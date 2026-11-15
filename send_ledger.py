"""One-shot test-send ledger. Ambiguous results always block another send."""
import json
import sqlite3
import time

TEST_TEXT = 'FDE-API-TEST-03: This is the agreed API sending test. Please reply FDE-API-REPLY-03.'


def open_ledger(path):
    db = sqlite3.connect(path, timeout=10)
    db.execute('''CREATE TABLE IF NOT EXISTS test_sends (
        sender TEXT NOT NULL, recipient TEXT NOT NULL, message_id TEXT NOT NULL,
        text TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL,
        approved_at REAL NOT NULL, PRIMARY KEY (sender, recipient))''')
    db.commit()
    return db


def existing(db, sender, recipient):
    return db.execute('SELECT status, message_id FROM test_sends WHERE sender=? AND recipient=?',
                      (sender, recipient)).fetchone()


def reserve(db, sender, recipient, payload, message_text=TEST_TEXT):
    try:
        with db:
            db.execute('INSERT INTO test_sends VALUES (?,?,?,?,?,?,?)',
                       (sender, recipient, payload['message_id'], message_text,
                        json.dumps(payload), 'unknown', time.time()))
    except sqlite3.IntegrityError:
        raise ValueError('Blocked: a test send already exists for this sender and recipient.') from None


def send_once(db, sender, recipient, payload, transport):
    reserve(db, sender, recipient, payload)
    # Commit BEFORE network I/O. A crash/timeout or rejected request stays unknown;
    # no automatic retry and no way to clear it through the CLI.
    response = transport(payload)
    if response.get('errors') or not response.get('data', {}).get('encoded_message_event'):
        raise ValueError('Send result is ambiguous. Inspect X manually; do not resend.')
    with db:
        db.execute('UPDATE test_sends SET status=? WHERE sender=? AND recipient=?',
                   ('accepted', sender, recipient))
    return payload['message_id']
