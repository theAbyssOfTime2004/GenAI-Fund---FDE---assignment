"""Bounded, manual conversation sync. Private messages never enter AI inputs."""
from datetime import datetime, timedelta, timezone
import json

from sqlalchemy import select, or_
from sqlalchemy.exc import IntegrityError

from app.chat import ChatError
from app.models import Candidate, ChatEvent, ControlledTestSend, Conversation, SendAttempt, SyncRun, utcnow
from app.x_client import XApiError


def sync_conversation(sessions, manager, owner, recipient_id, expected_sender, mode, source='chat'):
    if mode not in ('latest', 'continue'):
        raise ChatError('Choose refresh latest or continue history.')
    if source not in ('chat','dm'):
        raise ChatError('Choose Chat or Direct Messages history.')
    with manager.lease(owner) as backend:
        sender_id = backend.sender_id
        if sender_id != expected_sender:
            raise ChatError('Sender account changed. Reload before syncing this conversation.')
        try:
            with sessions.begin() as db:
                db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                if not db.get(Candidate, recipient_id) or recipient_id == sender_id:
                    raise ChatError('Choose another stored candidate for conversation sync.')
                conversation = db.get(Conversation, (sender_id, recipient_id))
                if conversation is None:
                    conversation = Conversation(sender_id=sender_id, recipient_id=recipient_id)
                    db.add(conversation)
                    db.flush()
                if mode == 'continue' and not conversation.next_token:
                    raise ChatError('No pending history cursor. Refresh latest first.')
                token = conversation.next_token if mode == 'continue' else None
                stored_seen=json.loads(conversation.seen_tokens)
                stored_source='dm' if stored_seen and stored_seen[0]=='@source:dm' else 'chat'
                if mode=='continue' and source!=stored_source:
                    raise ChatError('History source changed. Use Refresh latest instead of continuing another source cursor.')
                seen = [v for v in stored_seen if v!='@source:dm'] if mode == 'continue' else []
                run = SyncRun(sender_id=sender_id, recipient_id=recipient_id, mode=mode, status='running')
                db.add(run)
                db.flush()
                run_id = run.id
                conversation.sync_status = 'running'
        except IntegrityError:
            raise ChatError('A sync is already running for this account and conversation.') from None
        try:
            if source=='dm':backend.begin_dm_sync(recipient_id)
            else:backend.begin_sync(recipient_id)  # Identity + signing keys, no writes to X.
            for _ in range(3):
                if not manager.status(owner)['unlocked']:
                    raise ChatError('Chat session expired during sync. Saved pages were kept.')
                key = token or ''
                if key in seen:
                    raise ChatError('A repeated cursor was detected. Refresh latest to start a new scan; stored events were kept.')
                page = backend.read_dm_page(recipient_id, token) if source=='dm' else backend.read_page(recipient_id, token)
                events, next_token, failures = page['events'], page['next_token'], page['failures']
                if not isinstance(events, list) or len(events) > 10:
                    raise ChatError('Conversation page exceeded the approved event budget.')
                loop = next_token is not None and next_token in seen + [key]
                with sessions.begin() as db:
                    db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                    conversation = db.get(Conversation, (sender_id, recipient_id))
                    run = db.get(SyncRun, run_id)
                    for event in events:
                        event_id = event['id']
                        existing = db.get(ChatEvent, (sender_id, recipient_id, event_id))
                        verified = event.get('verified') is True and event.get('author_id') in (sender_id, recipient_id)
                        api_authenticated = event.get('api_authenticated') is True and event.get('author_id') in (sender_id,recipient_id)
                        trusted=verified or api_authenticated
                        if existing is None:
                            existing = ChatEvent(sender_id=sender_id, recipient_id=recipient_id, event_id=event_id)
                            db.add(existing)
                            run.events_added += 1
                        # A later successful key recovery can fill an unresolved
                        # event. A later failed read must not erase verified text.
                        if verified or (api_authenticated and not existing.verified) or not (existing.verified or existing.api_authenticated):
                            existing.event_type = event['event_type']
                            existing.verified = verified
                            existing.api_authenticated = api_authenticated and not verified
                            existing.author_id = event.get('author_id', '') if trusted else ''
                            existing.message_id = event.get('message_id', '') if trusted else ''
                            existing.body = event.get('body', '') if trusted and event['event_type'] == 'Message' else ''
                            existing.occurred_at = event.get('occurred_at') if trusted else None
                    run.pages_read += 1
                    conversation.last_synced_at = utcnow()
                    if failures or loop:
                        # Keep the cursor at the unresolved page, including on
                        # the first page of a deliberately restarted latest scan.
                        conversation.next_token = token
                        conversation.seen_tokens = json.dumps((['@source:dm'] if source=='dm' else [])+seen)
                        conversation.sync_status = run.status = 'needs_attention'
                        run.summary = ('Repeated pagination cursor. Valid events were kept; the scan did not advance.' if loop else
                            'Some events or signatures could not be verified. Only verified text was saved; cursor did not advance past this page.')
                        return
                    seen.append(key)
                    conversation.next_token = next_token
                    conversation.seen_tokens = json.dumps((['@source:dm'] if source=='dm' else [])+seen)
                    conversation.sync_status = run.status = 'complete' if next_token is None else 'partial'
                    run.summary = ('Reached the end of this API history scan. Refresh latest later for new messages.' if next_token is None else
                                   'Page budget reached or more history remains. Continue history to read the next bounded batch.')
                    if next_token is not None:
                        run.status = 'running'
                        conversation.sync_status = 'running'
                token = next_token
                if token is None:
                    return
            with sessions.begin() as db:
                db.get(SyncRun, run_id).status = 'partial'
                db.get(Conversation, (sender_id, recipient_id)).sync_status = 'partial'
        except Exception as exc:
            with sessions.begin() as db:
                run = db.get(SyncRun, run_id)
                run.status = 'failed'
                run.summary = (str(exc) if isinstance(exc, (ChatError, XApiError)) else
                    'Conversation sync failed. Committed pages and their cursor were kept. No automatic retry was made.')
                db.get(Conversation, (sender_id, recipient_id)).sync_status = 'failed'


def as_utc(value):
    return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value


def tracking_status(db, sender_id, recipient_id):
    attempt = db.scalar(select(SendAttempt).where(SendAttempt.sender_id == sender_id,
                                                 SendAttempt.recipient_id == recipient_id))
    test_attempt = db.scalar(select(ControlledTestSend).where(ControlledTestSend.sender_id == sender_id,
        ControlledTestSend.recipient_id == recipient_id).order_by(ControlledTestSend.id.desc()).limit(1))
    if test_attempt and (not attempt or as_utc(test_attempt.created_at) > as_utc(attempt.created_at)):
        attempt = test_attempt
    messages = db.scalars(select(ChatEvent).where(ChatEvent.sender_id == sender_id,
        ChatEvent.recipient_id == recipient_id, or_(ChatEvent.verified.is_(True),ChatEvent.api_authenticated.is_(True)), ChatEvent.event_type == 'Message')).all()
    incoming = [event for event in messages if event.author_id == recipient_id]
    outbound = next((event for event in messages if attempt and event.author_id == sender_id
                     and event.message_id == attempt.message_id), None)
    baseline = as_utc(outbound.occurred_at) if outbound and outbound.occurred_at else (
        as_utc(attempt.created_at) if attempt and attempt.status == 'accepted' else None)
    def after_send(events):
        return baseline is not None and any(event.occurred_at and baseline < as_utc(event.occurred_at)
            <= utcnow() + timedelta(minutes=5) for event in events)
    # Hosted mode cannot read encrypted X Chat events, only who sent one and when.
    # One from the recipient after our message means they saw it (read receipt,
    # reaction or reply); which one is unknown.
    encrypted = db.scalars(select(ChatEvent).where(ChatEvent.sender_id == sender_id,
        ChatEvent.recipient_id == recipient_id, ChatEvent.api_authenticated.is_(True),
        ChatEvent.event_type == 'Encrypted', ChatEvent.author_id == recipient_id)).all()
    replied = after_send(incoming)
    if replied:
        status = 'replied'
    elif after_send(encrypted):
        status = 'seen_or_replied'
    elif incoming and not attempt:
        status = 'incoming_verified'
    elif attempt:
        status = attempt.status
    else:
        status = 'not_sent'
    return {'status': status, 'outbound_observed': outbound is not None,
            'incoming_count': len(incoming), 'encrypted_count': len(encrypted), 'attempt': attempt}
