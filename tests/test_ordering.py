"""Campaign candidate ordering: review state, keyword signal, newest evidence, then name."""
from types import SimpleNamespace as NS
import unittest

from app.main import sort_candidates


def row(name, state='unreviewed', signal='Needs evidence', posts=()):
    return {'link': NS(review_state=state, assessment=signal),
            'candidate': NS(name=name, username=name.lower()),
            'evidence': [NS(posted_at=posted) for posted in posts]}


def names(rows):
    return [item['candidate'].name for item in sort_candidates(rows)]


class OrderingTests(unittest.TestCase):
    def test_before_shortlisting_rows_rank_by_signal_then_newest_post_then_name(self):
        rows = [row('Cara', posts=['2026-11-15T10:00:00.000Z']),
                row('Ben', signal='Work signals', posts=['2026-11-10T10:00:00.000Z']),
                row('Ada', signal='Work signals', posts=['2026-11-14T10:00:00.000Z']),
                row('Dan'), row('Abe')]
        self.assertEqual(names(rows), ['Ada', 'Ben', 'Cara', 'Abe', 'Dan'])

    def test_review_state_comes_first_and_ties_fall_back_to_signal_recency_and_name(self):
        rows = [row('Zed', 'unreviewed', 'Work signals', ['2026-11-16T00:00:00.000Z']),
                row('Old', 'shortlisted', 'Work signals', ['2026-11-01T00:00:00.000Z']),
                row('New', 'shortlisted', 'Work signals', ['2026-11-15T00:00:00.000Z']),
                row('Weak', 'shortlisted', 'Needs evidence', ['2026-11-16T00:00:00.000Z']),
                row('Gone', 'dismissed', 'Work signals', ['2026-11-16T00:00:00.000Z']),
                row('beta', 'shortlisted'), row('Alpha', 'shortlisted')]
        self.assertEqual(names(rows), ['New', 'Old', 'Weak', 'Alpha', 'beta', 'Zed', 'Gone'])


if __name__ == '__main__':
    unittest.main()
