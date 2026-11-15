"""Persist each paid attempt before calling AI and preserve concurrent edits."""
import json

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.drafting import DraftConflict, save_draft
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
            body = result['body']
            sources = [item for item in payload['sources'] if item['source_id'] == result['source_id']]
            draft = save_draft(db, campaign_id, candidate_id, body, previous_id,
                               source_snapshot=sources, force_revision=True)
            run.status = 'complete'
            run.draft_id = draft.id
            run.result_snapshot = json.dumps(result, ensure_ascii=False)
            run.summary = ('AI wrote a draft from selected evidence; automated review passed. Human review is still required.'
                           if result['mode'] == 'ai_written' else
                           'AI writing or review did not pass. A fixed-template draft was saved for human review.')
    except Exception as exc:
        with sessions.begin() as db:
            run = db.get(GenerationRun, run_id)
            run.status = 'conflict' if isinstance(exc, (DraftConflict, IntegrityError)) else 'failed'
            run.summary = str(exc) if isinstance(exc, (DraftConflict, LLMError)) else 'AI generation failed. Existing draft was kept. No automatic retry was made; usage may have been billed.'
