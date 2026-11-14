"""Evidence persistence and conservative, explicitly non-AI screening."""
import re

from sqlalchemy import select

from app.models import Candidate, CampaignCandidate, Evidence, utcnow


def normalize_source(source_type, value):
    value = value.strip()
    if source_type == 'topic':
        if not value or len(value) > 512:
            raise ValueError('Enter a search query between 1 and 512 characters.')
        return value
    if source_type != 'seeds':
        raise ValueError('Choose topic search or seed accounts.')
    handles = list(dict.fromkeys(part.lstrip('@').lower() for part in re.split(r'[\s,]+', value) if part))
    if not 1 <= len(handles) <= 3 or any(not re.fullmatch(r'[a-z0-9_]{1,15}', part) for part in handles):
        raise ValueError('Enter 1–3 valid X handles, separated by spaces or commas.')
    return ' '.join(handles)


def assess(bio, posts):
    profile_signal = re.search(r'\b(founder|co-founder|researcher|engineer|roboticist|phd|building)\b', bio, re.I)
    work_signal = re.search(r'\b(i built|we built|our robot|my research|our research|we released|i released)\b',
                            ' '.join(post['text'] for post in posts), re.I)
    publisher = re.search(r'\b(news|marketing|paid collabs|kol manager)\b', bio, re.I)
    if publisher:
        return 'Check account type', 'Bio contains publishing or promotion terms. Confirm this is a relevant individual before shortlisting.'
    if profile_signal or work_signal:
        signals = []
        if profile_signal:
            signals.append(f'bio contains “{profile_signal.group()}”')
        if work_signal:
            signals.append(f'post contains “{work_signal.group()}”')
        return 'Work signals', 'Preliminary keyword screen: ' + '; '.join(signals) + '. Role, project ownership, location and segment fit still need human review.'
    return 'Needs evidence', 'Topic match or seed input alone does not establish builder, founder or researcher status. Review the profile and posts.'


def save_results(db, campaign_id, users, posts):
    by_author = {}
    for post in posts:
        if str(post.get('id', '')).isdigit() and str(post.get('author_id', '')).isdigit():
            by_author.setdefault(str(post['author_id']), []).append(post)
    for user in users:
        user_id = str(user.get('id', ''))
        if not user_id.isdigit():
            continue
        candidate = db.get(Candidate, user_id)
        if candidate is None:
            candidate = Candidate(id=user_id)
            db.add(candidate)
        candidate.username = user.get('username', '')
        candidate.name = user.get('name', '')
        candidate.bio = user.get('description', '')
        candidate.updated_at = utcnow()
        db.flush()
        link = db.get(CampaignCandidate, (campaign_id, user_id))
        if link is None:
            link = CampaignCandidate(campaign_id=campaign_id, candidate_id=user_id,
                                     assessment='Needs evidence', reason='Awaiting evidence review.')
            db.add(link)
        for post in by_author.get(user_id, []):
            present = db.scalar(select(Evidence.id).where(Evidence.campaign_id == campaign_id,
                Evidence.candidate_id == user_id, Evidence.post_id == str(post['id'])))
            if present is None:
                db.add(Evidence(campaign_id=campaign_id, candidate_id=user_id, post_id=str(post['id']),
                    text=post.get('text', ''), posted_at=post.get('created_at', '')))
                db.flush()
        all_posts = db.scalars(select(Evidence).where(Evidence.campaign_id == campaign_id,
            Evidence.candidate_id == user_id)).all()
        link.assessment, link.reason = assess(candidate.bio, [{'text': post.text} for post in all_posts])
    db.flush()
