from contextlib import closing
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest

import httpx
from sqlalchemy import select
from app.chat import ChatError
from app.config import ROOT, Settings
from app.delivery import prepare_delivery, message_payload
from app.models import Campaign, ConversationSetup, SendAttempt, SendResolution
from app.resolution import resolve_denied_setup
from app.x_client import XClient, XApiError
from app.sending import SendBlocked
import send_ledger
from tests import test_sending
from tests import test_controlled_test
from tests.test_conversation_state import scaffold, no_events

def capability(mode):
    response=scaffold()
    response['includes']={'users':[{'id':'123','receives_your_chat':mode}]}
    return response


class DeliveryTests(unittest.TestCase):
    def case(self):
        case=test_sending.SendingTests();case.setUp();self.addCleanup(case.tearDown)
        case.unlock();case.permission('first_outreach')
        case.backend.delivery_mode=lambda recipient:'unencrypted'
        return case

    def test_request_requires_explicit_checkbox_before_any_reservation(self):
        c=self.case()
        self.assertEqual(c.send().status_code,409)
        self.assertIsNone(c.attempt())
        self.assertEqual((c.backend.prepares,c.backend.posts),(0,0))

    def test_exact_plaintext_request_is_reserved_once_without_crypto(self):
        c=self.case()
        self.assertEqual(c.send(allow_unencrypted='yes').status_code,200)
        attempt=c.attempt();payload=json.loads(attempt.payload)
        self.assertEqual(payload['content'],{'message':{'text':c.draft.body}})
        self.assertEqual(set(payload),{'message_id','content'})
        self.assertEqual(attempt.status,'accepted')
        self.assertIn('unencrypted message request',attempt.summary)
        self.assertEqual(c.send(allow_unencrypted='yes').status_code,409)
        self.assertEqual((c.backend.prepares,c.backend.posts),(0,1))

    def test_none_or_unknown_capability_never_reserves(self):
        c=self.case()
        for mode in ('none',None,'unexpected'):
            c.backend.delivery_mode=lambda recipient:mode
            self.assertEqual(c.send(allow_unencrypted='yes').status_code,409)
            self.assertIsNone(c.attempt())
        self.assertEqual(c.backend.posts,0)

    def test_explicit_plain_option_does_not_downgrade_an_encrypted_recipient(self):
        c=self.case();c.backend.delivery_mode=lambda recipient:'encrypted'
        self.assertEqual(c.send(allow_unencrypted='yes').status_code,200)
        self.assertNotIn('content',json.loads(c.attempt().payload))
        self.assertEqual(c.backend.prepares,1)

    def test_request_timeout_stays_unknown_and_cannot_retry(self):
        c=self.case();c.backend.response=TimeoutError()
        c.send(allow_unencrypted='yes')
        self.assertEqual(c.attempt().status,'unknown')
        self.assertEqual(c.send(allow_unencrypted='yes').status_code,409)
        self.assertEqual(c.backend.posts,1)

    def test_plaintext_payload_cannot_mix_crypto_or_change_approved_body(self):
        for payload in [ {'message_id':'id','content':{'message':{'text':'Changed'}}},
            {'message_id':'id','content':{'message':{'text':'Approved'}},'conversation_setup':{}},
            {'message_id':'id','content':{'text':'Approved'}} ]:
            with self.assertRaises(ChatError):message_payload(payload,'Approved',True)


class RequestTransportTests(unittest.TestCase):
    def test_direct_messages_route_posts_only_exact_text_and_verifies_sender_and_capability(self):
        for mode in ('unencrypted','encrypted'):
            with self.subTest(mode=mode),tempfile.TemporaryDirectory() as folder:
                settings=Settings(ROOT,Path(folder),'sqlite://','','','http://localhost/callback')
                settings.token_path.write_text(json.dumps({'access_token':'test','scope':'users.read dm.read dm.write',
                    'expires_at':time.time()+7200}))
                calls=[]
                def handler(request):
                    calls.append(request)
                    self.assertEqual(request.headers['Authorization'],'Bearer test')
                    if request.url.path=='/2/users/me':return httpx.Response(200,json={'data':{'id':'999'}})
                    if request.method=='GET':return httpx.Response(200,json=capability(mode))
                    self.assertEqual(request.url.path,'/2/dm_conversations/with/123/messages')
                    self.assertEqual(json.loads(request.content),{'text':'Approved'})
                    return httpx.Response(201,json={'data':{'dm_event_id':'12345','dm_conversation_id':'123-999'}})
                client=XClient(settings,httpx.MockTransport(handler))
                if mode=='unencrypted':
                    self.assertEqual(client.send_direct_message('999','123','Approved')['data']['dm_event_id'],'12345')
                    self.assertEqual(len(calls),3)
                else:
                    with self.assertRaises(XApiError):client.send_direct_message('999','123','Approved')
                    self.assertEqual(len(calls),2)

    def test_problem_type_is_retained_without_raw_server_detail(self):
        client=XClient(None)
        response=httpx.Response(403,json={'type':'https://api.x.com/2/problems/message-request-not-supported',
                                        'detail':'PRIVATE-RESPONSE-TEXT'})
        with self.assertRaises(XApiError) as ctx:client._decode(response)
        self.assertIn('message-request-not-supported',str(ctx.exception))
        self.assertNotIn('PRIVATE-RESPONSE-TEXT',str(ctx.exception))
        self.assertEqual(ctx.exception.status_code,403)

    def test_capability_parser_rejects_wrong_user_pair_and_missing_field(self):
        from app.conversation_state import recipient_capability
        for response in ({}, {'data':None}, {'data':scaffold()['data'],'includes':None}):
            self.assertIsNone(recipient_capability(response,'999','123'))
        for field,value in [('id','123-888'),('type','group'),('participant_ids',['777'])]:
            response=capability('unencrypted');response['data'][field]=value
            self.assertIsNone(recipient_capability(response,'999','123'))

    def test_capability_rechecked_with_same_token_and_no_error_fallback(self):
        for mode in ('unencrypted','encrypted','none'):
            with self.subTest(mode=mode),tempfile.TemporaryDirectory() as folder:
                settings=Settings(ROOT,Path(folder),'sqlite://','','','http://localhost/callback')
                settings.token_path.write_text(json.dumps({'access_token':'test','scope':'users.read dm.read dm.write',
                    'expires_at':time.time()+7200}))
                calls=[]
                def handler(request):
                    calls.append(request)
                    self.assertEqual(request.headers['Authorization'],'Bearer test')
                    if request.url.path=='/2/users/me':return httpx.Response(200,json={'data':{'id':'999'}})
                    if request.method=='GET':return httpx.Response(200,json=capability(mode))
                    self.assertEqual(json.loads(request.content),{'message_id':'uuid','content':{'message':{'text':'Approved'}}})
                    return httpx.Response(400,json={'type':'https://api.x.com/2/problems/encryption-required'})
                client=XClient(settings,httpx.MockTransport(handler))
                with self.assertRaises(XApiError):
                    client.send_chat('999','123',{'message_id':'uuid','content':{'message':{'text':'Approved'}}})
                self.assertEqual([r.method for r in calls],['GET','GET','POST'] if mode=='unencrypted' else ['GET','GET'])


class DenialResolutionTests(unittest.TestCase):
    def case(self):
        c=test_controlled_test.ControlledTestTests();c.setUp();self.addCleanup(c.tearDown)
        c.create_test();c.save_approve();c.unlock();c.permission();c.backend.needs_new=True
        def denied(*args):raise XApiError('X denied this request. Check scopes, endpoint access and account restrictions.',403)
        c.backend.register_conversation=denied
        c.send_test(allow_new='yes')
        c.backend.delivery_mode=lambda recipient:'unencrypted'
        c.backend.x=SimpleNamespace(get=lambda path,*args:no_events() if path.endswith('/events') else scaffold())
        return c

    def resolve(self,c):
        owner=c.manager.owner
        resolve_denied_setup(c.app.state.sessions,c.settings,c.manager,owner,1,'123','999',
                            'Inspected my owned receiver: no test DM arrived on 2026-11-16.')

    def test_review_keeps_old_reservation_and_requires_a_distinct_approved_test(self):
        c=self.case();original_id=c.draft.id
        self.resolve(c)
        with c.app.state.sessions() as db:
            attempt=db.scalar(select(SendAttempt));old_id=attempt.id
            self.assertEqual(attempt.status,'blocked')
            self.assertIsNotNone(db.scalar(select(SendResolution)))
        with closing(send_ledger.open_ledger(c.data/'sends.sqlite3')) as ledger:
            self.assertEqual(send_ledger.existing(ledger,'999','123')[0],'not_sent')
        self.assertEqual(c.send_test(allow_unencrypted='yes').status_code,409)
        c.save_approve('A distinct controlled plaintext request after reviewed key-only denial.')
        self.assertEqual(c.send_test(allow_unencrypted='yes').status_code,200)
        self.assertEqual(c.backend.posts,1)
        with c.app.state.sessions() as db:self.assertEqual(db.scalar(select(SendAttempt)).id,old_id)

    def test_nonempty_history_never_resolves(self):
        c=self.case()
        c.backend.x=SimpleNamespace(get=lambda path,*args:{'data':[{'id':'existing'}],'meta':{'has_more':False,'result_count':1}})
        with self.assertRaises(SendBlocked):self.resolve(c)
        with c.app.state.sessions() as db:
            self.assertEqual(db.scalar(select(SendAttempt)).status,'unknown')
            self.assertIsNone(db.scalar(select(SendResolution)))

    def test_timeout_is_not_eligible_for_denial_resolution(self):
        c=self.case()
        with c.app.state.sessions.begin() as db:
            db.scalar(select(SendAttempt)).summary='Conversation key registration outcome is unknown. No DM was sent by this request. Timeout.'
        with self.assertRaises(SendBlocked):self.resolve(c)

    def test_regular_outreach_cannot_resolve_or_bypass_initial_reservation(self):
        c=self.case()
        with c.app.state.sessions.begin() as db:db.get(Campaign,1).is_controlled_test=False
        with self.assertRaises(SendBlocked):self.resolve(c)
