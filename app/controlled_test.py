"""Owned-recipient delivery tests, separate from candidate sourcing and cold outreach."""
import json
import re

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

import send_ledger
from app.chat import ChatError, numeric_id
from app.drafting import normalize_body
from app.models import Campaign, CampaignCandidate, Candidate, ControlledTestSend, SendAttempt, SendResolution, utcnow
from app.sending import SendBlocked, body_digest, check_send, send_approved
from app.x_client import XApiError


def normalize_test_form(name, handle, attestation):
    name, handle, attestation = name.strip(), handle.strip().removeprefix('@').lower(), attestation.strip()
    if not 1 <= len(name) <= 100 or not re.fullmatch(r'[a-z0-9_]{1,15}', handle):
        raise ValueError('Enter a campaign name (1-100 characters) and one valid X handle, not a URL.')
    if not 10 <= len(attestation) <= 1500:
        raise ValueError('Describe your ownership/control of this recipient account in 10-1500 characters.')
    return name, handle, attestation


def create_controlled_campaign(sessions, x_client, name, handle, attestation, user_id=None):
    """Return (campaign_id, recipient_id, created); an owned recipient keeps a single controlled-test campaign."""
    name, handle, attestation = normalize_test_form(name, handle, attestation)
    user = x_client.lookup_test_account(handle)  # One user lookup; no post search.
    if (not isinstance(user, dict) or not numeric_id(user.get('id'))
            or not isinstance(user.get('username'), str) or user['username'].lower() != handle):
        raise ValueError('X did not resolve the exact requested handle to a user ID. No test campaign was created.')
    with sessions.begin() as db:
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        candidate = db.get(Candidate, user['id'])
        if candidate is None:
            candidate = Candidate(id=user['id'])
            db.add(candidate)
        candidate.username = user['username']
        candidate.name = user.get('name') if isinstance(user.get('name'), str) else user['username']
        candidate.bio = user.get('description') if isinstance(user.get('description'), str) else ''
        candidate.updated_at = utcnow()
        db.flush()
        # user_id: hosted mode, the app user who owns the test; local mode, None.
        owner = Campaign.user_id.is_(None) if user_id is None else Campaign.user_id == user_id
        existing = db.scalar(select(Campaign).where(Campaign.is_controlled_test.is_(True),
            Campaign.test_recipient_id == candidate.id, owner).order_by(Campaign.id))
        if existing:
            # Same account under a changed handle: reuse its campaign instead of splitting history.
            return existing.id, candidate.id, False
        campaign = Campaign(name=name, segment='Controlled delivery test between operator-owned accounts. Not a sourcing or investment assessment.',
            source_type='seeds', source_value=handle, is_controlled_test=True,
            test_recipient_id=candidate.id, test_attestation=attestation, user_id=user_id)
        db.add(campaign)
        db.flush()
        db.add(CampaignCandidate(campaign_id=campaign.id, candidate_id=candidate.id,
            assessment='Controlled test account', reason='Added directly by handle with operator ownership attestation. No AI or keyword qualification was applied.',
            review_state='shortlisted'))
        return campaign.id, candidate.id, True


def test_gate(db, sender_id, campaign_id, recipient_id, draft_id, digest, reserved_id=None):
    campaign = db.get(Campaign, campaign_id)
    if not campaign or not campaign.is_controlled_test or campaign.test_recipient_id != recipient_id:
        raise SendBlocked('A controlled test can only target its recorded owned recipient.')
    initial = db.scalar(select(SendAttempt).where(SendAttempt.sender_id == sender_id, SendAttempt.recipient_id == recipient_id))
    resolved = initial and initial.status == 'blocked' and db.scalar(select(SendResolution.id).where(SendResolution.attempt_id == initial.id))
    if initial and initial.status != 'accepted' and not resolved:
        raise SendBlocked('An earlier send is unresolved or blocked. Inspect X; controlled tests cannot bypass it.')
    if resolved and initial.draft_id == draft_id:
        raise SendBlocked('The resolved test revision is still reserved. Save and approve a distinct new test message.')
    draft, permission = check_send(db, sender_id, campaign_id, recipient_id, draft_id, digest, initial.id if initial else None)
    prior_tests = db.scalars(select(ControlledTestSend).where(ControlledTestSend.sender_id == sender_id,
        ControlledTestSend.recipient_id == recipient_id)).all()
    for prior in prior_tests:
        if prior.id == reserved_id:
            continue
        if prior.status == 'unknown':
            raise SendBlocked('An earlier controlled test has unknown outcome. Inspect X; do not retry it.')
        if prior.draft_id == draft_id or prior.body_digest == body_digest(normalize_body(draft.body)):
            raise SendBlocked('This test revision or message was already reserved. Compose and approve a different test message.')
    return draft, permission, campaign


def send_controlled_test(sessions, settings, manager, owner, campaign_id, recipient_id, draft_id, digest, expected_sender, allow_new, allow_unencrypted=False, delivery_route='chat'):
    with manager.lease(owner) as backend:
        sender = backend.sender_id
        if sender != expected_sender:
            raise SendBlocked('Sender changed. Reload the controlled-test preview.')
        with sessions() as db:
            test_gate(db, sender, campaign_id, recipient_id, draft_id, digest)
        ledger = send_ledger.open_ledger(settings.data_dir / 'sends.sqlite3')
        try:
            prior = send_ledger.existing(ledger, sender, recipient_id)
            if prior is None:
                # First-ever test uses the same globally deduplicated initial
                # send path, including optional new conversation provisioning.
                ledger.close()
                return send_approved(sessions, settings, manager, owner, campaign_id, recipient_id,
                    draft_id, digest, sender, allow_new, _controlled_initial=True, allow_unencrypted=allow_unencrypted,delivery_route=delivery_route)
            if prior[0] not in ('accepted','not_sent'):
                raise SendBlocked('Shared ledger contains an unresolved prior send. A controlled test cannot bypass it.')
            if ledger.execute('SELECT 1 FROM controlled_test_sends WHERE sender=? AND recipient=? AND status=?',
                              (sender, recipient_id, 'unknown')).fetchone():
                raise SendBlocked('An earlier controlled test is unresolved in the shared ledger.')
            with sessions() as db:
                draft, _, _ = test_gate(db, sender, campaign_id, recipient_id, draft_id, digest)
                body = draft.body
            original_text = ledger.execute('SELECT text FROM test_sends WHERE sender=? AND recipient=?', (sender, recipient_id)).fetchone()[0]
            if normalize_body(original_text) == normalize_body(body):
                raise SendBlocked('This repeats the prior accepted message. Write and approve a distinct controlled test message.')
            # Accepted prior sends require an existing verified conversation;
            # controlled follow-up tests never rotate/reinitialize its keys.
            from app.delivery import prepare_delivery, message_payload, confirmed_response
            prepared = prepare_delivery(backend, recipient_id, body, allow_unencrypted=allow_unencrypted,delivery_route=delivery_route)
            if not isinstance(prepared, dict) or 'conversation_setup' in prepared:
                raise ChatError('Expected an existing verified conversation and encrypted message, without key changes.')
            payload = message_payload(prepared, body, allow_unencrypted)
            if not manager.status(owner)['unlocked']:
                raise ChatError('Chat session expired during test preparation. No message was sent.')
            try:
                with sessions.begin() as db:
                    db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                    draft, permission, campaign = test_gate(db, sender, campaign_id, recipient_id, draft_id, digest)
                    attempt = ControlledTestSend(sender_id=sender, recipient_id=recipient_id, campaign_id=campaign_id,
                        draft_id=draft_id, body=draft.body, body_digest=body_digest(normalize_body(draft.body)),
                        payload=json.dumps(payload), message_id=payload['message_id'], status='unknown',
                        permission_snapshot=json.dumps({'status': permission.status, 'evidence': permission.evidence,
                            'ownership_attestation': campaign.test_attestation, 'approved_at': draft.decided_at.isoformat()}),
                        summary='Separately approved controlled test reserved before network send. Not a retry of earlier outreach.')
                    db.add(attempt)
                    db.flush()
                    attempt_id = attempt.id
            except IntegrityError:
                raise SendBlocked('This controlled test revision or message was already reserved.') from None
            operation = f'campaign:{campaign_id}:draft:{draft_id}'
            try:
                send_ledger.reserve_controlled(ledger, sender, recipient_id, operation, payload, normalize_body(body))
            except ValueError as exc:
                with sessions.begin() as db:
                    attempt = db.get(ControlledTestSend, attempt_id)
                    attempt.status = 'blocked'
                    attempt.summary = str(exc)
                raise SendBlocked(str(exc)) from None
            try:
                if not manager.status(owner)['unlocked']:
                    raise ChatError('Chat session expired after reservation.')
                with sessions.begin() as db:
                    db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                    test_gate(db, sender, campaign_id, recipient_id, draft_id, digest, attempt_id)
            except (ChatError, SendBlocked) as exc:
                with sessions.begin() as db:
                    attempt = db.get(ControlledTestSend, attempt_id)
                    attempt.status = 'blocked'
                    attempt.summary = 'Controlled test was reserved but no message was sent: ' + str(exc)
                return attempt_id
            try:
                response = backend.transmit(recipient_id, payload)
                if not confirmed_response(response,payload,sender,recipient_id):
                    raise ChatError('X did not confirm message acceptance.')
            except Exception as exc:
                with sessions.begin() as db:
                    detail = str(exc) if isinstance(exc, (ChatError, XApiError)) else 'Timeout, connection error or ambiguous response.'
                    db.get(ControlledTestSend, attempt_id).summary = 'Controlled test outcome unknown. Do not resend; inspect X. ' + detail
                return attempt_id
            with sessions.begin() as db:
                attempt = db.get(ControlledTestSend, attempt_id)
                attempt.status = 'accepted'
                if payload.get('transport')=='direct_message':
                    snapshot=json.loads(attempt.permission_snapshot);snapshot['remote_ack']=response['data']
                    attempt.permission_snapshot=json.dumps(snapshot)
                    attempt.message_id=response['data']['dm_event_id']
                attempt.summary = 'X accepted this separately approved controlled test. Delivery/read not confirmed; sync to check for a verified reply.'
            send_ledger.accept_controlled(ledger, sender, recipient_id, operation)
            return attempt_id
        finally:
            ledger.close()
