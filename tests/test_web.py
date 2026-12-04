import json
from pathlib import Path
import re
import tempfile
import time
import unittest

from fastapi.testclient import TestClient
import httpx
from sqlalchemy import func, select

from app.config import ROOT, Settings
from app.main import create_app
from app.models import CampaignCandidate, Candidate, Evidence
from app.x_client import XApiError, XClient


class FakeX:
    def __init__(self):
        self.calls = 0
        self.fail = False

    def discover(self, source_type, source_value):
        self.calls += 1
        if self.fail:
            raise XApiError('X rate limit reached. Wait for the reset before trying again.')
        return ([{'id': '123', 'username': 'robot_builder', 'name': '<script>alert(1)</script>',
                  'description': 'Robotics engineer. Building useful robots.'}],
                [{'id': '456', 'author_id': '123', 'text': 'We built a new robot hand.',
                  'created_at': '2026-11-12T00:00:00Z'}])


class WebTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data = Path(self.temp.name)
        self.settings = Settings(ROOT, self.data, 'sqlite:///' + (self.data / 'test.sqlite3').as_posix(),
                                 '', '', 'http://127.0.0.1:3000/auth/x/callback')
        self.fake = FakeX()
        self.app = create_app(self.settings, self.fake)
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.temp.cleanup()

    def token(self, path='/campaigns/new'):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        return re.search(r'name="csrf" value="([^"]+)"', response.text).group(1)

    def campaign(self, source_type='topic', source_value='robotics -is:retweet'):
        response = self.client.post('/campaigns', data={'csrf': self.token(), 'name': 'Robot builders',
            'segment': 'People building embodied AI', 'source_type': source_type,
            'source_value': source_value}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        return response.headers['location']

    def discover(self, path):
        return self.client.post(path + '/discover', data={'csrf': self.token(path), 'confirm_paid': 'yes'})

    def test_create_persists_without_paid_calls_and_csrf_blocks_forgery(self):
        response = self.client.post('/campaigns', data={'name': 'forged'})
        self.assertEqual(response.status_code, 403)
        path = self.campaign()
        self.assertIn('Robot builders', self.client.get('/').text)
        self.assertEqual(self.fake.calls, 0)
        response = self.client.post(path + '/discover', data={'csrf': self.token(path)})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.fake.calls, 0)

    def test_repeat_discovery_merges_evidence_and_preserves_review_across_restart(self):
        path = self.campaign()
        response = self.discover(path)
        self.assertIn('Latest run: Complete', response.text)
        self.assertNotIn('<script>alert(1)</script>', response.text)
        self.assertIn('&lt;script&gt;', response.text)
        self.client.post(path + '/candidates/123/review', data={'csrf': self.token(path), 'state': 'shortlisted'})
        self.discover(path)
        with self.app.state.sessions() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(Candidate)), 1)
            self.assertEqual(db.scalar(select(func.count()).select_from(Evidence)), 1)
            self.assertEqual(db.get(CampaignCandidate, (1, '123')).review_state, 'shortlisted')
        with TestClient(create_app(self.settings, self.fake)) as restarted:
            page = restarted.get(path)
            self.assertEqual(page.status_code, 200)
            self.assertIn('shortlisted', page.text)
            self.assertIn('https://x.com/i/status/456', page.text)

    def test_failure_is_recorded_without_retry_and_bad_seed_is_rejected(self):
        response = self.client.post('/campaigns', data={'csrf': self.token(), 'name': 'Seeds',
            'segment': 'Founders', 'source_type': 'seeds', 'source_value': 'one two three four'})
        self.assertEqual(response.status_code, 422)
        path = self.campaign('seeds', '@Builder, Builder')
        self.fake.fail = True
        response = self.discover(path)
        self.assertIn('Latest run: Failed', response.text)
        self.assertIn('rate limit', response.text)
        self.assertEqual(self.fake.calls, 1)


class XClientTests(unittest.TestCase):
    def test_refresh_and_bounded_search_use_existing_token_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            settings = Settings(ROOT, root, 'sqlite://', 'client', 'secret', 'http://127.0.0.1:3000/auth/x/callback')
            settings.token_path.write_text(json.dumps({'access_token': 'expired', 'refresh_token': 'refresh',
                'scope': 'users.read tweet.read', 'expires_at': 0}), encoding='utf-8')
            seen = []

            def handler(request):
                seen.append(request)
                if request.url.path.endswith('/token'):
                    return httpx.Response(200, json={'access_token': 'new', 'refresh_token': 'rotated', 'expires_in': 7200})
                self.assertEqual(request.headers['Authorization'], 'Bearer new')
                self.assertEqual(request.url.params['max_results'], '10')
                self.assertEqual(request.url.params['sort_order'], 'relevancy')
                return httpx.Response(200, json={'data': [], 'meta': {'result_count': 0}})

            client = XClient(settings, httpx.MockTransport(handler))
            self.assertEqual(client.discover('topic', 'robotics'), ([], [], None))
            self.assertEqual(len(seen), 2)
            stored = json.loads(settings.token_path.read_text(encoding='utf-8'))
            self.assertEqual(stored['refresh_token'], 'rotated')
            self.assertEqual(stored['scope'], 'users.read tweet.read')

    def test_rate_limit_does_not_retry_or_expose_response(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = Settings(ROOT, Path(folder), 'sqlite://', '', '', '')
            settings.token_path.write_text(json.dumps({'access_token': 'token', 'scope': 'users.read tweet.read',
                'expires_at': time.time() + 7200}), encoding='utf-8')
            calls = []
            def handler(request):
                calls.append(request)
                return httpx.Response(429, json={'detail': 'sensitive diagnostic'})
            with self.assertRaises(XApiError) as error:
                XClient(settings, httpx.MockTransport(handler)).discover('topic', 'robotics')
            self.assertNotIn('sensitive diagnostic', str(error.exception))
            self.assertEqual(len(calls), 1)


if __name__ == '__main__':
    unittest.main()
