from types import SimpleNamespace
import unittest

from app.chat import ChatError, XChatBackend


class MixedHistoryTests(unittest.TestCase):
    def backend(self, *, encrypted=True, bad_key=False):
        self.encrypted = 0
        self.recovery_inputs = []
        test = self

        class Chat:
            def set_signing_keys(self, keys):
                pass

            def decrypt_events(self, raw):
                test.recovery_inputs.append(raw)
                errors = {'plain': 'not a signed encrypted event'} if 'plaintext' in raw else {}
                if bad_key:
                    errors['key'] = 'invalid signature'
                return {'conversation_keys': {'latest_version': '1' if 'key' in raw else None}, 'errors': errors}

            def encrypt_message(self, params):
                test.encrypted += 1
                return SimpleNamespace(message_id='fresh', encoded_message_create_event='cipher',
                    encoded_message_event_signature='signature', xdk_version='0.7.2')

        def get(path, params, scopes):
            if path.endswith('/public_keys'):
                return {'data': [{'public_key_version': '1', 'public_key': 'identity',
                    'signing_public_key': 'signing', 'identity_public_key_signature': 'binding'}]}
            events = [{'id': '1', 'sender_id': '999', 'conversation_id': '123-999', 'encoded_event': 'plaintext'}]
            if encrypted:
                events.append({'id': '2', 'sender_id': '123', 'conversation_id': '123-999',
                    'encoded_event': 'encrypted', 'conversation_key_version': '1'})
            return {'data': events, 'meta': {'conversation_key_events': ['key'] if encrypted else []}}

        sdk = SimpleNamespace(DecryptEventsParams=lambda raw: raw, EncryptMessageParams=lambda *args: args)
        return XChatBackend(SimpleNamespace(get=get), sdk, Chat(), '999', [], '1')

    def test_plaintext_request_does_not_block_verified_encrypted_key_recovery(self):
        backend = self.backend()
        payload = backend.prepare('123', 'A newly approved message')
        self.assertEqual(payload['message_id'], 'fresh')
        self.assertEqual(self.encrypted, 1)
        self.assertEqual(set(self.recovery_inputs[0]), {'key', 'encrypted'})

    def test_invalid_key_still_blocks_even_with_plaintext_history(self):
        backend = self.backend(bad_key=True)
        with self.assertRaises(ChatError):
            backend.prepare('123', 'Approved')
        self.assertEqual(self.encrypted, 0)

    def test_plaintext_only_history_never_initializes_a_replacement_key(self):
        backend = self.backend(encrypted=False)
        with self.assertRaises(ChatError):
            backend.prepare('123', 'Approved', allow_new=True)
        self.assertEqual(self.encrypted, 0)
