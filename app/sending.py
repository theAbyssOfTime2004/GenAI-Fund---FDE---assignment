"""Send the exact approved revision once, with durable reservation before POST."""
import hashlib
import json

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

import send_ledger
from app.chat import ChatError, numeric_id
from app.models import CampaignCandidate, ContactPermission, Draft, PermissionEvent, SendAttempt, utcnow
from app.x_client import XApiError


class SendBlocked(ValueError):
    pass


def body_digest(body):
    return hashlib.sha256(body.encode('utf-8')).hexdigest()


def record_permission(sessions, sender_id, recipient_id, status, evidence):
    if status not in ('unknown', 'consented', 'opted_out', 'already_contacted'):
        raise SendBlocked('Invalid contact permission status.')
    evidence = evidence.strip()
    if not 10 <= len(evidence) <= 1500:
        raise SendBlocked('Describe the consent, opt-out or contact history in 10-1500 characters. For consent, include its source, date and outreach scope; account ownership is valid for your own test account.')
    with sessions.begin() as db:
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        permission = db.get(ContactPermission, (sender_id, recipient_id))
        if permission and permission.status == 'already_contacted' and status != 'already_contacted':
            raise SendBlocked('Already-contacted recipients cannot receive another first outreach in this prototype.')
        if permission is None:
            permission = ContactPermission(sender_id=sender_id, recipient_id=recipient_id)
            db.add(permission)
        permission.status, permission.evidence, permission.updated_at = status, evidence, utcnow()
        db.add(PermissionEvent(sender_id=sender_id, recipient_id=recipient_id, status=status, evidence=evidence))


def check_send(db, sender_id, campaign_id, recipient_id, draft_id, expected_digest):
    if not numeric_id(sender_id) or not numeric_id(recipient_id) or sender_id == recipient_id:
        raise SendBlocked('Choose another numeric X account as recipient.')
    link = db.get(CampaignCandidate, (campaign_id, recipient_id))
    draft = db.get(Draft, draft_id)
    if (not link or link.review_state != 'shortlisted' or not draft or draft.campaign_id != campaign_id
            or draft.candidate_id != recipient_id or draft.status != 'approved'
            or draft.decided_at is None or body_digest(draft.body) != expected_digest):
        raise SendBlocked('Only the exact current approved revision of a shortlisted candidate can be sent. Reload and review before sending.')
    permission = db.get(ContactPermission, (sender_id, recipient_id))
    if permission is None or permission.status != 'consented':
        raise SendBlocked('Send blocked: record explicit recipient consent (or your own test-account ownership) first. Opt-out and already-contacted states block sending.')
    previous = db.scalar(select(SendAttempt).where(SendAttempt.sender_id == sender_id,
                                                  SendAttempt.recipient_id == recipient_id))
    if previous:
        raise SendBlocked('A send attempt already exists for this account and recipient. Inspect its status and X; no retry is available.')
    return draft, permission


def send_approved(sessions, settings, chat_sessions, owner, campaign_id, recipient_id, draft_id, expected_digest, expected_sender_id):
    with chat_sessions.lease(owner) as backend:
        sender_id = backend.sender_id
        if sender_id != expected_sender_id:
            raise SendBlocked('Unlocked sender changed since the preview. Reload and check the sender account before sending.')
        with sessions() as db:
            draft, _ = check_send(db, sender_id, campaign_id, recipient_id, draft_id, expected_digest)
            body = draft.body
        # This file is also reserved by the diagnostic CLI, including earlier test
        # sends. Never reset or bypass it to retry an unknown result.
        ledger = send_ledger.open_ledger(settings.data_dir / 'sends.sqlite3')
        try:
            if send_ledger.existing(ledger, sender_id, recipient_id):
                raise SendBlocked('The shared CLI/web ledger already records this recipient. Send blocked; inspect X manually.')
            payload = backend.prepare(recipient_id, body)  # Reads + crypto only, no send.
            if not chat_sessions.status(owner)['unlocked']:
                raise ChatError('Chat session expired during preparation. No message was sent.')
            required = ('message_id', 'encoded_message_create_event', 'encoded_message_event_signature', 'xdk_version')
            if not isinstance(payload, dict) or any(not isinstance(payload.get(key), str) or not payload[key] for key in required):
                raise ChatError('Encrypted payload is incomplete. No message was sent.')
            try:
                with sessions.begin() as db:
                    # Serialize final approval/permission check and reservation,
                    # including other app processes writing to the same SQLite DB.
                    db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                    draft, permission = check_send(db, sender_id, campaign_id, recipient_id, draft_id, expected_digest)
                    attempt = SendAttempt(sender_id=sender_id, recipient_id=recipient_id, draft_id=draft_id,
                        body=draft.body, payload=json.dumps(payload), message_id=payload['message_id'], status='unknown',
                        permission_snapshot=json.dumps({'status': permission.status, 'evidence': permission.evidence,
                            'recorded_at': permission.updated_at.isoformat(), 'approved_at': draft.decided_at.isoformat()}),
                        summary='Reserved before network send. Outcome is unknown until X confirms acceptance.')
                    db.add(attempt)
                    db.flush()
                    attempt_id = attempt.id
            except IntegrityError:
                raise SendBlocked('Another send attempt already reserved this account and recipient.') from None
            try:
                send_ledger.reserve(ledger, sender_id, recipient_id, payload, body)
            except ValueError:
                with sessions.begin() as db:
                    attempt = db.get(SendAttempt, attempt_id)
                    attempt.status = 'blocked'
                    attempt.summary = 'The shared CLI/web ledger was already reserved. This web attempt did not send.'
                raise SendBlocked('Another CLI or web attempt already reserved this recipient. No message sent by this request.') from None
            try:
                response = backend.transmit(recipient_id, payload)  # Exactly one POST.
                if (not isinstance(response, dict) or response.get('errors')
                        or not response.get('data', {}).get('encoded_message_event')):
                    raise ChatError('X did not confirm acceptance.')
            except Exception as exc:
                with sessions.begin() as db:
                    attempt = db.get(SendAttempt, attempt_id)
                    detail = str(exc) if isinstance(exc, (XApiError, ChatError)) else 'X error, timeout or ambiguous response.'
                    attempt.summary = 'Send outcome is unknown. ' + detail + ' Inspect X manually. Resending is blocked.'
                return attempt_id
            with sessions.begin() as db:
                attempt = db.get(SendAttempt, attempt_id)
                attempt.status = 'accepted'
                attempt.summary = 'X API accepted the encrypted message. Delivery and read status are not confirmed. Check the recipient account in X.'
            with ledger:
                ledger.execute('UPDATE test_sends SET status=? WHERE sender=? AND recipient=?',
                               ('accepted', sender_id, recipient_id))
            return attempt_id
        finally:
            ledger.close()
