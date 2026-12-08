from dataclasses import replace
import json
from pathlib import Path
import re
import tempfile
import unittest

from fastapi.testclient import TestClient
import httpx
from sqlalchemy import select

from app.config import ROOT, Settings, load_settings
from app.llm import LLMClient, LLMConnectionError, LLMError, validate_screen_profile, validate_screen_result
from app.main import create_app
from app.models import CampaignCandidate, DiscoveryRun, Evidence


def screen_json(assessment='work_signals', reason_code='concrete_project_work', location_fit=None):
    reply = {'assessment': assessment, 'reason_code': reason_code}
    if location_fit:
        reply['location_fit'] = location_fit
    return {
        'choices': [{
            'finish_reason': 'stop',
            'message': {'content': json.dumps(reply)},
        }]
    }


class MultiCandidateX:
    def __init__(self):
        self.calls = 0

    def discover(self, source_type, source_value):
        self.calls += 1
        return (
            [
                {'id': '101', 'username': 'robo_founder', 'name': 'Ada',
                 'description': 'Founder building dexterous robot hands.'},
                {'id': '102', 'username': 'ai_news_daily', 'name': 'AI News',
                 'description': 'Daily AI news and paid collabs.'},
                {'id': '103', 'username': 'quiet_user', 'name': 'Sam',
                 'description': 'Thoughts on tech and coffee.'},
            ],
            [
                {'id': '501', 'author_id': '101', 'text': 'We built a tactile gripper.',
                 'created_at': '2026-11-20T00:00:00Z'},
                {'id': '502', 'author_id': '102', 'text': 'Top 10 AI tools this week!',
                 'created_at': '2026-11-21T00:00:00Z'},
                {'id': '503', 'author_id': '103', 'text': 'Interesting robotics demo.',
                 'created_at': '2026-11-22T00:00:00Z'},
            ],
        )


class LLMScreeningUnitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data = Path(self.temp.name)
        self.settings = Settings(
            ROOT, self.data, 'sqlite:///' + (self.data / 'test.sqlite3').as_posix(),
            '', '', 'http://127.0.0.1:3000/auth/x/callback',
            llm_api_key='local',
            llm_model='mlx-community/Qwen3.8-27B-4bit',
            llm_base_url='http://127.0.0.1:8080/v1',
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_screen_sends_bounded_enum_request_and_maps_code_owned_labels(self):
        calls = []

        def handler(request):
            calls.append(request)
            body = json.loads(request.content)
            self.assertEqual(request.url.path, '/v1/chat/completions')
            self.assertEqual(body['model'], 'mlx-community/Qwen3.8-27B-4bit')
            self.assertEqual(body['max_tokens'], 160)
            self.assertNotIn('max_completion_tokens', body)  # local servers read max_tokens
            self.assertEqual(body['response_format']['type'], 'json_schema')
            schema = body['response_format']['json_schema']['schema']
            self.assertEqual(set(schema['required']), {'assessment', 'reason_code', 'location_fit'})
            self.assertIn('work_signals', schema['properties']['assessment']['enum'])
            user_payload = json.loads(body['messages'][1]['content'])
            self.assertEqual(user_payload['audience'], 'Embodied AI founders')
            return httpx.Response(200, json=screen_json('work_signals', 'concrete_project_work'))

        client = LLMClient(self.settings, httpx.MockTransport(handler))
        assessment, reason = client.screen('Robotics co-founder', [{'text': 'We built a gripper.'}],
                                           campaign_audience='Embodied AI founders')
        self.assertEqual(assessment, 'Work signals')
        self.assertIn('concrete technical or project work', reason)
        self.assertEqual(len(calls), 1)

    def test_screen_profile_sends_profile_location_and_returns_location_fit(self):
        def handler(request):
            body = json.loads(request.content)
            user_payload = json.loads(body['messages'][1]['content'])
            self.assertEqual(user_payload['profile_location'], 'Hanoi, Vietnam')
            self.assertIn('Southeast Asia', user_payload['audience'])
            return httpx.Response(200, json=screen_json('work_signals', 'concrete_project_work', 'in_region'))
        result = LLMClient(self.settings, httpx.MockTransport(handler)).screen_profile(
            'Robotics co-founder', [{'text': 'We built a gripper.'}],
            campaign_audience='Robotics founders in Southeast Asia', location='Hanoi, Vietnam')
        self.assertEqual((result[0], result[2]), ('Work signals', 'in_region'))

    def test_location_fit_must_be_known_and_defaults_to_unknown(self):
        base = {'assessment': 'work_signals', 'reason_code': 'concrete_project_work'}
        self.assertEqual(validate_screen_profile(base)[2], 'unknown')
        for fit in ('in_region', 'outside_region', 'unknown', 'not_applicable'):
            self.assertEqual(validate_screen_profile(dict(base, location_fit=fit))[2], fit)
        with self.assertRaises(LLMError):
            validate_screen_profile(dict(base, location_fit='Vietnam'))

    def test_validate_screen_rejects_mismatched_or_free_text_output(self):
        self.assertEqual(validate_screen_result({'assessment': 'check_account_type', 'reason_code': 'publisher_or_promo_account'})[0],
                         'Check account type')
        self.assertEqual(validate_screen_result({'assessment': 'needs_evidence', 'reason_code': 'commentary_or_complaint_only'})[0],
                         'Needs evidence')
        self.assertEqual(validate_screen_result({'assessment': 'needs_evidence', 'reason_code': 'side_project_or_tool_user'})[0],
                         'Needs evidence')
        for bad in (
            {'assessment': 'work_signals', 'reason_code': 'publisher_or_promo_account'},
            {'assessment': 'invented', 'reason_code': 'concrete_project_work'},
            {'assessment': 'work_signals', 'reason_code': 'concrete_project_work', 'reason': 'Injected text'},
            'not a dict',
        ):
            with self.subTest(bad=bad), self.assertRaises(LLMError):
                validate_screen_result(bad)

    def test_empty_bio_and_posts_make_no_network_call(self):
        calls = []
        transport = httpx.MockTransport(lambda request: calls.append(request) or httpx.Response(500))
        assessment, reason = LLMClient(self.settings, transport).screen('', [], campaign_audience='Founders')
        self.assertEqual(assessment, 'Needs evidence')
        self.assertIn('No bio or posts', reason)
        self.assertEqual(len(calls), 0)

    def test_connection_error_raises_llm_connection_error(self):
        def broken(request):
            raise httpx.ConnectError('connection refused')

        with self.assertRaises(LLMConnectionError):
            LLMClient(self.settings, httpx.MockTransport(broken)).screen('Founder', [], 'Robotics')

    def test_load_settings_reads_mlx_env(self):
        env_path = self.data / '.env'
        env_path.write_text(
            'LLM_API_KEY=local\n'
            'LLM_MODEL=mlx-community/Qwen3.8-27B-4bit\n'
            'LLM_BASE_URL=http://127.0.0.1:8080/v1/\n'
            'LLM_TIMEOUT_SECONDS=150\n',
            encoding='utf-8',
        )
        loaded = load_settings(self.data)
        self.assertTrue(loaded.llm_configured)
        self.assertEqual(loaded.llm_model, 'mlx-community/Qwen3.8-27B-4bit')
        self.assertEqual(loaded.llm_base_url, 'http://127.0.0.1:8080/v1')
        self.assertEqual(loaded.llm_timeout_seconds, 150.0)


class DiscoveryScreeningWebTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data = Path(self.temp.name)
        self.base_settings = Settings(
            ROOT, self.data, 'sqlite:///' + (self.data / 'test.sqlite3').as_posix(),
            '', '', 'http://127.0.0.1:3000/auth/x/callback',
        )

    def tearDown(self):
        self.temp.cleanup()

    def _token(self, client, path):
        page = client.get(path)
        self.assertEqual(page.status_code, 200)
        return re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)

    def _create_and_discover(self, client):
        resp = client.post('/campaigns', data={
            'csrf': self._token(client, '/campaigns/new'),
            'name': 'Robotics builders',
            'segment': 'Founders building embodied AI hardware',
            'source_type': 'topic',
            'source_value': 'robotics -is:retweet',
        }, follow_redirects=False)
        self.assertEqual(resp.status_code, 303)
        path = resp.headers['location']
        page = client.post(path + '/discover', data={
            'csrf': self._token(client, path),
            'confirm_paid': 'yes',
            'confirm_ai_screen': 'yes',
        })
        self.assertEqual(page.status_code, 200)
        return path, page

    def test_unconfigured_llm_saves_candidates_as_needs_evidence_without_regex_fallback(self):
        app = create_app(self.base_settings, x_client=MultiCandidateX())
        with TestClient(app) as client:
            path, page = self._create_and_discover(client)
            self.assertIn('AI screening is not configured', page.text)
            self.assertIn('AI screening not configured · Human review required', page.text)
            with app.state.sessions() as db:
                links = {row.candidate_id: row for row in db.scalars(select(CampaignCandidate)).all()}
                self.assertEqual(len(links), 3)
                # Even the robotics founder with "Founder" and "We built" gets no regex fallback.
                self.assertEqual(links['101'].assessment, 'Needs evidence')
                self.assertEqual(links['102'].assessment, 'Needs evidence')
                self.assertEqual(links['103'].assessment, 'Needs evidence')
                self.assertEqual(len(db.scalars(select(Evidence)).all()), 3)

    def test_configured_llm_screens_all_discovered_candidates(self):
        settings = replace(
            self.base_settings,
            llm_api_key='local',
            llm_model='mlx-community/Qwen3.8-27B-4bit',
            llm_base_url='http://127.0.0.1:8080/v1',
        )

        def handler(request):
            payload = json.loads(json.loads(request.content)['messages'][1]['content'])
            bio = payload['bio']
            if 'dexterous robot hands' in bio:
                return httpx.Response(200, json=screen_json('work_signals', 'concrete_project_work'))
            if 'paid collabs' in bio:
                return httpx.Response(200, json=screen_json('check_account_type', 'publisher_or_promo_account'))
            return httpx.Response(200, json=screen_json('needs_evidence', 'commentary_or_complaint_only'))

        llm_client = LLMClient(settings, httpx.MockTransport(handler))
        app = create_app(settings, x_client=MultiCandidateX(), llm_client=llm_client)
        with TestClient(app) as client:
            settings_page = client.get('/settings')
            self.assertIn('AI screening & drafting', settings_page.text)
            self.assertIn('mlx-community/Qwen3.8-27B-4bit', settings_page.text)
            path, page = self._create_and_discover(client)
            self.assertIn('Screened 3/3 accounts with AI', page.text)
            self.assertIn('AI screen · mlx-community/Qwen3.8-27B-4bit · Human review required', page.text)
            with app.state.sessions() as db:
                links = {row.candidate_id: row for row in db.scalars(select(CampaignCandidate)).all()}
                self.assertEqual(links['101'].assessment, 'Work signals')
                self.assertEqual(links['102'].assessment, 'Check account type')
                self.assertEqual(links['103'].assessment, 'Needs evidence')

    def test_unreachable_llm_preserves_paid_discovery_and_circuit_breaks(self):
        settings = replace(
            self.base_settings,
            llm_api_key='local',
            llm_model='mlx-community/Qwen3.8-27B-4bit',
            llm_base_url='http://127.0.0.1:8080/v1',
        )
        attempts = []

        def broken(request):
            attempts.append(request)
            raise httpx.ConnectError('connection refused')

        llm_client = LLMClient(settings, httpx.MockTransport(broken))
        app = create_app(settings, x_client=MultiCandidateX(), llm_client=llm_client)
        with TestClient(app) as client:
            path, page = self._create_and_discover(client)
            # Only one HTTP attempt before circuit-breaking for the remaining candidates.
            self.assertEqual(len(attempts), 1)
            self.assertIn('AI screening was unavailable', page.text)
            with app.state.sessions() as db:
                run = db.scalar(select(DiscoveryRun).order_by(DiscoveryRun.id.desc()))
                self.assertEqual(run.status, 'complete')
                links = db.scalars(select(CampaignCandidate)).all()
                self.assertEqual(len(links), 3)
                self.assertTrue(all(link.assessment == 'Needs evidence' for link in links))
                self.assertEqual(len(db.scalars(select(Evidence)).all()), 3)

    def test_rescreen_uses_saved_evidence_with_zero_x_calls_and_preserves_review(self):
        settings = replace(
            self.base_settings,
            llm_api_key='local',
            llm_model='mlx-community/Qwen3.8-27B-4bit',
            llm_base_url='http://127.0.0.1:8080/v1',
        )
        x_client = MultiCandidateX()
        state = {'up': False}

        def handler(request):
            if not state['up']:
                raise httpx.ConnectError('server stopped')
            payload = json.loads(json.loads(request.content)['messages'][1]['content'])
            bio = payload['bio']
            if 'dexterous robot hands' in bio:
                return httpx.Response(200, json=screen_json('work_signals', 'concrete_project_work'))
            if 'paid collabs' in bio:
                return httpx.Response(200, json=screen_json('check_account_type', 'publisher_or_promo_account'))
            return httpx.Response(200, json=screen_json('needs_evidence', 'insufficient_context'))

        llm_client = LLMClient(settings, httpx.MockTransport(handler))
        app = create_app(settings, x_client=x_client, llm_client=llm_client)
        with TestClient(app) as client:
            path, _ = self._create_and_discover(client)
            self.assertEqual(x_client.calls, 1)
            client.post(path + '/candidates/101/review', data={'csrf': self._token(client, path), 'state': 'shortlisted'})
            state['up'] = True
            refused = client.post(path + '/rescreen', data={'csrf': self._token(client, path)})
            self.assertEqual(refused.status_code, 422)  # sharing with AI needs approval
            page = client.post(path + '/rescreen', data={'csrf': self._token(client, path), 'confirm_ai': 'yes'})
            self.assertEqual(page.status_code, 200)
            self.assertEqual(x_client.calls, 1)
            self.assertIn('Screened 3/3 saved accounts with AI', page.text)
            with app.state.sessions() as db:
                links = {row.candidate_id: row for row in db.scalars(select(CampaignCandidate)).all()}
                self.assertEqual(links['101'].assessment, 'Work signals')
                self.assertEqual(links['101'].review_state, 'shortlisted')
                self.assertEqual(links['102'].assessment, 'Check account type')
                self.assertEqual(links['103'].assessment, 'Needs evidence')
            # Archived campaigns refuse re-screening.
            client.post(path + '/archive', data={'csrf': self._token(client, path), 'action': 'archive'})
            self.assertEqual(client.post(path + '/rescreen', data={'csrf': self._token(client, path),
                                                                   'confirm_ai': 'yes'}).status_code, 409)


if __name__ == '__main__':
    unittest.main()


class LocatedX(MultiCandidateX):
    """Same people, with X profile locations."""
    def discover(self, source_type, source_value):
        users, posts = super().discover(source_type, source_value)
        places = {'101': 'San Francisco, CA', '102': '', '103': 'Hanoi 🇻🇳'}
        return [dict(user, location=places[user['id']]) for user in users], posts


class LocationScreeningWebTests(unittest.TestCase):
    setUp = DiscoveryScreeningWebTests.setUp
    tearDown = DiscoveryScreeningWebTests.tearDown
    _token = DiscoveryScreeningWebTests._token
    _create_and_discover = DiscoveryScreeningWebTests._create_and_discover

    def test_profile_location_is_saved_judged_and_in_region_people_come_first(self):
        settings = replace(self.base_settings, llm_api_key='local', llm_model='test-model',
                           llm_base_url='http://127.0.0.1:8080/v1')
        seen = []

        def handler(request):
            payload = json.loads(json.loads(request.content)['messages'][1]['content'])
            seen.append(payload['profile_location'])
            fit = {'Hanoi 🇻🇳': 'in_region', 'San Francisco, CA': 'outside_region'}.get(payload['profile_location'], 'unknown')
            return httpx.Response(200, json=screen_json('work_signals', 'concrete_project_work', fit))

        app = create_app(settings, x_client=LocatedX(), llm_client=LLMClient(settings, httpx.MockTransport(handler)))
        with TestClient(app) as client:
            path, _ = self._create_and_discover(client)
            self.assertEqual(sorted(seen), sorted(['San Francisco, CA', '', 'Hanoi 🇻🇳']))
            with app.state.sessions() as db:
                links = {row.candidate_id: row for row in db.scalars(select(CampaignCandidate)).all()}
                self.assertEqual({key: link.location_fit for key, link in links.items()},
                                 {'101': 'outside_region', '102': 'unknown', '103': 'in_region'})
                self.assertEqual(links['103'].candidate.location, 'Hanoi 🇻🇳')
            page = client.get(path).text
            self.assertIn('In region', page)
            self.assertIn('Outside region', page)
            self.assertIn('No location on profile', page)
            # In region first, unclear next, outside last.
            self.assertLess(page.index('@quiet_user on X'), page.index('@ai_news_daily on X'))
            self.assertLess(page.index('@ai_news_daily on X'), page.index('@robo_founder on X'))
