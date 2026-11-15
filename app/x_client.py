"""Bounded X reads using the existing local OAuth token file."""
import json
import threading
import time

import httpx

from app.config import Settings

TOKEN_LOCK = threading.Lock()


class XApiError(Exception):
    """Safe message for the operator; never exposes raw API response bodies."""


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
                429: 'X rate limit reached. Wait for the reset before trying again.',
            }
            raise XApiError(hints.get(response.status_code, 'X is unavailable. No automatic retry was made.'))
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
        """Verify identity using the same access token as the one outbound POST."""
        try:
            with httpx.Client(timeout=25, transport=self.transport, follow_redirects=False) as client:
                token = self._token(client, {'users.read', 'dm.write'})
                headers = {'Authorization': 'Bearer ' + token}
                identity = self._decode(client.get('https://api.x.com/2/users/me', headers=headers))
                if identity.get('data', {}).get('id') != sender_id:
                    raise XApiError('Connected X account changed. Lock Chat and unlock the correct account.')
                return self._decode(client.post(f'https://api.x.com/2/chat/conversations/{recipient_id}/messages',
                                                headers=headers, json=payload))
        except httpx.RequestError:
            raise XApiError('Chat send timed out or connection failed. Result is unknown; inspect X before any further action.') from None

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
