from sqlalchemy import select
import unittest

from app.models import Draft
from tests import test_web


class DraftTests(unittest.TestCase):
    token = test_web.WebTests.token
    campaign = test_web.WebTests.campaign
    discover = test_web.WebTests.discover
    tearDown = test_web.WebTests.tearDown

    def setUp(self):
        test_web.WebTests.setUp(self)
        self.path = self.campaign()
        self.discover(self.path)
        self.review('shortlisted')
        self.url = self.path + '/candidates/123/draft'

    def review(self, state):
        return self.client.post(self.path + '/candidates/123/review',
            data={'csrf': self.token(self.path), 'state': state})

    def action(self, action, draft_id=0, body='I saw your robot hand post. Would you be open to a conversation with GenAI Fund?'):
        return self.client.post(self.url, data={'csrf': self.token(self.url),
            'action': action, 'draft_id': str(draft_id), 'body': body})

    def latest(self):
        with self.app.state.sessions() as db:
            return db.scalar(select(Draft).order_by(Draft.revision.desc()))

    def test_edit_invalidates_approval_and_stale_actions_are_blocked(self):
        self.assertEqual(self.action('save').status_code, 200)
        first = self.latest()
        self.assertEqual(self.action('approved', first.id).status_code, 200)
        self.assertEqual(self.latest().status, 'approved')
        self.assertEqual(self.action('save', first.id, 'Updated message').status_code, 200)
        second = self.latest()
        self.assertEqual((second.revision, second.status), (2, 'draft'))
        self.assertEqual(self.action('approved', first.id).status_code, 409)
        self.assertEqual(self.action('save', first.id, 'Stale edit').status_code, 409)
        self.assertEqual(self.latest().body, 'Updated message')
        self.assertEqual(self.action('rejected', second.id).status_code, 200)
        self.assertEqual(self.action('approved', second.id).status_code, 409)

    def test_dismiss_revokes_approval_and_blocks_changes(self):
        self.action('save')
        draft = self.latest()
        self.action('approved', draft.id)
        self.review('dismissed')
        self.assertEqual(self.latest().status, 'draft')
        self.assertEqual(self.action('approved', draft.id).status_code, 409)
        self.assertEqual(self.action('save', draft.id).status_code, 409)

    def test_snapshot_persists_and_missing_evidence_blocks_drafting(self):
        self.action('save')
        draft = self.latest()
        self.assertIn('We built a new robot hand.', draft.evidence_snapshot)
        self.assertIn('https://x.com/i/status/456', draft.evidence_snapshot)
        from app.models import Evidence
        from sqlalchemy import delete
        with self.app.state.sessions.begin() as db:
            db.execute(delete(Evidence))
        self.assertEqual(self.action('save', draft.id, 'New text').status_code, 422)
        self.assertEqual(self.latest().id, draft.id)
        self.assertIn('We built a new robot hand.', self.client.get(self.url).text)

    def test_validation_csrf_and_html_escaping(self):
        self.assertEqual(self.client.post(self.url, data={'action': 'save'}).status_code, 403)
        self.assertEqual(self.action('save', body=' ').status_code, 422)
        self.assertEqual(self.action('save', body='x' * 2001).status_code, 422)
        page = self.action('save', body='<script>alert(1)</script>')
        self.assertNotIn('<script>alert(1)</script>', page.text)
        self.assertIn('&lt;script&gt;', page.text)
        self.assertEqual(self.action('approved', self.latest().id + 10).status_code, 409)

    def test_browser_line_endings_do_not_create_duplicate_or_revoke_approval(self):
        text = 'Hi, I saw your robot hand post.\n\nWould you be open to a conversation?'
        self.action('save', body=text)
        first = self.latest()
        self.action('approved', first.id)
        for body in (text.replace('\n', '\r\n'), text, '  ' + text + '\n'):
            self.assertEqual(self.action('save', first.id, body).status_code, 200)
            self.assertEqual((self.latest().id, self.latest().status), (first.id, 'approved'))
        with self.app.state.sessions.begin() as db:
            db.get(Draft, first.id).body = text.replace('\n', '\r\n')
        self.assertEqual(self.action('save', first.id, text).status_code, 200)
        self.assertEqual(self.latest().id, first.id)
