"""Archiving hides a campaign from the dashboard, keeps its history and pauses changes until restored."""
import unittest

from sqlalchemy import select

from app.models import Campaign, CampaignCandidate, Evidence
from tests import test_web


class ArchiveTests(unittest.TestCase):
    setUp = test_web.WebTests.setUp
    tearDown = test_web.WebTests.tearDown
    token = test_web.WebTests.token
    campaign = test_web.WebTests.campaign
    discover = test_web.WebTests.discover

    def archive(self, path, action='archive'):
        return self.client.post(path + '/archive', data={'csrf': self.token(path), 'action': action},
                                follow_redirects=False)

    def test_archive_hides_campaign_keeps_history_and_restore_brings_it_back(self):
        path = self.campaign()
        self.discover(path)
        response = self.archive(path)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers['location'], '/?archived=1')
        home = self.client.get(response.headers['location']).text
        self.assertIn('Archived “Robot builders”', home)
        self.assertIn('Archived campaigns (1)', home)
        self.assertNotIn('class="campaign-card"', home)
        with self.app.state.sessions() as db:
            self.assertIsNotNone(db.get(Campaign, 1).archived_at)
            self.assertEqual(len(db.scalars(select(Evidence)).all()), 1)
        page = self.client.get(path)
        self.assertEqual(page.status_code, 200)
        self.assertIn('This campaign is read-only', page.text)
        self.assertNotIn('action="/campaigns/1/discover"', page.text)
        self.assertEqual(self.archive(path, 'restore').headers['location'], path)
        self.assertIn('class="campaign-card"', self.client.get('/').text)
        with self.app.state.sessions() as db:
            self.assertIsNone(db.get(Campaign, 1).archived_at)

    def test_archived_campaign_blocks_discovery_review_and_drafting(self):
        path = self.campaign()
        self.discover(path)
        self.archive(path)
        token = self.token(path)
        self.assertEqual(self.client.post(path + '/discover', data={'csrf': token, 'confirm_paid': 'yes'}).status_code, 409)
        self.assertEqual(self.fake.calls, 1)
        self.assertEqual(self.client.post(path + '/candidates/123/review',
                                          data={'csrf': token, 'state': 'shortlisted'}).status_code, 409)
        self.assertEqual(self.client.post(path + '/candidates/123/draft',
                                          data={'csrf': token, 'action': 'save', 'draft_id': '0', 'body': 'Hello'}).status_code, 409)
        with self.app.state.sessions() as db:
            self.assertEqual(db.get(CampaignCandidate, (1, '123')).review_state, 'unreviewed')

    def test_archive_requires_csrf_and_existing_campaign(self):
        path = self.campaign()
        self.assertEqual(self.client.post(path + '/archive', data={}).status_code, 403)
        self.assertEqual(self.client.post('/campaigns/99/archive', data={'csrf': self.token(path)}).status_code, 404)


if __name__ == '__main__':
    unittest.main()
