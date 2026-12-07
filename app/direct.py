"""Hosted mode: send and sync through X's Direct Messages API, no Chat passcode.

The connected X account (from the browser OAuth flow) is the sender. Messages go
to POST /2/dm_conversations/with/{id}/messages; they are not end-to-end encrypted.
All approval, contact-basis and duplicate guards in app.sending still apply.
"""
from contextlib import contextmanager
import json
import threading

from app.chat import ChatError, decode_dm_page, decode_page, load_sdk, numeric_id
from app.conversation_state import CAPABILITY_FIELDS, recipient_capability
from app.x_client import XApiError

# X reports how this sender can reach the recipient. The Direct Messages API can
# deliver a plain message request in both cases; 'none' means X blocks contact.
DM_MODES = ('unencrypted', 'encrypted')


class DirectBackend:
    dm_only = True

    def __init__(self, settings, x_client, sender_id, username=''):
        self.settings = settings
        self.x = x_client
        self.sender_id = sender_id
        self.username = username
        self._sdk = None
        self._sdk_checked = False

    def close(self):
        pass

    def keyless_sdk(self):
        """The optional Chat SDK decodes plaintext Chat history without any keys."""
        if not self._sdk_checked:
            self._sdk_checked = True
            try:
                self._sdk = load_sdk(self.settings)
            except ChatError:
                self._sdk = None
        return self._sdk

    def delivery_mode(self, recipient_id):
        if not numeric_id(recipient_id) or recipient_id == self.sender_id:
            raise ChatError('Choose another X account as the recipient.')
        try:
            response = self.x.get(f'chat/conversations/{recipient_id}', CAPABILITY_FIELDS, {'users.read', 'dm.read'})
        except XApiError as exc:
            raise ChatError(str(exc)) from None
        mode = recipient_capability(response, self.sender_id, recipient_id)
        if mode is None:
            raise ChatError('X did not say whether this person can receive your messages. Nothing was sent.')
        return mode

    def prepare(self, recipient_id, body, allow_new=False):
        raise ChatError('Encrypted Chat is not used in the hosted app. Messages go through the Direct Messages API.')

    def register_conversation(self, recipient_id, payload):
        raise ChatError('Encrypted Chat is not used in the hosted app.')

    def transmit(self, recipient_id, payload):
        if payload.get('transport') != 'direct_message':
            raise ChatError('The hosted app only sends through the Direct Messages API.')
        return self.x.send_direct_message(self.sender_id, recipient_id, payload['content']['message']['text'],
                                          allowed_modes=DM_MODES)

    def transmit_new(self, conversation_id, payload):
        raise ChatError('Encrypted Chat is not used in the hosted app.')

    def _check_identity(self, recipient_id):
        if not numeric_id(recipient_id) or recipient_id == self.sender_id:
            raise ChatError('Choose another X account.')
        identity = self.x.get('users/me', {}, {'users.read', 'dm.read'})
        if identity.get('data', {}).get('id') != self.sender_id:
            raise ChatError('The connected X account changed. Reconnect X in Settings.')

    def begin_dm_sync(self, recipient_id):
        self._check_identity(recipient_id)

    def begin_sync(self, recipient_id):
        self._check_identity(recipient_id)
        if self.keyless_sdk() is None:
            raise ChatError('Chat history needs the optional Chat SDK on this server. Use Direct Messages history instead.')

    def read_dm_page(self, recipient_id, token=None):
        expected = '-'.join(sorted((self.sender_id, recipient_id), key=int))
        params = {'max_results': 10, 'event_types': 'MessageCreate',
                  'dm_event.fields': 'id,event_type,text,created_at,dm_conversation_id',
                  'expansions': 'sender_id', 'user.fields': 'id'}
        if token is not None:
            params['pagination_token'] = token
        response = self.x.get(f'dm_conversations/{expected}/dm_events', params, {'users.read', 'dm.read'})
        return decode_dm_page(response, self.sender_id, recipient_id)

    def read_page(self, recipient_id, token=None):
        """Chat history: plaintext replies are decoded; encrypted events stay unread."""
        sdk = self.keyless_sdk()
        if sdk is None:
            raise ChatError('Chat history needs the optional Chat SDK on this server. Use Direct Messages history instead.')
        params = {'max_results': 10, 'chat_message_event.fields': 'sender_id,created_at,conversation_key_version'}
        if token is not None:
            params['pagination_token'] = token
        response = self.x.get(f'chat/conversations/{recipient_id}/events', params, {'users.read', 'dm.read'})
        return decode_page(_NoKeys(), sdk, response, self.sender_id, recipient_id, keyless=True)


class _NoKeys:
    """Stands in for an unlocked Chat: no keys, so encrypted events stay unverified."""
    def decrypt_events(self, params):
        return {'events': [], 'errors': {}}


class ConnectedSessions:
    """Same interface as app.chat.ChatSessions, but 'unlocked' means 'X is connected'.

    Each app user ('owner') connects their own X account; the tokens and the
    account summary live in that user's folder (Settings.x_account_dir). Showing
    a page reads only those files and makes no X request. Sends re-check
    identity with X anyway.
    """
    def __init__(self, settings, x_client):
        self.settings = settings
        self.x = x_client
        self.mutex = threading.RLock()

    def client(self, owner):
        """This owner's X client, or None when the owner is not a signed-in user."""
        maker = getattr(self.x, 'for_owner', None)
        return maker(owner) if maker else self.x

    def account(self, owner=None):
        client = self.client(owner)
        if client is None:
            return None
        try:
            data = json.loads(client.account_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or not numeric_id(data.get('id')) or not client.token_path.is_file():
            return None
        return data

    def status(self, owner=None):
        account = self.account(owner)
        return {'unlocked': account is not None, 'sender_id': account['id'] if account else None,
                'username': account.get('username', '') if account else '',
                'name': account.get('name', '') if account else '', 'seconds_left': 0, 'connected': account is not None}

    @contextmanager
    def lease(self, owner=None):
        with self.mutex:
            account = self.account(owner)
            if account is None:
                raise ChatError('X is not connected. Open Settings and click Connect X.')
            yield DirectBackend(self.settings, self.client(owner), account['id'], account.get('username', ''))

    def remember(self, owner, account):
        client = self.client(owner)
        if client is None:
            raise ChatError('Sign in to the app before connecting X.')
        client.account_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = client.account_path.with_suffix('.tmp')
        temporary.write_text(json.dumps(account), encoding='utf-8')
        temporary.replace(client.account_path)

    def unlock(self, owner, pin):
        raise ChatError('The hosted app does not use a Chat passcode. Connect X in Settings instead.')

    def lock(self, owner=None):
        pass
