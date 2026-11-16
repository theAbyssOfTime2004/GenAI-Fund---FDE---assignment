"""Manual, owned-test-only resolution of key-denial where the code never sent a DM."""
import json
from sqlalchemy import select
import send_ledger
from app.models import Campaign, SendAttempt, ConversationSetup, SendResolution, ControlledTestSend, PermissionEvent
from app.sending import SendBlocked
from app.conversation_state import CONVERSATION_FIELDS, EVENT_FIELDS, empty_history, empty_direct_metadata

def resolve_denied_setup(sessions, settings, manager, owner, campaign_id, recipient_id, sender_id, evidence):
    if not 10 <= len(evidence.strip()) <= 1500:
        raise SendBlocked('Record how you checked the receiver and confirmed no test message arrived.')
    with manager.lease(owner) as backend:
        if backend.sender_id != sender_id:
            raise SendBlocked('Sender changed. Reload before resolving.')
        with sessions() as db:
            campaign=db.get(Campaign,campaign_id)
            attempt=db.scalar(select(SendAttempt).where(SendAttempt.sender_id==sender_id,SendAttempt.recipient_id==recipient_id))
            setup=db.scalar(select(ConversationSetup).where(ConversationSetup.attempt_id==attempt.id)) if attempt else None
            if (not campaign or not campaign.is_controlled_test or campaign.test_recipient_id!=recipient_id
                or not attempt or not attempt.is_controlled_test or not setup or setup.sequence_id
                or attempt.status not in ('unknown','blocked') or setup.status not in ('unknown','blocked')
                or 'No DM was sent by this request.' not in attempt.summary
                or 'X denied this request.' not in attempt.summary):
                raise SendBlocked('Only an owned test denied during key registration before any DM can use this resolution.')
            attempt_id,setup_id,message_id=attempt.id,setup.id,attempt.message_id
            original=attempt.summary
        mode=backend.delivery_mode(recipient_id)
        history=backend.x.get(f'chat/conversations/{recipient_id}/events',EVENT_FIELDS,{'users.read','dm.read'})
        metadata=backend.x.get(f'chat/conversations/{recipient_id}',CONVERSATION_FIELDS,{'users.read','dm.read'})
        if mode != 'unencrypted' or not empty_history(history) or not empty_direct_metadata(metadata,sender_id,recipient_id):
            raise SendBlocked('Resolution refused: recipient capability/history does not confirm the empty request state.')
        snapshot=json.dumps({'operator_evidence':evidence.strip(),'mode':mode,'empty_history':history,
                             'metadata':metadata,'message_id':message_id})
        with sessions.begin() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            attempt=db.get(SendAttempt,attempt_id);setup=db.get(ConversationSetup,setup_id)
            if attempt.status not in ('unknown','blocked') or setup.sequence_id:
                raise SendBlocked('Attempt changed during review. Resolution refused.')
            if not db.scalar(select(SendResolution.id).where(SendResolution.attempt_id==attempt_id)):
                db.add(SendResolution(attempt_id=attempt_id,evidence=snapshot,original_summary=original))
            attempt.status='blocked'
            # Preserve original denial text so an interrupted two-DB resolution is resumable.
            if 'Reviewed: no DM' not in attempt.summary:
                attempt.summary += ' Reviewed: no DM; original reservation retained. A distinct approved owned test may use the supported request route.'
            setup.status='blocked'
            setup.summary += ' Reviewed as a denied key-only attempt; keys are not retried.'
        ledger=send_ledger.open_ledger(settings.data_dir/'sends.sqlite3')
        try:
            send_ledger.resolve_no_dm(ledger,sender_id,recipient_id,message_id,snapshot)
        finally:
            ledger.close()


def review_request_denial(sessions, settings, manager, owner, campaign_id, recipient_id, sender_id, evidence):
    """Explicit HTTP-403 plaintext controlled-test review; never resolve timeouts."""
    if not 10 <= len(evidence.strip()) <= 1500:
        raise SendBlocked('Record receiver inspection evidence.')
    with manager.lease(owner) as backend:
        if backend.sender_id != sender_id:
            raise SendBlocked('Sender changed.')
        with sessions() as db:
            campaign=db.get(Campaign,campaign_id)
            attempt=db.scalar(select(ControlledTestSend).where(ControlledTestSend.sender_id==sender_id,
                ControlledTestSend.recipient_id==recipient_id).order_by(ControlledTestSend.id.desc()).limit(1))
            if (not campaign or not campaign.is_controlled_test or campaign.test_recipient_id!=recipient_id
                    or not attempt or attempt.campaign_id!=campaign_id or attempt.status not in ('unknown','blocked')
                    or 'X denied this request.' not in attempt.summary or 'content' not in json.loads(attempt.payload)):
                raise SendBlocked('Only an explicit HTTP-403 owned-test plaintext denial can be reviewed; never a timeout or ordinary outreach.')
            attempt_id,message_id,draft_id,original=attempt.id,attempt.message_id,attempt.draft_id,attempt.summary
        history=backend.x.get(f'chat/conversations/{recipient_id}/events',EVENT_FIELDS,{'users.read','dm.read'})
        if backend.delivery_mode(recipient_id)!='unencrypted' or not empty_history(history):
            raise SendBlocked('History/capability changed. Review refused.')
        snapshot=json.dumps({'controlled_attempt_id':attempt_id,'message_id':message_id,
            'original_summary':original,'operator_evidence':evidence.strip(),'empty_history':True,
            'http_status':403,'outcome':'request_refused_no_message'})
        with sessions.begin() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            attempt=db.get(ControlledTestSend,attempt_id)
            if attempt.status not in ('unknown','blocked') or attempt.message_id!=message_id:
                raise SendBlocked('Attempt changed during review.')
            if attempt.status=='unknown':
                db.add(PermissionEvent(sender_id=sender_id,recipient_id=recipient_id,
                    status='request_denial_review',evidence=snapshot))
                attempt.status='blocked'
                attempt.summary += ' Reviewed with receiver inspection and empty API history: request refused, no message observed. Original reservation retained.'
        ledger=send_ledger.open_ledger(settings.data_dir/'sends.sqlite3')
        try:
            with ledger:
                ledger.execute('BEGIN IMMEDIATE')
                row=ledger.execute('SELECT status,message_id FROM controlled_test_sends WHERE sender=? AND recipient=? AND operation=?',
                    (sender_id,recipient_id,f'campaign:{campaign_id}:draft:{draft_id}')).fetchone()
                if not row or row[1]!=message_id or row[0] not in ('unknown','blocked'):
                    raise SendBlocked('Shared test reservation changed; review is incomplete.')
                ledger.execute('UPDATE controlled_test_sends SET status=? WHERE sender=? AND recipient=? AND operation=?',
                    ('blocked',sender_id,recipient_id,f'campaign:{campaign_id}:draft:{draft_id}'))
        finally:
            ledger.close()
