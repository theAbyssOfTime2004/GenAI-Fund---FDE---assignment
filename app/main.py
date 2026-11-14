from contextlib import asynccontextmanager
import json
import secrets

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.config import ROOT, load_settings
from app.database import make_engine, migrate, session_factory
from app.discovery import normalize_source, save_results
from app.drafting import DraftConflict, decide_draft, save_draft
from app.generation import generate_draft
from app.llm import LLMClient
from app.models import Campaign, CampaignCandidate, Candidate, DiscoveryRun, Draft, Evidence, GenerationRun
from app.x_client import XApiError, XClient


def create_app(settings=None, x_client=None, llm_client=None):
    settings = settings or load_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    engine = make_engine(settings)
    sessions = session_factory(engine)

    @asynccontextmanager
    async def lifespan(app):
        migrate(engine)
        with sessions.begin() as db:
            db.execute(update(GenerationRun).where(GenerationRun.status == 'running').values(
                status='interrupted', summary='App stopped during AI generation. Usage may have been billed; no automatic retry was made.'))
            db.execute(update(DiscoveryRun).where(DiscoveryRun.status == 'running').values(
                status='interrupted', summary='App stopped during discovery. Some API reads may have been billed; retry only deliberately.'))
        yield
        engine.dispose()

    app = FastAPI(title='GenAI Fund Outreach', lifespan=lifespan)
    app.state.settings = settings
    app.state.sessions = sessions
    app.state.x_client = x_client or XClient(settings)
    app.state.llm_client = llm_client or LLMClient(settings)
    app.add_middleware(SessionMiddleware, secret_key=settings.session_secret(), same_site='strict',
                       session_cookie='outreach_session')
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=['127.0.0.1', 'localhost', 'testserver'])
    app.mount('/static', StaticFiles(directory=ROOT / 'app' / 'static'), name='static')
    templates = Jinja2Templates(directory=ROOT / 'app' / 'templates')

    def render(request, template, context=None, status=200):
        if 'csrf' not in request.session:
            request.session['csrf'] = secrets.token_urlsafe(32)
        return templates.TemplateResponse(request=request, name=template, context={
            'csrf': request.session['csrf'], **(context or {})}, status_code=status)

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

    @app.get('/')
    def home(request: Request):
        with sessions() as db:
            campaigns = db.scalars(select(Campaign).order_by(Campaign.id.desc())).all()
            count = db.scalar(select(func.count()).select_from(Candidate))
        return render(request, 'home.html', {'campaigns': campaigns, 'candidate_count': count,
            'token_saved': settings.token_path.is_file()})

    @app.get('/settings')
    def connection_settings(request: Request):
        return render(request, 'settings.html', {'oauth_configured': settings.oauth_configured,
            'token_saved': settings.token_path.is_file(), 'llm_configured': settings.llm_configured,
            'llm_model': settings.llm_model})

    @app.get('/campaigns/new')
    def new_campaign(request: Request):
        return render(request, 'campaign_form.html', {'values': {}, 'error': None})

    @app.post('/campaigns')
    async def create_campaign(request: Request):
        form = await checked_form(request)
        values = {key: str(form.get(key, '')).strip() for key in ('name', 'segment', 'source_type', 'source_value')}
        try:
            if not 1 <= len(values['name']) <= 100 or not 1 <= len(values['segment']) <= 1500:
                raise ValueError('Campaign name must be 1–100 characters and audience 1–1500 characters.')
            values['source_value'] = normalize_source(values['source_type'], values['source_value'])
        except ValueError as exc:
            return render(request, 'campaign_form.html', {'values': values, 'error': str(exc)}, 422)
        with sessions.begin() as db:
            campaign = Campaign(**values)
            db.add(campaign)
            db.flush()
            campaign_id = campaign.id
        return RedirectResponse(f'/campaigns/{campaign_id}', status_code=303)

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
            runs = db.scalars(select(DiscoveryRun).where(DiscoveryRun.campaign_id == campaign_id)
                             .order_by(DiscoveryRun.id.desc()).limit(10)).all()
        return render(request, 'campaign.html', {'campaign': campaign, 'rows': rows, 'runs': runs})

    @app.post('/campaigns/{campaign_id}/discover')
    async def discover(request: Request, campaign_id: int):
        form = await checked_form(request)
        if form.get('confirm_paid') != 'yes':
            raise HTTPException(422, 'Confirm API usage before starting discovery.')
        # Synchronous work is delegated to a thread below; requests do not block
        # FastAPI's event loop while X responds.
        from starlette.concurrency import run_in_threadpool
        await run_in_threadpool(run_discovery, campaign_id)
        return RedirectResponse(f'/campaigns/{campaign_id}', status_code=303)

    def run_discovery(campaign_id):
        with sessions() as db:
            campaign = db.get(Campaign, campaign_id)
            if not campaign:
                raise HTTPException(404, 'Campaign not found.')
            source_type, source_value = campaign.source_type, campaign.source_value
        try:
            with sessions.begin() as db:
                run = DiscoveryRun(campaign_id=campaign_id, status='running')
                db.add(run)
                db.flush()
                run_id = run.id
        except IntegrityError:
            raise HTTPException(409, 'Discovery is already running for this campaign.') from None
        try:
            users, posts = app.state.x_client.discover(source_type, source_value)
            with sessions.begin() as db:
                save_results(db, campaign_id, users, posts)
                run = db.get(DiscoveryRun, run_id)
                run.status = 'complete'
                run.resources_read = len(users) + len(posts)
                run.summary = f'Received {len(users)} profiles and {len(posts)} posts. Stored evidence and merged duplicate user IDs. Preliminary keyword screening; no AI assessment yet.'
        except Exception as exc:
            with sessions.begin() as db:
                run = db.get(DiscoveryRun, run_id)
                run.status = 'failed'
                run.summary = str(exc) if isinstance(exc, XApiError) else 'Discovery could not finish. Some reads may have been billed. No automatic retry was made.'

    @app.post('/campaigns/{campaign_id}/candidates/{candidate_id}/review')
    async def review(request: Request, campaign_id: int, candidate_id: str):
        form = await checked_form(request)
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
        return RedirectResponse(f'/campaigns/{campaign_id}', status_code=303)

    def draft_candidate(db, campaign_id, candidate_id):
        link = db.get(CampaignCandidate, (campaign_id, candidate_id))
        if not link:
            raise HTTPException(404, 'Candidate not found in this campaign.')
        return link

    @app.get('/campaigns/{campaign_id}/candidates/{candidate_id}/draft')
    def draft_detail(request: Request, campaign_id: int, candidate_id: str):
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
        return render(request, 'draft.html', {'campaign': campaign, 'candidate': candidate,
            'link': link, 'evidence': evidence, 'draft': current, 'history': history, 'sources': sources,
            'generations': generations, 'llm_configured': settings.llm_configured, 'llm_model': settings.llm_model})

    @app.post('/campaigns/{campaign_id}/candidates/{candidate_id}/generate')
    async def generate_message(request: Request, campaign_id: int, candidate_id: str):
        form = await checked_form(request)
        if form.get('confirm_ai') != 'yes':
            raise HTTPException(422, 'Confirm AI usage before generating a draft.')
        if not settings.llm_configured:
            raise HTTPException(422, 'Configure LLM_API_KEY and LLM_MODEL locally before AI drafting.')
        try:
            previous_id = int(str(form.get('draft_id', '0')))
            from starlette.concurrency import run_in_threadpool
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
        try:
            draft_id = int(str(form.get('draft_id', '0')))
            with sessions.begin() as db:
                link = draft_candidate(db, campaign_id, candidate_id)
                if link.review_state != 'shortlisted':
                    raise HTTPException(409, 'Shortlist this candidate before drafting or reviewing a message.')
                action = str(form.get('action', ''))
                if action == 'save':
                    save_draft(db, campaign_id, candidate_id, str(form.get('body', '')), draft_id)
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
