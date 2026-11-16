"""Draft revisions use optimistic concurrency; approvals apply to one saved body."""
import json

from sqlalchemy import select, update

from app.models import Campaign, Draft, Evidence, utcnow


class DraftConflict(ValueError):
    pass


def normalize_body(body):
    return body.replace('\r\n', '\n').replace('\r', '\n').strip()


def save_draft(db, campaign_id, candidate_id, body, previous_id, *, source_snapshot=None):
    body = normalize_body(body)
    if not 1 <= len(body) <= 2000:
        raise ValueError('Message must contain 1–2000 characters.')
    current = db.scalar(select(Draft).where(Draft.campaign_id == campaign_id,
        Draft.candidate_id == candidate_id, Draft.status != 'superseded'))
    if (current.id if current else 0) != previous_id:
        raise DraftConflict('This draft changed in another tab. Reload before editing.')
    if current and normalize_body(current.body) == body:
        return current
    evidence = db.scalars(select(Evidence).where(Evidence.campaign_id == campaign_id,
        Evidence.candidate_id == candidate_id).order_by(Evidence.id)).all()
    campaign = db.get(Campaign, campaign_id)
    if campaign and campaign.is_controlled_test:
        if campaign.test_recipient_id != candidate_id or len(campaign.test_attestation.strip()) < 10:
            raise ValueError('This account is not the recorded controlled-test recipient.')
        source_snapshot = [{'kind': 'controlled_test', 'source_id': 'test:' + candidate_id,
            'url': 'https://x.com/i/user/' + candidate_id, 'text': campaign.test_attestation,
            'posted_at': '', 'label': 'Operator ownership attestation, not project evidence'}]
    if not evidence and source_snapshot is None and current:
        previous_sources = json.loads(current.evidence_snapshot)
        if any(item.get('kind') == 'profile' for item in previous_sources):
            source_snapshot = previous_sources
    if not evidence and not source_snapshot:
        raise ValueError('Collect supporting post evidence before drafting.')
    revision = current.revision + 1 if current else 1
    if current:
        result = db.execute(update(Draft).where(Draft.id == current.id,
            Draft.status != 'superseded').values(status='superseded'))
        if result.rowcount != 1:
            raise DraftConflict('This draft changed. Reload before editing.')
    draft = Draft(campaign_id=campaign_id, candidate_id=candidate_id, revision=revision,
        body=body, status='draft', evidence_snapshot=json.dumps(source_snapshot if source_snapshot is not None else [
            {'post_id': item.post_id, 'url': item.url, 'text': item.text,
             'posted_at': item.posted_at} for item in evidence], ensure_ascii=False))
    db.add(draft)
    db.flush()
    return draft


def decide_draft(db, campaign_id, candidate_id, draft_id, decision):
    if decision not in ('approved', 'rejected'):
        raise ValueError('Invalid draft decision.')
    result = db.execute(update(Draft).where(Draft.id == draft_id,
        Draft.campaign_id == campaign_id, Draft.candidate_id == candidate_id,
        Draft.status == 'draft').values(status=decision, decided_at=utcnow()))
    if result.rowcount != 1:
        raise DraftConflict('Only the current undecided revision can be reviewed. Reload the page.')
