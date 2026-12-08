from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
import base64
import hashlib
import json
import re
import secrets
import time
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.auth import authenticate, change_password, create_user, user_count
from app.config import ROOT, load_settings
from app.direct import ConnectedSessions
from app.optout import may_ask_to_stop
from app.controlled_test import create_controlled_campaign, normalize_test_form
from app.attention import attention_items
from app.chat import ChatError, ChatSessions, XChatBackend
from app.database import make_engine, migrate, session_factory
from app.discovery import apply_screening, discovery_summary, load_campaign_candidates, normalize_source, save_results, screen_discovered, skipped_screening
from app.drafting import DraftConflict, decide_draft, save_draft
from app.generation import generate_draft, save_suggestion
from app.inbox import sync_conversation, tracking_status
from app.llm import DM_INVITATION, LLMClient, LLMError, MAX_SUGGESTED_QUERIES, UNKNOWN_LABELS
from app.models import utcnow, User, Campaign, CampaignCandidate, Candidate, ChatEvent, ContactPermission, ControlledTestSend, Conversation, ConversationSetup, DiscoveryRun, Draft, Evidence, GenerationRun, PermissionEvent, SendAttempt, SyncRun
from app.sending import SendBlocked, body_digest, record_permission, send_approved
from app.x_client import XApiError, XClient
from app.resolution import resolve_denied_setup


APPROVAL_MINUTES = 60
X_SCOPES = 'tweet.read users.read dm.read dm.write offline.access'
PUBLIC_PATHS = ('/login', '/health', '/static/')
CAMPAIGN_PATH = re.compile(r'/campaigns/([0-9]+)(?:/|$)')


class LoginRequired(Exception):
    def __init__(self, target):
        self.target = target
# Standing, revocable approvals for repetitive non-sending actions. Sending a
# message is never covered: it always needs its own typed confirmation.
APPROVAL_SCOPES = {
    'x_reads': {'title': 'Reading from X',
        'detail': 'Covers bounded discovery runs, Chat unlock reads with one existing-key recovery attempt, '
                  'conversation syncs (storing verified private messages in the local database, never shared with AI) '
                  'and controlled-test handle lookups. Each uses your X API credits.'},
    'ai_share': {'title': 'Using AI',
        'detail': 'Covers sharing public profiles, public posts and the campaign description with the AI provider '
                  'for screening and message drafts (up to 5 model calls per draft), using API credits.'},
}


def safe_next(value):
    """Only allow redirects back to a local path on this app."""
    value = str(value or '/')
    if not value.startswith('/') or value.startswith('//') or '\\' in value:
        return '/'
    return value


REVIEW_ORDER = {'shortlisted': 0, 'unreviewed': 1, 'dismissed': 2}
SIGNAL_ORDER = {'Work signals': 0}
# People the AI places inside the campaign's region come first, outside it last.
LOCATION_ORDER = {'in_region': 0, 'outside_region': 2}


def sort_candidates(rows):
    """Order campaign rows in place: review state, location, screening signal, newest evidence, name.

    Before anyone is shortlisted every row is unreviewed, so the list is effectively
    ranked by signal. Rows need 'link', 'candidate' and 'evidence' (newest post first).
    """
    def name(row):
        return (row['candidate'].name or row['candidate'].username or '').casefold()

    def newest(row):
        return max((item.posted_at or '' for item in row['evidence']), default='')

    # Stable sorts from the least to the most significant key.
    rows.sort(key=name)
    rows.sort(key=newest, reverse=True)
    rows.sort(key=lambda row: (REVIEW_ORDER.get(row['link'].review_state, 1),
                               LOCATION_ORDER.get(getattr(row['link'], 'location_fit', None), 1),
                               SIGNAL_ORDER.get(row['link'].assessment, 1)))
    return rows


def status_label(value):
    """Turn a stored status such as 'needs_research' into 'Needs research' for display."""
    text = str(value or '').replace('_', ' ').strip()
    return text[:1].upper() + text[1:]


def format_timestamp(value):
    """Format an ISO 8601 timestamp from X as '15 Nov 2026 18:18 UTC'; leave anything else unchanged."""
    if not value:
        return ''
    try:
        moment = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return value
    if moment.tzinfo:
        moment = moment.astimezone(timezone.utc)
    return moment.strftime('%d %b %Y %H:%M') + ' UTC'


def create_app(settings=None, x_client=None, llm_client=None, chat_sessions=None):
    settings = settings or load_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    engine = make_engine(settings)
    sessions = session_factory(engine)

    @asynccontextmanager
    async def lifespan(app):
        migrate(engine)
        if settings.hosted and settings.admin_username and settings.admin_password:
            with sessions.begin() as db:
                if user_count(db) == 0:
                    create_user(db, settings.admin_username, settings.admin_password, must_change=True)
        if settings.hosted:
            with sessions.begin() as db:
                # Campaigns from before per-user campaigns belong to the first app user (the owner).
                first = db.scalar(select(func.min(User.id)))
                if first is not None:
                    db.execute(update(Campaign).where(Campaign.user_id.is_(None)).values(user_id=first))
        with sessions.begin() as db:
            db.execute(update(SyncRun).where(SyncRun.status == 'running').values(
                status='interrupted', summary='App stopped during sync. Saved pages and cursor were kept; no automatic retry was made.'))
            db.execute(update(Conversation).where(Conversation.sync_status == 'running').values(sync_status='interrupted'))
            db.execute(update(GenerationRun).where(GenerationRun.status == 'running').values(
                status='interrupted', summary='App stopped during AI generation. Usage may have been billed; no automatic retry was made.'))
            db.execute(update(DiscoveryRun).where(DiscoveryRun.status == 'running').values(
                status='interrupted', summary='App stopped during discovery. Some API reads may have been billed; retry only deliberately.'))
        try:
            yield
        finally:
            chat_manager.lock()
            engine.dispose()

    def require_login(request: Request):
        """Hosted mode: every page needs an app login; a temporary password must be changed first."""
        if not settings.hosted:
            return
        path = request.url.path
        if path.startswith(PUBLIC_PATHS):
            return
        user_id = request.session.get('user_id')
        with sessions() as db:
            user = db.get(User, user_id) if user_id else None
        if user is None:
            request.session.pop('user_id', None)
            raise LoginRequired('/login?' + urlencode({'next': safe_next(path)}))
        if user.must_change_password and path not in ('/account/password', '/logout'):
            raise LoginRequired('/account/password')
        request.state.user = user
        # Every campaign page and action is for its owner only; others get "not found".
        match = CAMPAIGN_PATH.match(path)
        if match:
            with sessions() as db:
                owner = db.scalar(select(Campaign.user_id).where(Campaign.id == int(match.group(1))))
            if owner != user.id:
                raise HTTPException(404, 'Campaign not found.')

    app = FastAPI(title='GenAI Fund Outreach', lifespan=lifespan, dependencies=[Depends(require_login)])
    app.state.settings = settings
    app.state.sessions = sessions
    app.state.x_client = x_client or XClient(settings)
    app.state.llm_client = llm_client or LLMClient(settings)
    if chat_sessions is not None:
        chat_manager = chat_sessions
    elif settings.hosted:
        chat_manager = ConnectedSessions(settings, app.state.x_client)
    else:
        chat_manager = ChatSessions(lambda pin: XChatBackend.recover(settings, app.state.x_client, pin))
    app.state.chat_sessions = chat_manager
    direct_mode = isinstance(chat_manager, ConnectedSessions)
    # 'lax' lets the session cookie come back with X's OAuth redirect; forms still need the CSRF token.
    app.add_middleware(SessionMiddleware, secret_key=settings.session_secret(), same_site='lax',
                       session_cookie='outreach_session', https_only=settings.secure_cookies,
                       max_age=12 * 3600 if settings.hosted else 14 * 24 * 3600)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
    app.mount('/static', StaticFiles(directory=ROOT / 'app' / 'static'), name='static')
    templates = Jinja2Templates(directory=ROOT / 'app' / 'templates')
    templates.env.globals['research_gap_labels'] = UNKNOWN_LABELS
    templates.env.filters['label'] = status_label
    templates.env.filters['when'] = format_timestamp
    templates.env.globals['approval_scopes'] = APPROVAL_SCOPES
    templates.env.globals['approval_minutes'] = APPROVAL_MINUTES
    templates.env.globals['hosted'] = settings.hosted
    templates.env.globals['direct_mode'] = direct_mode
    templates.env.globals['default_invitation'] = DM_INVITATION
    # Approvals are tied to this app process, so a restart always clears them.
    boot_id = secrets.token_hex(16)
    busy_campaigns = set()
    search_ideas = {}

    @contextmanager
    def campaign_operation(campaign_id):
        # Used only by async routes on this process's event loop. There is no
        # await between checking and reserving; keep it through the worker call.
        if campaign_id in busy_campaigns:
            raise HTTPException(409, 'An operation is running for this campaign. Wait for it to finish.')
        ensure_active(campaign_id)
        busy_campaigns.add(campaign_id)
        try:
            yield
        finally:
            busy_campaigns.remove(campaign_id)

    @app.middleware('http')
    async def private_pages(request, call_next):
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Referrer-Policy'] = 'same-origin'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        if settings.secure_cookies:
            response.headers['Strict-Transport-Security'] = 'max-age=31536000'
        return response

    @app.exception_handler(LoginRequired)
    async def login_redirect(request, exc):
        return RedirectResponse(exc.target, status_code=303)

    def chat_owner(request):
        # Hosted: the signed-in user, so each user has their own X connection.
        user = getattr(request.state, 'user', None)
        if settings.hosted and user is not None:
            return f'user-{user.id}'
        if 'chat_owner' not in request.session:
            request.session['chat_owner'] = secrets.token_urlsafe(32)
        return request.session['chat_owner']

    def x_api(request):
        """The X client for this request: the signed-in user's account in hosted mode."""
        if not direct_mode:
            return app.state.x_client
        client = chat_manager.client(chat_owner(request))
        if client is None:
            raise HTTPException(401, 'Sign in to the app first.')
        return client

    def owner_id(request):
        """Hosted: the signed-in user's id, who owns the campaigns they create. Local: None."""
        user = getattr(request.state, 'user', None)
        return user.id if settings.hosted and user is not None else None

    def own_campaigns(query, request):
        """Limit a Campaign query to the campaigns this request may see."""
        if not settings.hosted:
            return query
        return query.where(Campaign.user_id == owner_id(request))

    def visible_ids(db, request):
        """Campaign ids this request may see, or None for all (local mode)."""
        if not settings.hosted:
            return None
        return set(db.scalars(own_campaigns(select(Campaign.id), request)))

    def visible_candidate(db, request, recipient_id):
        """Hosted: a person is visible only through one of the user's own campaigns."""
        ids = visible_ids(db, request)
        if ids is not None and not db.scalar(select(CampaignCandidate.candidate_id).where(
                CampaignCandidate.candidate_id == recipient_id, CampaignCandidate.campaign_id.in_(ids)).limit(1)):
            raise HTTPException(404, 'Candidate not found.')

    def own_attempts(query, ids):
        """Limit a SendAttempt query to sends of messages from the visible campaigns."""
        if ids is None:
            return query
        return query.where(SendAttempt.draft_id.in_(select(Draft.id).where(Draft.campaign_id.in_(ids))))

    def approvals(request):
        """Active session approvals as {scope: whole minutes left}."""
        stored = request.session.get('approvals')
        active, now = {}, time.time()
        if isinstance(stored, dict):
            for scope in APPROVAL_SCOPES:
                item = stored.get(scope)
                if (isinstance(item, dict) and item.get('boot') == boot_id
                        and isinstance(item.get('until'), (int, float)) and item['until'] > now):
                    active[scope] = max(1, int((item['until'] - now) // 60))
        return active

    def confirmed(request, form, field, scope):
        return form.get(field) == 'yes' or scope in approvals(request)

    def render(request, template, context=None, status=200):
        if 'csrf' not in request.session:
            request.session['csrf'] = secrets.token_urlsafe(32)
        chat_owner(request)
        return templates.TemplateResponse(request=request, name=template, context={
            'csrf': request.session['csrf'], 'approvals': approvals(request),
            'current_user': getattr(request.state, 'user', None),
            'x_status': chat_manager.status(chat_owner(request)) if direct_mode else None,
            **(context or {})}, status_code=status)

    async def checked_form(request):
        form = await request.form()
        expected = request.session.get('csrf', '')
        supplied = str(form.get('csrf', ''))
        if not expected or not secrets.compare_digest(expected, supplied):
            raise HTTPException(403, 'Form expired or invalid. Reload the page and try again.')
        return form

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return render(request, 'error.html', {'title': 'Action needs attention', 'message': str(exc.detail)}, exc.status_code)

    @app.get('/health')
    def health():
        return {'status': 'ok'}

    # ---- App login (hosted mode) ----
    @app.get('/login')
    def login_page(request: Request):
        if not settings.hosted:
            return RedirectResponse('/', status_code=303)
        with sessions() as db:
            has_users = user_count(db) > 0
        return render(request, 'login.html', {'error': None, 'username': '', 'has_users': has_users,
                                              'next': safe_next(request.query_params.get('next'))})

    @app.post('/login')
    async def login(request: Request):
        form = await checked_form(request)
        username, password = str(form.get('username', '')), str(form.get('password', ''))
        target = safe_next(form.get('next'))
        from starlette.concurrency import run_in_threadpool

        def attempt():
            with sessions.begin() as db:
                user, error = authenticate(db, username, password)
                return (user.id if user else None), error
        user_id, error = await run_in_threadpool(attempt)
        if error:
            return render(request, 'login.html', {'error': error, 'username': username, 'has_users': True,
                                                  'next': target}, 401)
        # New session on sign in: drop anything set before authentication.
        request.session.clear()
        request.session['user_id'] = user_id
        return RedirectResponse(target, status_code=303)

    @app.post('/logout')
    async def logout(request: Request):
        await checked_form(request)
        request.session.clear()
        return RedirectResponse('/login' if settings.hosted else '/', status_code=303)

    @app.get('/account/password')
    def password_page(request: Request):
        if not settings.hosted:
            return RedirectResponse('/settings', status_code=303)
        return render(request, 'password.html', {'error': None})

    @app.post('/account/password')
    async def password_change(request: Request):
        form = await checked_form(request)
        user = getattr(request.state, 'user', None)
        if user is None:
            return RedirectResponse('/login', status_code=303)
        from starlette.concurrency import run_in_threadpool

        def apply():
            with sessions.begin() as db:
                change_password(db, user.id, str(form.get('current', '')), str(form.get('new', '')),
                                str(form.get('confirm', '')))
        try:
            await run_in_threadpool(apply)
        except ValueError as exc:
            return render(request, 'password.html', {'error': str(exc)}, 422)
        return RedirectResponse('/?welcome=1', status_code=303)

    # ---- Connect X from the browser (OAuth 2.0 with PKCE) ----
    @app.post('/auth/x/connect')
    async def connect_x(request: Request):
        await checked_form(request)
        if not settings.oauth_configured:
            raise HTTPException(422, 'X app credentials are missing. Ask the app owner to set X_CLIENT_ID and X_CLIENT_SECRET.')
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
        request.session['x_oauth'] = {'state': state, 'verifier': verifier, 'at': time.time()}
        params = {'response_type': 'code', 'client_id': settings.client_id, 'redirect_uri': settings.redirect_uri,
                  'scope': X_SCOPES, 'state': state, 'code_challenge': challenge, 'code_challenge_method': 'S256'}
        return RedirectResponse('https://x.com/i/oauth2/authorize?' + urlencode(params), status_code=303)

    @app.get('/auth/x/callback')
    async def x_callback(request: Request):
        pending = request.session.pop('x_oauth', None)
        state = request.query_params.get('state', '')
        if (not isinstance(pending, dict) or not state or time.time() - pending.get('at', 0) > 600
                or not secrets.compare_digest(str(pending.get('state', '')), state)):
            raise HTTPException(400, 'This X sign in link expired or did not start here. Click Connect X again.')
        if request.query_params.get('error') or not request.query_params.get('code'):
            raise HTTPException(400, 'X sign in was cancelled. Nothing was connected. Click Connect X to try again.')
        from starlette.concurrency import run_in_threadpool

        client = x_api(request)
        owner = chat_owner(request)

        def finish():
            client.exchange_code(request.query_params['code'], pending['verifier'])
            account = client.whoami()
            if direct_mode:
                chat_manager.remember(owner, account)
            else:
                remember_account(account)
            return account
        try:
            await run_in_threadpool(finish)
        except XApiError as exc:
            raise HTTPException(502, str(exc)) from None
        chat_manager.lock()
        return RedirectResponse('/settings?connected=1', status_code=303)

    @app.post('/auth/x/disconnect')
    async def disconnect_x(request: Request):
        await checked_form(request)
        chat_manager.lock()
        x_api(request).disconnect()
        return RedirectResponse('/settings?disconnected=1', status_code=303)

    def remember_account(account):
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        temporary = settings.account_path.with_suffix('.tmp')
        temporary.write_text(json.dumps(account), encoding='utf-8')
        temporary.replace(settings.account_path)

    def connected_account(request):
        if direct_mode:
            return chat_manager.account(chat_owner(request))
        try:
            data = json.loads(settings.account_path.read_text(encoding='utf-8'))
            return data if isinstance(data, dict) and settings.token_path.is_file() else None
        except (OSError, ValueError):
            return None

    @app.get('/')
    def home(request: Request):
        with sessions() as db:
            campaigns = db.scalars(own_campaigns(select(Campaign), request).order_by(Campaign.id.desc())).all()
            ids = visible_ids(db, request)

            def mine(query, column):
                return query if ids is None else query.where(column.in_(ids))
            count = (db.scalar(select(func.count()).select_from(Candidate)) if ids is None else
                     db.scalar(select(func.count(func.distinct(CampaignCandidate.candidate_id)))
                               .where(CampaignCandidate.campaign_id.in_(ids))))
            chat = chat_manager.status(chat_owner(request))
            attention = attention_items(db, chat['sender_id'] if chat['unlocked'] else None, ids)
            shortlisted = db.scalar(mine(select(func.count()).select_from(CampaignCandidate)
                                    .where(CampaignCandidate.review_state == 'shortlisted'), CampaignCandidate.campaign_id)) or 0
            approved = db.scalar(mine(select(func.count()).select_from(Draft).where(Draft.status == 'approved'),
                                      Draft.campaign_id)) or 0
            sent = db.scalar(own_attempts(select(func.count()).select_from(SendAttempt)
                                          .where(SendAttempt.status == 'accepted'), ids)) or 0
            per_campaign = dict(db.execute(mine(select(CampaignCandidate.campaign_id, func.count()),
                                                CampaignCandidate.campaign_id).group_by(CampaignCandidate.campaign_id)).all())
            progress = campaign_progress(db, ids)
        active = [campaign for campaign in campaigns if not campaign.archived_at]
        archived = sorted((campaign for campaign in campaigns if campaign.archived_at),
                          key=lambda campaign: campaign.archived_at, reverse=True)
        connected = chat['unlocked'] if direct_mode else settings.token_path.is_file()
        real = [campaign for campaign in active if not campaign.is_controlled_test]
        first = real[0] if real else None
        steps = [
            {'label': 'Connect your X account', 'done': connected, 'href': '/settings#x',
             'action': 'Connect X'},
            {'label': 'Create a campaign', 'done': bool(real), 'href': '/campaigns/new', 'action': 'New campaign'},
            {'label': 'Find people', 'done': count > 0,
             'href': f'/campaigns/{first.id}' if first else '/campaigns/new', 'action': 'Find people'},
            {'label': 'Pick who to contact', 'done': shortlisted > 0,
             'href': f'/campaigns/{first.id}?state=unreviewed' if first else '/campaigns/new', 'action': 'Review people'},
            {'label': 'Write and approve a message', 'done': approved > 0 or sent > 0,
             'href': f'/campaigns/{first.id}?state=shortlisted' if first else '/campaigns/new', 'action': 'Write message'},
            {'label': 'Send it', 'done': sent > 0,
             'href': f'/campaigns/{first.id}?state=shortlisted' if first else '/campaigns/new', 'action': 'Send'},
        ]
        next_step = next((step for step in steps if not step['done']), None)
        return render(request, 'home.html', {'campaigns': active, 'archived': archived, 'candidate_count': count,
            'attention': attention, 'chat': chat, 'steps': steps, 'next_step': next_step,
            'people_per_campaign': per_campaign, 'progress': progress,
            'token_saved': settings.token_path.is_file()})

    def campaign_progress(db, ids=None):
        """Per campaign: counts at each step and the one next action, from local records only.
        ids: only these campaigns (hosted mode); None for all."""
        stats = {}

        def bucket(campaign_id):
            return stats.setdefault(campaign_id, {'people': 0, 'unreviewed': 0, 'shortlisted': 0, 'no_message': 0,
                                                  'to_approve': 0, 'to_send': 0, 'sent': 0, 'check': 0})
        links = db.scalars(select(CampaignCandidate) if ids is None else
                           select(CampaignCandidate).where(CampaignCandidate.campaign_id.in_(ids))).all()
        drafts = {(d.campaign_id, d.candidate_id): d for d in db.scalars(select(Draft).where(Draft.status != 'superseded'))
                  if ids is None or d.campaign_id in ids}
        sent_draft_ids, check_draft_ids = set(), set()
        for model in (SendAttempt, ControlledTestSend):
            for attempt in db.scalars(select(model)):
                (sent_draft_ids if attempt.status == 'accepted' else check_draft_ids
                 if attempt.status in ('unknown',) else set()).add(attempt.draft_id)
        sent_recipients = {a.recipient_id for a in db.scalars(own_attempts(
            select(SendAttempt).where(SendAttempt.status == 'accepted'), ids))}
        for link in links:
            row = bucket(link.campaign_id)
            row['people'] += 1
            if link.review_state == 'unreviewed':
                row['unreviewed'] += 1
            if link.review_state != 'shortlisted':
                continue
            row['shortlisted'] += 1
            draft = drafts.get((link.campaign_id, link.candidate_id))
            if draft and draft.id in sent_draft_ids:
                row['sent'] += 1
            elif draft and draft.id in check_draft_ids:
                row['check'] += 1
            elif link.candidate_id in sent_recipients and not draft:
                row['sent'] += 1
            elif draft is None:
                row['no_message'] += 1
            elif draft.status == 'draft':
                row['to_approve'] += 1
            elif draft.status == 'approved':
                row['to_send'] += 1
        for campaign_id, row in stats.items():
            base = f'/campaigns/{campaign_id}'
            if row['check']:
                row['next'] = (f"Check {row['check']} unconfirmed send{'s' if row['check'] > 1 else ''}", base + '?state=shortlisted')
            elif row['unreviewed']:
                row['next'] = (f"Review {row['unreviewed']} {'person' if row['unreviewed'] == 1 else 'people'}", base + '?state=unreviewed')
            elif row['to_send']:
                row['next'] = (f"Send {row['to_send']} approved message{'s' if row['to_send'] > 1 else ''}", base + '?state=shortlisted')
            elif row['to_approve']:
                row['next'] = (f"Approve {row['to_approve']} message{'s' if row['to_approve'] > 1 else ''}", base + '?state=shortlisted')
            elif row['no_message']:
                row['next'] = (f"Write {row['no_message']} message{'s' if row['no_message'] > 1 else ''}", base + '?state=shortlisted')
            else:
                row['next'] = ('Find more people', base + '?edit=1#find')
        return stats

    @app.post('/approvals')
    async def grant_approval(request: Request):
        form = await checked_form(request)
        scope = str(form.get('scope', ''))
        if scope not in APPROVAL_SCOPES:
            raise HTTPException(422, 'Unknown approval.')
        stored = request.session.get('approvals')
        stored = dict(stored) if isinstance(stored, dict) else {}
        stored[scope] = {'boot': boot_id, 'until': time.time() + APPROVAL_MINUTES * 60}
        request.session['approvals'] = stored
        return RedirectResponse(safe_next(form.get('next')), status_code=303)

    @app.post('/approvals/revoke')
    async def revoke_approval(request: Request):
        form = await checked_form(request)
        scope = str(form.get('scope', ''))
        stored = request.session.get('approvals')
        stored = dict(stored) if isinstance(stored, dict) else {}
        if scope == 'all':
            stored = {}
        else:
            stored.pop(scope, None)
        request.session['approvals'] = stored
        return RedirectResponse(safe_next(form.get('next')), status_code=303)

    @app.get('/settings')
    def connection_settings(request: Request):
        return render(request, 'settings.html', {'oauth_configured': settings.oauth_configured,
            'token_saved': settings.token_path.is_file(), 'llm_configured': settings.llm_configured,
            'llm_model': settings.llm_model, 'chat': chat_manager.status(chat_owner(request)),
            'account': connected_account(request), 'redirect_uri': settings.redirect_uri})

    @app.post('/chat/unlock')
    async def unlock_chat(request: Request):
        form = await checked_form(request)
        if not confirmed(request, form, 'confirm_unlock', 'x_reads'):
            raise HTTPException(422, 'Confirm the bounded X reads and one passcode recovery attempt.')
        pin = bytearray(str(form.get('passcode', '')).encode('utf-8'))
        try:
            from starlette.concurrency import run_in_threadpool
            await run_in_threadpool(chat_manager.unlock, chat_owner(request), pin)
        except (ChatError, XApiError) as exc:
            raise HTTPException(409, str(exc)) from None
        except Exception:
            raise HTTPException(503, 'Chat unlock failed. No automatic retry was made; no keys were created or reset.') from None
        finally:
            pin[:] = b'\x00' * len(pin)
        return RedirectResponse('/settings', status_code=303)

    @app.post('/chat/lock')
    async def lock_chat(request: Request):
        await checked_form(request)
        from starlette.concurrency import run_in_threadpool
        await run_in_threadpool(chat_manager.lock, chat_owner(request))
        return RedirectResponse('/settings', status_code=303)

    @app.get('/campaigns/new')
    def new_campaign(request: Request):
        return render(request, 'campaign_form.html', {'values': {}, 'error': None})

    @app.get('/controlled-tests/new')
    def new_controlled_test(request: Request):
        return render(request, 'controlled_test_form.html', {'values': {}, 'error': None})

    @app.post('/controlled-tests')
    async def create_controlled_test(request: Request):
        form = await checked_form(request)
        values = {key: str(form.get(key, '')).strip() for key in ('name', 'handle', 'attestation')}
        try:
            if form.get('confirm_owned') != 'yes' or not confirmed(request, form, 'confirm_lookup', 'x_reads'):
                raise ValueError('Confirm that you control the recipient account and approve one X user lookup.')
            name, handle, attestation = normalize_test_form(**values)
        except ValueError as exc:
            return render(request, 'controlled_test_form.html', {'values': values, 'error': str(exc)}, 422)
        with sessions() as db:
            # One controlled test per owned recipient: repeat tests are new revisions in the same campaign.
            existing = db.scalar(own_campaigns(select(Campaign).where(Campaign.is_controlled_test.is_(True),
                Campaign.source_value == handle), request).order_by(Campaign.id))
            if existing:
                return RedirectResponse(f'/campaigns/{existing.id}/candidates/{existing.test_recipient_id}/draft?existing=handle',
                                        status_code=303)
        try:
            from starlette.concurrency import run_in_threadpool
            campaign_id, candidate_id, created = await run_in_threadpool(create_controlled_campaign,
                sessions, x_api(request), name, handle, attestation, owner_id(request))
        except (ValueError, XApiError) as exc:
            return render(request, 'controlled_test_form.html', {'values': values, 'error': str(exc)}, 422)
        except Exception:
            raise HTTPException(503, 'Could not prepare the controlled test. The lookup may have been billed; no messages were sent.') from None
        suffix = '' if created else '?existing=account'
        return RedirectResponse(f'/campaigns/{campaign_id}/candidates/{candidate_id}/draft{suffix}', status_code=303)

    @app.get('/inbox')
    def inbox_overview(request: Request):
        chat = chat_manager.status(chat_owner(request))
        rows = []
        if chat['unlocked']:
            with sessions() as db:
                ids = visible_ids(db, request)
                query = select(Candidate)
                if ids is not None:
                    query = query.where(Candidate.id.in_(select(CampaignCandidate.candidate_id)
                                                         .where(CampaignCandidate.campaign_id.in_(ids))))
                candidates = db.scalars(query.order_by(Candidate.updated_at.desc()).limit(100)).all()
                for candidate in candidates:
                    if candidate.id != chat['sender_id']:
                        rows.append({'candidate': candidate,
                            'conversation': db.get(Conversation, (chat['sender_id'], candidate.id)),
                            'tracking': tracking_status(db, chat['sender_id'], candidate.id),
                            'permission': db.get(ContactPermission, (chat['sender_id'], candidate.id))})
        return render(request, 'inbox.html', {'chat': chat, 'rows': rows})

    @app.get('/inbox/{recipient_id}')
    def conversation_detail(request: Request, recipient_id: str):
        chat = chat_manager.status(chat_owner(request))
        with sessions() as db:
            candidate = db.get(Candidate, recipient_id)
            if not candidate:
                raise HTTPException(404, 'Candidate not found.')
            visible_candidate(db, request, recipient_id)
            ids = visible_ids(db, request)
            conversation, events, runs, tracking, permission = None, [], [], None, None
            if chat['unlocked']:
                sender = chat['sender_id']
                conversation = db.get(Conversation, (sender, recipient_id))
                events = db.scalars(select(ChatEvent).where(ChatEvent.sender_id == sender,
                    ChatEvent.recipient_id == recipient_id).order_by(ChatEvent.occurred_at.desc(), ChatEvent.observed_at.desc()).limit(100)).all()
                runs = db.scalars(select(SyncRun).where(SyncRun.sender_id == sender,
                    SyncRun.recipient_id == recipient_id).order_by(SyncRun.id.desc()).limit(10)).all()
                tracking = tracking_status(db, sender, recipient_id)
                permission = db.get(ContactPermission, (sender, recipient_id))
            links = [link for link in db.scalars(select(CampaignCandidate).where(CampaignCandidate.candidate_id == recipient_id))
                     if ids is None or link.campaign_id in ids]
        # Hint only: the newest readable message is theirs and may ask to stop.
        latest = next((event for event in events if (event.verified or event.api_authenticated)
                       and event.event_type == 'Message'), None)
        stop_hint = bool(latest and latest.author_id == recipient_id and may_ask_to_stop(latest.body)
                         and not (permission and permission.status == 'opted_out'))
        return render(request, 'conversation.html', {'chat': chat, 'candidate': candidate, 'stop_hint': stop_hint,
            'conversation': conversation, 'events': events, 'runs': runs, 'tracking': tracking,
            'permission': permission, 'campaign_links': links,
            # A DM request can become a Chat conversation after acceptance.
            # Its replies may be absent from the legacy DM history endpoint.
            'default_source': 'chat' if chat_history_available() else 'dm'})

    def chat_history_available():
        if not direct_mode:
            return True
        try:
            from app.chat import load_sdk
            load_sdk(settings)
            return True
        except ChatError:
            return False

    @app.post('/inbox/{recipient_id}/sync')
    async def conversation_sync(request: Request, recipient_id: str):
        form = await checked_form(request)
        if not confirmed(request, form, 'confirm_sync', 'x_reads'):
            raise HTTPException(422, 'Confirm bounded X reads and local storage of verified private messages before syncing.')
        with sessions() as db:
            visible_candidate(db, request, recipient_id)
        try:
            from starlette.concurrency import run_in_threadpool
            await run_in_threadpool(sync_conversation, sessions, chat_manager, chat_owner(request), recipient_id,
                                    str(form.get('sender_id', '')), str(form.get('mode', '')),str(form.get('source','chat')))
        except ChatError as exc:
            raise HTTPException(409, str(exc)) from None
        except Exception:
            raise HTTPException(503, 'Sync could not finish. Inspect sync history before trying again; committed pages were kept.') from None
        return RedirectResponse(f'/inbox/{recipient_id}', status_code=303)

    @app.post('/campaigns')
    async def create_campaign(request: Request):
        form = await checked_form(request)
        values = {key: str(form.get(key, '')).strip() for key in
                  ('name', 'segment', 'source_type', 'source_value', 'goal', 'call_to_action')}
        try:
            if not 1 <= len(values['name']) <= 100 or not 1 <= len(values['segment']) <= 1500:
                raise ValueError('Campaign name must be 1–100 characters and audience 1–1500 characters.')
            values['goal'], values['call_to_action'] = check_goal(values['goal'], values['call_to_action'])
            values['source_value'] = normalize_source(values['source_type'], values['source_value'])
        except ValueError as exc:
            return render(request, 'campaign_form.html', {'values': values, 'error': str(exc)}, 422)
        with sessions.begin() as db:
            campaign = Campaign(**values, user_id=owner_id(request))
            db.add(campaign)
            db.flush()
            campaign_id = campaign.id
        return RedirectResponse(f'/campaigns/{campaign_id}', status_code=303)

    def check_goal(goal, call_to_action):
        goal = ' '.join(goal.split())
        call_to_action = ' '.join(call_to_action.split())
        if len(goal) > 500:
            raise ValueError('Keep the goal under 500 characters.')
        if call_to_action and not 10 <= len(call_to_action) <= 300:
            raise ValueError('The closing line should be 10 to 300 characters, or empty to use the default.')
        if any(ord(c) < 32 for c in goal + call_to_action):
            raise ValueError('Remove special control characters from the goal or closing line.')
        return goal, call_to_action

    @app.post('/campaigns/{campaign_id}/details')
    async def update_campaign(request: Request, campaign_id: int):
        form = await checked_form(request)
        ensure_active(campaign_id)
        try:
            goal, call_to_action = check_goal(str(form.get('goal', '')), str(form.get('call_to_action', '')))
            segment = str(form.get('segment', '')).strip()
            if not 1 <= len(segment) <= 1500:
                raise ValueError('Describe who you are looking for in 1 to 1500 characters.')
            source_type = str(form.get('source_type', '')).strip()
            source_value = str(form.get('source_value', '')).strip()
            if source_type or source_value:
                source_value = normalize_source(source_type, source_value)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        with sessions.begin() as db:
            campaign = db.get(Campaign, campaign_id)
            if not campaign:
                raise HTTPException(404, 'Campaign not found.')
            if campaign.is_controlled_test:
                raise HTTPException(409, 'Test campaigns have no search to edit.')
            campaign.goal, campaign.call_to_action, campaign.segment = goal, call_to_action, segment
            if (source_type or source_value) and (source_type, source_value) != (campaign.source_type, campaign.source_value):
                # A new search starts from the first page of results.
                campaign.source_type, campaign.source_value = source_type, source_value
                campaign.discovery_cursor, campaign.discovery_cursor_query = None, ''
        return RedirectResponse(f'/campaigns/{campaign_id}?saved=1', status_code=303)

    @app.get('/campaigns/{campaign_id}')
    def campaign_detail(request: Request, campaign_id: int):
        with sessions() as db:
            campaign = db.get(Campaign, campaign_id)
            if not campaign:
                raise HTTPException(404, 'Campaign not found.')
            links = db.scalars(select(CampaignCandidate).where(CampaignCandidate.campaign_id == campaign_id)).all()
            rows = []
            for link in links:
                rows.append({'link': link, 'candidate': link.candidate,
                    'evidence': db.scalars(select(Evidence).where(Evidence.campaign_id == campaign_id,
                        Evidence.candidate_id == link.candidate_id).order_by(Evidence.posted_at.desc())).all()})
            sort_candidates(rows)
            runs = db.scalars(select(DiscoveryRun).where(DiscoveryRun.campaign_id == campaign_id)
                             .order_by(DiscoveryRun.id.desc()).limit(10)).all()
            # Message status per person, so the list shows what to do next.
            drafts = {draft.candidate_id: draft.status for draft in db.scalars(select(Draft).where(
                Draft.campaign_id == campaign_id, Draft.status != 'superseded'))}
            sends = {}
            for attempt in db.scalars(own_attempts(select(SendAttempt).where(SendAttempt.recipient_id.in_(
                    [row['link'].candidate_id for row in rows] or [''])), visible_ids(db, request))):
                sends[attempt.recipient_id] = attempt.status
            for row in rows:
                cid = row['link'].candidate_id
                send = sends.get(cid)
                row['message'] = ('sent' if send == 'accepted' else 'check' if send in ('unknown', 'blocked')
                                  else drafts.get(cid))
        counts = {key: sum(1 for row in rows if row['link'].review_state == key)
                  for key in ('unreviewed', 'shortlisted', 'dismissed')}
        ideas = search_ideas.get((chat_owner(request), campaign_id))
        return render(request, 'campaign.html', {'campaign': campaign, 'rows': rows, 'runs': runs, 'counts': counts,
            'ideas': ideas,
            'llm_configured': settings.llm_configured, 'llm_model': settings.llm_model})

    @app.post('/campaigns/{campaign_id}/archive')
    async def archive_campaign(request: Request, campaign_id: int):
        form = await checked_form(request)
        restore = form.get('action') == 'restore'
        if campaign_id in busy_campaigns:
            raise HTTPException(409, 'An operation is running for this campaign. Archive it after the operation finishes.')
        with sessions.begin() as db:
            campaign = db.get(Campaign, campaign_id)
            if not campaign:
                raise HTTPException(404, 'Campaign not found.')
            if not restore and db.scalar(select(DiscoveryRun.id).where(DiscoveryRun.campaign_id == campaign_id,
                                                                       DiscoveryRun.status == 'running')):
                raise HTTPException(409, 'Discovery is still running for this campaign. Archive it after the run finishes.')
            campaign.archived_at = None if restore else (campaign.archived_at or utcnow())
        return RedirectResponse(f'/campaigns/{campaign_id}' if restore else '/?archived=' + str(campaign_id), status_code=303)

    @app.post('/campaigns/{campaign_id}/discover')
    async def discover(request: Request, campaign_id: int):
        form = await checked_form(request)
        ensure_active(campaign_id)
        if not confirmed(request, form, 'confirm_paid', 'x_reads'):
            raise HTTPException(422, 'Confirm API usage before starting discovery.')
        # Public profiles go to the AI provider only with the AI approval or its checkbox.
        screen = settings.llm_configured and confirmed(request, form, 'confirm_ai_screen', 'ai_share')
        # Synchronous work is delegated to a thread below; requests do not block
        # FastAPI's event loop while X responds.
        from starlette.concurrency import run_in_threadpool
        with campaign_operation(campaign_id):
            await run_in_threadpool(run_discovery, campaign_id, screen, None, x_api(request))
        return RedirectResponse(f'/campaigns/{campaign_id}', status_code=303)

    def run_discovery(campaign_id, screen=True, queries=None, x=None):
        """queries: several topic searches to run once each and merge (AI suggested, human approved).
        x: the X client of the user who clicked (hosted mode)."""
        x = x or app.state.x_client
        with sessions() as db:
            campaign = db.get(Campaign, campaign_id)
            if not campaign:
                raise HTTPException(404, 'Campaign not found.')
            if campaign.is_controlled_test:
                raise HTTPException(409, 'Controlled tests use their fixed owned recipient; discovery is not available.')
            source_type, source_value, segment = campaign.source_type, campaign.source_value, campaign.segment
            # Continue where the last topic search stopped, but only for the same query.
            cursor = (campaign.discovery_cursor if source_type == 'topic'
                      and campaign.discovery_cursor_query == source_value else None)
            known = set(db.scalars(select(CampaignCandidate.candidate_id)
                                   .where(CampaignCandidate.campaign_id == campaign_id)))
        try:
            with sessions.begin() as db:
                run = DiscoveryRun(campaign_id=campaign_id, status='running')
                db.add(run)
                db.flush()
                run_id = run.id
        except IntegrityError:
            raise HTTPException(409, 'Discovery is already running for this campaign.') from None
        try:
            per_query = []
            if queries:
                users, posts, hits, errors = [], [], {}, []
                for query in queries:
                    try:
                        found_users, found_posts = x.discover('topic', query)[:2]
                    except XApiError as exc:
                        errors.append(str(exc))
                        per_query.append(0)
                        continue
                    per_query.append(len(found_users))
                    users.extend(found_users)
                    posts.extend(found_posts)
                    for user in found_users:
                        hits[str(user.get('id'))] = hits.get(str(user.get('id')), 0) + 1
                if errors and len(errors) == len(queries):
                    raise XApiError(errors[0])
                next_token = None
            else:
                result = (x.discover(source_type, source_value, next_token=cursor) if cursor
                          else x.discover(source_type, source_value))
                users, posts = result[0], result[1]
                next_token = result[2] if len(result) > 2 else None
            with sessions.begin() as db:
                discovered = save_results(db, campaign_id, users, posts)
                if source_type == 'topic' and not queries:
                    campaign = db.get(Campaign, campaign_id)
                    campaign.discovery_cursor = next_token
                    campaign.discovery_cursor_query = source_value if next_token else ''
            # Only new people need AI; people found before keep their label.
            fresh = [item for item in discovered if item['candidate_id'] not in known]
            if screen or not settings.llm_configured:
                assessments, stats = screen_discovered(app.state.llm_client, segment, fresh)
            else:
                assessments, stats = skipped_screening(fresh)
            with sessions.begin() as db:
                apply_screening(db, campaign_id, assessments)
                run = db.get(DiscoveryRun, run_id)
                run.status = 'complete'
                run.resources_read = len(users) + len(posts)
                summary = discovery_summary(len(users), len(posts), stats)
                summary += f' {len(fresh)} new {"person" if len(fresh) == 1 else "people"}.'
                if queries:
                    repeated = sum(1 for count in hits.values() if count > 1)
                    summary += (f' Ran {len(queries)} AI suggested searches (people found per search: '
                                + ', '.join(str(n) for n in per_query) + ').')
                    if repeated:
                        summary += f' {repeated} matched more than one search, a stronger sign of fit.'
                    if errors:
                        summary += f' {len(errors)} search{"es" if len(errors) > 1 else ""} failed: {errors[0]}'
                elif source_type == 'topic':
                    summary += (' Find more will fetch the next page of results.' if next_token else
                                ' No more results for this search right now; next time starts from the top. '
                                'Try different words to reach new people.')
                run.summary = summary
        except Exception as exc:
            with sessions.begin() as db:
                run = db.get(DiscoveryRun, run_id)
                run.status = 'failed'
                run.summary = str(exc) if isinstance(exc, XApiError) else 'Discovery could not finish. Some reads may have been billed. No automatic retry was made.'

    def search_context(db, campaign_id):
        """Public examples the operator already judged: people to find more of, and to avoid."""
        def examples(state):
            items = []
            for link in db.scalars(select(CampaignCandidate).where(CampaignCandidate.campaign_id == campaign_id,
                                   CampaignCandidate.review_state == state).limit(5)):
                post = db.scalar(select(Evidence.text).where(Evidence.campaign_id == campaign_id,
                                 Evidence.candidate_id == link.candidate_id).order_by(Evidence.posted_at.desc()))
                items.append({'bio': (link.candidate.bio or '')[:300], 'recent_post': (post or '')[:300]})
            return items
        return examples('shortlisted'), examples('dismissed')

    @app.post('/campaigns/{campaign_id}/suggest-searches')
    async def suggest_searches(request: Request, campaign_id: int):
        form = await checked_form(request)
        ensure_active(campaign_id)
        if not settings.llm_configured:
            raise HTTPException(422, 'AI is not set up. Ask the app owner to set LLM_API_KEY and LLM_MODEL.')
        if not confirmed(request, form, 'confirm_ai', 'ai_share'):
            raise HTTPException(422, 'Approve sharing the campaign description and chosen profiles with the AI provider.')
        with sessions() as db:
            campaign = db.get(Campaign, campaign_id)
            if not campaign or campaign.is_controlled_test:
                raise HTTPException(404, 'Campaign not found.')
            liked, skipped = search_context(db, campaign_id)
            payload = {'audience': campaign.segment[:1500], 'goal': (campaign.goal or '')[:500],
                       'current_query': campaign.source_value if campaign.source_type == 'topic' else '',
                       'liked_examples': liked, 'skipped_examples': skipped}
        from starlette.concurrency import run_in_threadpool
        try:
            with campaign_operation(campaign_id):
                ideas = await run_in_threadpool(app.state.llm_client.suggest_queries, payload)
        except LLMError as exc:
            raise HTTPException(502, str(exc)) from None
        # Kept in memory (not the cookie, which has a 4 KB limit) for this browser session.
        search_ideas[(chat_owner(request), campaign_id)] = {'campaign': campaign_id, 'ideas': ideas,
                                                            'used_examples': len(liked) + len(skipped)}
        return RedirectResponse(f'/campaigns/{campaign_id}?ideas=1#ideas', status_code=303)

    @app.post('/campaigns/{campaign_id}/discover-many')
    async def discover_many(request: Request, campaign_id: int):
        form = await checked_form(request)
        ensure_active(campaign_id)
        if not confirmed(request, form, 'confirm_paid', 'x_reads'):
            raise HTTPException(422, 'Confirm X credit use before running the searches.')
        queries = []
        for index in range(1, MAX_SUGGESTED_QUERIES + 1):
            if form.get(f'use_{index}') == 'yes':
                try:
                    query = normalize_source('topic', str(form.get(f'query_{index}', '')))
                except ValueError as exc:
                    raise HTTPException(422, f'Search {index}: {exc}') from None
                if query not in queries:
                    queries.append(query)
        if not queries:
            raise HTTPException(422, 'Tick at least one search to run.')
        screen = settings.llm_configured and confirmed(request, form, 'confirm_ai_screen', 'ai_share')
        from starlette.concurrency import run_in_threadpool
        with campaign_operation(campaign_id):
            await run_in_threadpool(run_discovery, campaign_id, screen, queries, x_api(request))
        search_ideas.pop((chat_owner(request), campaign_id), None)
        return RedirectResponse(f'/campaigns/{campaign_id}', status_code=303)

    @app.post('/campaigns/{campaign_id}/rescreen')
    async def rescreen_campaign(request: Request, campaign_id: int):
        form = await checked_form(request)
        ensure_active(campaign_id)
        if not settings.llm_configured:
            raise HTTPException(422, 'AI is not set up. Ask the app owner to set LLM_API_KEY and LLM_MODEL.')
        if not confirmed(request, form, 'confirm_ai', 'ai_share'):
            raise HTTPException(422, 'Approve sharing public profiles with the AI provider before screening.')
        from starlette.concurrency import run_in_threadpool
        with campaign_operation(campaign_id):
            stats = await run_in_threadpool(run_rescreen, campaign_id)
        status_flag = '&screen_error=1' if stats['failed'] else ''
        return RedirectResponse(
            f"/campaigns/{campaign_id}?rescreened={stats['screened']}&total={stats['total']}{status_flag}",
            status_code=303,
        )

    def run_rescreen(campaign_id):
        with sessions() as db:
            campaign = db.get(Campaign, campaign_id)
            if not campaign:
                raise HTTPException(404, 'Campaign not found.')
            if campaign.is_controlled_test:
                raise HTTPException(409, 'Controlled tests use their fixed owned recipient; screening is not available.')
            segment = campaign.segment
            saved = load_campaign_candidates(db, campaign_id)
        assessments, stats = screen_discovered(app.state.llm_client, segment, saved)
        with sessions.begin() as db:
            # A failed call this time never erases an earlier successful AI label.
            apply_screening(db, campaign_id, assessments, keep_ids=stats.get('failed_ids', ()))
        return stats

    @app.post('/campaigns/{campaign_id}/candidates/{candidate_id}/review')
    async def review(request: Request, campaign_id: int, candidate_id: str):
        form = await checked_form(request)
        ensure_active(campaign_id)
        state = str(form.get('state', ''))
        if state not in ('shortlisted', 'dismissed', 'unreviewed'):
            raise HTTPException(422, 'Invalid review decision.')
        with sessions.begin() as db:
            candidate = db.get(CampaignCandidate, (campaign_id, candidate_id))
            if not candidate:
                raise HTTPException(404, 'Candidate not found in this campaign.')
            candidate.review_state = state
            if state != 'shortlisted':
                db.execute(update(Draft).where(Draft.campaign_id == campaign_id,
                    Draft.candidate_id == candidate_id, Draft.status == 'approved')
                    .values(status='draft', decided_at=None))
        target = safe_next(form.get('next')) if form.get('next') else f'/campaigns/{campaign_id}'
        return RedirectResponse(target, status_code=303)

    def ensure_active(campaign_id):
        """Archived campaigns are read-only: no discovery, review, drafting, generation or sending."""
        with sessions() as db:
            campaign = db.get(Campaign, campaign_id)
            if campaign and campaign.archived_at:
                raise HTTPException(409, 'This campaign is archived. Restore it before making changes; its history is kept.')

    def draft_candidate(db, campaign_id, candidate_id):
        link = db.get(CampaignCandidate, (campaign_id, candidate_id))
        if not link:
            raise HTTPException(404, 'Candidate not found in this campaign.')
        return link

    @app.get('/campaigns/{campaign_id}/candidates/{candidate_id}/draft')
    def draft_detail(request: Request, campaign_id: int, candidate_id: str):
        chat_status = chat_manager.status(chat_owner(request))
        with sessions() as db:
            link = draft_candidate(db, campaign_id, candidate_id)
            campaign = db.get(Campaign, campaign_id)
            candidate = link.candidate
            evidence = db.scalars(select(Evidence).where(Evidence.campaign_id == campaign_id,
                Evidence.candidate_id == candidate_id).order_by(Evidence.id)).all()
            history = db.scalars(select(Draft).where(Draft.campaign_id == campaign_id,
                Draft.candidate_id == candidate_id).order_by(Draft.revision.desc())).all()
            current = next((draft for draft in history if draft.status != 'superseded'), None)
            sources = json.loads(current.evidence_snapshot) if current else []
            generations = db.scalars(select(GenerationRun).where(GenerationRun.campaign_id == campaign_id,
                GenerationRun.candidate_id == candidate_id).order_by(GenerationRun.id.desc()).limit(10)).all()
            for run in generations:
                run.display_result = json.loads(run.result_snapshot) if run.result_snapshot else None
            proposal = next((run for run in generations if run.status == 'complete' and run.draft_id is None
                and run.display_result and 'base_draft_id' in run.display_result
                and run.display_result['base_draft_id'] == (current.id if current else 0)
                and run.display_result['base_draft_status'] == (current.status if current else None)), None)
            proposal_sources = ([source for source in json.loads(proposal.input_snapshot)['sources']
                if source['source_id'] == proposal.display_result['source_id']] if proposal else [])
            permission = db.get(ContactPermission, (chat_status['sender_id'], candidate_id)) if chat_status['unlocked'] else None
            tracking = tracking_status(db, chat_status['sender_id'], candidate_id) if chat_status['unlocked'] else None
            ids = visible_ids(db, request)
            attempts = db.scalars(own_attempts(select(SendAttempt).where(SendAttempt.recipient_id == candidate_id), ids)
                                 .order_by(SendAttempt.id.desc())).all()
            setups = db.scalars(select(ConversationSetup).where(ConversationSetup.recipient_id == candidate_id)
                               .order_by(ConversationSetup.id.desc())).all()
            test_attempts = db.scalars(select(ControlledTestSend).where(ControlledTestSend.recipient_id == candidate_id)
                                      .order_by(ControlledTestSend.id.desc())).all()
            permission_history = db.scalars(select(PermissionEvent).where(PermissionEvent.recipient_id == candidate_id)
                                           .order_by(PermissionEvent.id.desc()).limit(10)).all()
            if ids is not None:
                # Hosted: only this user's campaigns and the X account they connected.
                sender = chat_status['sender_id']
                setups = [row for row in setups if row.sender_id == sender]
                test_attempts = [row for row in test_attempts if row.campaign_id in ids]
                permission_history = [row for row in permission_history if row.sender_id == sender]
        return render(request, 'draft.html', {'campaign': campaign, 'candidate': candidate,
            'link': link, 'evidence': evidence, 'draft': current, 'history': history, 'sources': sources,
            'generations': generations, 'llm_configured': settings.llm_configured, 'llm_model': settings.llm_model,
            'proposal': proposal, 'proposal_sources': proposal_sources,
            'chat': chat_status, 'tracking': tracking, 'permission': permission, 'attempts': attempts, 'permission_history': permission_history,
            'conversation_setups': setups,
            'test_attempts': test_attempts,
            # A new marker for every try, so a repeat test never repeats an earlier message.
            'test_message': (f'CONTROLLED TEST #{campaign_id}.{(history[0].revision + 1) if history else 1} '
                             f'({datetime.now(timezone.utc).strftime("%d %b %H:%M")} UTC): this is a test between my own '
                             f'accounts. Please reply TEST-REPLY-{campaign_id}.'),
            'body_digest': body_digest(current.body) if current else ''})

    @app.post('/campaigns/{campaign_id}/candidates/{candidate_id}/permission')
    async def permission_action(request: Request, campaign_id: int, candidate_id: str):
        form = await checked_form(request)
        try:
            with sessions() as db:
                draft_candidate(db, campaign_id, candidate_id)
                campaign = db.get(Campaign, campaign_id)
                controlled = bool(campaign and campaign.is_controlled_test)
            from starlette.concurrency import run_in_threadpool
            await run_in_threadpool(save_permission, chat_owner(request), candidate_id,
                str(form.get('sender_id', '')), str(form.get('status', '')), str(form.get('evidence', '')), controlled)
        except (ChatError, SendBlocked) as exc:
            raise HTTPException(409, str(exc)) from None
        return RedirectResponse(f'/campaigns/{campaign_id}/candidates/{candidate_id}/draft', status_code=303)

    def save_permission(owner, candidate_id, sender_id, status, evidence, controlled=False):
        with chat_manager.lease(owner) as backend:
            if sender_id != backend.sender_id:
                raise SendBlocked('Sender changed. Reload before recording permission.')
            record_permission(sessions, backend.sender_id, candidate_id, status, evidence, controlled)

    @app.post('/campaigns/{campaign_id}/candidates/{candidate_id}/resolve-key-denial')
    async def resolve_key_denial(request: Request, campaign_id: int, candidate_id: str):
        form=await checked_form(request)
        if form.get('confirm_resolution') != f'RESOLVE NO DM {candidate_id}' or form.get('confirm_no_dm') != 'yes':
            raise HTTPException(422,'Confirm receiver inspection, bounded reads and the exact account pair.')
        try:
            from starlette.concurrency import run_in_threadpool
            with campaign_operation(campaign_id):
                await run_in_threadpool(resolve_denied_setup,sessions,settings,chat_manager,chat_owner(request),
                    campaign_id,candidate_id,str(form.get('sender_id','')),str(form.get('evidence','')))
        except (ChatError,SendBlocked,ValueError) as exc:
            raise HTTPException(409,str(exc)) from None
        return RedirectResponse(f'/campaigns/{campaign_id}/candidates/{candidate_id}/draft',status_code=303)

    @app.post('/campaigns/{campaign_id}/candidates/{candidate_id}/send')
    async def send_message(request: Request, campaign_id: int, candidate_id: str):
        form = await checked_form(request)
        ensure_active(campaign_id)
        with sessions() as db:
            campaign = db.get(Campaign, campaign_id)
            is_test = bool(campaign and campaign.is_controlled_test)
        confirmation = f'TEST TO {candidate_id}' if is_test else f'SEND TO {candidate_id}'
        # One checkbox per send: controlled tests use the ownership wording, outreach the consent wording.
        if form.get('confirm_send') != confirmation or form.get('confirm_controlled' if is_test else 'confirm_paid') != 'yes':
            raise HTTPException(422, 'Confirm the exact recipient and X API usage before sending.')
        try:
            draft_id = int(str(form.get('draft_id', '0')))
            from starlette.concurrency import run_in_threadpool
            if direct_mode:
                # The send click is the decision: record the basis automatically unless one exists.
                await run_in_threadpool(auto_basis, request, campaign_id, candidate_id, str(form.get('sender_id', '')))
            with campaign_operation(campaign_id):
                await run_in_threadpool(send_approved, sessions, settings, chat_manager, chat_owner(request),
                    campaign_id, candidate_id, draft_id, str(form.get('body_digest', '')), str(form.get('sender_id', '')),
                    form.get('allow_new') == 'yes', allow_unencrypted=form.get('allow_unencrypted') == 'yes',
                    delivery_route=str(form.get('delivery_route','chat')))
        except HTTPException:
            raise
        except (ChatError, SendBlocked) as exc:
            raise HTTPException(409, str(exc)) from None
        except ValueError:
            raise HTTPException(422, 'Invalid draft reference.') from None
        except Exception:
            raise HTTPException(503, 'Sending could not finish. Inspect send history and X before continuing; do not resend an unknown attempt.') from None
        return RedirectResponse(f'/campaigns/{campaign_id}/candidates/{candidate_id}/draft', status_code=303)

    def auto_basis(request, campaign_id, candidate_id, sender_id):
        """First introduction (or own test account) recorded at send time, with the evidence used."""
        with sessions() as db:
            permission = db.get(ContactPermission, (sender_id, candidate_id))
            if permission is not None and permission.status != 'unknown':
                return  # an existing choice stands, including blocks
            campaign = db.get(Campaign, campaign_id)
            link = db.get(CampaignCandidate, (campaign_id, candidate_id))
            if not campaign or not link:
                return
            user = getattr(request.state, 'user', None)
            who = f' by {user.username}' if user else ''
            if campaign.is_controlled_test:
                status, note = 'consented', 'Own test account: ' + (campaign.test_attestation or '')[:1400]
            else:
                status = 'first_outreach'
                note = (f'First introduction, approved at send time{who}. Campaign: {campaign.name}. '
                        f'Screening: {link.assessment}. Public evidence reviewed on the message page.')
        try:
            save_permission(chat_owner(request), candidate_id, sender_id, status, note[:1500], campaign.is_controlled_test)
        except (ChatError, SendBlocked) as exc:
            raise HTTPException(409, str(exc)) from None

    @app.post('/campaigns/{campaign_id}/candidates/{candidate_id}/generate')
    async def generate_message(request: Request, campaign_id: int, candidate_id: str):
        form = await checked_form(request)
        ensure_active(campaign_id)
        with sessions() as db:
            campaign = db.get(Campaign, campaign_id)
            if campaign and campaign.is_controlled_test:
                raise HTTPException(409, 'Use the manual controlled-test composer; no AI qualification or fabricated project evidence is needed.')
        if not confirmed(request, form, 'confirm_ai', 'ai_share'):
            raise HTTPException(422, 'Confirm AI usage before generating a draft.')
        if not settings.llm_configured:
            raise HTTPException(422, 'Configure LLM_API_KEY and LLM_MODEL locally before AI drafting.')
        try:
            previous_id = int(str(form.get('draft_id', '0')))
            from starlette.concurrency import run_in_threadpool
            with campaign_operation(campaign_id):
                await run_in_threadpool(generate_draft, sessions, app.state.llm_client,
                                       settings.llm_model, campaign_id, candidate_id, previous_id)
        except DraftConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        return RedirectResponse(f'/campaigns/{campaign_id}/candidates/{candidate_id}/draft', status_code=303)

    @app.post('/campaigns/{campaign_id}/candidates/{candidate_id}/draft')
    async def draft_action(request: Request, campaign_id: int, candidate_id: str):
        form = await checked_form(request)
        ensure_active(campaign_id)
        try:
            draft_id = int(str(form.get('draft_id', '0')))
            with sessions.begin() as db:
                db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                link = draft_candidate(db, campaign_id, candidate_id)
                if link.review_state != 'shortlisted':
                    raise HTTPException(409, 'Shortlist this candidate before drafting or reviewing a message.')
                action = str(form.get('action', ''))
                if action == 'save':
                    generation_id = int(str(form.get('generation_id', '0')))
                    if generation_id:
                        save_suggestion(db, campaign_id, candidate_id, generation_id, str(form.get('body', '')), draft_id)
                    else:
                        save_draft(db, campaign_id, candidate_id, str(form.get('body', '')), draft_id)
                elif action == 'discard_suggestion':
                    run = db.get(GenerationRun, int(str(form.get('generation_id', '0'))))
                    if (not run or run.campaign_id != campaign_id or run.candidate_id != candidate_id
                            or run.status != 'complete' or run.draft_id is not None):
                        raise DraftConflict('This suggestion is no longer available.')
                    run.status = 'discarded'
                    run.summary = 'AI suggestion discarded by the operator. Saved revisions were not changed.'
                elif action in ('approved', 'rejected'):
                    decide_draft(db, campaign_id, candidate_id, draft_id, action)
                else:
                    raise ValueError('Invalid draft action.')
        except (DraftConflict, IntegrityError):
            raise HTTPException(409, 'Draft changed or was already reviewed. Reload before continuing.') from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        return RedirectResponse(f'/campaigns/{campaign_id}/candidates/{candidate_id}/draft', status_code=303)

    return app
