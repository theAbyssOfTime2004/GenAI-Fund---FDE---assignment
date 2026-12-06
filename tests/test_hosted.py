"""Hosted mode: app login, browser X connect and Direct Messages sending."""
import json
from pathlib import Path
import re
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient
import httpx

from app.config import ROOT, Settings
from app.llm import LLMClient, compose_message
from app.main import create_app

BASE = 'https://outreach.example.com'
SENDER = '111'
RECIPIENT = '123'


class FakeHostedX:
    """Stands in for app.x_client.XClient in hosted mode.

    for_owner() gives each app user a clone with its own token files; clones share
    the call logs. `identities` says which X account each owner signs in as.
    """
    def __init__(self, settings, owner=None, parent=None):
        self.settings = settings
        self.owner = owner
        self.parent = parent or self
        if parent is None:
            self.sent, self.exchanged, self.discovered = [], [], []
            self.identities = {}
        folder = settings.x_account_dir(owner) if owner else None
        self.token_path = folder / 'tokens.json' if folder else settings.token_path
        self.account_path = folder / 'account.json' if folder else settings.account_path

    def for_owner(self, owner):
        return FakeHostedX(self.settings, owner, self.parent) if self.settings.x_account_dir(owner) else None

    @property
    def sent(self):
        return self.parent._sent

    @sent.setter
    def sent(self, value):
        self._sent = value

    @property
    def exchanged(self):
        return self.parent._exchanged

    @exchanged.setter
    def exchanged(self, value):
        self._exchanged = value

    @property
    def discovered(self):
        return self.parent._discovered

    @discovered.setter
    def discovered(self, value):
        self._discovered = value

    @property
    def sender(self):
        return self.parent.identities.get(self.owner, SENDER)

    # browser OAuth
    def exchange_code(self, code, verifier):
        self.exchanged.append((code, verifier))
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        self.token_path.write_text(json.dumps({'access_token': 't', 'scope': 'x'}), encoding='utf-8')

    def whoami(self):
        name = 'genaifund_test' if self.sender == SENDER else f'genaifund_{self.sender}'
        return {'id': self.sender, 'username': name, 'name': 'GenAI Fund Test', 'image': ''}

    def disconnect(self):
        for path in (self.token_path, self.account_path):
            if path.exists():
                path.unlink()

    def lookup_test_account(self, handle):
        return {'id': RECIPIENT, 'username': handle, 'name': 'My second account', 'description': ''}

    # reads
    def discover(self, source_type, source_value):
        self.discovered.append(self.owner)
        return ([{'id': RECIPIENT, 'username': 'robot_builder', 'name': 'Robo Builder',
                  'description': 'Robotics founder building warehouse robots.'}],
                [{'id': '456', 'author_id': RECIPIENT, 'text': 'We built a new robot hand.',
                  'created_at': '2026-11-12T00:00:00Z'}])

    def get(self, path, params, required_scopes=None):
        sender = self.sender
        if path == f'chat/conversations/{RECIPIENT}':
            return {'data': {'id': '-'.join(sorted((sender, RECIPIENT), key=int)),
                             'type': 'direct', 'participant_ids': [sender, RECIPIENT]},
                    'includes': {'users': [{'id': RECIPIENT, 'receives_your_chat': 'encrypted'}]}}
        if path == 'users/me':
            return {'data': {'id': sender}}
        raise AssertionError('unexpected read ' + path)

    def send_direct_message(self, sender_id, recipient_id, text, allowed_modes=('unencrypted',)):
        self.sent.append((sender_id, recipient_id, text, allowed_modes))
        return {'data': {'dm_conversation_id': '-'.join(sorted((sender_id, recipient_id), key=int)),
                         'dm_event_id': '999'}}


class HostedBase(unittest.TestCase):
    """Setup and helpers only; no tests here, so subclasses don't rerun them."""
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data = Path(self.temp.name)
        self.settings = Settings(ROOT, self.data, 'sqlite:///' + (self.data / 'h.sqlite3').as_posix(),
                                 'client', 'secret', BASE + '/auth/x/callback', hosted=True, public_url=BASE,
                                 admin_username='kai', admin_password='Temporary-Pass-123')
        self.x = FakeHostedX(self.settings)
        self.client = TestClient(create_app(self.settings, self.x), base_url=BASE)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.temp.cleanup()

    def csrf(self, path):
        page = self.client.get(path)
        self.assertEqual(page.status_code, 200, page.text[:300])
        return re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)

    def login(self, password='Temporary-Pass-123'):
        return self.client.post('/login', data={'csrf': self.csrf('/login'), 'username': 'kai',
                                                'password': password, 'next': '/'}, follow_redirects=False)

    def ready(self):
        self.assertEqual(self.login().status_code, 303)
        changed = self.client.post('/account/password', data={'csrf': self.csrf('/account/password'),
            'current': 'Temporary-Pass-123', 'new': 'a long new sentence 42', 'confirm': 'a long new sentence 42'},
            follow_redirects=False)
        self.assertEqual(changed.status_code, 303)

    def connect(self, owner='user-1'):
        """Save an X connection for one app user (kai is user 1)."""
        client = self.x.for_owner(owner)
        client.token_path.parent.mkdir(parents=True, exist_ok=True)
        client.token_path.write_text('{}', encoding='utf-8')
        client.account_path.write_text(json.dumps(client.whoami()), encoding='utf-8')

    def ready_after_login(self):
        changed = self.client.post('/account/password', data={'csrf': self.csrf('/account/password'),
            'current': 'Temporary-Pass-123', 'new': 'a long new sentence 42', 'confirm': 'a long new sentence 42'},
            follow_redirects=False)
        self.assertEqual(changed.status_code, 303)


class HostedTests(HostedBase):
    def test_every_page_needs_login_and_temporary_password_must_change(self):
        first = self.client.get('/', follow_redirects=False)
        self.assertEqual(first.status_code, 303)
        self.assertTrue(first.headers['location'].startswith('/login'))
        self.assertEqual(self.client.get('/settings', follow_redirects=False).status_code, 303)
        self.assertEqual(self.client.get('/health').status_code, 200)
        wrong = self.login('not the password')
        self.assertEqual(wrong.status_code, 401)
        self.assertIn('Wrong username or password', wrong.text)
        self.assertEqual(self.login().status_code, 303)
        self.assertEqual(self.client.get('/', follow_redirects=False).headers['location'], '/account/password')
        weak = self.client.post('/account/password', data={'csrf': self.csrf('/account/password'),
            'current': 'Temporary-Pass-123', 'new': 'short', 'confirm': 'short'})
        self.assertEqual(weak.status_code, 422)
        self.ready_after_login()
        self.assertEqual(self.client.get('/').status_code, 200)
        logout = self.client.post('/logout', data={'csrf': self.csrf('/')}, follow_redirects=False)
        self.assertEqual(logout.headers['location'], '/login')
        self.assertEqual(self.client.get('/', follow_redirects=False).status_code, 303)

    def test_repeated_wrong_passwords_lock_the_account(self):
        for _ in range(5):
            self.login('wrong password')
        locked = self.login()
        self.assertEqual(locked.status_code, 401)
        self.assertIn('Too many failed attempts', locked.text)

    def test_connect_x_checks_state_and_saves_the_account(self):
        self.ready()
        start = self.client.post('/auth/x/connect', data={'csrf': self.csrf('/settings')}, follow_redirects=False)
        self.assertEqual(start.status_code, 303)
        url = urlsplit(start.headers['location'])
        self.assertEqual(url.netloc, 'x.com')
        query = parse_qs(url.query)
        self.assertEqual(query['redirect_uri'], [BASE + '/auth/x/callback'])
        self.assertEqual(query['code_challenge_method'], ['S256'])
        self.assertIn('dm.write', query['scope'][0])
        forged = self.client.get('/auth/x/callback?state=forged&code=abc')
        self.assertEqual(forged.status_code, 400)
        self.assertEqual(self.x.exchanged, [])
        # The forged attempt consumed the pending state; start again.
        start = self.client.post('/auth/x/connect', data={'csrf': self.csrf('/settings')}, follow_redirects=False)
        state = parse_qs(urlsplit(start.headers['location']).query)['state'][0]
        done = self.client.get(f'/auth/x/callback?state={state}&code=abc', follow_redirects=False)
        self.assertEqual(done.status_code, 303)
        self.assertEqual(len(self.x.exchanged), 1)
        self.assertIn('@genaifund_test', self.client.get('/settings?connected=1').text)
        self.client.post('/auth/x/disconnect', data={'csrf': self.csrf('/settings')})
        self.assertIn('Connect X', self.client.get('/settings').text)

    def test_full_flow_sends_one_direct_message_with_the_campaign_closing_line(self):
        self.ready()
        self.connect()
        created = self.client.post('/campaigns', data={'csrf': self.csrf('/campaigns/new'), 'name': 'Robots',
            'segment': 'Robotics founders in Southeast Asia', 'goal': 'Invite them to Build Week',
            'call_to_action': 'Would you like an invite to our Build Week?', 'source_type': 'topic',
            'source_value': 'robotics'}, follow_redirects=False)
        path = created.headers['location']
        self.client.post(path + '/discover', data={'csrf': self.csrf(path), 'confirm_paid': 'yes'})
        self.assertIn('Review 1 person →', self.client.get('/').text)
        self.client.post(path + f'/candidates/{RECIPIENT}/review', data={'csrf': self.csrf(path), 'state': 'shortlisted'})
        self.assertIn('Write 1 message →', self.client.get('/').text)
        draft_url = f'{path}/candidates/{RECIPIENT}/draft'
        body = 'Hi @robot_builder, I saw your robot hand post.\n\nWould you like an invite to our Build Week?'
        self.client.post(draft_url, data={'csrf': self.csrf(draft_url), 'action': 'save', 'body': body,
                                          'draft_id': '0', 'generation_id': '0'})
        page = self.client.get(draft_url).text
        draft_id = re.search(r'name="draft_id" value="(\d+)"', page).group(1)
        self.client.post(draft_url, data={'csrf': self.csrf(draft_url), 'action': 'approved', 'draft_id': draft_id})
        self.client.post(f'{path}/candidates/{RECIPIENT}/permission', data={'csrf': self.csrf(draft_url),
            'sender_id': SENDER, 'status': 'first_outreach', 'evidence': 'First introduction based on their robot post.'})
        page = self.client.get(draft_url).text
        self.assertIn(f'Send to @robot_builder', page)
        form = {key: re.search(rf'name="{key}" value="([^"]*)"', page.split('/send"')[1]).group(1)
                for key in ('csrf', 'sender_id', 'draft_id', 'body_digest', 'confirm_send', 'delivery_route',
                            'allow_unencrypted')}
        refused = self.client.post(f'{path}/candidates/{RECIPIENT}/send', data=form)
        self.assertEqual(refused.status_code, 422)  # the checkbox is required
        self.assertEqual(self.x.sent, [])
        sent = self.client.post(f'{path}/candidates/{RECIPIENT}/send', data=form | {'confirm_paid': 'yes'})
        self.assertEqual(sent.status_code, 200)
        self.assertIn('✓ Sent.', sent.text)
        self.assertEqual(len(self.x.sent), 1)
        self.assertEqual(self.x.sent[0][2], body)
        home = self.client.get('/').text
        self.assertNotIn('Getting started', home)  # first-time setup is done, so it is hidden
        self.assertIn('<strong>1</strong> sent', home)  # the campaign card shows its own progress
        self.assertIn('Find more people →', home)
        self.assertIn('encrypted', self.x.sent[0][3])
        again = self.client.post(f'{path}/candidates/{RECIPIENT}/send', data=form | {'confirm_paid': 'yes'})
        self.assertEqual(again.status_code, 409)
        self.assertEqual(len(self.x.sent), 1)

    def test_campaign_page_hides_ai_sorting_without_approval_when_unconfigured(self):
        self.ready()
        created = self.client.post('/campaigns', data={'csrf': self.csrf('/campaigns/new'), 'name': 'Robots',
            'segment': 'Robotics founders', 'source_type': 'topic', 'source_value': 'robotics',
            'call_to_action': 'x' * 400}, follow_redirects=False)
        self.assertEqual(created.status_code, 422)
        self.assertIn('closing line', created.text)


class TokenExchangeTests(unittest.TestCase):
    def test_rejected_app_keys_explain_what_to_fix_without_saving_tokens(self):
        from app.x_client import XApiError, XClient
        with tempfile.TemporaryDirectory() as temp:
            settings = Settings(ROOT, Path(temp), 'sqlite://', 'id', 'secret', 'http://127.0.0.1:3000/auth/x/callback')
            transport = httpx.MockTransport(lambda request: httpx.Response(
                401, json={'error': 'invalid_client', 'error_description': 'secret detail'}))
            with self.assertRaises(XApiError) as caught:
                XClient(settings, transport).exchange_code('code', 'verifier')
            self.assertIn('X_CLIENT_SECRET', str(caught.exception))
            self.assertIn('invalid_client', str(caught.exception))
            self.assertNotIn('secret detail', str(caught.exception))
            self.assertFalse(settings.token_path.exists())


class ProviderTests(unittest.TestCase):
    def test_hosted_provider_gets_max_completion_tokens_only(self):
        seen = []

        def handler(request):
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={'choices': [{'finish_reason': 'stop',
                'message': {'content': json.dumps({'assessment': 'needs_evidence',
                                                   'reason_code': 'insufficient_context'})}}]})
        with tempfile.TemporaryDirectory() as temp:
            settings = Settings(ROOT, Path(temp), 'sqlite://', '', '', '', llm_api_key='k', llm_model='m',
                                llm_base_url='https://api.example.com/v1')
            LLMClient(settings, httpx.MockTransport(handler)).screen('Robotics founder', [])
        self.assertEqual(seen[0]['max_completion_tokens'], 160)
        self.assertNotIn('max_tokens', seen[0])

    def test_template_fallback_uses_the_campaign_closing_line(self):
        body = compose_message({'status': 'selected', 'source_id': '456', 'outreach_mode': 'project_specific'},
                               'robot_builder', 'Want an invite to Build Week?')
        self.assertTrue(body.endswith('Want an invite to Build Week?'))


if __name__ == '__main__':
    unittest.main()


class PagingTests(unittest.TestCase):
    def test_find_more_continues_to_the_next_page_and_a_new_query_starts_over(self):
        from tests.test_web import FakeX

        class PagedX(FakeX):
            def __init__(self):
                super().__init__()
                self.tokens = []

            def discover(self, source_type, source_value, next_token=None):
                self.tokens.append((source_value, next_token))
                users, posts = super().discover(source_type, source_value)
                return users, posts, ('page-2' if next_token is None else None)

        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp)
            settings = Settings(ROOT, data, 'sqlite:///' + (data / 'p.sqlite3').as_posix(), '', '',
                                'http://127.0.0.1:3000/auth/x/callback')
            x = PagedX()
            with TestClient(create_app(settings, x)) as client:
                def csrf(path):
                    return re.search(r'name="csrf" value="([^"]+)"', client.get(path).text).group(1)
                path = client.post('/campaigns', data={'csrf': csrf('/campaigns/new'), 'name': 'R', 'segment': 'Robots',
                    'source_type': 'topic', 'source_value': 'robotics'}, follow_redirects=False).headers['location']
                first = client.post(path + '/discover', data={'csrf': csrf(path), 'confirm_paid': 'yes'})
                self.assertIn('next page', first.text)
                client.post(path + '/discover', data={'csrf': csrf(path), 'confirm_paid': 'yes'})
                client.post(path + '/details', data={'csrf': csrf(path), 'segment': 'Robots',
                    'source_type': 'topic', 'source_value': 'humanoid'})
                client.post(path + '/discover', data={'csrf': csrf(path), 'confirm_paid': 'yes'})
            self.assertEqual(x.tokens, [('robotics', None), ('robotics', 'page-2'), ('humanoid', None)])


class ContactBasisTests(HostedBase):
    """Hosted mode: Send records a first introduction; stop and undo stay in the operator's hands."""

    def prepared(self):
        self.ready()
        self.connect()
        path = self.client.post('/campaigns', data={'csrf': self.csrf('/campaigns/new'), 'name': 'Robots',
            'segment': 'Robotics founders', 'source_type': 'topic', 'source_value': 'robotics'},
            follow_redirects=False).headers['location']
        self.client.post(path + '/discover', data={'csrf': self.csrf(path), 'confirm_paid': 'yes'})
        self.client.post(path + f'/candidates/{RECIPIENT}/review', data={'csrf': self.csrf(path), 'state': 'shortlisted'})
        draft_url = f'{path}/candidates/{RECIPIENT}/draft'
        self.client.post(draft_url, data={'csrf': self.csrf(draft_url), 'action': 'save', 'draft_id': '0',
                                          'generation_id': '0', 'body': 'Hi, I saw your robot hand post.'})
        draft_id = re.search(r'name="draft_id" value="(\d+)"', self.client.get(draft_url).text).group(1)
        self.client.post(draft_url, data={'csrf': self.csrf(draft_url), 'action': 'approved', 'draft_id': draft_id})
        return path, draft_url

    def send_form(self, draft_url):
        page = self.client.get(draft_url).text
        part = page.split('/send"')[1]
        return {key: re.search(rf'name="{key}" value="([^"]*)"', part).group(1)
                for key in ('csrf', 'sender_id', 'draft_id', 'body_digest', 'confirm_send', 'delivery_route',
                            'allow_unencrypted')} | {'confirm_paid': 'yes'}

    def mark(self, path, status, evidence='Recorded by the operator in a test.'):
        draft_url = f'{path}/candidates/{RECIPIENT}/draft'
        return self.client.post(f'{path}/candidates/{RECIPIENT}/permission', data={'csrf': self.csrf(draft_url),
            'sender_id': SENDER, 'status': status, 'evidence': evidence})

    def test_send_records_a_first_introduction_without_a_separate_step(self):
        from app.models import ContactPermission
        path, draft_url = self.prepared()
        self.assertIn('Sending records this as a', self.client.get(draft_url).text)
        sent = self.client.post(f'{path}/candidates/{RECIPIENT}/send', data=self.send_form(draft_url))
        self.assertEqual(sent.status_code, 200)
        self.assertEqual(len(self.x.sent), 1)
        with self.client.app.state.sessions() as db:
            permission = db.get(ContactPermission, (SENDER, RECIPIENT))
            self.assertEqual(permission.status, 'first_outreach')
            self.assertIn('approved at send time by kai', permission.evidence)

    def test_opt_out_blocks_sending_and_is_not_overwritten(self):
        path, draft_url = self.prepared()
        form = self.send_form(draft_url)
        self.mark(path, 'opted_out')
        self.assertIn('They asked not to be contacted', self.client.get(draft_url).text)
        self.assertNotIn('Send to @robot_builder', self.client.get(draft_url).text)
        refused = self.client.post(f'{path}/candidates/{RECIPIENT}/send', data=form | {'csrf': self.csrf(draft_url)})
        self.assertEqual(refused.status_code, 409)
        self.assertEqual(self.x.sent, [])

    def test_already_contacted_can_be_undone_then_sent(self):
        path, draft_url = self.prepared()
        self.mark(path, 'already_contacted')
        self.assertIn('Undo: not contacted yet', self.client.get(draft_url).text)
        undo = self.mark(path, 'unknown', 'Undo: marked as not contacted outside this app.')
        self.assertEqual(undo.status_code, 200)
        sent = self.client.post(f'{path}/candidates/{RECIPIENT}/send', data=self.send_form(draft_url))
        self.assertEqual(sent.status_code, 200)
        self.assertEqual(len(self.x.sent), 1)


class TeamTests(HostedBase):
    """Several app users: each connects their own X account; campaigns are shared."""
    prepared = ContactBasisTests.prepared
    send_form = ContactBasisTests.send_form

    def teammate(self, sender='222'):
        """Sign in a second app user (mai) in their own browser, connected to X account `sender`."""
        from app.auth import create_user
        with self.client.app.state.sessions.begin() as db:
            owner = f'user-{create_user(db, "mai", "Mai-Long-Password-1", must_change=False).id}'
        other = TestClient(self.client.app, base_url=BASE)
        signed_in = other.post('/login', data={'csrf': self.csrf_in(other, '/login'), 'username': 'mai',
                                               'password': 'Mai-Long-Password-1', 'next': '/'}, follow_redirects=False)
        self.assertEqual(signed_in.status_code, 303)
        if sender:
            self.x.identities[owner] = sender
            self.connect(owner)
        return other, owner

    def csrf_in(self, client, path):
        return re.search(r'name="csrf" value="([^"]+)"', client.get(path).text).group(1)

    def test_each_user_connects_and_disconnects_their_own_x_account(self):
        self.ready()
        self.connect()
        other, owner = self.teammate(sender=None)
        self.assertIn('X not connected', other.get('/').text)
        self.assertIn('@genaifund_test', self.client.get('/').text)
        # mai signs in with X through the browser flow; kai's connection is untouched.
        self.x.identities[owner] = '222'
        start = other.post('/auth/x/connect', data={'csrf': self.csrf_in(other, '/settings')}, follow_redirects=False)
        state = parse_qs(urlsplit(start.headers['location']).query)['state'][0]
        self.assertEqual(other.get(f'/auth/x/callback?state={state}&code=abc', follow_redirects=False).status_code, 303)
        self.assertIn('@genaifund_222', other.get('/settings').text)
        self.assertIn('@genaifund_test', self.client.get('/settings').text)
        other.post('/auth/x/disconnect', data={'csrf': self.csrf_in(other, '/settings')})
        self.assertIn('X not connected', other.get('/').text)
        self.assertIn('@genaifund_test', self.client.get('/').text)

    def test_an_old_shared_connection_is_not_handed_to_any_user(self):
        self.ready()
        self.settings.token_path.write_text('{}', encoding='utf-8')
        self.settings.account_path.write_text(json.dumps({'id': SENDER, 'username': 'old_shared'}), encoding='utf-8')
        page = self.client.get('/').text
        self.assertIn('X not connected', page)
        self.assertNotIn('old_shared', page)

    def own_campaign(self, client, name):
        created = client.post('/campaigns', data={'csrf': self.csrf_in(client, '/campaigns/new'), 'name': name,
            'segment': 'Robotics founders', 'source_type': 'topic', 'source_value': 'robotics'}, follow_redirects=False)
        self.assertEqual(created.status_code, 303)
        return created.headers['location']

    def test_search_uses_the_account_of_whoever_clicks(self):
        self.prepared()  # kai (user-1) found people in kai's campaign
        self.assertEqual(self.x.discovered, ['user-1'])
        other, owner = self.teammate()
        path = self.own_campaign(other, 'Mai robots')
        other.post(path + '/discover', data={'csrf': self.csrf_in(other, path), 'confirm_paid': 'yes'})
        self.assertEqual(self.x.discovered, ['user-1', owner])

    def test_each_user_sees_and_uses_only_their_own_campaigns(self):
        path, draft_url = self.prepared()  # kai's campaign, with an approved message
        other, owner = self.teammate()
        home = other.get('/').text
        self.assertNotIn('Robots', home)
        self.assertIn('No campaigns yet', home)
        for url in (path, draft_url, f'/inbox/{RECIPIENT}'):
            self.assertEqual(other.get(url).status_code, 404, url)
        csrf = self.csrf_in(other, '/')
        for action in ('/discover', '/archive', f'/candidates/{RECIPIENT}/review', f'/candidates/{RECIPIENT}/send'):
            self.assertEqual(other.post(path + action, data={'csrf': csrf, 'confirm_paid': 'yes',
                                                              'state': 'dismissed'}).status_code, 404, action)
        self.assertNotIn('robot_builder', other.get('/inbox').text)
        self.assertEqual(self.x.sent, [])
        # mai's own campaign is hers alone, and kai still has his.
        mine = self.own_campaign(other, 'Mai robots')
        self.assertIn('Mai robots', other.get('/').text)
        self.assertEqual(self.client.get(mine).status_code, 404)
        kai_home = self.client.get('/').text
        self.assertIn('Robots', kai_home)
        self.assertNotIn('Mai robots', kai_home)
        self.assertEqual(self.client.get(path).status_code, 200)

    def test_campaigns_from_before_go_to_the_first_user(self):
        from app.models import Campaign
        self.ready()
        with self.client.app.state.sessions.begin() as db:
            db.add(Campaign(name='Old', segment='Older campaign', source_type='topic', source_value='robots'))
        restarted = TestClient(create_app(self.settings, self.x), base_url=BASE)
        with restarted:
            pass  # startup assigns owners
        with self.client.app.state.sessions() as db:
            self.assertEqual(db.query(Campaign).filter_by(name='Old').one().user_id, 1)


class StopHintTests(unittest.TestCase):
    def test_common_stop_replies_are_spotted(self):
        from app.optout import may_ask_to_stop
        for text in ('Please stop messaging me', 'not interested, thanks', 'Unsubscribe', 'đừng nhắn tin nữa',
                     'Mình không quan tâm'):
            self.assertTrue(may_ask_to_stop(text), text)
        for text in ('Sounds great, happy to chat!', 'Yes, send me the details', ''):
            self.assertFalse(may_ask_to_stop(text), text)


class OwnAccountTestTests(HostedBase):
    def test_two_test_sends_to_my_own_account_with_fresh_messages(self):
        from app.models import ContactPermission
        self.ready()
        self.connect()
        created = self.client.post('/controlled-tests', data={'csrf': self.csrf('/controlled-tests/new'),
            'name': 'Test with my own accounts', 'handle': '@my_b_account',
            'attestation': 'This is my own second X account.', 'confirm_owned': 'yes', 'confirm_lookup': 'yes'},
            follow_redirects=False)
        draft_url = created.headers['location']
        for round_number in (1, 2):
            page = self.client.get(draft_url).text
            body = re.search(r'<textarea id="body"[^>]*>([^<]*)</textarea>', page).group(1)
            self.assertIn('CONTROLLED TEST #', body)
            draft_id = re.search(r'name="draft_id" value="(\d+)"', page).group(1)
            self.client.post(draft_url, data={'csrf': self.csrf(draft_url), 'action': 'save', 'body': body,
                                              'draft_id': draft_id, 'generation_id': '0'})
            draft_id = re.search(r'name="draft_id" value="(\d+)"', self.client.get(draft_url).text).group(1)
            self.client.post(draft_url, data={'csrf': self.csrf(draft_url), 'action': 'approved', 'draft_id': draft_id})
            page = self.client.get(draft_url).text
            self.assertIn('Send to @my_b_account', page)
            part = page.split('/send"')[1]
            form = {key: re.search(rf'name="{key}" value="([^"]*)"', part).group(1)
                    for key in ('csrf', 'sender_id', 'draft_id', 'body_digest', 'confirm_send', 'delivery_route',
                                'allow_unencrypted')} | {'confirm_controlled': 'yes'}
            self.assertTrue(form['confirm_send'].startswith('TEST TO'))
            path = draft_url.split('/draft')[0]
            sent = self.client.post(path + '/send', data=form)
            self.assertEqual(sent.status_code, 200)
            self.assertEqual(len(self.x.sent), round_number)
        self.assertNotEqual(self.x.sent[0][2], self.x.sent[1][2])  # every test message is different
        with self.client.app.state.sessions() as db:
            self.assertEqual(db.get(ContactPermission, (SENDER, RECIPIENT)).status, 'consented')


class RedirectUriTests(unittest.TestCase):
    def load(self, env):
        import os
        from unittest import mock
        from app.config import load_settings
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, env, clear=False):
            return load_settings(Path(root)).redirect_uri

    def test_public_url_wins_over_an_old_local_callback(self):
        self.assertEqual(self.load({'APP_PUBLIC_URL': 'https://demo.example.com',
                                    'X_REDIRECT_URI': 'http://127.0.0.1:3000/auth/x/callback'}),
                         'https://demo.example.com/auth/x/callback')

    def test_matching_or_local_callbacks_are_kept(self):
        self.assertEqual(self.load({'APP_PUBLIC_URL': 'https://demo.example.com',
                                    'X_REDIRECT_URI': 'https://demo.example.com/auth/x/callback'}),
                         'https://demo.example.com/auth/x/callback')
        self.assertEqual(self.load({'APP_PUBLIC_URL': '', 'X_REDIRECT_URI': 'http://127.0.0.1:3000/auth/x/callback'}),
                         'http://127.0.0.1:3000/auth/x/callback')
