import tempfile
import unittest
from pathlib import Path

from send_ledger import existing, open_ledger, send_once


class SendLedgerTests(unittest.TestCase):
    def test_accepted_message_cannot_send_again(self):
        with tempfile.TemporaryDirectory() as folder:
            db = open_ledger(Path(folder) / 'sends.sqlite3')
            calls = []
            def transport(payload):
                calls.append(payload)
                return {'data': {'encoded_message_event': 'test-response'}}
            send_once(db, 'A', 'B', {'message_id': 'one'}, transport)
            with self.assertRaises(ValueError):
                send_once(db, 'A', 'B', {'message_id': 'two'}, transport)
            self.assertEqual(len(calls), 1)
            self.assertEqual(existing(db, 'A', 'B'), ('accepted', 'one'))
            db.close()

    def test_timeout_survives_restart_and_blocks_retry(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'sends.sqlite3'
            db = open_ledger(path)
            def timeout(payload):
                raise TimeoutError('Simulated response lost after request')
            with self.assertRaises(TimeoutError):
                send_once(db, 'A', 'B', {'message_id': 'one'}, timeout)
            db.close()
            db = open_ledger(path)
            self.assertEqual(existing(db, 'A', 'B'), ('unknown', 'one'))
            with self.assertRaises(ValueError):
                send_once(db, 'A', 'B', {'message_id': 'two'}, lambda _: self.fail('Must not send'))
            db.close()


if __name__ == '__main__':
    unittest.main()
