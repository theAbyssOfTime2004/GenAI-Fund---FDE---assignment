from datetime import timedelta
import unittest

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.chat import ChatError, ChatSessions
from app.inbox import as_utc, tracking_status
from app.main import create_app
from app.models import ChatEvent, ContactPermission, Conversation, SyncRun, utcnow
from tests import test_sending, test_web


def event(event_id, author='123', body='Verified incoming text', verified=True, at=None, kind='Message', message_id=''):
    return {'id': event_id, 'event_type': kind, 'author_id': author, 'verified': verified,
            'body': body, 'occurred_at': at, 'message_id': message_id}


def page(events=(), token=None, failures=0):
    return {'events': list(events), 'next_token': token, 'failures': failures}


class InboxTests(unittest.TestCase):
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
        self.calls = []
        self.responses = {None: page()}
        self.begins = 0
        def begin(recipient):
            self.begins += 1
        def read(recipient, token):
            self.calls.append(token)
            result = self.responses[token]
            if isinstance(result, Exception):
                raise result
            return result
        self.backend.begin_sync = begin
        self.backend.read_page = read

    def sync(self, mode='latest', **overrides):
        data = {'csrf': self.token('/settings'), 'sender_id': '999', 'mode': mode, 'confirm_sync': 'yes'}
        data.update(overrides)
        return self.client.post('/inbox/123/sync', data=data)

    def record(self):
        with self.app.state.sessions() as db:
            return db.get(Conversation, ('999', '123')), db.scalar(select(SyncRun).order_by(SyncRun.id.desc()))

    def count(self):
        with self.app.state.sessions() as db:
            return db.scalar(select(func.count()).select_from(ChatEvent))

    def tracking(self):
        with self.app.state.sessions() as db:
            return tracking_status(db, '999', '123')

    def test_progress_completes_after_verified_reply_and_hides_when_locked(self):
        self.unlock()
        self.permission()
        self.send()
        self.responses = {None: page([event('reply', at=utcnow() + timedelta(seconds=1))])}
        self.sync()
        page_text = self.client.get(self.url).text
        self.assertIn('Track reply<span class="sr-only"> (done)', page_text)
        self.client.post('/chat/lock', data={'csrf': self.token('/settings')})
        self.assertNotIn('Track reply<span class="sr-only"> (done)', self.client.get(self.url).text)

    def test_page_budget_cursor_resume_and_duplicate_events(self):
        self.unlock()
        self.responses = {None: page([event('1')], 'a'), 'a': page([event('2')], 'b'),
                          'b': page([event('3')], 'c'), 'c': page([event('4')])}
        self.assertEqual(self.sync().status_code, 200)
        conversation, run = self.record()
        self.assertEqual((conversation.next_token, run.status, run.pages_read), ('c', 'partial', 3))
        self.assertEqual(self.calls, [None, 'a', 'b'])
        self.assertEqual(self.sync('continue').status_code, 200)
        self.assertEqual(self.count(), 4)
        self.assertEqual(self.record()[1].status, 'complete')
        self.sync()
        self.assertEqual(self.count(), 4)
        self.assertEqual(self.record()[1].events_added, 0)

    def test_failed_second_page_keeps_first_page_and_cursor_for_resume(self):
        self.unlock()
        self.responses = {None: page([event('1')], 'a'), 'a': ChatError('API read unavailable.')}
        self.sync()
        conversation, run = self.record()
        self.assertEqual((run.status, run.pages_read, conversation.next_token), ('failed', 1, 'a'))
        self.responses['a'] = page([event('2')])
        self.sync('continue')
        self.assertEqual(self.count(), 2)
        self.assertEqual(self.record()[1].status, 'complete')

    def test_dm_source_cannot_resume_a_chat_cursor(self):
        self.unlock()
        self.responses={None:page([event('1')],'a'),'a':page([], 'b'),'b':page([], 'next')}
        self.sync()
        before=list(self.calls)
        self.backend.begin_dm_sync=self.backend.begin_sync
        self.backend.read_dm_page=self.backend.read_page
        self.assertEqual(self.sync('continue',source='dm').status_code,409)
        self.assertEqual(self.calls,before)
        self.assertEqual(self.sync(source='dm').status_code,200)
        self.assertEqual(self.calls,before+before)
        self.assertEqual(self.sync('continue',source='chat').status_code,409)

    def test_dm_request_defaults_to_chat_history_and_tracks_a_chat_reply(self):
        self.unlock()
        self.permission()
        self.backend.delivery_mode = lambda recipient: 'unencrypted'
        self.backend.response = {'data': {'dm_conversation_id': '123-999', 'dm_event_id': '456'}}
        self.assertEqual(self.send(allow_unencrypted='yes', delivery_route='dm').status_code, 200)
        self.assertEqual(self.attempt().message_id, '456')
        self.assertIn('value="chat" selected', self.client.get('/inbox/123').text)
        self.responses = {None: page([event('chat-reply', at=utcnow() + timedelta(seconds=1))])}
        self.assertEqual(self.sync().status_code, 200)
        self.assertEqual(self.begins, 1)
        self.assertEqual(self.tracking()['status'], 'replied')

    def test_api_plaintext_sync_does_not_downgrade_signature_verification(self):
        self.unlock()
        self.responses={None:page([event('same',body='Signature verified text')])}
        self.sync()
        incoming=event('same',body='Weaker API text',verified=False)
        incoming['api_authenticated']=True
        self.responses={None:page([incoming])}
        self.sync()
        with self.app.state.sessions() as db:
            stored=db.get(ChatEvent,('999','123','same'))
            self.assertTrue(stored.verified)
            self.assertEqual(stored.body,'Signature verified text')

    def test_api_authenticated_plain_reply_tracks_and_is_labeled_without_signature_claim(self):
        self.unlock();self.permission();self.send()
        incoming=event('plain',body='PLAINTEXT REPLY',verified=False,at=utcnow()+timedelta(seconds=1))
        incoming['api_authenticated']=True
        self.responses={None:page([incoming])}
        self.sync()
        self.assertEqual(self.tracking()['status'],'replied')
        with self.app.state.sessions() as db:
            stored=db.get(ChatEvent,('999','123','plain'))
            self.assertFalse(stored.verified)
            self.assertTrue(stored.api_authenticated)
        text=self.client.get('/inbox/123').text
        self.assertIn('API-authenticated plaintext; not end-to-end encrypted',text)
        self.assertIn('PLAINTEXT REPLY',text)

    def test_bad_verification_never_stores_text_and_retry_can_fill_same_event(self):
        self.unlock()
        self.responses = {None: page([event('1', body='UNVERIFIED-PRIVATE-TEXT', verified=False)], failures=1)}
        self.sync()
        self.assertEqual(self.record()[1].status, 'needs_attention')
        with self.app.state.sessions() as db:
            stored = db.get(ChatEvent, ('999', '123', '1'))
            self.assertEqual((stored.body, stored.author_id, stored.verified), ('', '', False))
        self.assertNotIn('UNVERIFIED-PRIVATE-TEXT', self.client.get('/inbox/123').text)
        self.responses = {None: page([event('1', body='Now verified')])}
        self.sync()
        self.assertEqual(self.count(), 1)
        self.assertEqual(self.record()[1].events_added, 0)
        self.assertIn('Now verified', self.client.get('/inbox/123').text)

    def test_repeated_cursor_stops_without_an_unbounded_loop(self):
        self.unlock()
        self.responses = {None: page([event('1')], 'a'), 'a': page([event('1')], 'a')}
        self.sync()
        self.assertEqual(self.calls, [None, 'a'])
        self.assertEqual(self.record()[1].status, 'needs_attention')
        self.assertEqual(self.record()[0].next_token, 'a')
        self.assertEqual(self.count(), 1)

    def test_only_verified_recipient_text_after_outreach_counts_as_reply(self):
        self.unlock()
        self.permission()
        self.send()
        baseline = as_utc(self.attempt().created_at)
        self.responses = {None: page([
            event('old', at=baseline - timedelta(days=1)),
            event('own', author='999', at=baseline + timedelta(seconds=1)),
            event('reaction', kind='Message:Reaction', at=baseline + timedelta(seconds=1)),
            event('bad', verified=False, at=baseline + timedelta(seconds=1)),
            event('no-time'), event('wrong-person', author='777', at=baseline + timedelta(seconds=1))])}
        self.sync()
        self.assertEqual(self.tracking()['status'], 'accepted')
        self.responses = {None: page([event('reply', body='Thanks, interested.', at=baseline + timedelta(milliseconds=1))])}
        self.sync()
        self.assertEqual(self.tracking()['status'], 'replied')
        self.assertIn('Tracking: Replied', self.client.get('/inbox/123').text)

    def test_unknown_send_stays_blocked_even_when_outbound_and_reply_observed(self):
        self.unlock()
        self.permission()
        self.backend.response = TimeoutError('private diagnostics')
        self.send()
        baseline = as_utc(self.attempt().created_at)
        self.responses = {None: page([
            event('sent', author='999', message_id=self.attempt().message_id, at=baseline),
            event('reply', at=baseline + timedelta(milliseconds=1))])}
        self.sync()
        self.assertEqual(self.tracking()['status'], 'replied')
        self.assertTrue(self.tracking()['outbound_observed'])
        self.assertEqual(self.attempt().status, 'unknown')
        self.assertEqual(self.send().status_code, 409)

    def test_locked_other_browser_or_different_sender_cannot_view_stored_body(self):
        self.unlock()
        self.responses = {None: page([event('1', body='<script>PRIVATE-MESSAGE</script>')])}
        self.sync()
        visible = self.client.get('/inbox/123').text
        self.assertIn('&lt;script&gt;PRIVATE-MESSAGE', visible)
        other = TestClient(self.app)
        self.assertNotIn('PRIVATE-MESSAGE', other.get('/inbox/123').text)
        self.backend.sender_id = '888'
        self.assertNotIn('PRIVATE-MESSAGE', self.client.get('/inbox/123').text)
        self.client.post('/chat/lock', data={'csrf': self.token('/settings')})
        self.assertNotIn('PRIVATE-MESSAGE', self.client.get('/inbox/123').text)

    def test_sync_requires_csrf_confirmation_unlocked_session_and_expected_account(self):
        self.assertEqual(self.client.post('/inbox/123/sync', data={}).status_code, 403)
        self.assertEqual(self.sync(confirm_sync='').status_code, 422)
        self.assertEqual(self.sync().status_code, 409)
        self.unlock()
        self.assertEqual(self.sync(sender_id='888').status_code, 409)
        self.assertEqual(self.sync('continue').status_code, 409)
        self.assertEqual(self.calls, [])

    def test_restart_marks_incomplete_sync_interrupted(self):
        with self.app.state.sessions.begin() as db:
            db.add(Conversation(sender_id='999', recipient_id='123', sync_status='running', next_token='keep-me'))
            db.flush()
            db.add(SyncRun(sender_id='999', recipient_id='123', mode='latest', status='running'))
        with TestClient(create_app(self.settings, test_web.FakeX())):
            conversation, run = self.record()
            self.assertEqual((conversation.sync_status, conversation.next_token, run.status), ('interrupted', 'keep-me', 'interrupted'))

    def test_sync_does_not_change_consent_and_never_sends_a_message(self):
        self.unlock()
        self.permission()
        self.responses = {None: page([event('1', body='Please stop contacting me')])}
        self.sync()
        with self.app.state.sessions() as db:
            self.assertEqual(db.get(ContactPermission, ('999', '123')).status, 'consented')
        self.assertEqual(self.backend.posts, 0)

    # Hosted mode: an encrypted X Chat event from the recipient after the send.
    def encrypted(self, event_id, author='123', at=None):
        return {'id': event_id, 'event_type': 'Encrypted', 'author_id': author, 'verified': False,
                'api_authenticated': True, 'body': '', 'occurred_at': at, 'message_id': ''}

    def sent(self):
        self.unlock()
        self.permission()
        self.send()

    def test_encrypted_event_after_send_means_seen_or_replied(self):
        self.sent()
        self.responses = {None: page([self.encrypted('enc-1', at=utcnow() + timedelta(seconds=1))])}
        self.sync()
        self.assertEqual(self.tracking()['status'], 'seen_or_replied')
        self.assertEqual(self.record()[1].status, 'complete')
        text = self.client.get('/inbox/123').text
        self.assertIn('opened this conversation after your message', text)
        self.assertIn('end-to-end encrypted in X Chat', text)
        self.assertIn('Track reply<span class="sr-only"> (done)', self.client.get(self.url).text)
        self.assertIn('saw or replied to your message', self.client.get('/').text)

    def test_encrypted_event_before_send_or_from_sender_does_not_count(self):
        self.sent()
        self.responses = {None: page([self.encrypted('old', at=utcnow() - timedelta(days=1)),
                                      self.encrypted('mine', author='999', at=utcnow() + timedelta(seconds=1))])}
        self.sync()
        self.assertEqual(self.tracking()['status'], 'accepted')

    def test_readable_reply_wins_over_encrypted_event(self):
        self.sent()
        self.responses = {None: page([self.encrypted('enc', at=utcnow() + timedelta(seconds=1)),
                                      event('text', at=utcnow() + timedelta(seconds=2))])}
        self.sync()
        self.assertEqual(self.tracking()['status'], 'replied')
