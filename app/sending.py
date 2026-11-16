"""Send the exact approved revision once, with durable reservation before POST."""
import hashlib
import json

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

import send_ledger
from app.chat import ChatError, numeric_id
from app.models import Campaign, CampaignCandidate, ContactPermission, ControlledTestSend, ConversationSetup, Draft, PermissionEvent, SendAttempt, utcnow
from app.x_client import XApiError
from app.delivery import prepare_delivery, message_payload, confirmed_response


class SendBlocked(ValueError):
    pass


def body_digest(body):
    return hashlib.sha256(body.encode('utf-8')).hexdigest()


PERMISSION_STATUSES = ('unknown', 'consented', 'first_outreach', 'opted_out', 'already_contacted')
# Statuses that allow one approved send. 'first_outreach' is the operator's documented
# basis for a single warm introduction to someone not yet contacted; controlled tests
# still require 'consented' (ownership of the receiver account).
SENDABLE_STATUSES = ('consented', 'first_outreach')


def check_first_outreach_history(db, sender_id, recipient_id, permission):
    opted_out = (permission is not None and permission.status == 'opted_out') or db.scalar(
        select(PermissionEvent.id).where(PermissionEvent.sender_id == sender_id,
            PermissionEvent.recipient_id == recipient_id, PermissionEvent.status == 'opted_out').limit(1))
    if opted_out:
        raise SendBlocked('This account pair has an opt-out history. First outreach is not available; '
                          'record new explicit consent with its source, date and scope before considering contact again.')


def record_permission(sessions, sender_id, recipient_id, status, evidence, controlled_test=False):
    if status not in PERMISSION_STATUSES:
        raise SendBlocked('Invalid contact permission status.')
    if controlled_test and status == 'first_outreach':
        raise SendBlocked('Controlled tests record ownership of the receiver account as consent, not first outreach.')
    evidence = evidence.strip()
    if not 10 <= len(evidence) <= 1500:
        raise SendBlocked('Describe the contact basis in 10-1500 characters: for consent its source, date and scope; for first outreach why this person and why now; or the opt-out / contact history. Account ownership is valid for your own test account.')
    with sessions.begin() as db:
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        permission = db.get(ContactPermission, (sender_id, recipient_id))
        if permission and permission.status == 'already_contacted' and status != 'already_contacted':
            raise SendBlocked('Already-contacted recipients cannot receive another first outreach in this prototype.')
        if status == 'first_outreach':
            check_first_outreach_history(db, sender_id, recipient_id, permission)
        # Preserve an older/imported opt-out even if it predates the event log.
        if permission and permission.status == 'opted_out' and not db.scalar(select(PermissionEvent.id).where(
                PermissionEvent.sender_id == sender_id, PermissionEvent.recipient_id == recipient_id,
                PermissionEvent.status == 'opted_out').limit(1)):
            db.add(PermissionEvent(sender_id=sender_id, recipient_id=recipient_id, status='opted_out',
                evidence=permission.evidence, created_at=permission.updated_at))
        if permission is None:
            permission = ContactPermission(sender_id=sender_id, recipient_id=recipient_id)
            db.add(permission)
        permission.status, permission.evidence, permission.updated_at = status, evidence, utcnow()
        db.add(PermissionEvent(sender_id=sender_id, recipient_id=recipient_id, status=status, evidence=evidence))


def check_send(db, sender_id, campaign_id, recipient_id, draft_id, expected_digest, reserved_attempt_id=None):
    if not numeric_id(sender_id) or not numeric_id(recipient_id) or sender_id == recipient_id:
        raise SendBlocked('Choose another numeric X account as recipient.')
    link = db.get(CampaignCandidate, (campaign_id, recipient_id))
    campaign = db.get(Campaign, campaign_id)
    if not campaign or campaign.archived_at:
        raise SendBlocked('Restore the campaign before sending.')
    if campaign and campaign.is_controlled_test and (
            campaign.test_recipient_id != recipient_id or len(campaign.test_attestation.strip()) < 10):
        raise SendBlocked('Controlled tests may only target the explicitly recorded owned test account.')
    if campaign and not campaign.is_controlled_test and db.scalar(select(ControlledTestSend.id).where(
            ControlledTestSend.sender_id == sender_id, ControlledTestSend.recipient_id == recipient_id).limit(1)):
        raise SendBlocked('This account pair already has controlled-test contact history. Normal first outreach is blocked.')
    draft = db.get(Draft, draft_id)
    if (not link or link.review_state != 'shortlisted' or not draft or draft.campaign_id != campaign_id
            or draft.candidate_id != recipient_id or draft.status != 'approved'
            or draft.decided_at is None or body_digest(draft.body) != expected_digest):
        raise SendBlocked('Only the exact current approved revision of a shortlisted candidate can be sent. Reload and review before sending.')
    permission = db.get(ContactPermission, (sender_id, recipient_id))
    allowed = ('consented',) if campaign.is_controlled_test else SENDABLE_STATUSES
    if permission is None or permission.status not in allowed:
        raise SendBlocked('Send blocked: record a contact basis first: explicit consent, your own test-account ownership, '
                          'or (normal campaigns only) an approved first outreach. Opt-out and already-contacted states block sending.')
    if permission.status == 'first_outreach':
        check_first_outreach_history(db, sender_id, recipient_id, permission)
    previous = db.scalar(select(SendAttempt).where(SendAttempt.sender_id == sender_id,
                                                  SendAttempt.recipient_id == recipient_id))
    if previous and previous.id != reserved_attempt_id:
        raise SendBlocked('A send attempt already exists for this account and recipient. Inspect its status and X; no retry is available.')
    return draft, permission


def validate_setup(setup, sender_id, recipient_id):
    expected = '-'.join(sorted([sender_id, recipient_id], key=int))
    if not isinstance(setup, dict) or set(setup) != {'payload', 'conversation_id'} or setup['conversation_id'] != expected:
        raise ChatError('Invalid new-conversation preparation. No keys were registered.')
    payload = setup['payload']
    if not isinstance(payload, dict) or set(payload) != {'conversation_key_version', 'conversation_participant_keys', 'action_signatures'}:
        raise ChatError('Unexpected key registration fields. Raw key storage is not permitted.')
    def strings(item, fields):
        return isinstance(item, dict) and set(item) == set(fields) and all(isinstance(item[key], str) and item[key] for key in fields)
    if not isinstance(payload['conversation_key_version'], str) or not payload['conversation_key_version']:
        raise ChatError('Invalid conversation key version.')
    keys, sigs = payload['conversation_participant_keys'], payload['action_signatures']
    if (not isinstance(keys, list) or len(keys) != 2
            or any(not strings(key, ('user_id', 'encrypted_conversation_key', 'public_key_version')) for key in keys)
            or {key['user_id'] for key in keys} != {sender_id, recipient_id}
            or not isinstance(sigs, list) or not 1 <= len(sigs) <= 4):
        raise ChatError('Key registration must wrap the conversation key for exactly these two participants.')
    for sig in sigs:
        if (not isinstance(sig, dict) or set(sig) != {'message_id', 'encoded_message_event_detail', 'message_event_signature'}
                or any(not isinstance(sig[key], str) or not sig[key] for key in ('message_id', 'encoded_message_event_detail'))
                or not strings(sig['message_event_signature'], ('signature', 'public_key_version', 'signature_version'))):
            raise ChatError('Invalid conversation key-change signature.')
    return setup


def send_approved(sessions, settings, chat_sessions, owner, campaign_id, recipient_id, draft_id, expected_digest, expected_sender_id, allow_new=False, _controlled_initial=False, allow_unencrypted=False, delivery_route='chat'):
    with sessions() as db:
        campaign = db.get(Campaign, campaign_id)
        is_test = bool(campaign and campaign.is_controlled_test)
    if is_test and not _controlled_initial:
        from app.controlled_test import send_controlled_test
        return send_controlled_test(sessions, settings, chat_sessions, owner, campaign_id, recipient_id,
                                   draft_id, expected_digest, expected_sender_id, allow_new, allow_unencrypted, delivery_route)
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
            prepared = prepare_delivery(backend, recipient_id, body, allow_new, allow_unencrypted, delivery_route)
            # prepare() performs reads and local crypto only, never API writes.
            if not chat_sessions.status(owner)['unlocked']:
                raise ChatError('Chat session expired during preparation. No message was sent.')
            payload = message_payload(prepared, body, allow_unencrypted)
            setup = prepared.get('conversation_setup')
            if setup is not None:
                if not allow_new:
                    raise ChatError('New conversation initialization was not authorized.')
                validate_setup(setup, sender_id, recipient_id)
            setup_id = None
            try:
                with sessions.begin() as db:
                    # Serialize final approval/permission check and reservation,
                    # including other app processes writing to the same SQLite DB.
                    db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                    draft, permission = check_send(db, sender_id, campaign_id, recipient_id, draft_id, expected_digest)
                    attempt = SendAttempt(sender_id=sender_id, recipient_id=recipient_id, draft_id=draft_id,
                        is_controlled_test=is_test,
                        body=draft.body, payload=json.dumps(payload), message_id=payload['message_id'], status='unknown',
                        permission_snapshot=json.dumps({'status': permission.status, 'evidence': permission.evidence,
                            'recorded_at': permission.updated_at.isoformat(), 'approved_at': draft.decided_at.isoformat()}),
                        summary='Reserved before network send. Outcome is unknown until X confirms acceptance.')
                    db.add(attempt)
                    db.flush()
                    attempt_id = attempt.id
                    if setup:
                        setup_record = ConversationSetup(sender_id=sender_id, recipient_id=recipient_id,
                            attempt_id=attempt_id, status='prepared', payload=json.dumps(setup['payload']),
                            conversation_id=setup['conversation_id'],
                            summary='Wrapped keys and the signed key change were prepared. No registration result yet.')
                        db.add(setup_record)
                        db.flush()
                        setup_id = setup_record.id
            except IntegrityError:
                raise SendBlocked('Another send attempt already reserved this account and recipient.') from None
            try:
                send_ledger.reserve(ledger, sender_id, recipient_id, payload, body)
            except ValueError:
                with sessions.begin() as db:
                    attempt = db.get(SendAttempt, attempt_id)
                    attempt.status = 'blocked'
                    attempt.summary = 'The shared CLI/web ledger was already reserved. This web attempt did not send.'
                    if setup_id:
                        db.get(ConversationSetup, setup_id).status = 'blocked'
                raise SendBlocked('Another CLI or web attempt already reserved this recipient. No message sent by this request.') from None
            if setup_id:
                with sessions.begin() as db:
                    db.get(ConversationSetup, setup_id).status = 'unknown'
                    db.get(SendAttempt, attempt_id).summary = 'Conversation key registration is in progress. No DM result yet.'
                try:
                    response = backend.register_conversation(recipient_id, setup['payload'])
                    data = response.get('data', {}) if isinstance(response, dict) else {}
                    conversation_id = data.get('conversation_id')
                    sequence_id = data.get('sequence_id')
                    if (response.get('errors') or not isinstance(conversation_id, str)
                            or conversation_id.replace(':', '-') != setup['conversation_id']
                            or not isinstance(sequence_id, str) or not sequence_id or len(sequence_id) > 100):
                        raise ChatError('X did not confirm the expected conversation and key-change event.')
                    conversation_id = conversation_id.replace(':', '-')
                except Exception as exc:
                    with sessions.begin() as db:
                        detail = str(exc) if isinstance(exc, (XApiError, ChatError)) else 'X error, timeout or ambiguous registration response.'
                        db.get(ConversationSetup, setup_id).summary = detail + ' Registration outcome needs inspection; no automatic retry.'
                        db.get(SendAttempt, attempt_id).summary = 'Conversation key registration outcome is unknown. No DM was sent by this request. Inspect X; retries are blocked. ' + detail
                    return attempt_id
                with sessions.begin() as db:
                    setup_record = db.get(ConversationSetup, setup_id)
                    setup_record.status = 'accepted'
                    setup_record.conversation_id = conversation_id
                    setup_record.sequence_id = sequence_id
                    setup_record.summary = 'X accepted the signed conversation key change. Raw conversation keys were not stored.'
                    db.get(SendAttempt, attempt_id).summary = 'Conversation keys were accepted. The approved DM has not yet been confirmed sent.'
                try:
                    if not chat_sessions.status(owner)['unlocked']:
                        raise ChatError('Chat session expired after key registration.')
                    with sessions.begin() as db:
                        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                        check_send(db, sender_id, campaign_id, recipient_id, draft_id, expected_digest, attempt_id)
                except (ChatError, SendBlocked) as exc:
                    with sessions.begin() as db:
                        attempt = db.get(SendAttempt, attempt_id)
                        attempt.status = 'blocked'
                        attempt.summary = 'Conversation keys were accepted, but no DM was sent: ' + str(exc)
                    return attempt_id
            try:
                response = (backend.transmit_new(conversation_id, payload) if setup_id else backend.transmit(recipient_id, payload))
                if not confirmed_response(response,payload,sender_id,recipient_id):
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
                if payload.get('transport')=='direct_message':
                    snapshot=json.loads(attempt.permission_snapshot);snapshot['remote_ack']=response['data']
                    attempt.permission_snapshot=json.dumps(snapshot)
                    attempt.message_id=response['data']['dm_event_id']
                mode = 'unencrypted message request' if 'content' in payload else 'encrypted message'
                attempt.summary = f'X API accepted the {mode}. Delivery and read status are not confirmed. Check the recipient account in X.'
            with ledger:
                ledger.execute('UPDATE test_sends SET status=? WHERE sender=? AND recipient=?',
                               ('accepted', sender_id, recipient_id))
            return attempt_id
        finally:
            ledger.close()
