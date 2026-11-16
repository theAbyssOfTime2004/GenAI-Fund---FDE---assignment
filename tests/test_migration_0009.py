"""Migration 0009 widens the contact-permission CHECK constraint without losing rows."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine

from app.config import ROOT


def upgrade(url, target):
    cfg = Config(str(ROOT / 'alembic.ini'))
    cfg.set_main_option('script_location', str(ROOT / 'migrations'))
    engine = create_engine(url)
    with engine.begin() as connection:
        cfg.attributes['connection'] = connection
        command.upgrade(cfg, target)
    engine.dispose()


class Migration0009Tests(unittest.TestCase):
    def test_existing_permissions_survive_and_first_outreach_becomes_valid(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'db.sqlite3'
            url = 'sqlite:///' + path.as_posix()
            upgrade(url, '0008')
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("INSERT INTO candidates (id, username, name, bio, updated_at) VALUES ('123', 'b', 'B', '', '2026-11-16')")
                db.execute("INSERT INTO contact_permissions VALUES ('999', '123', 'opted_out', 'Asked to stop.', '2026-11-16')")
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute("UPDATE contact_permissions SET status = 'first_outreach'")
            upgrade(url, '0009')
            with closing(sqlite3.connect(path)) as db, db:
                self.assertEqual(db.execute('SELECT status, evidence FROM contact_permissions').fetchall(),
                                 [('opted_out', 'Asked to stop.')])
                db.execute("UPDATE contact_permissions SET status = 'first_outreach'")
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute("UPDATE contact_permissions SET status = 'anything_else'")


if __name__ == '__main__':
    unittest.main()
