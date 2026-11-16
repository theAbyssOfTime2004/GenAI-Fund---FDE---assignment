"""Dashboard 'Needs attention' panel: local-only signals, no private text, archived campaigns skipped."""
from datetime import timedelta
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient

from app.attention import attention_items
from app.config import ROOT, Settings
from app.main import create_app
from app.models import (Campaign, CampaignCandidate, Candidate, ChatEvent, ContactPermission, Conversation, Draft,
                        SendAttempt, utcnow)
from tests import test_web


class AttentionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        data = Path(self.temp.name)
        settings = Settings(ROOT, data, 'sqlite:///' + (data / 'test.sqlite3').as_posix(),
                            '', '', 'http://127.0.0.1:3000/auth/x/callback')
        self.app = create_app(settings, test_web.FakeX())
        self.client = TestClient(self.app)
        self.client.__enter__()
        with self.app.state.sessions.begin() as db:
            db.add(Candidate(id='123', username='robot_builder', name='Robot Builder'))
            db.add(Campaign(id=1, name='Robot builders', segment='Builders', source_type='topic', source_value='robotics'))
            db.flush()
            db.add(CampaignCandidate(campaign_id=1, candidate_id='123', assessment='Work signals', reason='',
                                     review_state='shortlisted'))

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.temp.cleanup()

    def items(self, unlocked=True):
        with self.app.state.sessions() as db:
            return attention_items(db, '999' if unlocked else None)

    def add_draft(self, status):
        with self.app.state.sessions.begin() as db:
            draft = Draft(campaign_id=1, candidate_id='123', revision=1, body='Hello', evidence_snapshot='[]', status=status)
            db.add(draft)
            db.flush()
            return draft.id

    def add_send(self, draft_id, status):
        with self.app.state.sessions.begin() as db:
            db.add(SendAttempt(sender_id='999', recipient_id='123', draft_id=draft_id, body='Hello', payload='{}',
                               message_id='m1', permission_snapshot='{}', status=status))

    def test_empty_workspace_shows_nothing_to_do(self):
        self.assertEqual(self.items(), {'blocked': [], 'replies': [], 'reply_count': 0, 'next': []})
        self.assertIn('No campaign decisions waiting.', self.client.get('/').text)

    def test_sender_switch_does_not_inherit_other_senders_state(self):
        draft_id = self.add_draft('approved')
        self.add_send(draft_id, 'unknown')
        with self.app.state.sessions.begin() as db:
            db.add(ContactPermission(sender_id='999', recipient_id='123', status='opted_out', evidence='Asked to stop.'))
            db.add(Conversation(sender_id='999', recipient_id='123'))
            db.flush()
            db.add(ChatEvent(sender_id='999', recipient_id='123', event_id='reply', event_type='Message',
                             author_id='123', verified=True, body='Private', occurred_at=utcnow()))
        with self.app.state.sessions() as db:
            other = attention_items(db, '888')
            locked = attention_items(db)
        self.assertEqual(other['blocked'], [])
        self.assertEqual(other['reply_count'], 0)
        self.assertEqual(other['next'][0]['title'], 'Approved message ready for @robot_builder')
        self.assertEqual((locked['replies'], locked['reply_count'], locked['next']), ([], 0, []))
        self.assertEqual([(item['title'], item['detail'][:11]) for item in locked['blocked']],
                         [('Send outcome unknown for @robot_builder', 'Sender 999.')])
        self.assertEqual(len(self.items()['blocked']), 1)

    def test_drafts_move_from_review_to_ready_and_disappear_once_sent(self):
        draft_id = self.add_draft('draft')
        self.assertEqual([item['title'] for item in self.items()['next']], ['Review revision 1 for @robot_builder'])
        with self.app.state.sessions.begin() as db:
            db.get(Draft, draft_id).status = 'approved'
        ready = self.items()['next']
        self.assertEqual(ready[0]['title'], 'Approved message ready for @robot_builder')
        self.assertEqual(ready[0]['href'], '/campaigns/1/candidates/123/draft#send')
        self.add_send(draft_id, 'accepted')
        self.assertEqual(self.items()['next'], [])

    def test_unknown_send_is_blocked_even_when_the_campaign_is_archived(self):
        draft_id = self.add_draft('approved')
        self.add_send(draft_id, 'unknown')
        with self.app.state.sessions.begin() as db:
            db.get(Campaign, 1).archived_at = utcnow()
        items = self.items()
        self.assertEqual([item['title'] for item in items['blocked']], ['Send outcome unknown for @robot_builder'])
        self.assertEqual(items['next'], [])
        page = self.client.get('/').text
        self.assertIn('Send outcome unknown for @robot_builder', page)
        self.assertIn('Sender 999. Check the conversation on X', page)

    def test_opted_out_recipient_turns_ready_message_into_blocked_item(self):
        self.add_draft('approved')
        with self.app.state.sessions.begin() as db:
            db.add(ContactPermission(sender_id='999', recipient_id='123', status='opted_out', evidence='Asked to stop.'))
        items = self.items()
        self.assertEqual(items['next'], [])
        self.assertEqual(items['blocked'][0]['title'], 'Approved message for @robot_builder, who opted out')

    def test_reply_waiting_is_listed_by_handle_only_while_chat_is_unlocked(self):
        now = utcnow()
        with self.app.state.sessions.begin() as db:
            db.add(Conversation(sender_id='999', recipient_id='123'))
            db.flush()
            db.add(ChatEvent(sender_id='999', recipient_id='123', event_id='e1', event_type='Message', author_id='999',
                             verified=True, body='Hello', occurred_at=now - timedelta(hours=1)))
            db.add(ChatEvent(sender_id='999', recipient_id='123', event_id='e2', event_type='Message', author_id='123',
                             verified=True, body='PRIVATE-REPLY', occurred_at=now))
        unlocked = self.items(unlocked=True)
        self.assertEqual([item['title'] for item in unlocked['replies']], ['@robot_builder replied'])
        locked = self.items(unlocked=False)
        self.assertEqual((locked['replies'], locked['reply_count']), ([], 0))
        page = self.client.get('/').text
        self.assertIn('Unlock Chat', page)
        self.assertNotIn('@robot_builder replied', page)
        self.assertNotIn('PRIVATE-REPLY', page)
        with self.app.state.sessions.begin() as db:
            db.add(ChatEvent(sender_id='999', recipient_id='123', event_id='e3', event_type='Message', author_id='999',
                             verified=True, body='Thanks!', occurred_at=now + timedelta(minutes=1)))
        self.assertEqual(self.items()['reply_count'], 0)


if __name__ == '__main__':
    unittest.main()
