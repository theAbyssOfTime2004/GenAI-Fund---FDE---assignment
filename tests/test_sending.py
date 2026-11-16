from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import tempfile
import threading
import unittest

from fastapi.testclient import TestClient
from sqlalchemy import select

import send_ledger
from app.chat import ChatError, ChatSessions
from app.config import ROOT, Settings
from app.main import create_app
from app.models import Campaign, ContactPermission, PermissionEvent, SendAttempt, utcnow
from app.sending import SendBlocked, body_digest, record_permission, send_approved
from tests import test_drafting, test_web


class FakeBackend:
    sender_id = '999'

    def __init__(self):
        self.prepares = 0
        self.posts = 0
        self.closed = False
        self.prepare_hook = None
        self.post_hook = None
        self.response = {'data': {'encoded_message_event': 'accepted-event'}}

    def close(self):
        self.closed = True

    def prepare(self, recipient, body):
        self.prepares += 1
        if self.prepare_hook:
            self.prepare_hook()
        return {'message_id': 'message-1', 'encoded_message_create_event': 'ciphertext',
                'encoded_message_event_signature': 'signature', 'xdk_version': '0.7.2'}

    def transmit(self, recipient, payload):
        self.posts += 1
        if self.post_hook:
            self.post_hook()
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class SendingTests(unittest.TestCase):
    token = test_web.WebTests.token
    campaign = test_web.WebTests.campaign
    discover = test_web.WebTests.discover
    review = test_drafting.DraftTests.review
    action = test_drafting.DraftTests.action
    latest = test_drafting.DraftTests.latest

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data = Path(self.temp.name)
        self.settings = Settings(ROOT, self.data, 'sqlite:///' + (self.data / 'test.sqlite3').as_posix(),
                                 '', '', 'http://127.0.0.1:3000/auth/x/callback')
        self.backend = FakeBackend()
        self.now = 100
        self.chat = ChatSessions(lambda pin: self.backend, clock=lambda: self.now)
        self.app = create_app(self.settings, test_web.FakeX(), chat_sessions=self.chat)
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.path = self.campaign()
        self.discover(self.path)
        self.review('shortlisted')
        self.url = self.path + '/candidates/123/draft'
        self.action('save')
        self.draft = self.latest()
        self.action('approved', self.draft.id)

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.temp.cleanup()

    def unlock(self):
        return self.client.post('/chat/unlock', data={'csrf': self.token('/settings'),
            'passcode': 'known-test-passcode', 'confirm_unlock': 'yes'})

    def permission(self, status='consented'):
        return self.client.post(self.path + '/candidates/123/permission', data={
            'csrf': self.token(self.url), 'sender_id': '999', 'status': status,
            'evidence': 'My own test account, agreed test outreach on 2026-11-16.'})

    def send(self, **overrides):
        data = {'csrf': self.token(self.url), 'draft_id': str(self.draft.id),
                'body_digest': body_digest(self.draft.body), 'sender_id': '999',
                'confirm_send': 'SEND TO 123', 'confirm_paid': 'yes'}
        data.update(overrides)
        return self.client.post(self.path + '/candidates/123/send', data=data)

    def attempt(self):
        with self.app.state.sessions() as db:
            return db.scalar(select(SendAttempt))

    def test_success_reserves_both_ledgers_before_post_and_blocks_duplicate(self):
        self.unlock()
        self.permission()
        def check_reservation():
            attempt = self.attempt()
            self.assertEqual(attempt.status, 'unknown')
            self.assertEqual(attempt.body, self.draft.body)
            self.assertEqual(json.loads(attempt.permission_snapshot)['status'], 'consented')
            with closing(send_ledger.open_ledger(self.data / 'sends.sqlite3')) as ledger:
                self.assertEqual(send_ledger.existing(ledger, '999', '123')[0], 'unknown')
        self.backend.post_hook = check_reservation
        page = self.send()
        self.assertEqual(page.status_code, 200)
        self.assertEqual(self.attempt().status, 'accepted')
        self.assertIn('Delivery and read status are not confirmed', page.text)
        self.assertEqual(self.send().status_code, 409)
        self.assertEqual(self.backend.posts, 1)

    def test_first_outreach_basis_allows_exactly_one_send_and_opt_out_still_blocks(self):
        self.unlock()
        page = self.client.get(self.url).text
        self.assertIn('value="first_outreach"', page)
        self.assertEqual(self.permission('first_outreach').status_code, 200)
        self.assertIn('Contact basis<span class="sr-only"> (done)', self.client.get(self.url).text)
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual(self.attempt().status, 'accepted')
        self.assertEqual(json.loads(self.attempt().permission_snapshot)['status'], 'first_outreach')
        self.assertEqual(self.send().status_code, 409)
        self.assertEqual(self.backend.posts, 1)

    def test_opt_out_history_blocks_direct_and_unknown_first_outreach_transitions(self):
        self.unlock()
        self.assertEqual(self.permission('opted_out').status_code, 200)
        self.assertEqual(self.permission('first_outreach').status_code, 409)
        self.assertEqual(self.permission('unknown').status_code, 200)
        self.assertEqual(self.permission('first_outreach').status_code, 409)
        self.assertEqual(self.send().status_code, 409)
        self.assertEqual((self.backend.prepares, self.backend.posts), (0, 0))
        with self.app.state.sessions() as db:
            self.assertEqual(db.get(ContactPermission, ('999', '123')).status, 'unknown')
            self.assertEqual(list(db.scalars(select(PermissionEvent.status))), ['opted_out', 'unknown'])

    def test_send_rechecks_opt_out_history_for_forced_first_outreach_row(self):
        self.unlock()
        self.permission('opted_out')
        with self.app.state.sessions.begin() as db:
            db.get(ContactPermission, ('999', '123')).status = 'first_outreach'
        self.assertEqual(self.send().status_code, 409)
        self.assertEqual((self.backend.prepares, self.backend.posts), (0, 0))

    def test_new_explicit_consent_after_opt_out_can_allow_one_send(self):
        self.unlock()
        self.permission('opted_out')
        self.permission('unknown')
        response = self.client.post(self.path + '/candidates/123/permission', data={
            'csrf': self.token(self.url), 'sender_id': '999', 'status': 'consented',
            'evidence': 'New explicit consent in our test chat on 2026-11-16 for this one test message.'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual(self.send().status_code, 409)
        self.assertEqual(self.backend.posts, 1)

    def test_opt_out_history_is_checked_again_after_preparation(self):
        self.unlock()
        self.permission('first_outreach')
        def opt_out_then_force_first():
            record_permission(self.app.state.sessions, '999', '123', 'opted_out', 'Recipient requested no contact.')
            with self.app.state.sessions.begin() as db:
                db.get(ContactPermission, ('999', '123')).status = 'first_outreach'
        self.backend.prepare_hook = opt_out_then_force_first
        self.assertEqual(self.send().status_code, 409)
        self.assertEqual(self.backend.posts, 0)
        self.assertIsNone(self.attempt())

    def test_legacy_opt_out_without_event_survives_unknown_transition(self):
        self.unlock()
        with self.app.state.sessions.begin() as db:
            db.add(ContactPermission(sender_id='999', recipient_id='123', status='opted_out',
                                     evidence='Legacy opt-out, no event record.'))
        self.assertEqual(self.permission('unknown').status_code, 200)
        self.assertEqual(self.permission('first_outreach').status_code, 409)
        self.assertEqual(self.backend.posts, 0)

    def test_other_sender_opt_out_does_not_block_first_outreach(self):
        self.unlock()
        record_permission(self.app.state.sessions, '888', '123', 'opted_out', 'Opted out for another sender.')
        self.assertEqual(self.permission('first_outreach').status_code, 200)
        page = self.client.get(self.url).text
        self.assertIn('under the recorded contact basis', page)
        self.assertNotIn('to this consenting recipient', page)
        self.assertNotIn('and separately recorded recipient consent.', page)
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual(self.backend.posts, 1)

    def test_opted_out_after_first_outreach_basis_blocks_sending(self):
        self.unlock()
        self.permission('first_outreach')
        self.permission('opted_out')
        self.assertEqual(self.send().status_code, 409)
        self.assertEqual(self.backend.posts, 0)

    def test_gates_block_before_any_chat_preparation(self):
        self.assertEqual(self.send().status_code, 409)  # locked
        self.unlock()
        self.assertEqual(self.send().status_code, 409)  # no permission
        self.permission('opted_out')
        self.assertEqual(self.send().status_code, 409)
        self.permission()
        self.assertEqual(self.send(body_digest='stale').status_code, 409)
        self.assertEqual(self.send(sender_id='another-account').status_code, 409)
        self.action('save', self.draft.id, 'Edited message requiring a fresh approval')
        self.assertEqual(self.send().status_code, 409)
        self.assertEqual((self.backend.prepares, self.backend.posts), (0, 0))

    def test_archive_refused_while_sending_and_allowed_afterward(self):
        self.unlock()
        self.permission()
        csrf = self.token(self.path)
        responses = []
        self.backend.prepare_hook = lambda: responses.append(self.client.post(self.path + '/archive',
            data={'csrf': csrf, 'action': 'archive'}, follow_redirects=False).status_code)
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual(responses, [409])
        self.assertEqual(self.backend.posts, 1)
        self.assertEqual(self.client.post(self.path + '/archive', data={'csrf': csrf, 'action': 'archive'},
                                         follow_redirects=False).status_code, 303)

    def test_archived_state_is_rechecked_after_preparation(self):
        self.unlock()
        self.permission()
        def archive():
            with self.app.state.sessions.begin() as db:
                db.get(Campaign, 1).archived_at = utcnow()
        self.backend.prepare_hook = archive
        self.assertEqual(self.send().status_code, 409)
        self.assertEqual(self.backend.posts, 0)
        self.assertIsNone(self.attempt())
        self.assertEqual(self.client.post(self.path + '/archive', data={'csrf': self.token(self.path),
            'action': 'restore'}, follow_redirects=False).status_code, 303)

    def test_revoked_consent_during_preparation_is_rechecked(self):
        self.unlock()
        self.permission()
        self.backend.prepare_hook = lambda: record_permission(self.app.state.sessions, '999', '123',
            'opted_out', 'Recipient withdrew consent before this send.')
        self.assertEqual(self.send().status_code, 409)
        self.assertEqual(self.backend.posts, 0)
        self.assertIsNone(self.attempt())

    def test_timeout_remains_unknown_after_restart_and_is_not_retried(self):
        self.unlock()
        self.permission()
        self.backend.response = TimeoutError('sensitive provider diagnostic')
        page = self.send()
        self.assertEqual(self.attempt().status, 'unknown')
        self.assertNotIn('sensitive provider diagnostic', page.text)
        self.client.__exit__(None, None, None)
        self.backend = FakeBackend()
        self.chat = ChatSessions(lambda pin: self.backend, clock=lambda: self.now)
        self.app = create_app(self.settings, test_web.FakeX(), chat_sessions=self.chat)
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.unlock()
        self.assertEqual(self.send().status_code, 409)
        self.assertEqual(self.backend.posts, 0)

    def test_cli_history_and_racing_cli_reservation_block_web(self):
        self.unlock()
        self.permission()
        def cli_reserves():
            with closing(send_ledger.open_ledger(self.data / 'sends.sqlite3')) as ledger:
                send_ledger.reserve(ledger, '999', '123', {'message_id': 'cli-message'})
        self.backend.prepare_hook = cli_reserves
        self.assertEqual(self.send().status_code, 409)
        self.assertEqual(self.attempt().status, 'blocked')
        self.assertEqual(self.backend.posts, 0)

    def test_expiry_and_other_browser_cannot_send_or_use_keys(self):
        self.unlock()
        self.permission()
        other = TestClient(self.app)
        page = other.get('/settings')
        self.assertNotIn('Unlocked for sender account', page.text)
        self.now += 601
        self.assertEqual(self.send().status_code, 409)
        self.assertTrue(self.backend.closed)
        self.assertEqual(self.backend.posts, 0)

    def test_csrf_and_exact_recipient_confirmation(self):
        self.assertEqual(self.client.post('/chat/unlock', data={'passcode': 'test'}).status_code, 403)
        self.assertEqual(self.send(confirm_send='SEND TO 456').status_code, 422)
        self.assertEqual(self.send(confirm_paid='').status_code, 422)
        self.assertEqual(self.backend.posts, 0)
        self.assertIn('no-store', self.client.get('/settings').headers['Cache-Control'])

    def test_parallel_process_sessions_reserve_only_one_send(self):
        record_permission(self.app.state.sessions, '999', '123', 'consented', 'Owned test account; agreed outreach test.')
        barrier = threading.Barrier(2)
        backends = [FakeBackend(), FakeBackend()]
        managers = []
        for backend in backends:
            backend.prepare_hook = lambda: barrier.wait(timeout=5)
            manager = ChatSessions(lambda pin, backend=backend: backend)
            manager.unlock('owner', bytearray(b'known'))
            managers.append(manager)
        def work(manager):
            try:
                return send_approved(self.app.state.sessions, self.settings, manager, 'owner',
                    1, '123', self.draft.id, body_digest(self.draft.body), '999')
            except SendBlocked:
                return 'blocked'
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(work, managers))
            self.assertEqual(results.count('blocked'), 1)
            self.assertEqual(sum(backend.posts for backend in backends), 1)
            self.assertEqual(self.attempt().status, 'accepted')
        finally:
            for manager in managers:
                manager.lock()
