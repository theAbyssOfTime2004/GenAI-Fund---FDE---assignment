"""Dashboard summary of what needs the operator's attention, built only from local records.

Nothing here calls X or AI, and private message text is never included: replies are
reported by handle only, and only while Chat is unlocked.
"""
from sqlalchemy import select

from app.inbox import as_utc
from app.models import (Campaign, CampaignCandidate, Candidate, ChatEvent, ContactPermission, ControlledTestSend,
                        ConversationSetup, DiscoveryRun, Draft, GenerationRun, SendAttempt, SyncRun)
from app.optout import may_ask_to_stop

FAILED_RUN = ('failed', 'interrupted', 'needs_attention')


def _latest(rows, key):
    latest = {}
    for row in rows:
        current = latest.get(key(row))
        if current is None or row.id > current.id:
            latest[key(row)] = row
    return latest


def attention_items(db, sender_id=None, campaign_ids=None):
    """campaign_ids: only these campaigns (hosted mode: the user's own); None for all.

    Return {'blocked': [...], 'replies': [...], 'reply_count': int, 'next': [...]}.

    Each item is a dict with 'title', 'detail' and 'href'.
    """
    def account_rows(model):
        return db.scalars(select(model).where(model.sender_id == sender_id))

    def uncertain_rows(model):
        # Unknown outcomes are the most safety-relevant item and each record names its
        # sender, so while Chat is locked they are listed for every sender, labelled.
        query = select(model).where(model.status == 'unknown')
        return db.scalars(query.where(model.sender_id == sender_id) if sender_id else query)

    def sender_note(row):
        return '' if sender_id else f'Sender {row.sender_id}. '

    campaigns = {campaign.id: campaign for campaign in db.scalars(select(Campaign))
                 if campaign_ids is None or campaign.id in campaign_ids}
    active = {campaign_id for campaign_id, campaign in campaigns.items() if not campaign.archived_at}
    candidates = {candidate.id: candidate for candidate in db.scalars(select(Candidate))}
    drafts = {draft.id: draft for draft in db.scalars(select(Draft)) if draft.campaign_id in campaigns}

    def handle(recipient_id):
        candidate = candidates.get(recipient_id)
        return '@' + candidate.username if candidate else recipient_id

    def draft_href(campaign_id, recipient_id, anchor=''):
        return f'/campaigns/{campaign_id}/candidates/{recipient_id}/draft{anchor}'

    blocked, replies, upcoming = [], [], []

    # 1. Uncertain writes always come first, even in archived campaigns: they block retries.
    for attempt in uncertain_rows(SendAttempt):
        draft = drafts.get(attempt.draft_id)
        if campaign_ids is not None and draft is None:
            continue  # another user's campaign
        blocked.append({'title': f'Send outcome unknown for {handle(attempt.recipient_id)}',
            'detail': sender_note(attempt) + 'Check the conversation on X before doing anything else. Retrying is blocked.',
            'href': draft_href(draft.campaign_id, attempt.recipient_id, '#send') if draft else '/inbox'})
    for attempt in uncertain_rows(ControlledTestSend):
        if attempt.campaign_id not in campaigns:
            continue
        blocked.append({'title': f'Controlled test outcome unknown for {handle(attempt.recipient_id)}',
            'detail': sender_note(attempt) + 'Check the conversation on X. Retrying is blocked.',
            'href': draft_href(attempt.campaign_id, attempt.recipient_id, '#send')})
    for setup in uncertain_rows(ConversationSetup):
        blocked.append({'title': f'Conversation setup unknown for {handle(setup.recipient_id)}',
            'detail': sender_note(setup) + 'Key initialization may or may not have reached X. It is not retried automatically.',
            'href': '/inbox/' + setup.recipient_id})

    # 2. Failed background-style runs: the latest run per campaign / conversation / candidate.
    for run in _latest(db.scalars(select(DiscoveryRun)), lambda run: run.campaign_id).values():
        if run.status in FAILED_RUN and run.campaign_id in active:
            blocked.append({'title': f'Discovery {run.status} in “{campaigns[run.campaign_id].name}”',
                'detail': 'Some reads may have been billed. Retry only deliberately.',
                'href': f'/campaigns/{run.campaign_id}'})
    for run in _latest(account_rows(SyncRun), lambda run: (run.sender_id, run.recipient_id)).values():
        if run.status in FAILED_RUN:
            blocked.append({'title': f'Sync {run.status.replace("_", " ")} for {handle(run.recipient_id)}',
                'detail': 'Saved pages were kept. Open the conversation to review and sync again.',
                'href': '/inbox/' + run.recipient_id})
    for run in _latest(db.scalars(select(GenerationRun)), lambda run: (run.campaign_id, run.candidate_id)).values():
        if run.status in ('failed', 'interrupted') and run.campaign_id in active:
            blocked.append({'title': f'AI draft {run.status} for {handle(run.candidate_id)}',
                'detail': 'No draft was replaced. Generate again or write the message manually.',
                'href': draft_href(run.campaign_id, run.candidate_id)})

    # 3. Replies waiting for a human answer: the latest verified message came from the recipient
    # (or, in hosted mode, an encrypted event X says the recipient sent).
    latest_message = {}
    for event in (row for row in account_rows(ChatEvent) if (row.verified or row.api_authenticated)
                  and row.event_type in ('Message', 'Encrypted')):
        if event.occurred_at is None:
            continue
        key = (event.sender_id, event.recipient_id)
        if key not in latest_message or as_utc(event.occurred_at) > as_utc(latest_message[key].occurred_at):
            latest_message[key] = event
    opted_out = {(row.sender_id, row.recipient_id) for row in
                 (row for row in account_rows(ContactPermission) if row.status == 'opted_out')}
    for (event_sender, recipient_id), event in latest_message.items():
        if event.author_id == recipient_id and (event_sender, recipient_id) not in opted_out:
            if may_ask_to_stop(event.body):
                # The text itself is never shown here; only a hint to go and read it.
                blocked.append({'title': f'{handle(recipient_id)} may be asking you to stop',
                    'detail': 'Read their reply. If they want no more messages, click “They asked to stop”.',
                    'href': '/inbox/' + recipient_id})
                continue
            if event.event_type == 'Encrypted':
                replies.append({'title': f'{handle(recipient_id)} saw or replied to your message',
                    'detail': 'X Chat encrypted it, so open X to see whether they replied. Replies are never sent automatically.',
                    'href': '/inbox/' + recipient_id})
                continue
            replies.append({'title': f'{handle(recipient_id)} replied',
                'detail': 'Their latest message has no answer from you yet. Replies are never sent automatically.',
                'href': '/inbox/' + recipient_id})

    # 4. Next decisions in active campaigns: drafts to review and approved messages not yet sent.
    sent_outreach = {attempt.recipient_id for attempt in account_rows(SendAttempt)}
    sent_tests = {attempt.draft_id for attempt in account_rows(ControlledTestSend)}
    sent_tests |= {attempt.draft_id for attempt in account_rows(SendAttempt)}
    opted_out_recipients = {recipient for _, recipient in opted_out}
    links = {(link.campaign_id, link.candidate_id): link for link in db.scalars(select(CampaignCandidate))}
    for draft in sorted(drafts.values(), key=lambda draft: draft.id, reverse=True):
        link = links.get((draft.campaign_id, draft.candidate_id))
        if draft.campaign_id not in active or not link or link.review_state != 'shortlisted':
            continue
        campaign = campaigns[draft.campaign_id]
        who = handle(draft.candidate_id)
        if draft.status == 'draft':
            upcoming.append({'title': f'Review revision {draft.revision} for {who}',
                'detail': f'Saved in “{campaign.name}” and waiting for approval or rejection.',
                'href': draft_href(draft.campaign_id, draft.candidate_id, '#compose')})
        elif draft.status == 'approved' and sender_id:
            already_sent = (draft.id in sent_tests) if campaign.is_controlled_test else (draft.candidate_id in sent_outreach)
            if already_sent:
                continue
            if draft.candidate_id in opted_out_recipients:
                blocked.append({'title': f'Approved message for {who}, who opted out',
                    'detail': 'Sending is blocked. Archive the campaign if no further action is needed.',
                    'href': draft_href(draft.campaign_id, draft.candidate_id, '#send')})
            else:
                upcoming.append({'title': f'Approved message ready for {who}',
                    'detail': f'Version {draft.revision} in “{campaign.name}” is approved. Open it and send when ready.',
                    'href': draft_href(draft.campaign_id, draft.candidate_id, '#send')})

    return {'blocked': blocked, 'replies': replies, 'reply_count': len(replies),
            'next': upcoming}
