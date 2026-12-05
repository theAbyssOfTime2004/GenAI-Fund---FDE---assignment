import unittest

from app.ai_workflow import run_workflow
from app.llm import LLMError


NEEDS_RESEARCH = {'status': 'needs_research', 'fit_signal': 'unclear', 'evidence_level': 'insufficient', 'outreach_mode': 'none', 'reason_code': 'insufficient_context', 'unknowns': ['current_product']}

SELECTION = {'status': 'selected', 'fit_signal': 'potentially_relevant', 'evidence_level': 'project_work', 'outreach_mode': 'project_specific', 'unknowns': [], 'source_id': '456', 'quote': 'I built a robot hand.'}
PAYLOAD = {'audience': 'Robotics builders', 'sources': [
    {'source_id': '456', 'kind': 'post', 'text': 'I built a robot hand. Design files are available.',
     'url': 'https://x.com/i/status/456', 'posted_at': ''}]}
MESSAGE = {'opening': 'Hi, I saw your robot hand post.',
           'claims': [{'text': 'your robot hand post', 'source_id': '456', 'quote': 'I built a robot hand.'}]}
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
    def test_profile_role_allows_exploratory_outreach_without_project_posts(self):
        profile = {'source_id': 'profile:123', 'kind': 'profile',
                   'text': 'Co-founder at a robotics company.', 'url': 'https://x.com/i/user/123', 'posted_at': ''}
        selection = {**SELECTION, 'source_id': 'profile:123', 'quote': profile['text'],
                     'evidence_level': 'self_reported_role', 'outreach_mode': 'exploratory'}
        opening = 'Hi, your bio introduces you as a robotics co-founder. What are you building?'
        message = {'opening': opening, 'claims': [{'text': 'your bio introduces you as a robotics co-founder',
                   'source_id': 'profile:123', 'quote': profile['text']}]}
        client = ScriptedClient(selection=selection, writes=[message])
        result = run_workflow(client, {'audience': PAYLOAD['audience'], 'sources': [profile]}, 'builder')
        self.assertEqual(result['outreach_mode'], 'exploratory')
        self.assertEqual(result['evidence_level'], 'self_reported_role')
        self.assertEqual(result['source_url'], profile['url'])
        self.assertIn('role_verification', result['unknowns'])
        self.assertIn('current_product', result['unknowns'])
        self.assertEqual(client.calls[1][1]['outreach_mode'], 'exploratory')
        self.assertEqual(client.calls[2][1]['source']['kind'], 'profile')
        self.assertTrue(result['body'].startswith(opening))

    def test_profile_cannot_be_promoted_to_project_work_by_model(self):
        from app.llm import validate_result
        profile = {'source_id': 'profile:123', 'kind': 'profile', 'text': 'I built a robot hand.',
                   'url': 'https://x.com/i/user/123', 'posted_at': ''}
        payload = {'audience': PAYLOAD['audience'], 'sources': [profile]}
        with self.assertRaises(LLMError):
            validate_result({**SELECTION, 'source_id': 'profile:123'}, payload)
        with self.assertRaises(LLMError):
            validate_result({**SELECTION, 'outreach_mode': 'exploratory'}, PAYLOAD)

    def test_verbatim_bio_quote_is_bound_to_its_actual_unique_source(self):
        from app.llm import validate_result
        profile = {'source_id': 'profile:123', 'kind': 'profile', 'text': 'Co-founder at a robotics company.',
                   'url': 'https://x.com/i/user/123', 'posted_at': ''}
        payload = {**PAYLOAD, 'sources': PAYLOAD['sources'] + [profile]}
        mixed = {**SELECTION, 'quote': profile['text'], 'evidence_level': 'self_reported_role',
                 'outreach_mode': 'exploratory'}
        result = validate_result(mixed, payload)
        self.assertEqual(result['source_id'], 'profile:123')
        with self.assertRaises(LLMError):
            validate_result({**mixed, 'evidence_level': 'project_work', 'outreach_mode': 'project_specific'}, payload)
        duplicate = {**profile, 'source_id': 'profile:456'}
        with self.assertRaises(LLMError):
            validate_result(mixed, {**payload, 'sources': payload['sources'] + [duplicate]})

    def test_evidence_level_mismatch_rewrites_without_rejecting_candidate(self):
        client = ScriptedClient(writes=[MESSAGE, MESSAGE], reviews=[
            {'verdict': 'revise', 'issues': ['evidence_level_mismatch']}, PASS])
        result = run_workflow(client, PAYLOAD, 'builder')
        self.assertEqual(result['status'], 'selected')
        self.assertEqual(result['mode'], 'ai_written')
        self.assertEqual(len(client.calls), 5)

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
        bad = {**MESSAGE, 'claims': [{'text': 'robot hand', 'source_id': '456', 'quote': 'invented'}]}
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
            self.assertEqual(result['status'], 'needs_research')
            self.assertNotIn('body', result)
            self.assertEqual(len(client.calls), 3)

    def test_selection_abstention_never_calls_writer(self):
        client = ScriptedClient(selection=dict(NEEDS_RESEARCH))
        result = run_workflow(client, PAYLOAD, 'builder')
        self.assertEqual(result['status'], 'needs_research')
        self.assertEqual(len(client.calls), 1)

    def test_extra_link_and_injected_fields_require_repair_or_fallback(self):
        for bad in [{**MESSAGE, 'opening': MESSAGE['opening'] + ' https://evil.example'},
                    {**MESSAGE, 'approved': True},
                    {**MESSAGE, 'opening': MESSAGE['opening'] + ' GenAI Fund invests in robotics.'},
                    {**MESSAGE, 'opening': MESSAGE['opening'] + ' Contact us anytime.'},
                    {**MESSAGE, 'opening': MESSAGE['opening'] + '\u202eevil'}]:
            with self.subTest(bad=bad):
                client = ScriptedClient(writes=[bad, MESSAGE])
                result = run_workflow(client, PAYLOAD, 'builder')
                self.assertEqual(result['body'], MESSAGE['opening'] + '\n\nWould you be open to a conversation with GenAI Fund?')
                self.assertEqual(len(client.calls), 4)
                self.assertTrue(client.calls[2][1]['repair_issues'][0].startswith('invalid_output: '))

    def test_uppercase_us_country_code_is_allowed_while_lowercase_us_is_blocked(self):
        from app.ai_workflow import validate_message
        valid = {**MESSAGE, 'opening': 'Hi, I saw your robot hand post in the US.'}
        self.assertIn('in the US.', validate_message(valid, SELECTION)['body'])
        with self.assertRaises(LLMError):
            validate_message({**MESSAGE, 'opening': 'Hi, I saw your robot hand post. Reach out to us.'}, SELECTION)


class ClaimMatchingTests(unittest.TestCase):
    SELECTION = {'source_id': '111', 'quote': 'We shipped our second picking arm to a customer. 40% faster than v1.'}

    def draft(self, text, quote, source_id='111'):
        from app.ai_workflow import validate_message
        body = 'Hi @warebot, congrats on shipping your second picking arm to a customer. Curious how it is going.'
        return validate_message({'opening': body, 'claims': [{'text': text, 'source_id': source_id, 'quote': quote}]},
                                self.SELECTION)

    def test_typography_and_source_id_differences_are_accepted(self):
        result = self.draft('Shipping your second picking arm to a customer.',
                            '“shipped our second picking arm to a customer”', source_id='post:111')
        self.assertEqual(result['claims'][0]['source_id'], '111')

    def test_invented_quotes_and_claims_are_still_rejected(self):
        from app.llm import LLMError
        with self.assertRaises(LLMError):
            self.draft('shipping your second picking arm', 'shipped 500 robots to Amazon')
        with self.assertRaises(LLMError):
            self.draft('raised a Series A last month', 'shipped our second picking arm')


class CutOffDraftTests(unittest.TestCase):
    def test_a_draft_cut_off_at_the_token_cap_gets_one_rewrite(self):
        from app.llm import LLMIncomplete
        client = ScriptedClient(writes=[LLMIncomplete('AI output was incomplete or refused.'), MESSAGE])
        result = run_workflow(client, PAYLOAD, 'builder')
        self.assertEqual(result['mode'], 'ai_written')
        self.assertEqual([name for name, _ in client.calls], ['select', 'write', 'write', 'review'])

    def test_other_provider_errors_still_use_the_template(self):
        client = ScriptedClient(writes=[LLMError('AI provider could not complete the request.')])
        result = run_workflow(client, PAYLOAD, 'builder')
        self.assertEqual(result['mode'], 'template_fallback')
        self.assertEqual([name for name, _ in client.calls], ['select', 'write'])
