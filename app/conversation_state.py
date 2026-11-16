"""Recognize an empty direct-chat scaffold without treating all metadata as empty."""

CONVERSATION_FIELDS = {'chat_conversation.fields': 'id,type,created_at,updated_at,newest_event_id'}
EVENT_FIELDS = {'max_results': 10,
                'chat_message_event.fields': 'sender_id,created_at,conversation_key_version'}
CAPABILITY_FIELDS = {'chat_conversation.fields': 'id,type', 'expansions': 'participant_ids',
                     'user.fields': 'id,receives_your_chat'}


def recipient_capability(response, sender_id, recipient_id):
    if not isinstance(response, dict) or response.get('errors'):
        return None
    data = response.get('data', {})
    expected = '-'.join(sorted((sender_id, recipient_id), key=int))
    if not isinstance(data, dict) or data.get('id') != expected or data.get('type') != 'direct':
        return None
    participants = data.get('participant_ids', [])
    if (not isinstance(participants, list) or not all(isinstance(p, str) for p in participants)
            or recipient_id not in participants or not set(participants).issubset({sender_id, recipient_id})):
        return None
    includes=response.get('includes')
    if not isinstance(includes,dict):
        return None
    users = includes.get('users', [])
    if not isinstance(users, list):
        return None
    matches = [u for u in users if isinstance(u, dict) and u.get('id') == recipient_id]
    if len(matches) != 1 or matches[0].get('receives_your_chat') not in ('encrypted', 'unencrypted', 'none'):
        return None
    return matches[0]['receives_your_chat']


def empty_history(response):
    if not isinstance(response, dict) or response.get('errors') or response.get('data') not in (None, []):
        return False
    meta = response.get('meta')
    return (isinstance(meta, dict) and meta.get('has_more') is False
            and type(meta.get('result_count')) is int and meta['result_count'] == 0
            and not meta.get('next_token') and not meta.get('conversation_key_events'))


def empty_direct_metadata(response, sender_id, recipient_id):
    if not isinstance(response, dict) or response.get('errors'):
        return False
    data = response.get('data')
    if not isinstance(data, dict) or data.get('type') != 'direct':
        return False
    expected = '-'.join(sorted((sender_id, recipient_id), key=int))
    participants = data.get('participant_ids')
    allowed = {'id', 'type', 'participant_ids', 'is_archived', 'is_muted',
               'created_at', 'updated_at', 'newest_event_id'}
    return (data.get('id') == expected and isinstance(participants, list)
            and all(isinstance(p, str) for p in participants)
            and len(participants) == len(set(participants))
            and set(participants) in ({recipient_id}, {sender_id, recipient_id})
            and not (set(data) - allowed)
            and all(not data.get(field) for field in ('created_at', 'updated_at', 'newest_event_id')))
