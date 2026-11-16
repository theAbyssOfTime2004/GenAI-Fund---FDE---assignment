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
    db.execute('''CREATE TABLE IF NOT EXISTS controlled_test_sends (
        sender TEXT NOT NULL, recipient TEXT NOT NULL, operation TEXT NOT NULL,
        message_id TEXT NOT NULL, payload TEXT NOT NULL, text TEXT NOT NULL,
        status TEXT NOT NULL, approved_at REAL NOT NULL,
        PRIMARY KEY (sender, recipient, operation))''')
    db.execute('''CREATE TABLE IF NOT EXISTS send_resolutions (
        sender TEXT NOT NULL, recipient TEXT NOT NULL, message_id TEXT NOT NULL,
        evidence TEXT NOT NULL, resolved_at REAL NOT NULL, PRIMARY KEY (sender,recipient))''')
    db.commit()
    return db


def existing(db, sender, recipient):
    return db.execute('SELECT status, message_id FROM test_sends WHERE sender=? AND recipient=?',
                      (sender, recipient)).fetchone()


def reserve_controlled(db, sender, recipient, operation, payload, message_text):
    """A separately approved test message, never a retry or outreach-ledger reset."""
    try:
        with db:
            db.execute('BEGIN IMMEDIATE')
            prior = existing(db, sender, recipient)
            resolved = prior and prior[0] == 'not_sent' and db.execute(
                'SELECT 1 FROM send_resolutions WHERE sender=? AND recipient=? AND message_id=?',
                (sender,recipient,prior[1])).fetchone()
            if not prior or (prior[0] != 'accepted' and not resolved):
                raise ValueError('A prior accepted send is required for a controlled follow-up test.')
            if prior[1] == payload['message_id'] or db.execute(
                    'SELECT 1 FROM controlled_test_sends WHERE sender=? AND recipient=? AND message_id=?',
                    (sender, recipient, payload['message_id'])).fetchone():
                raise ValueError('The message ID was already used. A new controlled test requires a freshly encrypted message.')
            if db.execute('SELECT 1 FROM controlled_test_sends WHERE sender=? AND recipient=? AND status=?',
                          (sender, recipient, 'unknown')).fetchone():
                raise ValueError('An unresolved controlled test already exists. Inspect X; do not retry.')
            if db.execute('SELECT 1 FROM controlled_test_sends WHERE sender=? AND recipient=? AND text=?',
                          (sender, recipient, message_text)).fetchone():
                raise ValueError('This exact test message is already recorded. Compose and approve a new test message.')
            db.execute('INSERT INTO controlled_test_sends VALUES (?,?,?,?,?,?,?,?)',
                (sender, recipient, operation, payload['message_id'], json.dumps(payload), message_text, 'unknown', time.time()))
    except sqlite3.IntegrityError:
        raise ValueError('This controlled test revision was already reserved.') from None


def accept_controlled(db, sender, recipient, operation):
    with db:
        db.execute('UPDATE controlled_test_sends SET status=? WHERE sender=? AND recipient=? AND operation=?',
                   ('accepted', sender, recipient, operation))


def resolve_no_dm(db, sender, recipient, message_id, evidence):
    with db:
        db.execute('BEGIN IMMEDIATE')
        prior=existing(db,sender,recipient)
        if not prior or prior[1] != message_id or prior[0] not in ('unknown','not_sent'):
            raise ValueError('Shared reservation changed; resolution refused.')
        db.execute('INSERT OR IGNORE INTO send_resolutions VALUES (?,?,?,?,?)',
                   (sender,recipient,message_id,evidence,time.time()))
        db.execute('UPDATE test_sends SET status=? WHERE sender=? AND recipient=?',('not_sent',sender,recipient))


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
