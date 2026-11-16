import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import httpx

from app.chat import ChatError, ChatSessions, XChatBackend
from app.config import ROOT, Settings
from app.x_client import XApiError, XClient


class SessionTests(unittest.TestCase):
    def test_pin_buffer_cleared_on_success_and_failure_and_owner_isolated(self):
        backend = SimpleNamespace(sender_id='999', close=lambda: None)
        manager = ChatSessions(lambda pin: backend)
        pin = bytearray(b'known-passcode')
        try:
            manager.unlock('browser-a', pin)
            self.assertEqual(pin, b'\x00' * len(pin))
            self.assertTrue(manager.status('browser-a')['unlocked'])
            self.assertFalse(manager.status('browser-b')['unlocked'])
            with self.assertRaises(ChatError), manager.lease('browser-b'):
                pass
            manager.lock('browser-b')
            self.assertTrue(manager.status('browser-a')['unlocked'])
        finally:
            manager.lock()
        def fail(pin):
            raise ChatError('Recovery failed; no retry.')
        manager = ChatSessions(fail)
        pin = bytearray(b'known-passcode')
        with self.assertRaises(ChatError):
            manager.unlock('browser-a', pin)
        self.assertEqual(pin, b'\x00' * len(pin))
        self.assertFalse(manager.status('browser-a')['unlocked'])

    def test_expiry_locks_keys_without_another_browser_request(self):
        closed = threading.Event()
        manager = ChatSessions(lambda pin: SimpleNamespace(sender_id='999', close=closed.set), ttl=0.03)
        manager.unlock('browser', bytearray(b'known'))
        try:
            self.assertTrue(closed.wait(timeout=2))
            self.assertFalse(manager.status('browser')['unlocked'])
        finally:
            manager.lock()


class CryptoTests(unittest.TestCase):
    def sdk(self, *, mismatch=False, unlock_error=False, decrypt_errors=False, key=True):
        self.unlock_calls = 0
        self.lock_calls = 0
        self.encrypt_calls = 0
        test = self
        class Chat:
            def __init__(self, config):
                pass
            def unlock(self, pin):
                test.unlock_calls += 1
                if unlock_error:
                    raise ValueError('secret SDK diagnostic')
            def lock(self):
                test.lock_calls += 1
            def matches_registered_key(self, key):
                return not mismatch
            def set_identity(self, params):
                pass
            def set_reject_unverified(self, value):
                test.assertTrue(value)
            def set_cache_keys(self, value):
                test.assertTrue(value)
            def set_signing_keys(self, keys):
                pass
            def decrypt_events(self, params):
                return {'conversation_keys': {'latest_version': '1' if key else None},
                        'errors': {'0': 'invalid'} if decrypt_errors else {}}
            def encrypt_message(self, params):
                test.encrypt_calls += 1
                return SimpleNamespace(message_id='id', encoded_message_create_event='cipher',
                    encoded_message_event_signature='sig', xdk_version='0.7.2')
        return SimpleNamespace(Chat=Chat, SetIdentityParams=lambda *args: args,
            DecryptEventsParams=lambda *args: args, EncryptMessageParams=lambda *args: args)

    def x(self, wrong_participant=False):
        key = {'public_key_version': '1', 'public_key': 'identity',
               'signing_public_key': 'signing', 'identity_public_key_signature': 'signature'}
        def get(path, params, scopes):
            if path == 'users/me':
                return {'data': {'id': '999'}}
            if path == 'users/999/public_keys':
                return {'data': [{**key, 'juicebox_config': {'secure': 'config'}}]}
            if path.endswith('/public_keys'):
                return {'data': [key]}
            return {'data': [{'sender_id': '777' if wrong_participant else '123',
                             'conversation_id': '123-999', 'encoded_event': 'event', 'conversation_key_version': '1'}]}
        return SimpleNamespace(get=get)

    def test_recovery_once_and_key_mismatch_locks_without_encrypting(self):
        for settings in ({'unlock_error': True}, {'mismatch': True}):
            with self.subTest(settings=settings), patch('app.chat.load_sdk', return_value=self.sdk(**settings)):
                with self.assertRaises(ChatError) as error:
                    XChatBackend.recover(None, self.x(), bytearray(b'known'))
                self.assertNotIn('secret SDK diagnostic', str(error.exception))
                self.assertEqual(self.unlock_calls, 1)
                self.assertEqual(self.lock_calls, 1)
                self.assertEqual(self.encrypt_calls, 0)

    def test_no_key_bad_signature_or_wrong_participant_blocks_encryption(self):
        for options, wrong in [({'key': False}, False), ({'decrypt_errors': True}, False), ({}, True)]:
            with self.subTest(options=options, wrong=wrong), patch('app.chat.load_sdk', return_value=self.sdk(**options)):
                backend = XChatBackend.recover(None, self.x(wrong), bytearray(b'known'))
                try:
                    with self.assertRaises(ChatError):
                        backend.prepare('123', 'Approved message')
                    self.assertEqual(self.encrypt_calls, 0)
                finally:
                    backend.close()

    def test_verified_key_allows_one_encrypted_payload(self):
        with patch('app.chat.load_sdk', return_value=self.sdk()):
            backend = XChatBackend.recover(None, self.x(), bytearray(b'known'))
            try:
                self.assertEqual(backend.prepare('123', 'Approved message')['message_id'], 'id')
                self.assertEqual(self.encrypt_calls, 1)
            finally:
                backend.close()


class SendTransportTests(unittest.TestCase):
    def test_sender_identity_change_blocks_post_and_missing_scope_blocks_reads(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = Settings(ROOT, Path(folder), 'sqlite://', '', '', 'http://localhost/callback')
            settings.token_path.write_text(json.dumps({'access_token': 'test', 'scope': 'users.read dm.write',
                'expires_at': time.time() + 7200}), encoding='utf-8')
            requests = []
            def handler(request):
                requests.append(request)
                self.assertEqual(request.method, 'GET')
                return httpx.Response(200, json={'data': {'id': 'different-account'}})
            client = XClient(settings, httpx.MockTransport(handler))
            with self.assertRaises(XApiError):
                client.send_chat('999', '123', {'message_id': 'test'})
            self.assertEqual(len(requests), 1)
            with self.assertRaises(XApiError):
                client.get('users/me', {}, {'users.read', 'dm.read'})
            self.assertEqual(len(requests), 1)
