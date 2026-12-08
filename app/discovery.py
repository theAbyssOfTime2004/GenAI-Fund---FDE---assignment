"""Evidence persistence and bounded AI discovery screening (no regex fallback)."""
import re

from sqlalchemy import select

from app.llm import LLMConnectionError, LLMError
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


def save_results(db, campaign_id, users, posts):
    """Persist discovered profiles and posts; return candidate inputs for screening."""
    by_author = {}
    for post in posts:
        if str(post.get('id', '')).isdigit() and str(post.get('author_id', '')).isdigit():
            by_author.setdefault(str(post['author_id']), []).append(post)
    seen_ids = []
    seen = set()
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
        candidate.location = str(user.get('location') or '').strip()[:200]
        candidate.updated_at = utcnow()
        db.flush()
        link = db.get(CampaignCandidate, (campaign_id, user_id))
        if link is None:
            link = CampaignCandidate(campaign_id=campaign_id, candidate_id=user_id,
                                     assessment='Needs evidence',
                                     reason='Awaiting AI screening.')
            db.add(link)
        for post in by_author.get(user_id, []):
            present = db.scalar(select(Evidence.id).where(Evidence.campaign_id == campaign_id,
                Evidence.candidate_id == user_id, Evidence.post_id == str(post['id'])))
            if present is None:
                db.add(Evidence(campaign_id=campaign_id, candidate_id=user_id, post_id=str(post['id']),
                    text=post.get('text', ''), posted_at=post.get('created_at', '')))
                db.flush()
        if user_id not in seen:
            seen.add(user_id)
            seen_ids.append(user_id)
    db.flush()
    discovered = []
    for user_id in seen_ids:
        candidate = db.get(Candidate, user_id)
        all_posts = db.scalars(select(Evidence).where(Evidence.campaign_id == campaign_id,
            Evidence.candidate_id == user_id).order_by(Evidence.posted_at.desc())).all()
        discovered.append({
            'candidate_id': user_id,
            'bio': candidate.bio,
            'location': candidate.location or '',
            'posts': [{'text': post.text} for post in all_posts],
        })
    return discovered


def screen_discovered(llm_client, campaign_audience, discovered):
    """Screen discovered candidates with the configured LLM; no regex fallback."""
    total = len(discovered)
    if total == 0:
        return {}, {'mode': 'empty', 'screened': 0, 'failed': 0, 'total': 0}
    if llm_client is None or not getattr(llm_client, 'configured', False) or not hasattr(llm_client, 'screen'):
        assessments = {
            item['candidate_id']: (
                'Needs evidence',
                'AI screening is not configured. Configure LLM_API_KEY and LLM_MODEL to screen '
                'discovered accounts, or review the profile and posts manually.',
            )
            for item in discovered
        }
        return assessments, {'mode': 'unconfigured', 'screened': 0, 'failed': 0, 'total': total}

    assessments = {}
    screened = 0
    failed = 0
    failed_ids = set()
    first_error = ''
    connection_broken = False
    for item in discovered:
        candidate_id = item['candidate_id']
        if connection_broken:
            assessments[candidate_id] = (
                'Needs evidence',
                'AI provider was unreachable during discovery screening. '
                'Review the profile and posts manually.',
            )
            failed += 1
            failed_ids.add(candidate_id)
            continue
        try:
            if hasattr(llm_client, 'screen_profile'):
                # (assessment, reason, location_fit)
                assessments[candidate_id] = llm_client.screen_profile(
                    item['bio'], item['posts'], campaign_audience=campaign_audience,
                    location=item.get('location', ''))
            else:
                assessments[candidate_id] = llm_client.screen(
                    item['bio'], item['posts'], campaign_audience=campaign_audience
                )
            screened += 1
        except LLMConnectionError:
            connection_broken = True
            assessments[candidate_id] = (
                'Needs evidence',
                'AI provider was unreachable during discovery screening. '
                'Review the profile and posts manually.',
            )
            failed += 1
            failed_ids.add(candidate_id)
        except LLMError as exc:
            first_error = first_error or str(exc)
            assessments[candidate_id] = (
                'Needs evidence',
                'AI screening could not evaluate this account. '
                'Review the profile and posts manually.',
            )
            failed += 1
            failed_ids.add(candidate_id)

    mode = 'unavailable' if screened == 0 and failed > 0 else 'ai'
    return assessments, {'mode': mode, 'screened': screened, 'failed': failed, 'total': total,
                         'failed_ids': failed_ids, 'first_error': first_error}


def skipped_screening(discovered):
    """The operator did not approve sharing public profiles with the AI provider."""
    assessments = {item['candidate_id']: ('Needs evidence', 'AI screening was not approved for this run. '
                   'Review the profile and posts yourself, or use Re-check these people with AI later (no X cost).')
                   for item in discovered}
    return assessments, {'mode': 'skipped', 'screened': 0, 'failed': 0, 'total': len(discovered)}


def load_campaign_candidates(db, campaign_id):
    """Load already-persisted candidates and evidence for re-screening without X API calls."""
    links = db.scalars(select(CampaignCandidate).where(CampaignCandidate.campaign_id == campaign_id)).all()
    items = []
    for link in links:
        candidate = link.candidate
        all_posts = db.scalars(select(Evidence).where(Evidence.campaign_id == campaign_id,
            Evidence.candidate_id == link.candidate_id).order_by(Evidence.posted_at.desc())).all()
        items.append({
            'candidate_id': link.candidate_id,
            'bio': candidate.bio,
            'location': candidate.location or '',
            'posts': [{'text': post.text} for post in all_posts],
        })
    return items


def apply_screening(db, campaign_id, assessments, keep_ids=()):
    """Store labels. keep_ids failed this time: an earlier AI result for them is kept."""
    for candidate_id, result in assessments.items():
        assessment, reason = result[0], result[1]
        link = db.get(CampaignCandidate, (campaign_id, candidate_id))
        if link is not None and candidate_id in keep_ids and link.reason.startswith('AI screen:'):
            continue
        if link is not None:
            link.assessment = assessment
            link.reason = reason
            # Only an AI answer changes the location judgment; a failed screen keeps none.
            link.location_fit = result[2] if len(result) > 2 else None
    db.flush()


def discovery_summary(user_count, post_count, stats):
    base = f'Received {user_count} profiles and {post_count} posts. Stored evidence and merged duplicate user IDs.'
    if stats['total'] == 0:
        return base
    if stats['mode'] == 'skipped':
        return base + ' AI screening was not approved for this run; accounts were saved as Needs evidence.'
    if stats['mode'] == 'unconfigured':
        return base + ' AI screening is not configured; accounts were saved as Needs evidence for manual review.'
    if stats['mode'] == 'unavailable':
        reason = f" Reason: {stats['first_error']}" if stats.get('first_error') else ''
        return base + ' AI screening was unavailable; accounts were saved as Needs evidence for manual review.' + reason
    if stats['failed']:
        return (base + f" Screened {stats['screened']}/{stats['total']} accounts with AI; "
                f"{stats['failed']} left as Needs evidence (AI unavailable). Human review required.")
    return base + f" Screened {stats['screened']}/{stats['total']} accounts with AI; human review required."
