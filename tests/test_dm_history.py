import unittest
from app.chat import ChatError, decode_dm_page

def wire(**updates):
    value={'id':'1001','sender_id':'123','dm_conversation_id':'123-999',
        'event_type':'MessageCreate','text':'A test reply','created_at':'2026-11-17T00:00:00Z'}
    value.update(updates)
    return value

class DmHistoryTests(unittest.TestCase):
    def test_direct_message_is_api_authenticated_not_signature_verified(self):
        result=decode_dm_page({'data':[wire()],'meta':{}},'999','123')
        event=result['events'][0]
        self.assertTrue(event['api_authenticated'])
        self.assertFalse(event['verified'])
        self.assertEqual(event['body'],'A test reply')
        self.assertEqual(event['message_id'],'1001')
        self.assertEqual(result['failures'],0)

    def test_wrong_pair_sender_or_nontext_never_yields_trusted_text(self):
        for changes in ({'sender_id':'777'},{'dm_conversation_id':'123-888'},
                        {'event_type':'ParticipantsJoin'},{'text':None}):
            result=decode_dm_page({'data':[wire(**changes)],'meta':{}},'999','123')
            self.assertFalse(result['events'][0]['api_authenticated'])
            self.assertEqual(result['events'][0]['body'],'')
            self.assertEqual(result['failures'],1)

    def test_page_budget_and_invalid_cursor_are_rejected(self):
        for response in ({'data':[wire()]*11,'meta':{}},{'data':[wire()],'meta':{'next_token':[]}}):
            with self.assertRaises(ChatError):decode_dm_page(response,'999','123')
