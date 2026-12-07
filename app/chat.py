"""Existing Chat key recovery; private keys live only in a short local session."""
from contextlib import contextmanager
from datetime import datetime, timezone
import importlib
import json
import sys
import threading
import time

from app.x_client import XApiError
from app.conversation_state import CAPABILITY_FIELDS, CONVERSATION_FIELDS, empty_direct_metadata, empty_history, recipient_capability


class ChatError(ValueError):
    """Only deliberately constructed operator-safe messages cross this boundary."""


def numeric_id(value):
    return isinstance(value, str) and value.isascii() and value.isdigit() and 1 <= len(value) <= 30


def load_sdk(settings):
    try:
        try:
            sdk = importlib.import_module('chat_xdk')
        except ImportError:
            sys.path.insert(0, str(settings.root / '.local' / 'sdk'))
            sdk = importlib.import_module('chat_xdk')
        if sdk.__version__ != '0.7.2':
            raise ChatError('This integration requires chatxdk==0.7.2. Install requirements-chat.txt.')
        return sdk
    except (ImportError, OSError):
        raise ChatError('Chat SDK unavailable. Install it with python -m pip install -r requirements-chat.txt.') from None


class XChatBackend:
    def __init__(self, x_client, sdk, chat, sender_id, own_keys, identity_version=None):
        self.x = x_client
        self.sdk = sdk
        self.chat = chat
        self.sender_id = sender_id
        self.own_keys = own_keys
        self.identity_version = identity_version

    @classmethod
    def recover(cls, settings, x_client, pin):
        sdk = load_sdk(settings)
        identity = x_client.get('users/me', {}, {'users.read', 'dm.read'})
        sender_id = identity.get('data', {}).get('id')
        if not numeric_id(sender_id):
            raise ChatError('X identity could not be verified. No recovery attempted.')
        keys = x_client.get(f'users/{sender_id}/public_keys', {'public_key.fields':
            'public_key_version,public_key,signing_public_key,identity_public_key_signature,juicebox_config'},
            {'users.read', 'dm.read'}).get('data', [])
        recoverable = [key for key in keys if key.get('juicebox_config')]
        if len(recoverable) != 1:
            raise ChatError('Expected exactly one existing recoverable key. No passcode attempted; no keys were created.')
        record = recoverable[0]
        chat = None
        try:
            config = record['juicebox_config']
            chat = sdk.Chat(config if isinstance(config, str) else json.dumps(config))
            chat.unlock(pin)  # Exactly one recovery attempt, never setup/reset/export.
            if not chat.matches_registered_key(record['public_key']):
                raise ChatError('Recovered key does not match the registered account. Chat remains locked.')
            chat.set_identity(sdk.SetIdentityParams(sender_id, str(record['public_key_version'])))
            chat.set_reject_unverified(True)
            chat.set_cache_keys(True)
            return cls(x_client, sdk, chat, sender_id, keys, str(record['public_key_version']))
        except Exception:
            if chat is not None:
                chat.lock()
            raise ChatError('Chat unlock failed. No automatic retry was made. Verify the passcode locally; do not guess.') from None

    def close(self):
        self.chat.lock()

    def delivery_mode(self, recipient_id):
        if not numeric_id(recipient_id) or recipient_id == self.sender_id:
            raise ChatError('Choose another numeric X account as recipient.')
        response = self.x.get(f'chat/conversations/{recipient_id}', CAPABILITY_FIELDS, {'users.read', 'dm.read'})
        mode = recipient_capability(response, self.sender_id, recipient_id)
        if mode is None:
            raise ChatError('X did not return a verifiable recipient message capability. No message was prepared.')
        return mode

    def prepare(self, recipient_id, body, allow_new=False):
        if not numeric_id(recipient_id) or recipient_id == self.sender_id:
            raise ChatError('Recipient must be another numeric X user ID.')
        try:
            peer_keys = self.x.get(f'users/{recipient_id}/public_keys', {'public_key.fields':
                'public_key_version,public_key,signing_public_key,identity_public_key_signature'},
                {'users.read', 'dm.read'}).get('data', [])
            if not peer_keys:
                raise ChatError('Recipient has no available Chat public keys. No conversation was created.')
            signing_keys = []
            for user_id, keys in ((self.sender_id, self.own_keys), (recipient_id, peer_keys)):
                for key in keys:
                    signing_keys.append({'user_id': user_id, 'public_key_version': str(key['public_key_version']),
                        'public_key': key['signing_public_key'], 'identity_public_key': key['public_key'],
                        'identity_public_key_signature': key['identity_public_key_signature']})
            self.chat.set_signing_keys(signing_keys)
            try:
                response = self.x.get(f'chat/conversations/{recipient_id}/events', {'max_results': 10,
                    'chat_message_event.fields': 'sender_id,created_at,conversation_key_version'},
                    {'users.read', 'dm.read'})
            except XApiError as exc:
                if exc.status_code != 404:
                    raise
                response = {'data': [], 'meta': {}}
            expected = '-'.join(sorted([self.sender_id, recipient_id], key=int))
            events = response.get('data', [])
            for event in events:
                if (event.get('conversation_id', expected).replace(':', '-') != expected
                        or event.get('sender_id') not in (None, self.sender_id, recipient_id)):
                    raise ChatError('Conversation participants do not match. Send blocked.')
            key_events = response.get('meta', {}).get('conversation_key_events', [])
            if events or key_events:
                # A message request can precede an encrypted Chat conversation.
                # That plaintext event is not evidence for encrypted key recovery
                # and must not be fed into the strict encrypted-event decoder.
                raw = [event['encoded_event'] for event in events
                       if event.get('encoded_event') and event.get('conversation_key_version')] + key_events
                if not raw:
                    raise ChatError('Existing history has no encrypted key events to recover. Send blocked; keys will not be replaced.')
                result = self.chat.decrypt_events(self.sdk.DecryptEventsParams(list(dict.fromkeys(raw))))
                if result.get('errors') or not result.get('conversation_keys', {}).get('latest_version'):
                    raise ChatError('Existing history has missing or unverified keys. Send blocked; existing keys will not be rotated.')
                payload = self.chat.encrypt_message(self.sdk.EncryptMessageParams(expected, body))
                return self.message_payload(payload)
            if not allow_new:
                raise ChatError('No existing conversation key was found. Enable new-conversation initialization in the send confirmation to proceed.')
            if response.get('meta', {}).get('next_token') or response.get('meta', {}).get('has_more'):
                raise ChatError('More existing history remains. Sync it first; no key initialization was attempted.')
            try:
                metadata = self.x.get(f'chat/conversations/{recipient_id}', CONVERSATION_FIELDS, {'users.read', 'dm.read'})
            except XApiError as exc:
                if exc.status_code != 404:
                    raise
            else:
                if not (empty_direct_metadata(metadata, self.sender_id, recipient_id) and empty_history(response)):
                    raise ChatError('A conversation already exists but its key is unavailable. Sync existing history; keys will not be rotated.')
            return self.prepare_new(recipient_id, body, peer_keys, expected)
        except ChatError:
            raise
        except XApiError as exc:
            raise ChatError(str(exc)) from None
        except Exception:
            raise ChatError('Could not prepare a verified encrypted Chat message. No message was sent.') from None

    @staticmethod
    def message_payload(payload):
        return {'message_id': payload.message_id,
                'encoded_message_create_event': payload.encoded_message_create_event,
                'encoded_message_event_signature': payload.encoded_message_event_signature,
                'xdk_version': payload.xdk_version}

    def prepare_new(self, recipient_id, body, peer_keys, expected):
        own = [key for key in self.own_keys if str(key['public_key_version']) == self.identity_version]
        if len(own) != 1 or not self.chat.matches_registered_key(own[0]['public_key']):
            raise ChatError('The unlocked sender identity does not match exactly one registered key. Initialization blocked.')
        if any(not str(key['public_key_version']).isascii() or not str(key['public_key_version']).isdigit() for key in peer_keys):
            raise ChatError('Recipient key versions could not be ordered safely. Initialization blocked.')
        latest = max(int(key['public_key_version']) for key in peer_keys)
        peers = [key for key in peer_keys if int(key['public_key_version']) == latest]
        if len(peers) != 1:
            raise ChatError('Recipient has ambiguous latest keys. Initialization blocked.')
        inputs = []
        for user_id, key in ((self.sender_id, own[0]), (recipient_id, peers[0])):
            if self.chat.verify_key_binding(key['public_key'], key['signing_public_key'],
                                             key['identity_public_key_signature']) is not True:
                raise ChatError('A participant public-key binding failed verification. No keys were registered.')
            inputs.append({'user_id': user_id, 'identity_public_key': key['public_key'],
                           'public_key_version': str(key['public_key_version'])})
        prepared = self.chat.prepare_conversation_key_change(self.sdk.ConversationKeyChangeParams(inputs))
        try:
            if prepared['conversation_id'].replace(':', '-') != expected:
                raise ChatError('Prepared conversation participants do not match. Initialization blocked.')
            if not isinstance(prepared['conversation_key'], bytes) or len(prepared['conversation_key']) != 32:
                raise ChatError('SDK returned an invalid conversation key. Initialization blocked.')
            key_body = {'conversation_key_version': prepared['conversation_key_version'],
                'conversation_participant_keys': [
                    {field: key[field] for field in ('user_id', 'encrypted_conversation_key', 'public_key_version')}
                    for key in prepared['conversation_participant_keys']],
                'action_signatures': [
                    {'message_id': sig['message_id'], 'encoded_message_event_detail': sig['encoded_message_event_detail'],
                     'message_event_signature': {field: sig['message_event_signature'][field]
                        for field in ('signature', 'public_key_version', 'signature_version')}}
                    for sig in prepared['action_signatures']]}
            payload = self.chat.encrypt_message(self.sdk.EncryptMessageParams(expected, body,
                conversation_key=prepared['conversation_key'], conversation_key_version=prepared['conversation_key_version']))
            return self.message_payload(payload) | {'conversation_setup': {'payload': key_body, 'conversation_id': expected}}
        finally:
            # Never export or return the raw key; the SDK argument is RAM-only.
            prepared.pop('conversation_key', None)

    def register_conversation(self, recipient_id, payload):
        return self.x.add_conversation_keys(self.sender_id, recipient_id, payload)

    def transmit(self, recipient_id, payload):
        if payload.get('transport')=='direct_message':
            return self.x.send_direct_message(self.sender_id,recipient_id,payload['content']['message']['text'])
        return self.x.send_chat(self.sender_id, recipient_id, payload)

    def transmit_new(self, conversation_id, payload):
        return self.x.send_chat(self.sender_id, conversation_id, payload)

    def begin_sync(self, recipient_id):
        if not numeric_id(recipient_id) or recipient_id == self.sender_id:
            raise ChatError('Choose another numeric X account as the conversation participant.')
        identity = self.x.get('users/me', {}, {'users.read', 'dm.read'})
        if identity.get('data', {}).get('id') != self.sender_id:
            raise ChatError('Connected X account changed. Lock Chat and unlock the correct account.')
        peers = self.x.get(f'users/{recipient_id}/public_keys', {'public_key.fields':
            'public_key_version,public_key,signing_public_key,identity_public_key_signature'},
            {'users.read', 'dm.read'}).get('data', [])
        try:
            signing = []
            for user_id, keys in ((self.sender_id, self.own_keys), (recipient_id, peers)):
                for key in keys:
                    signing.append({'user_id': user_id, 'public_key_version': str(key['public_key_version']),
                        'public_key': key['signing_public_key'], 'identity_public_key': key['public_key'],
                        'identity_public_key_signature': key['identity_public_key_signature']})
            self.chat.set_signing_keys(signing)
        except Exception:
            raise ChatError('Could not load signing keys for this conversation. Sync stopped.') from None

    def begin_dm_sync(self,recipient_id):
        if not numeric_id(recipient_id) or recipient_id==self.sender_id:
            raise ChatError('Choose another numeric X account.')
        identity=self.x.get('users/me',{}, {'users.read','dm.read'})
        if identity.get('data',{}).get('id')!=self.sender_id:
            raise ChatError('Connected sender changed. Sync stopped.')

    def read_dm_page(self,recipient_id,token=None):
        expected='-'.join(sorted((self.sender_id,recipient_id),key=int))
        params={'max_results':10,'event_types':'MessageCreate',
            'dm_event.fields':'id,event_type,text,created_at,dm_conversation_id',
            'expansions':'sender_id','user.fields':'id'}
        if token is not None:params['pagination_token']=token
        response=self.x.get(f'dm_conversations/{expected}/dm_events',params,{'users.read','dm.read'})
        return decode_dm_page(response,self.sender_id,recipient_id)

    def read_page(self, recipient_id, token=None):
        params = {'max_results': 10, 'chat_message_event.fields': 'sender_id,created_at,conversation_key_version'}
        if token is not None:
            params['pagination_token'] = token
        response = self.x.get(f'chat/conversations/{recipient_id}/events', params, {'users.read', 'dm.read'})
        return decode_page(self.chat, self.sdk, response, self.sender_id, recipient_id)


def event_time(event, wire):
    try:
        milliseconds = event.get('created_at_msec')
        if isinstance(milliseconds, (int, float)) and not isinstance(milliseconds, bool):
            return datetime.fromtimestamp(milliseconds / 1000, timezone.utc)
        value = wire.get('created_at')
        if isinstance(value, str):
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
            return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except (ValueError, OverflowError, OSError):
        pass
    return None


def decode_dm_page(response,sender_id,recipient_id):
    expected='-'.join(sorted((sender_id,recipient_id),key=int))
    events=response.get('data',[]);meta=response.get('meta',{})
    if not isinstance(events,list) or len(events)>10 or not isinstance(meta,dict):
        raise ChatError('Invalid bounded Direct Messages history page.')
    records=[];failures=0
    for event in events:
        if not isinstance(event,dict) or not numeric_id(event.get('id')):
            raise ChatError('Invalid DM event identity.')
        trusted=(event.get('dm_conversation_id')==expected and event.get('sender_id') in (sender_id,recipient_id)
                 and event.get('event_type')=='MessageCreate' and isinstance(event.get('text'),str)
                 and len(event['text'])<=10000)
        if not trusted:failures+=1
        records.append({'id':event['id'],'event_type':'Message' if trusted else 'Unavailable',
            'message_id':event['id'] if trusted else '', 'author_id':event.get('sender_id','') if trusted else '',
            'verified':False,'api_authenticated':trusted,'body':event['text'] if trusted else '',
            'occurred_at':event_time({},event) if trusted else None})
    token=meta.get('next_token')
    if token is not None and (not isinstance(token,str) or not 1<=len(token)<=4096):
        raise ChatError('Invalid DM history cursor.')
    return {'events':records,'next_token':token,'failures':failures}


def decode_page(chat, sdk, response, sender_id, recipient_id, keyless=False):
    """Bind decrypted data to its original wire event, never to array position.

    keyless (hosted mode, no Chat keys): an encrypted event that cannot be read is
    kept as 'Encrypted' with only the sender and time X reports for it, so the app
    can say that something arrived. Its content and kind (read receipt, reaction or
    reply) stay unknown, and it is never treated as readable text.
    """
    expected = '-'.join(sorted([sender_id, recipient_id], key=int))
    wires = response.get('data', [])
    meta = response.get('meta', {})
    if not isinstance(wires, list) or len(wires) > 10 or not isinstance(meta, dict):
        raise ChatError('X returned an invalid conversation page. Cursor was not advanced.')
    for wire in wires:
        if (not isinstance(wire, dict) or not isinstance(wire.get('id'), str) or not wire['id']
                or len(wire['id']) > 100
                or wire.get('conversation_id', expected).replace(':', '-') != expected
                or wire.get('sender_id') not in (None, sender_id, recipient_id)):
            raise ChatError('Conversation metadata does not match the requested participants. Cursor was not advanced.')
    # Decode API-reported unencrypted events with a separate, keyless instance.
    # Never relax signature enforcement on the unlocked encrypted-chat instance.
    plaintext = {}
    candidates=[w for w in wires if not w.get('conversation_key_version') and w.get('encoded_event')]
    if candidates and hasattr(sdk,'Chat'):
        decoder=None
        try:
            decoder=sdk.Chat()
            decoder.set_reject_unverified(False)
            plain=decoder.decrypt_events(sdk.DecryptEventsParams([w['encoded_event'] for w in candidates]))
            for wire in candidates:
                matches=[x.get('event') for x in plain.get('events',[]) if x.get('original_b64')==wire['encoded_event']]
                event=matches[0] if len(matches)==1 and isinstance(matches[0],dict) else {}
                content=event.get('content',{})
                if (event.get('type')=='Message' and isinstance(content,dict) and content.get('content_type')=='Text'
                        and event.get('sender_id')==wire.get('sender_id') and event.get('sender_id') in (sender_id,recipient_id)
                        and str(event.get('conversation_id','')).replace(':','-')==expected
                        and not event.get('conversation_key_version')
                        and isinstance(content.get('text'),str) and len(content['text'])<=10000):
                    plaintext[wire['id']]=event
        except Exception:
            pass  # Unresolved events remain unverified in the normal decoder.
        finally:
            if decoder is not None: decoder.lock()
    raw = [wire['encoded_event'] for wire in wires if wire.get('encoded_event') and wire['id'] not in plaintext]
    raw += meta.get('conversation_key_events', [])
    try:
        result = chat.decrypt_events(sdk.DecryptEventsParams(list(dict.fromkeys(raw))))
        decoded = {item['original_b64']: item['event'] for item in result.get('events', [])
                   if item.get('original_b64') and isinstance(item.get('event'), dict)}
    except Exception:
        raise ChatError('Could not decode this Chat page. Cursor was not advanced; no automatic retry was made.') from None
    records, failures = [], len(result.get('errors', {}))
    for wire in wires:
        if wire['id'] in plaintext:
            event=plaintext[wire['id']]
            records.append({'id':wire['id'],'event_type':'Message','author_id':event['sender_id'],
                'message_id':str(event.get('id') or '')[:100], 'verified':False,'api_authenticated':True,
                'body':event['content']['text'],'occurred_at':event_time(event,wire)})
            continue
        event = decoded.get(wire.get('encoded_event'), {})
        # Some SDK outputs omit original_b64. Only a unique matching server
        # sequence ID may bind it; never guess using the returned event order.
        if not event:
            matches = [item['event'] for item in result.get('events', []) if isinstance(item.get('event'), dict)
                       and item['event'].get('sequence_id') == wire['id']]
            event = matches[0] if len(matches) == 1 else {}
        if (keyless and not event and wire.get('conversation_key_version')
                and wire.get('sender_id') in (sender_id, recipient_id)):
            moment = event_time({}, wire)
            if moment is not None:
                records.append({'id': wire['id'], 'event_type': 'Encrypted', 'author_id': wire['sender_id'],
                    'message_id': '', 'verified': False, 'api_authenticated': True, 'body': '',
                    'occurred_at': moment})
                continue
        author = event.get('sender_id', '')
        conversation = event.get('conversation_id', '')
        verified = (event.get('verified') is True and isinstance(conversation, str)
                    and conversation.replace(':', '-') == expected and author in (sender_id, recipient_id)
                    and wire.get('sender_id', author) == author)
        content = event.get('content', {})
        kind = event.get('type', 'Unavailable')
        # Reactions, edits, receipts and system events are not text replies.
        is_text = kind == 'Message' and isinstance(content, dict) and content.get('content_type') == 'Text'
        text = content.get('text', '') if is_text and verified else ''
        if not isinstance(text, str) or len(text) > 10000:
            text, verified = '', False
        # Without keys (hosted mode) an unreadable event is expected, not an error:
        # it is kept as unavailable and the scan moves on to older history.
        if not keyless and (not event or (kind == 'Message' and not verified)):
            failures += 1
        event_type = 'Message' if is_text else (f'Message:{content.get("content_type", "Unknown")}'
            if kind == 'Message' and isinstance(content, dict) else kind)
        records.append({'id': wire['id'], 'event_type': str(event_type)[:60],
            'author_id': author if verified else '', 'message_id': str(event.get('id') or '')[:100] if verified else '',
            'verified': verified, 'body': text if verified else '', 'occurred_at': event_time(event, wire) if verified else None})
    next_token = meta.get('next_token')
    if next_token is not None and (not isinstance(next_token, str) or not 1 <= len(next_token) <= 4096):
        raise ChatError('X returned an invalid pagination cursor. Cursor was not advanced.')
    return {'events': records, 'next_token': next_token, 'failures': failures}


class ChatSessions:
    """Single-operator, browser-bound session. One worker per local app process."""
    def __init__(self, backend_factory, ttl=600, clock=time.monotonic):
        self.factory = backend_factory
        self.ttl = ttl
        self.clock = clock
        self.mutex = threading.RLock()
        self.backend = None
        self.owner = None
        self.expires = 0
        self.timer = None

    def _close(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        backend, self.backend = self.backend, None
        self.owner = None
        self.expires = 0
        if backend:
            backend.close()

    def _expire(self):
        with self.mutex:
            if self.backend and self.clock() >= self.expires:
                self._close()

    def unlock(self, owner, pin):
        with self.mutex:
            try:
                self._close()
                if not pin or len(pin) > 256:
                    raise ChatError('Enter your existing Chat passcode. No recovery attempted.')
                self.backend = self.factory(pin)
                self.owner = owner
                self.expires = self.clock() + self.ttl
                self.timer = threading.Timer(self.ttl, self._expire)
                self.timer.daemon = True
                self.timer.start()
            finally:
                pin[:] = b'\x00' * len(pin)

    def status(self, owner):
        with self.mutex:
            self._expire()
            unlocked = self.backend is not None and self.owner == owner
            return {'unlocked': unlocked, 'sender_id': self.backend.sender_id if unlocked else None,
                    'seconds_left': max(0, int(self.expires - self.clock())) if unlocked else 0}

    @contextmanager
    def lease(self, owner):
        with self.mutex:
            self._expire()
            if self.backend is None or self.owner != owner:
                raise ChatError('Chat is locked or the session expired. Unlock from Settings before sending.')
            yield self.backend

    def lock(self, owner=None):
        with self.mutex:
            if owner is None or self.owner == owner:
                self._close()
