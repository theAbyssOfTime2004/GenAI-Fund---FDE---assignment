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

    def test_broken_syntax_and_messy_items_are_dropped(self):
        from app.llm import query_syntax_ok
        good = '(robotics OR "embodied AI") ("we built" OR "just shipped") -is:retweet lang:en'
        self.assertTrue(query_syntax_ok(good))
        for bad in ('(robotika OR robot || "kecerdasan buatan") (', '(robotics OR humanoid', 'robotics)',
                    '"embodied AI', '(robotics OR )', '() robots', 'robots OR', 'robots && drones',
                    '-is:retweet lang:en'):
            self.assertFalse(query_syntax_ok(bad), bad)
        clean = validate_queries({'queries': [
            {'query': good, 'purpose': 'Founders'},
            {'query': '(robotika OR robot) (', 'we build robots': 'kita bangun robot'}]})
        self.assertEqual([item['purpose'] for item in clean], ['Founders'])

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


class SchemaRequestTests(unittest.TestCase):
    """Servers that force JSON need field names; providers without schema support still work."""

    def client(self, handler):
        import httpx
        from app.llm import LLMClient
        settings = Settings(ROOT, Path(tempfile.gettempdir()), 'sqlite://', '', '', '', llm_api_key='k',
                            llm_model='m', llm_base_url='http://127.0.0.1:8000/v1')
        return LLMClient(settings, httpx.MockTransport(handler))

    def test_search_ideas_send_a_schema_with_query_and_purpose(self):
        import httpx, json
        seen = []

        def handler(request):
            body = json.loads(request.content)
            seen.append(body['response_format'])
            content = {'queries': [{'query': '(robotics OR humanoid) "we built"', 'purpose': 'Founders'}]}
            return httpx.Response(200, json={'choices': [{'finish_reason': 'stop',
                                                          'message': {'content': json.dumps(content)}}]})
        ideas = self.client(handler).suggest_queries({'audience': 'Robotics founders'})
        self.assertEqual(seen[0]['type'], 'json_schema')
        item = seen[0]['json_schema']['schema']['properties']['queries']['items']
        self.assertEqual(set(item['required']), {'query', 'purpose'})
        self.assertEqual(ideas[0]['purpose'], 'Founders')

    def test_provider_without_schema_support_falls_back_to_plain_json_once(self):
        import httpx, json
        seen = []

        def handler(request):
            body = json.loads(request.content)
            seen.append(body['response_format']['type'])
            if body['response_format']['type'] == 'json_schema':
                return httpx.Response(400, json={'error': 'response_format json_schema not supported'})
            content = {'assessment': 'needs_evidence', 'reason_code': 'insufficient_context'}
            return httpx.Response(200, json={'choices': [{'finish_reason': 'stop',
                                                          'message': {'content': json.dumps(content)}}]})
        label, _ = self.client(handler).screen('Robotics founder', [])
        self.assertEqual(seen, ['json_schema', 'json_object'])
        self.assertEqual(label, 'Needs evidence')

    def test_other_errors_are_not_retried(self):
        import httpx
        seen = []

        def handler(request):
            seen.append(1)
            return httpx.Response(500, json={'error': 'busy'})
        with self.assertRaises(LLMError):
            self.client(handler).screen('Robotics founder', [])
        self.assertEqual(len(seen), 1)


class PlainJsonModeTests(unittest.TestCase):
    """LLM_JSON_MODE=plain: no response_format is sent; the JSON is read from the reply text."""

    def test_plain_mode_only_affects_writing_steps_and_reads_fenced_json(self):
        import httpx, json
        from app.llm import LLMClient
        seen = []

        def handler(request):
            body = json.loads(request.content)
            seen.append(body)
            reply = '```json\n{"assessment": "work_signals", "reason_code": "concrete_project_work"}\n```'
            return httpx.Response(200, json={'choices': [{'finish_reason': 'stop', 'message': {'content': reply}}]})
        settings = Settings(ROOT, Path(tempfile.gettempdir()), 'sqlite://', '', '', '', llm_api_key='k',
                            llm_model='m', llm_base_url='http://127.0.0.1:8000/v1', llm_json_mode='plain')
        client = LLMClient(settings, httpx.MockTransport(handler))
        label, _ = client.screen('Robotics founder', [])
        self.assertEqual(seen[0]['response_format']['type'], 'json_schema')  # coded answers keep the schema
        self.assertEqual(label, 'Work signals')
        client.complete('Write an opening.', {'x': 1}, schema=('opening', {}))
        self.assertNotIn('response_format', seen[-1])  # writing steps are sent plain
        self.assertEqual(client.complete('x', {}), {'assessment': 'work_signals', 'reason_code': 'concrete_project_work'})

    def test_reply_parser(self):
        from app.llm import parse_json_reply
        self.assertEqual(parse_json_reply('{"a": 1}'), {'a': 1})
        self.assertEqual(parse_json_reply('Here it is:\n{"a": 1}\nThanks'), {'a': 1})
        with self.assertRaises(ValueError):
            parse_json_reply('no json here')

    def test_setting_is_validated(self):
        import os
        from unittest import mock
        from app.config import load_settings
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {'LLM_JSON_MODE': 'plain'}):
            self.assertEqual(load_settings(Path(root)).llm_json_mode, 'plain')
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {'LLM_JSON_MODE': 'weird'}):
            with self.assertRaises(ValueError):
                load_settings(Path(root))


class ServerErrorBodyTests(unittest.TestCase):
    def test_memory_abort_in_a_200_reply_gets_a_clear_message(self):
        import httpx
        from app.llm import LLMClient
        settings = Settings(ROOT, Path(tempfile.gettempdir()), 'sqlite://', '', '', '', llm_api_key='k',
                            llm_model='m', llm_base_url='http://127.0.0.1:8000/v1')
        body = {'error': {'message': 'Request aborted: process memory limit exceeded (usage 22.4 GB)'}}
        client = LLMClient(settings, httpx.MockTransport(lambda request: httpx.Response(200, json=body)))
        with self.assertRaises(LLMError) as caught:
            client.screen('Robotics founder', [])
        self.assertIn('ran out of memory', str(caught.exception))


class ThinkingSettingTests(unittest.TestCase):
    def body_for(self, thinking):
        import httpx, json
        from app.llm import LLMClient
        seen = []

        def handler(request):
            seen.append(json.loads(request.content))
            content = json.dumps({'assessment': 'needs_evidence', 'reason_code': 'insufficient_context'})
            return httpx.Response(200, json={'choices': [{'finish_reason': 'stop', 'message': {'content': content}}]})
        settings = Settings(ROOT, Path(tempfile.gettempdir()), 'sqlite://', '', '', '', llm_api_key='k',
                            llm_model='m', llm_base_url='http://127.0.0.1:8000/v1', llm_thinking=thinking)
        LLMClient(settings, httpx.MockTransport(handler)).screen('Robotics founder', [])
        return seen[0]

    def test_thinking_off_uses_each_providers_switch(self):
        from urllib.parse import urlsplit
        from app.llm import thinking_off_fields
        self.assertEqual(thinking_off_fields(urlsplit('https://openrouter.ai/api/v1')), {'reasoning': {'enabled': False}})
        self.assertEqual(thinking_off_fields(urlsplit('http://127.0.0.1:8000/v1')),
                         {'chat_template_kwargs': {'enable_thinking': False}})
        self.assertEqual(thinking_off_fields(urlsplit('https://api.openai.com/v1')), {})

    def test_thinking_off_is_sent_only_when_asked(self):
        self.assertEqual(self.body_for('off')['chat_template_kwargs'], {'enable_thinking': False})
        self.assertNotIn('chat_template_kwargs', self.body_for('default'))
