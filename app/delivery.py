"""Explicit delivery selection; never downgrade after a failed encrypted write."""
import uuid

from app.chat import ChatError


def prepare_delivery(backend, recipient_id, body, allow_new=False, allow_unencrypted=False, delivery_route='chat'):
    if delivery_route not in ('chat','dm'):
        raise ChatError('Unknown delivery route.')
    # Injected test/legacy adapters expose only their encrypted prepare contract.
    capability = getattr(backend, 'delivery_mode', None)
    mode = capability(recipient_id) if capability else 'encrypted'
    if mode == 'none':
        raise ChatError('X reports that this recipient cannot receive messages from this sender.')
    if getattr(backend, 'dm_only', False):
        # Hosted mode: always a plain Direct Message (message request), never encrypted Chat.
        if mode not in ('encrypted', 'unencrypted'):
            raise ChatError('Recipient message capability could not be verified. No message was prepared.')
        if not allow_unencrypted:
            raise ChatError('Confirm that this is a normal X Direct Message (not end to end encrypted) before sending.')
        return {'message_id': str(uuid.uuid4()), 'content': {'message': {'text': body}}, 'transport': 'direct_message'}
    if mode == 'unencrypted':
        if not allow_unencrypted:
            raise ChatError('X permits only an unencrypted message request to this recipient. '
                            'Read and explicitly approve the unencrypted request option before sending.')
        payload={'message_id': str(uuid.uuid4()), 'content': {'message': {'text': body}}}
        if delivery_route=='dm':payload['transport']='direct_message'
        return payload
    if mode != 'encrypted':
        raise ChatError('Recipient message capability could not be verified. No message was prepared.')
    return backend.prepare(recipient_id, body, allow_new=True) if allow_new else backend.prepare(recipient_id, body)


def message_payload(prepared, body, allow_unencrypted):
    if not isinstance(prepared, dict):
        raise ChatError('Message payload is incomplete. No message was sent.')
    if 'content' in prepared:
        if (not allow_unencrypted or set(prepared) not in ({'message_id', 'content'},{'message_id','content','transport'})
                or ('transport' in prepared and prepared['transport']!='direct_message')
                or not isinstance(prepared.get('message_id'), str) or not prepared['message_id']
                or prepared['content'] != {'message': {'text': body}}):
            raise ChatError('Unencrypted message must match the exact approved text and explicit permission.')
        return dict(prepared)
    required = ('message_id', 'encoded_message_create_event', 'encoded_message_event_signature', 'xdk_version')
    if any(not isinstance(prepared.get(key), str) or not prepared[key] for key in required):
        raise ChatError('Encrypted payload is incomplete. No message was sent.')
    return {key: prepared[key] for key in required}


def confirmed_response(response,payload,sender_id,recipient_id):
    if not isinstance(response,dict) or response.get('errors') or not isinstance(response.get('data'),dict):
        return False
    data=response['data']
    if payload.get('transport')=='direct_message':
        expected='-'.join(sorted((sender_id,recipient_id),key=int))
        return (data.get('dm_conversation_id')==expected and isinstance(data.get('dm_event_id'),str)
                and data['dm_event_id'].isascii() and data['dm_event_id'].isdigit())
    return bool(data.get('encoded_message_event'))
