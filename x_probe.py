"""Small, standard-library-only X API probe. No message sending."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import secrets
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
TOKEN_FILE = ROOT / '.local' / 'tokens.json'
SCOPES = 'tweet.read users.read dm.read dm.write offline.access'


def config():
    path = ROOT / '.env'
    if path.exists():
        for line in path.read_text(encoding='utf-8-sig').splitlines():
            if line.strip() and not line.lstrip().startswith('#'):
                key, value = line.split('=', 1)
                os.environ.setdefault(key.strip(), value.strip().strip('\"').strip("'"))
    for key in ('X_CLIENT_ID', 'X_CLIENT_SECRET'):
        if not os.environ.get(key):
            raise ValueError(f'Missing {key}. Copy .env.example to .env and configure locally.')


def request(url, headers=None, form=None, json_body=None):
    if form is not None and json_body is not None:
        raise ValueError('Choose form or JSON, not both.')
    data = urlencode(form).encode() if form is not None else None
    if json_body is not None:
        data = json.dumps(json_body).encode('utf-8')
        headers = {**(headers or {}), 'Content-Type': 'application/json'}
    req = Request(url, data=data, headers=headers or {})
    try:
        with urlopen(req, timeout=25) as response:
            return json.load(response)
    except HTTPError as exc:
        hints = {401: 'Token invalid/expired; reconnect.',
                 402: 'Check API credits in Developer Console.',
                 403: 'Check endpoint access, scopes and account restrictions.',
                 429: 'Rate limited; do not retry until reset.'}
        reset = exc.headers.get('x-rate-limit-reset', 'unknown')
        # Do not print response bodies: OAuth responses may contain sensitive data.
        raise RuntimeError(f'HTTP {exc.code}. {hints.get(exc.code, "Request rejected.")} '
                           f'Rate-limit reset: {reset}') from None


def exchange(form):
    credentials = f"{os.environ['X_CLIENT_ID']}:{os.environ['X_CLIENT_SECRET']}"
    headers = {'Authorization': 'Basic ' + base64.b64encode(credentials.encode()).decode(),
               'Content-Type': 'application/x-www-form-urlencoded'}
    tokens = request('https://api.x.com/2/oauth2/token', headers, form)
    tokens['expires_at'] = time.time() + tokens.get('expires_in', 7200)
    TOKEN_FILE.parent.mkdir(exist_ok=True)
    temporary = TOKEN_FILE.with_suffix('.tmp')
    temporary.write_text(json.dumps(tokens), encoding='utf-8')
    temporary.replace(TOKEN_FILE)
    return tokens


def connect():
    redirect = os.environ.get('X_REDIRECT_URI', 'http://127.0.0.1:3000/auth/x/callback')
    parsed = urlsplit(redirect)
    if parsed.scheme != 'http' or parsed.hostname != '127.0.0.1' or parsed.port != 3000:
        raise ValueError('This probe requires http://127.0.0.1:3000/auth/x/callback')
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
    result = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # OAuth code must not appear in access logs.

        def do_GET(self):
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            valid = (url.path == '/auth/x/callback' and
                     secrets.compare_digest(query.get('state', [''])[0], state))
            if valid:
                result.update(query)
            self.send_response(200 if valid else 400)
            self.end_headers()
            self.wfile.write(b'Return to the terminal.' if valid else b'Invalid callback.')

    with HTTPServer(('127.0.0.1', 3000), Callback) as server:
        server.timeout = 1
        params = dict(response_type='code', client_id=os.environ['X_CLIENT_ID'],
                      redirect_uri=redirect, scope=SCOPES, state=state,
                      code_challenge=challenge, code_challenge_method='S256')
        print('Open this URL in your browser and authorize the SENDING account:')
        print('https://x.com/i/oauth2/authorize?' + urlencode(params))
        deadline = time.monotonic() + 300
        while not result and time.monotonic() < deadline:
            server.handle_request()
    if 'code' not in result:
        raise RuntimeError('Authorization denied or timed out. Run connect again.')
    exchange(dict(grant_type='authorization_code', code=result['code'][0],
                  redirect_uri=redirect, code_verifier=verifier))
    print('Connected. Tokens saved locally; no paid data request was made.')


def read_api(path, params, summarize_chat=False):
    if not TOKEN_FILE.exists():
        raise ValueError('Run: python x_probe.py connect')
    tokens = json.loads(TOKEN_FILE.read_text(encoding='utf-8'))
    if tokens.get('expires_at', 0) < time.time() + 60:
        if not tokens.get('refresh_token'):
            raise ValueError('No refresh token; reconnect.')
        tokens = exchange(dict(grant_type='refresh_token', refresh_token=tokens['refresh_token']))
    url = 'https://api.x.com/2/' + path + '?' + urlencode(params)
    print('This reads real X data and may consume API credits.')
    if input('Type READ to continue: ').strip() != 'READ':
        print('Cancelled.')
        return
    result = request(url, {'Authorization': 'Bearer ' + tokens['access_token']})
    if summarize_chat:
        # Keep encoded private content local for later XDK decoding, never in console output.
        output = TOKEN_FILE.parent / 'chat_events.json'
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        events = result.get('data', [])
        summary = {
            'event_count': len(events),
            'has_more': result.get('meta', {}).get('has_more', False),
            'events': [
                {'id': event.get('id'), 'sender_id': event.get('sender_id'),
                 'created_at': event.get('created_at'),
                 'encrypted': bool(event.get('conversation_key_version')),
                 'has_encoded_event': bool(event.get('encoded_event'))}
                for event in events
            ],
            'error_titles': [error.get('title', 'Unknown error') for error in result.get('errors', [])],
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        print('Private raw response saved to .local/chat_events.json; do not share this file.')
        return
    print(json.dumps(result, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('connect')
    commands.add_parser('me')
    search = commands.add_parser('search')
    search.add_argument('query')
    commands.add_parser('inbox')
    commands.add_parser('chat-inbox', help='List conversations using the separate X Chat API')
    events = commands.add_parser('chat-events', help='Inspect Chat event metadata without printing message payloads')
    events.add_argument('participant_id', help='Numeric user ID of the OTHER account in a direct conversation')
    commands.add_parser('scopes', help='Show granted scopes locally without exposing tokens')
    args = parser.parse_args()
    config()
    if args.command == 'scopes':
        if not TOKEN_FILE.exists():
            raise ValueError('Connect first.')
        tokens = json.loads(TOKEN_FILE.read_text(encoding='utf-8'))
        print('Granted scopes:', tokens.get('scope', '(not included in token response)'))
    elif args.command == 'connect':
        connect()
    elif args.command == 'me':
        read_api('users/me', {})
    elif args.command == 'search':
        read_api('tweets/search/recent', {'query': args.query, 'max_results': 10,
                 'expansions': 'author_id', 'tweet.fields': 'created_at,author_id',
                 'user.fields': 'description'})
    elif args.command == 'chat-inbox':
        read_api('chat/conversations', {'max_results': 10})
    elif args.command == 'chat-events':
        if not args.participant_id.isascii() or not args.participant_id.isdigit():
            raise ValueError('Use the numeric user ID of the other account.')
        read_api(f'chat/conversations/{args.participant_id}/events', {
            'max_results': 10,
            'chat_message_event.fields': 'sender_id,created_at,conversation_key_version',
        }, summarize_chat=True)
    else:
        read_api('dm_events', {'max_results': 10,
                 'dm_event.fields': 'sender_id,created_at,dm_conversation_id',
                 'event_types': 'MessageCreate'})


if __name__ == '__main__':
    try:
        main()
    except (ValueError, RuntimeError, OSError) as exc:
        print(f'Error: {exc}')
        raise SystemExit(1)
