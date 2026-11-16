import unittest

from app.conversation_state import empty_direct_metadata, empty_history


def scaffold():
    return {'data': {'id': '123-999', 'type': 'direct', 'participant_ids': ['123'],
                     'is_archived': False, 'is_muted': False}}


def no_events():
    return {'meta': {'has_more': False, 'result_count': 0}}


class ConversationStateTests(unittest.TestCase):
    def test_observed_empty_direct_scaffold(self):
        self.assertTrue(empty_direct_metadata(scaffold(), '999', '123'))
        self.assertTrue(empty_history(no_events()))

    def test_wrong_conversation_or_participants_are_not_empty_scaffolds(self):
        for field, value in [('id','123-888'), ('type','group'), ('participant_ids',['888']),
                             ('participant_ids',['123','123']), ('participant_ids',['999']),
                             ('participant_ids',['123','999','888'])]:
            value_response=scaffold(); value_response['data'][field]=value
            self.assertFalse(empty_direct_metadata(value_response,'999','123'))

    def test_history_indicators_or_unknown_metadata_block_initialization(self):
        for field in ('newest_event_id', 'created_at', 'updated_at', 'conversation_key_version'):
            value=scaffold(); value['data'][field]='existing'
            self.assertFalse(empty_direct_metadata(value,'999','123'))

    def test_history_must_explicitly_end_with_zero_events_and_no_keys(self):
        invalid=[{}, {'data':[],'meta':{}}, {'meta':{'has_more':False,'result_count':False}}]
        for field,value in [('has_more',True),('result_count',1),('next_token','more'),
                            ('conversation_key_events',['key'])]:
            item=no_events();item['meta'][field]=value;invalid.append(item)
        item=no_events();item['data']=[{'encoded_event':'existing'}];invalid.append(item)
        for item in invalid:
            self.assertFalse(empty_history(item),item)

    def test_partial_errors_block_even_with_empty_data(self):
        for response, predicate in [(scaffold(),lambda x:empty_direct_metadata(x,'999','123')),
                                    (no_events(),empty_history)]:
            response['errors']=[{'detail':'Partial failure'}]
            self.assertFalse(predicate(response))
