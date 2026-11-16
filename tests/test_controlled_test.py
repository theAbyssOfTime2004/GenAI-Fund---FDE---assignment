from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
from pathlib import Path
import tempfile
import threading
import unittest
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import func, select

import send_ledger
from app.chat import ChatError, ChatSessions
from app.config import ROOT, Settings
from app.main import create_app
from app.inbox import as_utc, tracking_status
from app.models import Campaign, CampaignCandidate, Candidate, ChatEvent, ControlledTestSend, Conversation, Draft, Evidence, SendAttempt
from app.sending import SendBlocked, body_digest, send_approved
from tests import test_sending, test_web


class FakeX(test_web.FakeX):
    def __init__(self):
        super().__init__()
        self.lookup_calls = 0
        self.lookup_result = {'id': '123', 'username': 'my_receiver', 'name': 'My receiver', 'description': ''}
    def lookup_test_account(self, handle):
        self.lookup_calls += 1
        return self.lookup_result


class Backend(test_sending.FakeBackend):
    def __init__(self):
        super().__init__()
        self.needs_new = False
        self.registrations = 0
    def prepare(self, recipient, body, allow_new=False):
        if self.needs_new and not allow_new:
            raise ChatError('Enable initialization for this new conversation.')
        result = super().prepare(recipient, body) | {'message_id': str(uuid.uuid4())}
        if self.needs_new:
            from tests.test_conversation_setup import setup_payload
            result['conversation_setup'] = setup_payload()
        return result
    def register_conversation(self, recipient, payload):
        self.registrations += 1
        return {'data': {'conversation_id': '123-999', 'sequence_id': 'key-event'}}
    def transmit_new(self, conversation, payload):
        self.needs_new = False
        return self.transmit(conversation, payload)


class ControlledTestTests(unittest.TestCase):
    token = test_web.WebTests.token
    action = test_sending.SendingTests.action
    latest = test_sending.SendingTests.latest
    unlock = test_sending.SendingTests.unlock
    permission = test_sending.SendingTests.permission

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data = Path(self.temp.name)
        self.settings = Settings(ROOT, self.data, 'sqlite:///' + (self.data / 'test.sqlite3').as_posix(),
            '', '', 'http://127.0.0.1:3000/auth/x/callback')
        self.backend, self.x = Backend(), FakeX()
        self.manager = ChatSessions(lambda pin: self.backend)
        self.app = create_app(self.settings, self.x, chat_sessions=self.manager)
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.temp.cleanup()

    def create_test(self, **overrides):
        data = {'csrf': self.token('/controlled-tests/new'), 'name': 'A to B delivery test',
            'handle': '@my_receiver', 'attestation': 'I control and can log into this receiver account.',
            'confirm_owned': 'yes', 'confirm_lookup': 'yes'}
        data.update(overrides)
        response = self.client.post('/controlled-tests', data=data, follow_redirects=False)
        if response.status_code == 303:
            self.url = response.headers['location']
            self.path = self.url.split('/candidates/')[0]
        return response

    def save_approve(self, body='CONTROLLED TEST 1: Please reply from my receiver account.'):
        current = self.latest()
        self.assertEqual(self.action('save', current.id if current else 0, body).status_code, 200)
        self.draft = self.latest()
        self.assertEqual(self.action('approved', self.draft.id).status_code, 200)

    def send_test(self, **overrides):
        data = {'confirm_send': 'TEST TO 123', 'confirm_controlled': 'yes'}
        data.update(overrides)
        return test_sending.SendingTests.send(self, **data)

    def legacy(self, status='accepted'):
        with closing(send_ledger.open_ledger(self.data / 'sends.sqlite3')) as ledger:
            send_ledger.reserve(ledger, '999', '123', {'message_id': 'cli-original'}, 'Earlier CLI test message')
            if status == 'accepted':
                with ledger:
                    ledger.execute('UPDATE test_sends SET status=?', ('accepted',))

    def count(self, model):
        with self.app.state.sessions() as db:
            return db.scalar(select(func.count()).select_from(model))

    def test_direct_lookup_adds_unqualified_owned_account_without_posts_or_ai(self):
        self.assertEqual(self.create_test().status_code, 303)
        self.assertEqual(self.x.lookup_calls, 1)
        self.assertEqual(self.x.calls, 0)
        with self.app.state.sessions() as db:
            campaign = db.scalar(select(Campaign))
            candidate = db.get(Candidate, '123')
            link = db.get(CampaignCandidate, (campaign.id, '123'))
            self.assertTrue(campaign.is_controlled_test)
            self.assertEqual(campaign.test_recipient_id, '123')
            self.assertEqual(candidate.bio, '')
            self.assertEqual(link.assessment, 'Controlled test account')
        self.assertEqual(self.count(Evidence), 0)
        page = self.client.get(self.url)
        self.assertIn('CONTROLLED TEST #', page.text)
        self.assertNotIn('Generate draft</button>', page.text)
        self.assertEqual(self.client.post(self.path + '/discover', data={'csrf': self.token(self.url), 'confirm_paid': 'yes'}).status_code, 409)
        self.assertEqual(self.client.post(self.path + '/candidates/123/generate', data={'csrf': self.token(self.url), 'confirm_ai': 'yes'}).status_code, 409)

    def test_lookup_requires_csrf_ownership_valid_handle_and_paid_confirmation(self):
        self.assertEqual(self.client.post('/controlled-tests', data={}).status_code, 403)
        for override in ({'confirm_owned': ''}, {'confirm_lookup': ''}, {'handle': 'https://x.com/stranger'}, {'attestation': 'short'}):
            self.assertEqual(self.create_test(**override).status_code, 422)
        self.assertEqual(self.x.lookup_calls, 0)
        self.assertEqual(self.count(Campaign), 0)

    def test_same_recipient_reuses_its_controlled_test_campaign(self):
        self.assertEqual(self.create_test().status_code, 303)
        first = self.url
        again = self.create_test(name='A to B again')
        self.assertEqual(again.status_code, 303)
        self.assertEqual(again.headers['location'], first + '?existing=handle')
        self.assertEqual((self.x.lookup_calls, self.count(Campaign)), (1, 1))
        self.assertIn('This recipient already has a controlled test.', self.client.get(again.headers['location']).text)
        # The same account under a new handle is resolved once, then reuses the campaign.
        self.x.lookup_result = {'id': '123', 'username': 'new_receiver', 'name': 'My receiver', 'description': ''}
        renamed = self.create_test(handle='@new_receiver')
        self.assertEqual(renamed.headers['location'], first + '?existing=account')
        self.assertEqual((self.x.lookup_calls, self.count(Campaign)), (2, 1))

    def test_controlled_test_rejects_first_outreach_basis(self):
        self.create_test()
        self.save_approve()
        self.unlock()
        self.assertNotIn('value="first_outreach"', self.client.get(self.url).text)
        self.assertEqual(self.permission('first_outreach').status_code, 409)
        with self.app.state.sessions.begin() as db:
            from app.models import ContactPermission
            db.merge(ContactPermission(sender_id='999', recipient_id='123', status='first_outreach', evidence='Forced row.'))
        self.assertEqual(self.send_test().status_code, 409)
        self.assertEqual(self.backend.posts, 0)

    def test_controlled_send_needs_only_the_single_ownership_confirmation(self):
        self.create_test()
        self.save_approve()
        self.unlock()
        self.permission()
        self.assertEqual(self.send_test(confirm_paid='').status_code, 200)
        self.assertEqual(self.backend.posts, 1)

    def test_lookup_identity_mismatch_creates_no_test_campaign(self):
        self.x.lookup_result = {'id': '456', 'username': 'another_person'}
        self.assertEqual(self.create_test().status_code, 422)
        self.assertEqual(self.count(Campaign), 0)
        self.assertEqual(self.count(Candidate), 0)

    def test_first_test_can_initialize_new_conversation_without_project_evidence(self):
        self.create_test()
        self.save_approve()
        self.unlock()
        self.permission()
        self.backend.needs_new = True
        self.assertEqual(self.send_test(allow_new='yes').status_code, 200)
        self.assertEqual((self.backend.posts, self.backend.registrations), (1, 1))
        with self.app.state.sessions() as db:
            attempt = db.scalar(select(SendAttempt))
            self.assertTrue(attempt.is_controlled_test)
            self.assertEqual(attempt.status, 'accepted')
            snapshot = json.loads(db.get(Draft, self.draft.id).evidence_snapshot)
            self.assertEqual(snapshot[0]['kind'], 'controlled_test')
        self.assertEqual(self.send_test(allow_new='yes').status_code, 409)

    def test_accepted_cli_history_allows_new_explicit_test_without_resetting_ledger(self):
        self.create_test()
        self.save_approve()
        self.unlock()
        self.permission()
        self.legacy()
        self.assertEqual(self.send_test().status_code, 200)
        self.assertEqual(self.backend.posts, 1)
        self.assertEqual(self.count(SendAttempt), 0)
        self.assertEqual(self.count(ControlledTestSend), 1)
        with closing(send_ledger.open_ledger(self.data / 'sends.sqlite3')) as ledger:
            self.assertEqual(send_ledger.existing(ledger, '999', '123'), ('accepted', 'cli-original'))
        self.assertEqual(self.send_test().status_code, 409)
        self.assertEqual(self.backend.posts, 1)

    def test_repeated_tests_require_a_distinct_saved_and_approved_message(self):
        self.create_test()
        self.save_approve()
        self.unlock()
        self.permission()
        self.assertEqual(self.send_test().status_code, 200)
        self.save_approve('CONTROLLED TEST 2: Please reply to this new test marker.')
        self.assertEqual(self.send_test().status_code, 200)
        self.assertEqual((self.count(SendAttempt), self.count(ControlledTestSend), self.backend.posts), (1, 1, 2))
        self.assertEqual(self.send_test().status_code, 409)
        self.save_approve('CONTROLLED TEST 1: Please reply from my receiver account.')
        self.assertEqual(self.send_test().status_code, 409)
        self.assertEqual(self.backend.posts, 2)

    def test_unknown_cli_or_followup_is_never_bypassed(self):
        self.create_test()
        self.save_approve()
        self.unlock()
        self.permission()
        self.legacy(status='unknown')
        self.assertEqual(self.send_test().status_code, 409)
        self.assertEqual(self.backend.posts, 0)

    def test_unknown_controlled_test_blocks_even_a_different_new_revision(self):
        self.create_test()
        self.save_approve()
        self.unlock()
        self.permission()
        self.legacy()
        self.backend.response = TimeoutError('private diagnostic')
        page = self.send_test()
        self.assertNotIn('private diagnostic', page.text)
        self.save_approve('CONTROLLED TEST 2: A different message cannot bypass unknown outcome.')
        self.assertEqual(self.send_test().status_code, 409)
        self.assertEqual(self.backend.posts, 1)

    def test_test_confirmation_and_approved_revision_remain_required(self):
        self.create_test()
        self.save_approve()
        self.unlock()
        self.permission()
        self.assertEqual(self.send_test(confirm_send='SEND TO 123').status_code, 422)
        self.assertEqual(self.send_test(confirm_controlled='').status_code, 422)
        self.permission('opted_out')
        self.assertEqual(self.send_test().status_code, 409)
        self.assertEqual(self.backend.posts, 0)

    def test_archive_refused_during_repeat_test_and_guard_released_on_failure(self):
        self.create_test()
        self.save_approve()
        self.unlock()
        self.permission()
        self.legacy()
        csrf = self.token(self.path)
        def prepare():
            response = self.client.post(self.path + '/archive', data={'csrf': csrf, 'action': 'archive'},
                                        follow_redirects=False)
            self.assertEqual(response.status_code, 409)
            raise ChatError('Preparation failed')
        self.backend.prepare_hook = prepare
        self.assertEqual(self.send_test().status_code, 409)
        self.assertEqual(self.backend.posts, 0)
        self.assertEqual(self.client.post(self.path + '/archive', data={'csrf': csrf, 'action': 'archive'},
                                         follow_redirects=False).status_code, 303)

    def test_old_reply_does_not_complete_new_controlled_revision(self):
        self.create_test()
        self.save_approve()
        self.unlock()
        self.permission()
        self.send_test()
        with self.app.state.sessions.begin() as db:
            attempt = db.scalar(select(SendAttempt))
            db.add(Conversation(sender_id='999', recipient_id='123'))
            db.flush()
            db.add(ChatEvent(sender_id='999', recipient_id='123', event_id='reply', event_type='Message',
                author_id='123', verified=True, body='Reply', occurred_at=as_utc(attempt.created_at) + timedelta(seconds=1)))
        self.assertIn('Track reply<span class="sr-only"> (done)', self.client.get(self.url).text)
        self.save_approve('CONTROLLED TEST 2: A fresh test with another marker.')
        self.assertNotIn('Track reply<span class="sr-only"> (done)', self.client.get(self.url).text)

    def test_controlled_reply_is_tracked_against_the_new_test_message(self):
        self.create_test()
        self.save_approve()
        self.unlock()
        self.permission()
        self.legacy()
        self.send_test()
        with self.app.state.sessions.begin() as db:
            attempt = db.scalar(select(ControlledTestSend))
            baseline = as_utc(attempt.created_at)
            db.add(Conversation(sender_id='999', recipient_id='123'))
            db.flush()
            db.add(ChatEvent(sender_id='999', recipient_id='123', event_id='old', event_type='Message',
                author_id='123', verified=True, body='Old reply', occurred_at=baseline - timedelta(days=1)))
        with self.app.state.sessions() as db:
            self.assertEqual(tracking_status(db, '999', '123')['status'], 'accepted')
        with self.app.state.sessions.begin() as db:
            db.add(ChatEvent(sender_id='999', recipient_id='123', event_id='new', event_type='Message',
                author_id='123', verified=True, body='TEST-REPLY', occurred_at=baseline + timedelta(milliseconds=1)))
        self.assertIn('Tracking: Replied', self.client.get('/inbox/123').text)

    def test_normal_outreach_does_not_inherit_controlled_test_repeat_permission(self):
        self.create_test()
        self.save_approve()
        self.unlock()
        self.permission()
        self.legacy()
        self.send_test()
        response = self.client.post('/campaigns', data={'csrf': self.token(), 'name': 'Normal outreach',
            'segment': 'Robotics builders', 'source_type': 'seeds', 'source_value': 'my_receiver'}, follow_redirects=False)
        self.path = response.headers['location']
        self.url = self.path + '/candidates/123/draft'
        self.client.post(self.path + '/discover', data={'csrf': self.token(self.path), 'confirm_paid': 'yes'})
        self.client.post(self.path + '/candidates/123/review', data={'csrf': self.token(self.path), 'state': 'shortlisted'})
        self.action('save', 0, 'Ordinary outreach must not bypass the existing ledger.')
        self.draft = self.latest()
        self.action('approved', self.draft.id)
        self.assertEqual(test_sending.SendingTests.send(self).status_code, 409)
        self.assertEqual(self.backend.posts, 1)

    def test_parallel_submit_of_same_test_revision_sends_only_once(self):
        self.create_test()
        self.save_approve()
        self.unlock()
        self.permission()
        self.legacy()
        barrier = threading.Barrier(2)
        managers, backends = [], []
        for _ in range(2):
            backend = Backend()
            backend.prepare_hook = lambda: barrier.wait(timeout=5)
            manager = ChatSessions(lambda pin, backend=backend: backend)
            manager.unlock('owner', bytearray(b'known'))
            managers.append(manager)
            backends.append(backend)
        campaign_id = int(self.path.split('/')[-1])
        def work(manager):
            try:
                return send_approved(self.app.state.sessions, self.settings, manager, 'owner', campaign_id,
                    '123', self.draft.id, body_digest(self.draft.body), '999')
            except SendBlocked:
                return 'blocked'
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                result = list(pool.map(work, managers))
            self.assertEqual(result.count('blocked'), 1)
            self.assertEqual(sum(backend.posts for backend in backends), 1)
        finally:
            for manager in managers:
                manager.lock()
