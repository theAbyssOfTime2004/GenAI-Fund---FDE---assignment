"""Bounded X reads using the existing local OAuth token file."""
import json
import re
import threading
import time

import httpx

from app.config import Settings
from app.conversation_state import CAPABILITY_FIELDS, CONVERSATION_FIELDS, EVENT_FIELDS, empty_direct_metadata, empty_history, recipient_capability

TOKEN_LOCK = threading.Lock()


class XApiError(Exception):
    """Safe message for the operator; never exposes raw API response bodies."""
    def __init__(self, message, status_code=None, problem_type=None):
        super().__init__(message)
        self.status_code = status_code
        self.problem_type = problem_type


class XClient:
    def __init__(self, settings: Settings, transport=None):
        self.settings = settings
        self.transport = transport

    def _decode(self, response):
        if response.status_code >= 400:
            hints = {
                400: 'X rejected the query. Check the query syntax and available search operators.',
                401: 'X authorization expired or was revoked. Reconnect with the CLI.',
                402: 'X credits are unavailable. Check your Developer Console balance.',
                403: 'X denied this request. Check scopes, endpoint access and account restrictions.',
                404: 'X resource was not found or is not accessible to this account.',
                429: 'X rate limit reached. Wait for the reset before trying again.',
            }
            problem=None
            try:
                body=response.json()
                candidate=body.get('type') if isinstance(body,dict) else None
                if isinstance(candidate,str) and re.fullmatch(r'https://api\.(?:x|twitter)\.com/2/problems/[a-z0-9-]+',candidate):
                    problem=candidate
            except ValueError:
                pass
            hint=hints.get(response.status_code, 'X is unavailable. No automatic retry was made.')
            hint += f' HTTP {response.status_code}.'
            if problem:hint += ' X problem: '+problem.rsplit('/',1)[-1]+'.'
            raise XApiError(hint, response.status_code, problem)
        try:
            data = response.json()
        except ValueError:
            raise XApiError('X returned an unreadable response. No automatic retry was made.') from None
        if not isinstance(data, dict):
            raise XApiError('X returned an unexpected response.')
        if data.get('errors'):
            raise XApiError('X returned incomplete results. Review the query or seed handles before retrying; reads may have been billed.')
        return data

    def _token(self, client, required_scopes=None):
        with TOKEN_LOCK:
            try:
                tokens = json.loads(self.settings.token_path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                raise XApiError('No readable OAuth token. Connect with python x_probe.py connect first.') from None
            scopes = set(tokens.get('scope', '').split())
            required = required_scopes if required_scopes is not None else {'users.read', 'tweet.read'}
            if not required.issubset(scopes):
                raise XApiError('The saved token lacks required scopes: ' + ', '.join(sorted(required)) + '. Reconnect with the CLI.')
            if tokens.get('expires_at', 0) > time.time() + 60:
                return tokens['access_token']
            if not tokens.get('refresh_token') or not self.settings.oauth_configured:
                raise XApiError('Token expired and cannot be refreshed. Check OAuth configuration and reconnect.')
            response = client.post('https://api.x.com/2/oauth2/token',
                auth=(self.settings.client_id, self.settings.client_secret),
                data={'grant_type': 'refresh_token', 'refresh_token': tokens['refresh_token']})
            refreshed = self._decode(response)
            if not refreshed.get('access_token'):
                raise XApiError('X did not return a refreshed token. Reconnect with the CLI.')
            refreshed.setdefault('refresh_token', tokens['refresh_token'])
            refreshed.setdefault('scope', tokens.get('scope', ''))
            refreshed['expires_at'] = time.time() + refreshed.get('expires_in', 7200)
            temporary = self.settings.token_path.with_suffix('.web.tmp')
            temporary.write_text(json.dumps(refreshed), encoding='utf-8')
            temporary.replace(self.settings.token_path)
            return refreshed['access_token']

    def get(self, path, params, required_scopes=None):
        try:
            with httpx.Client(timeout=25, transport=self.transport, follow_redirects=False) as client:
                token = self._token(client, required_scopes)
                response = client.get('https://api.x.com/2/' + path,
                    params=params, headers={'Authorization': 'Bearer ' + token})
                return self._decode(response)
        except httpx.RequestError:
            raise XApiError('Could not reach X. No automatic retry was made; some reads may have been billed.') from None

    def send_chat(self, sender_id, recipient_id, payload):
        return self._chat_write(sender_id, recipient_id, payload, 'messages')

    def add_conversation_keys(self, sender_id, recipient_id, payload):
        return self._chat_write(sender_id, recipient_id, payload, 'keys')

    def send_direct_message(self,sender_id,recipient_id,text):
        if not isinstance(text,str) or not 1<=len(text)<=2000:
            raise XApiError('Invalid approved message text.')
        try:
            with httpx.Client(timeout=25,transport=self.transport,follow_redirects=False) as client:
                token=self._token(client,{'users.read','dm.read','dm.write'})
                headers={'Authorization':'Bearer '+token}
                identity=self._decode(client.get('https://api.x.com/2/users/me',headers=headers))
                if identity.get('data',{}).get('id')!=sender_id:
                    raise XApiError('Connected sender changed. No DM was sent.')
                capability=self._decode(client.get(f'https://api.x.com/2/chat/conversations/{recipient_id}',
                    params=CAPABILITY_FIELDS,headers=headers))
                if recipient_capability(capability,sender_id,recipient_id)!='unencrypted':
                    raise XApiError('Unencrypted Direct Messages route is not permitted for this recipient. No DM was sent.')
                return self._decode(client.post(f'https://api.x.com/2/dm_conversations/with/{recipient_id}/messages',
                    headers=headers,json={'text':text}))
        except httpx.RequestError:
            raise XApiError('DM write timed out or connection failed. Result is unknown; do not resend.') from None

    def _chat_write(self, sender_id, recipient_id, payload, operation):
        """Verify identity using the same access token as the one outbound POST."""
        try:
            with httpx.Client(timeout=25, transport=self.transport, follow_redirects=False) as client:
                required = {'users.read', 'dm.write'} | ({'dm.read'} if operation == 'keys' or 'content' in payload else set())
                token = self._token(client, required)
                headers = {'Authorization': 'Bearer ' + token}
                identity = self._decode(client.get('https://api.x.com/2/users/me', headers=headers))
                if identity.get('data', {}).get('id') != sender_id:
                    raise XApiError('Connected X account changed. Lock Chat and unlock the correct account.')
                if 'content' in payload:
                    if (operation != 'messages' or set(payload) != {'message_id','content'}
                            or not isinstance(payload['content'],dict) or set(payload['content']) != {'message'}
                            or not isinstance(payload['content']['message'],dict) or set(payload['content']['message']) != {'text'}
                            or not isinstance(payload['content']['message']['text'],str)
                            or not 1 <= len(payload['content']['message']['text']) <= 2000):
                        raise XApiError('Invalid unencrypted request payload. No message was sent.')
                    capability = self._decode(client.get(f'https://api.x.com/2/chat/conversations/{recipient_id}',
                                                        params=CAPABILITY_FIELDS,headers=headers))
                    if recipient_capability(capability,sender_id,recipient_id) != 'unencrypted':
                        raise XApiError('Recipient no longer permits an unencrypted request. No message was sent; review delivery mode again.')
                if operation == 'keys':
                    # Recheck immediately before the side effect, with the same
                    # token. Never deliberately rotate an accessible conversation.
                    existing = client.get(f'https://api.x.com/2/chat/conversations/{recipient_id}',
                                          params=CONVERSATION_FIELDS, headers=headers)
                    if existing.status_code != 404:
                        metadata = self._decode(existing)
                        if not empty_direct_metadata(metadata, sender_id, recipient_id):
                            raise XApiError('A conversation now exists. Key initialization was stopped; sync its existing keys instead.')
                        history = self._decode(client.get(f'https://api.x.com/2/chat/conversations/{recipient_id}/events',
                                                           params=EVENT_FIELDS, headers=headers))
                        if not empty_history(history):
                            raise XApiError('Conversation history changed or is not provably empty. No keys were registered.')
                return self._decode(client.post(f'https://api.x.com/2/chat/conversations/{recipient_id}/{operation}',
                                                headers=headers, json=payload))
        except httpx.RequestError:
            raise XApiError('Chat write timed out or connection failed. Result is unknown; inspect X before any further action.') from None

    def discover(self, source_type, source_value):
        if source_type == 'topic':
            response = self.get('tweets/search/recent', {
                'query': source_value, 'max_results': 10, 'expansions': 'author_id',
                'tweet.fields': 'created_at,author_id', 'user.fields': 'description'})
            return response.get('includes', {}).get('users', []), response.get('data', [])
        handles = source_value.split()
        response = self.get('users/by', {'usernames': ','.join(handles), 'user.fields': 'description'})
        users = response.get('data', [])
        posts = []
        for user in users:
            response = self.get(f"users/{user['id']}/tweets", {
                'max_results': 5, 'exclude': 'retweets,replies', 'tweet.fields': 'created_at,author_id'})
            posts.extend(response.get('data', []))
        return users, posts

    def lookup_test_account(self, handle):
        return self.get('users/by/username/' + handle, {'user.fields': 'description'}, {'users.read'}).get('data', {})
