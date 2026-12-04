"""AI suggested searches: human reviews them, app runs the ticked ones and merges people."""
from dataclasses import replace
from pathlib import Path
import re
import tempfile
import unittest

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.config import ROOT, Settings
from app.llm import LLMError, validate_queries
from app.main import create_app
from app.models import CampaignCandidate, Candidate


class TwoSearchX:
    def __init__(self):
        self.queries = []

    def discover(self, source_type, source_value, next_token=None):
        self.queries.append(source_value)
        shared = {'id': '1', 'username': 'both', 'name': 'Both', 'description': 'Robotics founder'}
        other = {'id': str(len(self.queries) + 1), 'username': f'u{len(self.queries)}', 'name': 'Other',
                 'description': 'Embodied AI researcher'}
        posts = [{'id': f'{len(self.queries)}0', 'author_id': '1', 'text': 'We built a robot.', 'created_at': '2026-12-01T00:00:00Z'},
                 {'id': f'{len(self.queries)}1', 'author_id': other['id'], 'text': 'Our paper is out.', 'created_at': '2026-12-01T00:00:00Z'}]
        return [shared, other], posts, None


class IdeasLLM:
    configured = True

    def __init__(self):
        self.payloads = []

    def suggest_queries(self, payload):
        self.payloads.append(payload)
        return validate_queries({'queries': [
            {'query': '(robotics OR humanoid) ("we built" OR "just shipped")', 'purpose': 'Founders shipping robots'},
            {'query': '("embodied AI" OR "robot learning") ("our paper")', 'purpose': 'Researchers'}]})

    def screen(self, bio, posts, campaign_audience=''):
        return ('Work signals', 'AI screen: posts indicate concrete technical or project work aligned with the campaign audience.')


class SearchIdeaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        data = Path(self.temp.name)
        self.settings = Settings(ROOT, data, 'sqlite:///' + (data / 's.sqlite3').as_posix(), '', '',
                                 'http://127.0.0.1:3000/auth/x/callback', llm_api_key='k', llm_model='m')
        self.x, self.llm = TwoSearchX(), IdeasLLM()
        self.app = create_app(self.settings, self.x, self.llm)
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.path = self.client.post('/campaigns', data={'csrf': self.csrf('/campaigns/new'), 'name': 'Robots',
            'segment': 'Robotics founders in SEA', 'goal': 'Invite to Build Week', 'source_type': 'topic',
            'source_value': 'robotics'}, follow_redirects=False).headers['location']

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.temp.cleanup()

    def csrf(self, path):
        return re.search(r'name="csrf" value="([^"]+)"', self.client.get(path).text).group(1)

    def test_ideas_need_ai_approval_then_show_for_review(self):
        refused = self.client.post(self.path + '/suggest-searches', data={'csrf': self.csrf(self.path)})
        self.assertEqual(refused.status_code, 422)
        page = self.client.post(self.path + '/suggest-searches', data={'csrf': self.csrf(self.path), 'confirm_ai': 'yes'})
        self.assertEqual(page.status_code, 200)
        self.assertIn('Search ideas from AI', page.text)
        self.assertIn('Founders shipping robots', page.text)
        self.assertEqual(self.llm.payloads[0]['audience'], 'Robotics founders in SEA')
        self.assertEqual(self.llm.payloads[0]['goal'], 'Invite to Build Week')
        self.assertEqual(self.llm.payloads[0]['current_query'], 'robotics')
        self.assertEqual(self.x.queries, [])  # suggesting never calls X

    def test_running_ticked_searches_merges_people_and_counts_overlap(self):
        self.client.post(self.path + '/suggest-searches', data={'csrf': self.csrf(self.path), 'confirm_ai': 'yes'})
        page = self.client.get(self.path).text
        form = {'csrf': self.csrf(self.path), 'confirm_paid': 'yes', 'confirm_ai_screen': 'yes',
                'use_1': 'yes', 'query_1': re.search(r'name="query_1"[^>]*>([^<]*)<', page).group(1).replace('&#34;', '"'),
                'use_2': 'yes', 'query_2': 'embodied AI edited by me'}
        done = self.client.post(self.path + '/discover-many', data=form)
        self.assertEqual(done.status_code, 200)
        self.assertEqual(len(self.x.queries), 2)
        self.assertEqual(self.x.queries[1], 'embodied AI edited by me')  # the human edit is what runs
        self.assertIn('matched more than one search', done.text)
        self.assertNotIn('Search ideas from AI', done.text)  # ideas are cleared after running
        with self.app.state.sessions() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(Candidate)), 3)
            self.assertEqual(db.scalar(select(func.count()).select_from(CampaignCandidate)), 3)

    def test_unticked_or_missing_searches_are_refused(self):
        refused = self.client.post(self.path + '/discover-many', data={'csrf': self.csrf(self.path), 'confirm_paid': 'yes',
                                                                       'query_1': 'robots'})
        self.assertEqual(refused.status_code, 422)
        self.assertEqual(self.x.queries, [])


class QueryValidationTests(unittest.TestCase):
    def test_unsafe_operators_handles_and_links_are_dropped(self):
        clean = validate_queries({'queries': [
            {'query': 'robots from:someone', 'purpose': 'a'},
            {'query': 'robots @handle', 'purpose': 'b'},
            {'query': 'robots https://example.com', 'purpose': 'c'},
            {'query': 'robots place_country:VN', 'purpose': 'd'},
            {'query': '(robotics OR humanoid) lang:vi', 'purpose': 'Vietnamese builders'}]})
        self.assertEqual(len(clean), 1)
        self.assertTrue(clean[0]['query'].startswith('(robotics OR humanoid) lang:vi'))
        self.assertIn('-is:retweet', clean[0]['query'])

    def test_literal_and_is_removed(self):
        clean = validate_queries({'queries': [{'query': '(robotics OR humanoid) AND ("we built")', 'purpose': 'x'}]})
        self.assertNotIn(' AND ', clean[0]['query'])
        self.assertTrue(clean[0]['query'].startswith('(robotics OR humanoid) ("we built")'))

    def test_nothing_usable_raises(self):
        with self.assertRaises(LLMError):
            validate_queries({'queries': [{'query': 'from:x', 'purpose': ''}]})
        with self.assertRaises(LLMError):
            validate_queries({'ideas': []})


if __name__ == '__main__':
    unittest.main()
