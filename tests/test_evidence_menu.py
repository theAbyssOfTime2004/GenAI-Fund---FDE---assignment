import unittest

from app.llm import LLMError, resolve_selection, selection_menu


class EvidenceMenuTests(unittest.TestCase):
    def payload(self):
        return {'audience': 'Robotics builders', 'sources': [
            {'source_id': '2122020303966732458', 'kind': 'post', 'url': 'https://x.com/i/status/2122020303966732458',
             'text': "I'm a robotics founder backed by @ycombinator (S26).\n\nRobotics advice and learning resources."},
            {'source_id': 'profile:1290874788450201600', 'kind': 'profile',
             'url': 'https://x.com/i/user/1290874788450201600',
             'text': 'Co-founder @aktoriarobotics (YC S26)\nKeeping deployed robots working - 24/7 Robotics'}]}

    def result(self, ref):
        return {'status': 'selected', 'fit_signal': 'potentially_relevant',
                'evidence_level': 'self_reported_role', 'outreach_mode': 'exploratory',
                'unknowns': [], 'excerpt_ref': ref}

    def test_short_reference_resolves_bio_without_copying_id_or_multiline_text(self):
        payload = self.payload()
        menu, lookup = selection_menu(payload)
        self.assertNotIn('source_id', menu['sources'][0])
        self.assertNotIn('url', menu['sources'][0])
        self.assertEqual(menu['sources'][1]['kind'], 'profile')
        result = resolve_selection(self.result('s2e1'), lookup, payload)
        self.assertEqual(result['source_id'], 'profile:1290874788450201600')
        self.assertEqual(result['quote'], 'Co-founder @aktoriarobotics (YC S26)')
        self.assertIn('third_party_backing', result['unknowns'])
        self.assertIn(result['quote'], payload['sources'][1]['text'])

    def test_unknown_reference_free_text_and_profile_project_upgrade_are_rejected(self):
        payload = self.payload()
        _, lookup = selection_menu(payload)
        for result in [self.result('s99e99'),
                       self.result('s1e1') | {'quote': 'A made-up sentence'},
                       self.result('s2e1') | {'evidence_level': 'project_work', 'outreach_mode': 'project_specific'}]:
            with self.subTest(result=result), self.assertRaises(LLMError):
                resolve_selection(result, lookup, payload)

    def test_long_sources_are_bounded_and_all_excerpts_are_original_substrings(self):
        payload = self.payload()
        payload['sources'][0]['text'] = ('Very long source without line breaks. ' * 40) + '\n' + 'x' * 350
        menu, lookup = selection_menu(payload)
        for source in menu['sources']:
            self.assertLessEqual(len(source['excerpts']), 16)
            for excerpt in source['excerpts']:
                bound = lookup[excerpt['excerpt_ref']]
                original = next(item for item in payload['sources'] if item['source_id'] == bound['source_id'])
                self.assertTrue(10 <= len(bound['quote']) <= 300)
                self.assertIn(bound['quote'], original['text'])

    def test_abstention_remains_available(self):
        result = {'status': 'needs_research', 'fit_signal': 'unclear', 'evidence_level': 'insufficient',
                  'outreach_mode': 'none', 'reason_code': 'insufficient_context', 'unknowns': ['current_product']}
        self.assertEqual(resolve_selection(result, {}, self.payload()), result)
