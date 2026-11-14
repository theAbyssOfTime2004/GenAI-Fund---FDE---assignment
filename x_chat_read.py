"""Recover existing X Chat keys and decode a previously downloaded test backlog."""
import argparse
import getpass
import json
import sys
import time
import warnings

import x_probe as probe
import send_ledger


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('participant_id', help='Numeric user ID of test account B')
    parser.add_argument('--show-text', action='store_true', help='Print verified text privately in this terminal')
    parser.add_argument('--send-test', action='store_true', help='Preview and explicitly approve ONE test message')
    args = parser.parse_args()
    if not args.participant_id.isascii() or not args.participant_id.isdigit():
        raise ValueError('Participant ID must be numeric.')
    sys.path.insert(0, str(probe.ROOT / '.local' / 'sdk'))
    try:
        from chat_xdk import Chat, DecryptEventsParams, SetIdentityParams, EncryptMessageParams
    except ImportError:
        raise ValueError('Install SDK: python -m pip install --target .local/sdk chatxdk==0.7.2') from None
    probe.config()
    backlog_path = probe.TOKEN_FILE.parent / 'chat_events.json'
    if not backlog_path.exists() or not probe.TOKEN_FILE.exists():
        raise ValueError('Connect and run chat-events first.')
    backlog = json.loads(backlog_path.read_text(encoding='utf-8'))
    tokens = json.loads(probe.TOKEN_FILE.read_text(encoding='utf-8'))
    print('Reads your identity and public-key records for A and B (up to 3 paid API requests).')
    print('Then makes ONE passcode recovery attempt with the configured secure-backup service.')
    print('Sending requires a separate preview and approval.' if args.send_test else 'No messages will be sent.')
    print('No keys will be created, registered or exported.')
    if input('Type READ to continue: ').strip() != 'READ':
        return
    if tokens.get('expires_at', 0) < time.time() + 60:
        tokens = probe.exchange({'grant_type': 'refresh_token', 'refresh_token': tokens['refresh_token']})
    headers = {'Authorization': 'Bearer ' + tokens['access_token']}

    def get(path, params=None):
        return probe.request('https://api.x.com/2/' + path + '?' + probe.urlencode(params or {}), headers)

    my_id = get('users/me')['data']['id']
    if my_id == args.participant_id:
        raise ValueError('Participant must be the OTHER account.')
    expected = '-'.join(sorted([my_id, args.participant_id], key=int))
    if args.send_test:
        with send_ledger.open_ledger(probe.TOKEN_FILE.parent / 'sends.sqlite3') as db:
            previous = send_ledger.existing(db, my_id, args.participant_id)
        if previous:
            raise ValueError(f'Blocked: test send already recorded (status={previous[0]}, message_id={previous[1]}). '
                             'Check X; do not delete the ledger to retry.')
    for event in backlog.get('data', []):
        conversation = event.get('conversation_id')
        if conversation and conversation.replace(':', '-') != expected:
            raise ValueError('Saved events are from another conversation. Run chat-events for B again.')
        if event.get('sender_id') not in (None, my_id, args.participant_id):
            raise ValueError('Saved events include another participant.')
    fields = 'public_key_version,public_key,signing_public_key,identity_public_key_signature,juicebox_config'
    mine = get(f'users/{my_id}/public_keys', {'public_key.fields': fields}).get('data', [])
    theirs = get(f'users/{args.participant_id}/public_keys', {
        'public_key.fields': fields.replace(',juicebox_config', '')}).get('data', [])
    recoverable = [record for record in mine if record.get('juicebox_config')]
    if len(recoverable) != 1:
        raise ValueError('Expected exactly one recoverable own key record; stop for inspection. No PIN attempted.')
    record = recoverable[0]
    signing_keys = []
    for user_id, records in ((my_id, mine), (args.participant_id, theirs)):
        for entry in records:
            signing_keys.append({'user_id': user_id,
                'public_key_version': str(entry['public_key_version']),
                'public_key': entry['signing_public_key'],
                'identity_public_key': entry['public_key'],
                'identity_public_key_signature': entry['identity_public_key_signature']})
    config = record['juicebox_config']
    chat = Chat(config if isinstance(config, str) else json.dumps(config))
    try:
        with warnings.catch_warnings():
            # Refuse fallback to visible PIN input in unsupported terminals.
            warnings.simplefilter('error', getpass.GetPassWarning)
            pin = bytearray(getpass.getpass('Passcode of account A (hidden): ').encode())
        if not pin:
            raise ValueError('Empty passcode; no recovery attempted.')
        try:
            chat.unlock(pin)
        except Exception as exc:
            kind = getattr(exc, 'kind', type(exc).__name__)
            remaining = getattr(exc, 'guesses_remaining', None)
            raise ValueError(f'Unlock failed ({kind}); attempts remaining: {remaining}. '
                             'Stopped without retrying. Do not guess your passcode.') from None
        finally:
            pin[:] = b'\x00' * len(pin)
        if not chat.matches_registered_key(record['public_key']):
            raise ValueError('Recovered key does not match registered identity. Stopped.')
        chat.set_identity(SetIdentityParams(my_id, str(record['public_key_version'])))
        chat.set_reject_unverified(True)
        chat.set_signing_keys(signing_keys)
        chat.set_cache_keys(True)
        raw = [event['encoded_event'] for event in backlog.get('data', []) if event.get('encoded_event')]
        raw += backlog.get('meta', {}).get('conversation_key_events', [])
        result = chat.decrypt_events(DecryptEventsParams(list(dict.fromkeys(raw))))
        messages = []
        for item in result.get('events', []):
            event = item.get('event', {})
            if event.get('type') == 'Message':
                content = event.get('content', {})
                text = content.get('text', '')
                row = {'sender_id': event.get('sender_id'), 'verified': event.get('verified'),
                       'is_test_marker': 'FDE-TEST-' in text}
                if args.show_text and event.get('verified') is True:
                    row['text'] = text
                messages.append(row)
        print(json.dumps({'decoded_message_count': len(messages), 'messages': messages,
                          'failed_event_count': len(result.get('errors', {}))}, indent=2, ensure_ascii=False))
        if args.send_test:
            verified_incoming = any(row['sender_id'] == args.participant_id and row['verified'] is True
                                    and row['is_test_marker'] for row in messages)
            if not verified_incoming:
                raise ValueError('No verified incoming test marker from B; send blocked.')
            if result.get('errors'):
                raise ValueError('Backlog has decode errors; send blocked until inspected.')
            print(f'FROM account ID: {my_id}\nTO test account ID: {args.participant_id}')
            print('Exact message:\n' + send_ledger.TEST_TEXT)
            print('Approve only if B is your test account or explicitly agreed to this test.')
            approval = f'SEND TO {args.participant_id}'
            if input(f'Type {approval} to confirm consent and approve this message: ').strip() != approval:
                print('Cancelled. No message sent.')
                return
            payload = chat.encrypt_message(EncryptMessageParams(expected, send_ledger.TEST_TEXT))
            body = {'message_id': payload.message_id,
                    'encoded_message_create_event': payload.encoded_message_create_event,
                    'encoded_message_event_signature': payload.encoded_message_event_signature,
                    'xdk_version': payload.xdk_version}

            def transport(body):
                return probe.request(f'https://api.x.com/2/chat/conversations/{args.participant_id}/messages',
                                     headers, json_body=body)

            db = send_ledger.open_ledger(probe.TOKEN_FILE.parent / 'sends.sqlite3')
            try:
                message_id = send_ledger.send_once(db, my_id, args.participant_id, body, transport)
                print(f'API accepted message. message_id={message_id}. Check delivery on B in X.')
            finally:
                db.close()
        else:
            print('No message sent.')
        print('No PIN or private key saved.')
    finally:
        chat.lock()


if __name__ == '__main__':
    try:
        run()
    except KeyboardInterrupt:
        print('Cancelled.')
        raise SystemExit(1)
    except Exception as exc:
        # Third-party exception bodies may contain private payloads; print only
        # explicitly constructed validation errors, never arbitrary SDK diagnostics.
        print(str(exc) if type(exc) is ValueError else f'Operation failed ({type(exc).__name__}). No automatic retry.')
        raise SystemExit(1)
