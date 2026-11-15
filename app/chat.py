"""Existing Chat key recovery; private keys live only in a short local session."""
from contextlib import contextmanager
import importlib
import json
import sys
import threading
import time

from app.x_client import XApiError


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
    def __init__(self, x_client, sdk, chat, sender_id, own_keys):
        self.x = x_client
        self.sdk = sdk
        self.chat = chat
        self.sender_id = sender_id
        self.own_keys = own_keys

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
            return cls(x_client, sdk, chat, sender_id, keys)
        except Exception:
            if chat is not None:
                chat.lock()
            raise ChatError('Chat unlock failed. No automatic retry was made. Verify the passcode locally; do not guess.') from None

    def close(self):
        self.chat.lock()

    def prepare(self, recipient_id, body):
        if not numeric_id(recipient_id) or recipient_id == self.sender_id:
            raise ChatError('Recipient must be another numeric X user ID.')
        peer_keys = self.x.get(f'users/{recipient_id}/public_keys', {'public_key.fields':
            'public_key_version,public_key,signing_public_key,identity_public_key_signature'},
            {'users.read', 'dm.read'}).get('data', [])
        signing_keys = []
        try:
            for user_id, keys in ((self.sender_id, self.own_keys), (recipient_id, peer_keys)):
                for key in keys:
                    signing_keys.append({'user_id': user_id, 'public_key_version': str(key['public_key_version']),
                        'public_key': key['signing_public_key'], 'identity_public_key': key['public_key'],
                        'identity_public_key_signature': key['identity_public_key_signature']})
            self.chat.set_signing_keys(signing_keys)
            response = self.x.get(f'chat/conversations/{recipient_id}/events', {'max_results': 10,
                'chat_message_event.fields': 'sender_id,created_at,conversation_key_version'},
                {'users.read', 'dm.read'})
            expected = '-'.join(sorted([self.sender_id, recipient_id], key=int))
            events = response.get('data', [])
            for event in events:
                if (event.get('conversation_id', expected).replace(':', '-') != expected
                        or event.get('sender_id') not in (None, self.sender_id, recipient_id)):
                    raise ChatError('Conversation participants do not match. Send blocked.')
            raw = [event['encoded_event'] for event in events if event.get('encoded_event')]
            raw += response.get('meta', {}).get('conversation_key_events', [])
            result = self.chat.decrypt_events(self.sdk.DecryptEventsParams(list(dict.fromkeys(raw))))
            if result.get('errors') or not result.get('conversation_keys', {}).get('latest_version'):
                raise ChatError('No verified conversation key was found in the bounded history, or decoding failed. Send blocked; new conversations are not provisioned by this build.')
            payload = self.chat.encrypt_message(self.sdk.EncryptMessageParams(expected, body))
            return {'message_id': payload.message_id,
                    'encoded_message_create_event': payload.encoded_message_create_event,
                    'encoded_message_event_signature': payload.encoded_message_event_signature,
                    'xdk_version': payload.xdk_version}
        except ChatError:
            raise
        except XApiError as exc:
            raise ChatError(str(exc)) from None
        except Exception:
            raise ChatError('Could not prepare a verified encrypted Chat message. No message was sent.') from None

    def transmit(self, recipient_id, payload):
        return self.x.send_chat(self.sender_id, recipient_id, payload)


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
