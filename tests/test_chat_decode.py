from datetime import datetime, timezone
from types import SimpleNamespace
import unittest

from app.chat import ChatError, XChatBackend, decode_page


class DecodePageTests(unittest.TestCase):
    def test_plaintext_is_api_authenticated_using_a_separate_keyless_decoder(self):
        wire=self.wire()
        event=self.decoded(verified=False)['event']
        calls=[]
        class Keyless:
            def set_reject_unverified(self,value):calls.append(('reject',value))
            def decrypt_events(self,raw):return {'events':[{'original_b64':'raw-1','event':event}],'errors':{}}
            def lock(self):calls.append(('lock',True))
        chat=SimpleNamespace(decrypt_events=lambda raw:{'events':[],'errors':{}})
        sdk=SimpleNamespace(Chat=Keyless,DecryptEventsParams=lambda raw:raw)
        result=decode_page(chat,sdk,{'data':[wire],'meta':{}},'999','123')
        record=result['events'][0]
        self.assertFalse(record['verified'])
        self.assertTrue(record['api_authenticated'])
        self.assertEqual(record['body'],'Private text 1')
        self.assertEqual(result['failures'],0)
        self.assertEqual(calls,[('reject',False),('lock',True)])

    def test_encrypted_or_wrong_sender_cannot_be_accepted_by_plaintext_decoder(self):
        for encrypted,wrong in [(True,False),(False,True)]:
            wire=self.wire()
            if encrypted:wire['conversation_key_version']='1'
            event=self.decoded(verified=False,sender='777' if wrong else '123')['event']
            class Keyless:
                def set_reject_unverified(self,value):pass
                def decrypt_events(self,raw):return {'events':[{'original_b64':'raw-1','event':event}],'errors':{}}
                def lock(self):pass
            sdk=SimpleNamespace(Chat=Keyless,DecryptEventsParams=lambda raw:raw)
            chat=SimpleNamespace(decrypt_events=lambda raw:{'events':[],'errors':{}})
            result=decode_page(chat,sdk,{'data':[wire],'meta':{}},'999','123')
            self.assertFalse(result['events'][0].get('api_authenticated',False))
            self.assertFalse(result['events'][0]['verified'])
            self.assertEqual(result['events'][0]['body'],'')

    def wire(self, event_id='1', encoded='raw-1', sender='123'):
        return {'id': event_id, 'encoded_event': encoded, 'sender_id': sender,
                'conversation_id': '123-999', 'created_at': '2026-11-16T00:00:00Z'}

    def decoded(self, raw='raw-1', event_id='1', sender='123', conversation='123:999', verified=True, kind='Text'):
        return {'original_b64': raw, 'event': {'type': 'Message', 'sequence_id': event_id,
            'id': 'message-' + event_id, 'conversation_id': conversation, 'sender_id': sender,
            'created_at_msec': 1794787200000, 'verified': verified,
            'content': {'content_type': kind, 'text': 'Private text ' + event_id}}}

    def decode(self, wires, decoded, errors=None, meta=None):
        self.raw_inputs = None
        def decrypt(raw):
            self.raw_inputs = raw
            return {'events': decoded, 'errors': errors or {}}
        chat = SimpleNamespace(decrypt_events=decrypt)
        sdk = SimpleNamespace(DecryptEventsParams=lambda raw: raw)
        return decode_page(chat, sdk, {'data': wires, 'meta': meta or {}}, '999', '123')

    def test_reordered_sdk_results_bind_by_original_ciphertext_not_array_index(self):
        result = self.decode([self.wire(), self.wire('2', 'raw-2', '999')],
            [self.decoded('raw-2', '2', '999'), self.decoded()],
            meta={'next_token': 'next', 'conversation_key_events': ['key-event']})
        self.assertEqual(result['events'][0]['body'], 'Private text 1')
        self.assertEqual(result['events'][1]['author_id'], '999')
        self.assertEqual(result['next_token'], 'next')
        self.assertEqual(result['failures'], 0)
        self.assertIn('key-event', self.raw_inputs)
        self.assertEqual(result['events'][0]['occurred_at'].tzinfo, timezone.utc)

    def test_unverified_wrong_sender_or_other_conversation_never_yield_private_text(self):
        for decoded in [self.decoded(verified=False), self.decoded(sender='777'),
                        self.decoded(conversation='123:777'), self.decoded(sender='999')]:
            with self.subTest(decoded=decoded):
                result = self.decode([self.wire()], [decoded])
                event = result['events'][0]
                self.assertFalse(event['verified'])
                self.assertEqual((event['body'], event['author_id']), ('', ''))
                self.assertGreater(result['failures'], 0)

    def test_reaction_and_edit_are_not_text_reply_events(self):
        for content_type in ('Reaction', 'Edit', 'MarkRead'):
            result = self.decode([self.wire()], [self.decoded(kind=content_type)])
            self.assertEqual(result['events'][0]['event_type'], 'Message:' + content_type)
            self.assertEqual(result['events'][0]['body'], '')

    def test_missing_original_uses_only_matching_sequence_id(self):
        decoded = self.decoded()
        del decoded['original_b64']
        result = self.decode([self.wire()], [decoded])
        self.assertTrue(result['events'][0]['verified'])
        decoded['event']['sequence_id'] = 'unrelated'
        result = self.decode([self.wire()], [decoded])
        self.assertEqual(result['events'][0]['body'], '')
        self.assertGreater(result['failures'], 0)

    def test_metadata_mismatch_and_invalid_cursor_are_rejected(self):
        with self.assertRaises(ChatError):
            self.decode([self.wire(sender='777')], [self.decoded()])
        with self.assertRaises(ChatError):
            self.decode([self.wire()], [self.decoded()], meta={'next_token': ['invalid']})

    def test_request_uses_bounded_pagination_and_read_scopes(self):
        requests = []
        def get(path, params, scopes):
            requests.append((path, params, scopes))
            return {'data': [], 'meta': {}}
        chat = SimpleNamespace(decrypt_events=lambda raw: {'events': [], 'errors': {}})
        backend = XChatBackend(SimpleNamespace(get=get), SimpleNamespace(DecryptEventsParams=lambda raw: raw), chat, '999', [])
        backend.read_page('123', 'cursor')
        self.assertEqual(requests[0][0], 'chat/conversations/123/events')
        self.assertEqual(requests[0][1]['pagination_token'], 'cursor')
        self.assertEqual(requests[0][1]['max_results'], 10)
        self.assertEqual(requests[0][2], {'users.read', 'dm.read'})
