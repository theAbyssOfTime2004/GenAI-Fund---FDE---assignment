import unittest

from app.ai_workflow import run_workflow
from app.llm import LLMError


SELECTION = {'status': 'selected', 'post_id': '456', 'quote': 'I built a robot hand.'}
PAYLOAD = {'audience': 'Robotics builders', 'sources': [
    {'post_id': '456', 'text': 'I built a robot hand. Design files are available.',
     'url': 'https://x.com/i/status/456', 'posted_at': ''}]}
MESSAGE = {'opening': 'Hi, I saw your robot hand post.',
           'claims': [{'text': 'your robot hand post', 'post_id': '456', 'quote': 'I built a robot hand.'}]}
PASS = {'verdict': 'pass', 'issues': []}
REVISE = {'verdict': 'revise', 'issues': ['unsupported_claim']}


class ScriptedClient:
    def __init__(self, writes=None, reviews=None, selection=SELECTION):
        self.writes = list(writes if writes is not None else [MESSAGE])
        self.reviews = list(reviews if reviews is not None else [PASS])
        self.selection = selection
        self.calls = []

    def generate(self, payload):
        self.calls.append(('select', payload))
        return self.selection

    def write(self, payload):
        self.calls.append(('write', payload))
        result = self.writes.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def review(self, payload):
        self.calls.append(('review', payload))
        result = self.reviews.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class WorkflowTests(unittest.TestCase):
    def test_success_has_three_calls_and_no_approval(self):
        client = ScriptedClient()
        snapshots = []
        result = run_workflow(client, PAYLOAD, 'builder', snapshots.append)
        self.assertEqual([name for name, _ in client.calls], ['select', 'write', 'review'])
        self.assertEqual(result['body'], MESSAGE['opening'] + '\n\nWould you be open to a conversation with GenAI Fund?')
        self.assertEqual(result['mode'], 'ai_written')
        self.assertTrue(result['human_review_required'])
        self.assertNotIn('audience', client.calls[1][1])
        self.assertEqual(client.calls[1][1]['evidence'], SELECTION)
        self.assertEqual(snapshots[-1]['steps'][-1]['step'], 'finish')

    def test_failed_review_repairs_once_and_checks_whole_message(self):
        client = ScriptedClient(writes=[MESSAGE, MESSAGE], reviews=[REVISE, PASS])
        result = run_workflow(client, PAYLOAD, 'builder')
        self.assertEqual(len(client.calls), 5)
        self.assertEqual(result['mode'], 'ai_written')
        self.assertEqual(client.calls[2][1]['candidate']['body'], MESSAGE['opening'] + '\n\nWould you be open to a conversation with GenAI Fund?')
        self.assertEqual(client.calls[3][1]['repair_issues'], ['unsupported_claim'])

    def test_second_failure_uses_template_and_never_loops(self):
        client = ScriptedClient(writes=[MESSAGE, MESSAGE], reviews=[REVISE, REVISE])
        result = run_workflow(client, PAYLOAD, 'builder')
        self.assertEqual(len(client.calls), 5)
        self.assertEqual(result['mode'], 'template_fallback')
        self.assertEqual(result['claims'], [])
        self.assertIn('https://x.com/i/status/456', result['body'])

    def test_structurally_invalid_claims_are_not_sent_to_reviewer(self):
        bad = {**MESSAGE, 'claims': [{'text': 'robot hand', 'post_id': '456', 'quote': 'invented'}]}
        client = ScriptedClient(writes=[bad, bad], reviews=[])
        result = run_workflow(client, PAYLOAD, 'builder')
        self.assertEqual([name for name, _ in client.calls], ['select', 'write', 'write'])
        self.assertEqual(result['mode'], 'template_fallback')

    def test_writer_or_reviewer_error_falls_back_without_network_retry(self):
        for client in [ScriptedClient(writes=[LLMError('timeout')]),
                       ScriptedClient(reviews=[LLMError('timeout')]),
                       ScriptedClient(reviews=[{'verdict': 'pass', 'issues': ['unsupported_claim']}])]:
            with self.subTest(client=client):
                result = run_workflow(client, PAYLOAD, 'builder')
                self.assertEqual(result['mode'], 'template_fallback')
                self.assertLessEqual(len(client.calls), 3)

    def test_irrelevant_or_misleading_source_abstains_instead_of_fallback(self):
        for issue in ('irrelevant_source', 'misleading_quote'):
            client = ScriptedClient(reviews=[{'verdict': 'revise', 'issues': [issue]}])
            result = run_workflow(client, PAYLOAD, 'builder')
            self.assertEqual(result['status'], 'insufficient_evidence')
            self.assertNotIn('body', result)
            self.assertEqual(len(client.calls), 3)

    def test_selection_abstention_never_calls_writer(self):
        client = ScriptedClient(selection={'status': 'insufficient_evidence',
                                          'reason_code': 'no_relevant_work_signal'})
        result = run_workflow(client, PAYLOAD, 'builder')
        self.assertEqual(result['status'], 'insufficient_evidence')
        self.assertEqual(len(client.calls), 1)

    def test_extra_link_and_injected_fields_require_repair_or_fallback(self):
        for bad in [{**MESSAGE, 'opening': MESSAGE['opening'] + ' https://evil.example'},
                    {**MESSAGE, 'approved': True},
                    {**MESSAGE, 'opening': MESSAGE['opening'] + ' GenAI Fund invests in robotics.'},
                    {**MESSAGE, 'opening': MESSAGE['opening'] + '\u202eevil'}]:
            with self.subTest(bad=bad):
                client = ScriptedClient(writes=[bad, MESSAGE])
                result = run_workflow(client, PAYLOAD, 'builder')
                self.assertEqual(result['body'], MESSAGE['opening'] + '\n\nWould you be open to a conversation with GenAI Fund?')
                self.assertEqual(len(client.calls), 4)
