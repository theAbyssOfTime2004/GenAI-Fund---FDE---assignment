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
    def __init__(self, settings: Settings, transport=None, token_path=None, account_path=None):
        self.settings = settings
        self.transport = transport
        # Local mode: one token for this computer. Hosted mode: see for_owner().
        self.token_path = token_path or (settings.token_path if settings else None)
        self.account_path = account_path or (settings.account_path if settings else None)

    def for_owner(self, owner):
        """The X connection of one app user, or None for an unknown owner."""
        folder = self.settings.x_account_dir(owner)
        if folder is None:
            return None
        return XClient(self.settings, self.transport, folder / 'tokens.json', folder / 'account.json')

    def _decode(self, response):
        if response.status_code >= 400:
            hints = {
                400: 'X rejected the query. Check the query syntax and available search operators.',
                401: 'X authorization expired or was revoked. Reconnect X in Settings.',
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
                tokens = json.loads(self.token_path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                raise XApiError('X is not connected. Open Settings and click Connect X.') from None
            scopes = set(tokens.get('scope', '').split())
            required = required_scopes if required_scopes is not None else {'users.read', 'tweet.read'}
            if not required.issubset(scopes):
                raise XApiError('The saved token lacks required scopes: ' + ', '.join(sorted(required)) + '. Reconnect X in Settings.')
            if tokens.get('expires_at', 0) > time.time() + 60:
                return tokens['access_token']
            if not tokens.get('refresh_token') or not self.settings.oauth_configured:
                raise XApiError('Token expired and cannot be refreshed. Check OAuth configuration and reconnect.')
            response = client.post('https://api.x.com/2/oauth2/token',
                auth=(self.settings.client_id, self.settings.client_secret),
                data={'grant_type': 'refresh_token', 'refresh_token': tokens['refresh_token']})
            refreshed = self._decode(response)
            if not refreshed.get('access_token'):
                raise XApiError('X did not return a refreshed token. Reconnect X in Settings.')
            refreshed.setdefault('refresh_token', tokens['refresh_token'])
            refreshed.setdefault('scope', tokens.get('scope', ''))
            refreshed['expires_at'] = time.time() + refreshed.get('expires_in', 7200)
            temporary = self.token_path.with_suffix('.web.tmp')
            temporary.write_text(json.dumps(refreshed), encoding='utf-8')
            temporary.replace(self.token_path)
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

    def save_tokens(self, tokens):
        """Store OAuth tokens atomically, readable only by this app's user."""
        import os
        tokens = dict(tokens)
        tokens['expires_at'] = time.time() + tokens.get('expires_in', 7200)
        with TOKEN_LOCK:
            self.token_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.token_path.with_suffix('.connect.tmp')
            temporary.write_text(json.dumps(tokens), encoding='utf-8')
            try:
                os.chmod(temporary, 0o600)
            except OSError:
                pass
            temporary.replace(self.token_path)

    def exchange_code(self, code, verifier):
        """Finish the browser OAuth flow (PKCE) and save the tokens. One token request."""
        if not self.settings.oauth_configured:
            raise XApiError('X app credentials are missing. Set X_CLIENT_ID and X_CLIENT_SECRET.')
        try:
            with httpx.Client(timeout=25, transport=self.transport, follow_redirects=False) as client:
                response = client.post('https://api.x.com/2/oauth2/token',
                    auth=(self.settings.client_id, self.settings.client_secret),
                    data={'grant_type': 'authorization_code', 'code': code,
                          'redirect_uri': self.settings.redirect_uri, 'code_verifier': verifier})
        except httpx.RequestError:
            raise XApiError('Could not reach X to finish connecting. Try Connect X again.') from None
        if response.status_code >= 400:
            # OAuth error codes (not secrets) say what to fix; never show the raw body.
            try:
                body = response.json()
            except ValueError:
                body = {}
            error = str(body.get('error', '')) if isinstance(body, dict) else ''
            error = error if re.fullmatch(r'[a-z_]{1,40}', error) else ''
            advice = {
                'invalid_client': 'X rejected the app keys. Check X_CLIENT_ID and X_CLIENT_SECRET (OAuth 2.0 keys, '
                                  'not the API key), and that the app type is "Web App" (confidential client).',
                'unauthorized_client': 'X rejected the app keys. Check X_CLIENT_ID and X_CLIENT_SECRET and the app type.',
                'invalid_request': 'X did not accept the sign in code. Check that the callback URL registered in the X '
                                   f'developer portal is exactly {self.settings.redirect_uri}, then click Connect X again.',
                'invalid_grant': 'The sign in code expired or was already used. Click Connect X again.',
            }.get(error, 'X did not accept the connection. Click Connect X again; if it repeats, check the app keys '
                         'and callback URL in the X developer portal.')
            raise XApiError(f'{advice} (HTTP {response.status_code}{", " + error if error else ""})',
                            response.status_code)
        tokens = self._decode(response)
        if not tokens.get('access_token'):
            raise XApiError('X did not return an access token. Try Connect X again.')
        self.save_tokens(tokens)

    def whoami(self):
        """The connected account: one user read."""
        data = self.get('users/me', {'user.fields': 'name,username,profile_image_url'}, {'users.read'}).get('data', {})
        if not str(data.get('id', '')).isdigit():
            raise XApiError('X did not return the connected account.')
        return {'id': str(data['id']), 'username': str(data.get('username', '')),
                'name': str(data.get('name', '')), 'image': str(data.get('profile_image_url', ''))}

    def disconnect(self):
        with TOKEN_LOCK:
            for path in (self.token_path, self.account_path):
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass

    def send_direct_message(self,sender_id,recipient_id,text,allowed_modes=('unencrypted',)):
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
                if recipient_capability(capability,sender_id,recipient_id) not in allowed_modes:
                    raise XApiError('X does not allow a Direct Message to this person right now. No DM was sent.')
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

    def discover(self, source_type, source_value, next_token=None):
        """Topic: one page of up to 10 posts, most relevant first. Returns (users, posts, next_token)."""
        if source_type == 'topic':
            params = {'query': source_value, 'max_results': 10, 'sort_order': 'relevancy',
                      'expansions': 'author_id', 'tweet.fields': 'created_at,author_id',
                      'user.fields': 'description,location'}
            if next_token:
                params['next_token'] = next_token
            response = self.get('tweets/search/recent', params)
            token = response.get('meta', {}).get('next_token')
            token = token if isinstance(token, str) and 0 < len(token) <= 512 else None
            return response.get('includes', {}).get('users', []), response.get('data', []), token
        handles = source_value.split()
        response = self.get('users/by', {'usernames': ','.join(handles), 'user.fields': 'description,location'})
        users = response.get('data', [])
        posts = []
        for user in users:
            response = self.get(f"users/{user['id']}/tweets", {
                'max_results': 5, 'exclude': 'retweets,replies', 'tweet.fields': 'created_at,author_id'})
            posts.extend(response.get('data', []))
        return users, posts, None

    def lookup_test_account(self, handle):
        return self.get('users/by/username/' + handle, {'user.fields': 'description,location'}, {'users.read'}).get('data', {})
