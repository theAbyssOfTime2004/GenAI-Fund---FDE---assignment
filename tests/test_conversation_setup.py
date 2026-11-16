from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from sqlalchemy import select

import send_ledger
from app.chat import ChatError, ChatSessions, XChatBackend
from app.config import ROOT, Settings
from app.models import ConversationSetup
from app.sending import SendBlocked, body_digest, record_permission, send_approved, validate_setup
from app.x_client import XApiError, XClient
import httpx
from fastapi.testclient import TestClient
from app.main import create_app
from tests import test_web
from tests import test_sending


def setup_payload():
    return {'conversation_id': '123-999', 'payload': {'conversation_key_version': '17',
        'conversation_participant_keys': [
            {'user_id': user, 'encrypted_conversation_key': 'wrapped-' + user, 'public_key_version': '1'}
            for user in ('999', '123')],
        'action_signatures': [{'message_id': 'key-message', 'encoded_message_event_detail': 'signed-detail',
            'message_event_signature': {'signature': 'signature', 'public_key_version': '1', 'signature_version': '7'}}]}}


class SetupServiceTests(unittest.TestCase):
    token = test_sending.SendingTests.token
    campaign = test_sending.SendingTests.campaign
    discover = test_sending.SendingTests.discover
    review = test_sending.SendingTests.review
    action = test_sending.SendingTests.action
    latest = test_sending.SendingTests.latest
    unlock = test_sending.SendingTests.unlock
    permission = test_sending.SendingTests.permission
    send = test_sending.SendingTests.send
    attempt = test_sending.SendingTests.attempt
    tearDown = test_sending.SendingTests.tearDown

    def setUp(self):
        test_sending.SendingTests.setUp(self)
        self.registrations = 0
        self.target = None
        self.register_hook = None
        self.register_response = {'data': {'conversation_id': '123-999', 'sequence_id': 'key-sequence'}}
        original_prepare = self.backend.prepare
        def prepare(recipient, body, allow_new=False):
            if not allow_new:
                raise ChatError('New-conversation initialization was not enabled.')
            return original_prepare(recipient, body) | {'conversation_setup': setup_payload()}
        def register(recipient, payload):
            self.registrations += 1
            if self.register_hook:
                self.register_hook()
            if isinstance(self.register_response, Exception):
                raise self.register_response
            return self.register_response
        def transmit_new(conversation_id, payload):
            self.target = conversation_id
            self.assertNotIn('conversation_setup', payload)
            self.assertEqual(self.setup_record().status, 'accepted')
            return self.backend.transmit(conversation_id, payload)
        self.backend.prepare = prepare
        self.backend.register_conversation = register
        self.backend.transmit_new = transmit_new
        self.unlock()
        self.permission()

    def setup_record(self):
        with self.app.state.sessions() as db:
            return db.scalar(select(ConversationSetup))

    def test_reserve_then_register_then_send_once_to_returned_conversation_id(self):
        def inspect_reservation():
            self.assertEqual(self.setup_record().status, 'unknown')
            self.assertEqual(self.attempt().status, 'unknown')
            with closing(send_ledger.open_ledger(self.data / 'sends.sqlite3')) as ledger:
                self.assertEqual(send_ledger.existing(ledger, '999', '123')[0], 'unknown')
            self.assertEqual(self.backend.posts, 0)
        self.register_hook = inspect_reservation
        page = self.send(allow_new='yes')
        self.assertEqual(page.status_code, 200)
        self.assertEqual((self.setup_record().status, self.attempt().status), ('accepted', 'accepted'))
        self.assertEqual(self.target, '123-999')
        self.assertEqual(self.setup_record().sequence_id, 'key-sequence')
        self.assertEqual(self.send(allow_new='yes').status_code, 409)
        self.assertEqual((self.registrations, self.backend.posts), (1, 1))

    def test_missing_opt_in_blocks_all_writes(self):
        self.assertEqual(self.send().status_code, 409)
        self.assertEqual((self.registrations, self.backend.posts), (0, 0))
        self.assertIsNone(self.attempt())

    def test_registration_timeout_or_wrong_ack_never_sends_dm_or_retries(self):
        self.register_response = TimeoutError('private key diagnostics')
        page = self.send(allow_new='yes')
        self.assertNotIn('private key diagnostics', page.text)
        self.assertEqual(self.setup_record().status, 'unknown')
        self.assertEqual(self.attempt().status, 'unknown')
        self.assertEqual(self.backend.posts, 0)
        self.assertEqual(self.send(allow_new='yes').status_code, 409)
        self.assertEqual(self.registrations, 1)

    def test_ack_for_another_conversation_blocks_dm(self):
        self.register_response = {'data': {'conversation_id': '123-888', 'sequence_id': 'wrong'}}
        self.send(allow_new='yes')
        self.assertEqual(self.setup_record().status, 'unknown')
        self.assertEqual(self.backend.posts, 0)

    def test_revoked_consent_after_keys_are_registered_blocks_message(self):
        self.register_hook = lambda: record_permission(self.app.state.sessions, '999', '123',
            'opted_out', 'Recipient withdrew permission during initialization.')
        self.send(allow_new='yes')
        self.assertEqual(self.setup_record().status, 'accepted')
        self.assertEqual(self.attempt().status, 'blocked')
        self.assertEqual(self.backend.posts, 0)

    def test_message_timeout_does_not_repeat_key_registration(self):
        self.backend.response = TimeoutError('message timeout')
        self.send(allow_new='yes')
        self.assertEqual(self.setup_record().status, 'accepted')
        self.assertEqual(self.attempt().status, 'unknown')
        self.assertEqual(self.send(allow_new='yes').status_code, 409)
        self.assertEqual((self.registrations, self.backend.posts), (1, 1))

    def test_unknown_registration_stays_blocked_after_app_restart(self):
        self.register_response = TimeoutError('unknown registration result')
        self.send(allow_new='yes')
        manager = ChatSessions(lambda pin: test_sending.FakeBackend())
        with TestClient(create_app(self.settings, test_web.FakeX(), chat_sessions=manager)) as restarted:
            manager.unlock('new-owner', bytearray(b'known'))
            with self.assertRaises(SendBlocked):
                send_approved(restarted.app.state.sessions, self.settings, manager, 'new-owner',
                    1, '123', self.draft.id, body_digest(self.draft.body), '999', allow_new=True)
            self.assertEqual(self.setup_record().status, 'unknown')
            self.assertEqual(self.registrations, 1)
            self.assertEqual(self.backend.posts, 0)

    def test_setup_payload_rejects_raw_key_or_other_participant(self):
        bad = setup_payload()
        bad['payload']['conversation_key'] = 'RAW-PRIVATE-KEY'
        with self.assertRaises(ChatError):
            validate_setup(bad, '999', '123')
        bad = setup_payload()
        bad['payload']['conversation_participant_keys'][1]['user_id'] = '777'
        with self.assertRaises(ChatError):
            validate_setup(bad, '999', '123')

    def test_parallel_initialization_registers_and_sends_only_once(self):
        barrier = threading.Barrier(2)
        backends, managers = [], []
        class Backend(test_sending.FakeBackend):
            def __init__(self):
                super().__init__()
                self.registrations = 0
            def prepare(self, recipient, body, allow_new=False):
                barrier.wait(timeout=5)
                return super().prepare(recipient, body) | {'conversation_setup': setup_payload()}
            def register_conversation(self, recipient, payload):
                self.registrations += 1
                return {'data': {'conversation_id': '123-999', 'sequence_id': 'key-sequence'}}
            def transmit_new(self, conversation, payload):
                return self.transmit(conversation, payload)
        for _ in range(2):
            backend = Backend()
            manager = ChatSessions(lambda pin, backend=backend: backend)
            manager.unlock('owner', bytearray(b'known'))
            backends.append(backend)
            managers.append(manager)
        def send(manager):
            try:
                return send_approved(self.app.state.sessions, self.settings, manager, 'owner', 1, '123',
                    self.draft.id, body_digest(self.draft.body), '999', allow_new=True)
            except SendBlocked:
                return 'blocked'
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(send, managers))
            self.assertEqual(results.count('blocked'), 1)
            self.assertEqual(sum(item.registrations for item in backends), 1)
            self.assertEqual(sum(item.posts for item in backends), 1)
        finally:
            for manager in managers:
                manager.lock()


class SetupTransportTests(unittest.TestCase):
    def test_scaffold_rechecks_history_with_same_token_before_registration(self):
        from tests.test_conversation_state import scaffold, no_events
        for changed in (False, True):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as folder:
                settings=Settings(ROOT,Path(folder),'sqlite://','','','http://localhost/callback')
                settings.token_path.write_text(json.dumps({'access_token':'test',
                    'scope':'users.read dm.read dm.write','expires_at':time.time()+7200}))
                calls=[]
                def handler(request):
                    calls.append(request)
                    self.assertEqual(request.headers['Authorization'],'Bearer test')
                    if request.url.path=='/2/users/me': return httpx.Response(200,json={'data':{'id':'999'}})
                    if request.method=='POST': return httpx.Response(200,json={'data':{'conversation_id':'123-999','sequence_id':'key'}})
                    if request.url.path.endswith('/events'):
                        history=no_events()
                        if changed: history['meta']['conversation_key_events']=['racing-key']
                        return httpx.Response(200,json=history)
                    self.assertIn('newest_event_id',request.url.params['chat_conversation.fields'])
                    return httpx.Response(200,json=scaffold())
                client=XClient(settings,httpx.MockTransport(handler))
                if changed:
                    with self.assertRaises(XApiError): client.add_conversation_keys('999','123',setup_payload()['payload'])
                    self.assertEqual([r.method for r in calls],['GET','GET','GET'])
                else:
                    client.add_conversation_keys('999','123',setup_payload()['payload'])
                    self.assertEqual([r.method for r in calls],['GET','GET','GET','POST'])

    def test_registration_checks_identity_and_absence_with_same_token_before_post(self):
        for existing_status in (404, 200, 403):
            with self.subTest(existing_status=existing_status), tempfile.TemporaryDirectory() as folder:
                settings = Settings(ROOT, Path(folder), 'sqlite://', '', '', 'http://localhost/callback')
                settings.token_path.write_text(json.dumps({'access_token': 'test',
                    'scope': 'users.read dm.read dm.write', 'expires_at': time.time() + 7200}), encoding='utf-8')
                requests = []
                def handler(request):
                    requests.append(request)
                    self.assertEqual(request.headers['Authorization'], 'Bearer test')
                    if request.url.path == '/2/users/me':
                        return httpx.Response(200, json={'data': {'id': '999'}})
                    if request.method == 'GET':
                        return httpx.Response(existing_status, json={'data': {'conversation_id': '123-999'}})
                    self.assertEqual(request.url.path, '/2/chat/conversations/123/keys')
                    self.assertEqual(json.loads(request.content), setup_payload()['payload'])
                    return httpx.Response(200, json={'data': {'conversation_id': '123-999', 'sequence_id': 'event'}})
                client = XClient(settings, httpx.MockTransport(handler))
                if existing_status == 404:
                    client.add_conversation_keys('999', '123', setup_payload()['payload'])
                    self.assertEqual([request.method for request in requests], ['GET', 'GET', 'POST'])
                else:
                    with self.assertRaises(XApiError):
                        client.add_conversation_keys('999', '123', setup_payload()['payload'])
                    self.assertEqual([request.method for request in requests], ['GET', 'GET'])
class SetupCryptoTests(unittest.TestCase):
    def test_scaffold_with_explicit_empty_history_can_initialize(self):
        from tests.test_conversation_state import scaffold, no_events
        backend=self.backend()
        original=backend.x.get
        def get(path,params,scopes):
            if path.endswith('/events'): return no_events()
            if path=='chat/conversations/123': return scaffold()
            return original(path,params,scopes)
        backend.x.get=get
        backend.prepare('123','Approved message',allow_new=True)
        self.assertEqual(self.prepared,1)

    def test_scaffold_does_not_initialize_with_incomplete_or_nonempty_history(self):
        from tests.test_conversation_state import scaffold, no_events
        histories=[{'data':[],'meta':{}}, {'meta':{'has_more':True,'result_count':0}},
                   {'meta':{'has_more':False,'result_count':0,'conversation_key_events':['old-key']}}]
        for history in histories:
            backend=self.backend();original=backend.x.get
            def get(path,params,scopes):
                if path.endswith('/events'): return history
                if path=='chat/conversations/123': return scaffold()
                return original(path,params,scopes)
            backend.x.get=get
            with self.assertRaises(ChatError): backend.prepare('123','Approved',allow_new=True)
            self.assertEqual(self.prepared,0)

    def backend(self, *, absent=True, invalid_binding=False, has_history=False, missing_peer=False):
        self.prepared = 0
        self.bindings = []
        self.encrypted_with_explicit_key = False
        self.raw_prepared = None
        test = self
        class Chat:
            def set_signing_keys(self, keys):
                pass
            def matches_registered_key(self, key):
                return key == 'identity-999'
            def verify_key_binding(self, identity, signing, signature):
                test.bindings.append(identity)
                return not invalid_binding
            def decrypt_events(self, params):
                return {'conversation_keys': {'latest_version': None}, 'errors': {}}
            def prepare_conversation_key_change(self, params):
                test.prepared += 1
                test.assertIsNone(params.conversation_id)
                test.assertEqual({key['user_id'] for key in params.public_keys}, {'999', '123'})
                spec = setup_payload()
                result = {'conversation_id': '123:999', 'conversation_key': b'S' * 32,
                          **spec['payload']}
                test.raw_prepared = result
                return result
            def encrypt_message(self, params):
                test.assertEqual(params.conversation_key, b'S' * 32)
                test.encrypted_with_explicit_key = True
                return SimpleNamespace(message_id='message', encoded_message_create_event='cipher',
                    encoded_message_event_signature='signed', xdk_version='0.7.2')
        def record(user):
            return {'public_key_version': '1', 'public_key': 'identity-' + user,
                    'signing_public_key': 'signing-' + user, 'identity_public_key_signature': 'signature'}
        def get(path, params, scopes):
            if path == 'users/123/public_keys':
                return {'data': [] if missing_peer else [record('123')]}
            if path.endswith('/events'):
                return {'data': [{'sender_id': '123', 'conversation_id': '123-999', 'encoded_event': 'old'}] if has_history else [], 'meta': {}}
            if absent:
                raise XApiError('Not found', 404)
            return {'data': {'conversation_id': '123-999'}}
        sdk = SimpleNamespace(ConversationKeyChangeParams=lambda keys: SimpleNamespace(public_keys=keys, conversation_id=None),
            DecryptEventsParams=lambda raw: raw,
            EncryptMessageParams=lambda conversation, body, **kwargs: SimpleNamespace(**kwargs))
        return XChatBackend(SimpleNamespace(get=get), sdk, Chat(), '999', [record('999')], '1')

    def test_uses_only_public_keys_and_raw_conversation_key_stays_in_memory(self):
        backend = self.backend()
        prepared = backend.prepare('123', 'Approved DM', allow_new=True)
        self.assertEqual(self.bindings, ['identity-999', 'identity-123'])
        self.assertEqual(self.prepared, 1)
        self.assertTrue(self.encrypted_with_explicit_key)
        self.assertNotIn('conversation_key', self.raw_prepared)
        self.assertNotIn('S' * 32, json.dumps(prepared))
        self.assertNotIn('conversation_key', prepared['conversation_setup']['payload'])

    def test_existing_history_or_existing_metadata_never_rotates_keys(self):
        for options in ({'has_history': True}, {'absent': False}):
            with self.subTest(options=options):
                backend = self.backend(**options)
                with self.assertRaises(ChatError):
                    backend.prepare('123', 'Approved DM', allow_new=True)
                self.assertEqual(self.prepared, 0)

    def test_missing_public_keys_or_invalid_binding_blocks_setup(self):
        for options in ({'missing_peer': True}, {'invalid_binding': True}):
            with self.subTest(options=options):
                backend = self.backend(**options)
                with self.assertRaises(ChatError):
                    backend.prepare('123', 'Approved DM', allow_new=True)
                self.assertEqual(self.prepared, 0)
