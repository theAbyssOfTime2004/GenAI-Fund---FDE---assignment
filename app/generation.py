"""Persist each paid attempt before calling AI and preserve concurrent edits."""
import json

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.drafting import DraftConflict, normalize_body, save_draft
from app.ai_workflow import run_workflow
from app.llm import LLMError, build_input
from app.models import Campaign, CampaignCandidate, Draft, Evidence, GenerationRun


def current_draft(db, campaign_id, candidate_id):
    return db.scalar(select(Draft).where(Draft.campaign_id == campaign_id,
        Draft.candidate_id == candidate_id, Draft.status != 'superseded'))


def generate_draft(sessions, client, model, campaign_id, candidate_id, previous_id):
    try:
        with sessions.begin() as db:
            link = db.get(CampaignCandidate, (campaign_id, candidate_id))
            if not link or link.review_state != 'shortlisted':
                raise DraftConflict('Shortlist this candidate before AI drafting.')
            if db.get(Campaign, campaign_id).is_controlled_test:
                raise DraftConflict('Controlled delivery tests use manual messages, not AI qualification.')
            current = current_draft(db, campaign_id, candidate_id)
            if (current.id if current else 0) != previous_id:
                raise DraftConflict('Draft changed. Reload before generating.')
            previous_status = current.status if current else None
            evidence = db.scalars(select(Evidence).where(Evidence.campaign_id == campaign_id,
                Evidence.candidate_id == candidate_id).order_by(Evidence.id).limit(3)).all()
            payload = build_input(db.get(Campaign, campaign_id), link.candidate, evidence)
            username = link.candidate.username
            run = GenerationRun(campaign_id=campaign_id, candidate_id=candidate_id,
                status='running', model=model, input_snapshot=json.dumps(payload, ensure_ascii=False))
            db.add(run)
            db.flush()
            run_id = run.id
    except IntegrityError:
        raise DraftConflict('AI generation is already running for this candidate.') from None

    try:
        def record(snapshot):
            with sessions.begin() as db:
                run = db.get(GenerationRun, run_id)
                run.result_snapshot = json.dumps(snapshot, ensure_ascii=False)

        result = run_workflow(client, payload, username, record=record)
        with sessions.begin() as db:
            run = db.get(GenerationRun, run_id)
            run.result_snapshot = json.dumps(result, ensure_ascii=False)
            if result['status'] == 'needs_research':
                run.status = 'needs_research'
                run.summary = 'More research is needed before a grounded opening can be written. This is not a candidate rejection. Existing drafts and approvals were kept.'
                return
            link = db.get(CampaignCandidate, (campaign_id, candidate_id))
            current = current_draft(db, campaign_id, candidate_id)
            if (not link or link.review_state != 'shortlisted'
                    or (current.id if current else 0) != previous_id
                    or (current.status if current else None) != previous_status):
                raise DraftConflict('Candidate or draft changed while AI was running. Existing draft was kept.')
            result = {**result, 'base_draft_id': previous_id, 'base_draft_status': previous_status}
            run.status = 'complete'
            run.result_snapshot = json.dumps(result, ensure_ascii=False)
            run.summary = ('AI suggestion ready. No revision was created. Read or edit it, then Save revision before reviewing for approval.'
                           if result['mode'] == 'ai_written' else
                           'AI writing or review did not pass. A template suggestion is ready; no revision was created. Save it only if you want to use it.')
    except Exception as exc:
        with sessions.begin() as db:
            run = db.get(GenerationRun, run_id)
            run.status = 'conflict' if isinstance(exc, (DraftConflict, IntegrityError)) else 'failed'
            run.summary = str(exc) if isinstance(exc, (DraftConflict, LLMError)) else 'AI generation failed. Existing draft was kept. No automatic retry was made; usage may have been billed.'


def save_suggestion(db, campaign_id, candidate_id, generation_id, body, previous_id):
    run = db.get(GenerationRun, generation_id)
    if (not run or run.campaign_id != campaign_id or run.candidate_id != candidate_id
            or run.status != 'complete'):
        raise DraftConflict('This AI suggestion is unavailable. Reload before saving.')
    result = json.loads(run.result_snapshot)
    current = current_draft(db, campaign_id, candidate_id)
    if run.draft_id is not None:
        # A double click/replayed POST may refer to the pre-save base revision.
        # It is idempotent only while this exact saved body is still current.
        if current and current.id == run.draft_id and normalize_body(current.body) == normalize_body(body):
            return current
        raise DraftConflict('This suggestion was already saved. Reload before editing the saved revision.')
    if ('base_draft_id' not in result or result['base_draft_id'] != previous_id
            or (current.id if current else 0) != previous_id
            or (current.status if current else None) != result['base_draft_status']):
        raise DraftConflict('The saved revision or its approval changed since this suggestion. Reload before continuing.')
    payload = json.loads(run.input_snapshot)
    sources = [source for source in payload['sources'] if source['source_id'] == result['source_id']]
    if not sources:
        raise DraftConflict('The suggestion has no saved source evidence. Generate again.')
    draft = save_draft(db, campaign_id, candidate_id, body, previous_id, source_snapshot=sources)
    run.draft_id = draft.id
    run.summary = f'Suggestion saved as revision {draft.revision}. Approval applies only to the saved text, not the AI suggestion.'
    return draft
