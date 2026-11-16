"""Session approvals replace repeated per-action ticks for X reads and AI sharing, never for sending."""
import unittest

from fastapi.testclient import TestClient

from app.main import create_app
from tests import test_web


class ApprovalTests(unittest.TestCase):
    setUp = test_web.WebTests.setUp
    tearDown = test_web.WebTests.tearDown
    token = test_web.WebTests.token
    campaign = test_web.WebTests.campaign
    discover = test_web.WebTests.discover

    def approve(self, scope, path='/settings', action='/approvals', next_path='/settings'):
        return self.client.post(action, data={'csrf': self.token(path), 'scope': scope, 'next': next_path},
                                follow_redirects=False)

    def bare_discover(self, path, client=None):
        client = client or self.client
        return client.post(path + '/discover', data={'csrf': self.token(path)})

    def test_x_reads_approval_replaces_discovery_tick_until_revoked(self):
        path = self.campaign()
        self.assertEqual(self.bare_discover(path).status_code, 422)
        self.assertEqual(self.approve('x_reads', next_path=path).headers['location'], path)
        page = self.client.get(path)
        self.assertIn('Covered by your session approval for X API reads', page.text)
        self.assertNotIn('name="confirm_paid"', page.text)
        self.assertEqual(self.bare_discover(path).status_code, 200)
        self.assertEqual(self.fake.calls, 1)
        self.approve('x_reads', action='/approvals/revoke')
        self.assertIn('name="confirm_paid"', self.client.get(path).text)
        self.assertEqual(self.bare_discover(path).status_code, 422)
        self.assertEqual(self.fake.calls, 1)

    def test_approval_scopes_are_separate_and_unknown_scope_is_rejected(self):
        self.assertEqual(self.approve('send_messages').status_code, 422)
        path = self.campaign()
        self.approve('ai_share')
        self.assertEqual(self.bare_discover(path).status_code, 422)
        self.assertEqual(self.fake.calls, 0)

    def test_approval_requires_csrf_and_redirects_only_to_local_paths(self):
        self.assertEqual(self.client.post('/approvals', data={'scope': 'x_reads'}).status_code, 403)
        for target in ('https://example.com/', '//example.com/', '/' + chr(92) + 'example.com'):
            self.assertEqual(self.approve('x_reads', next_path=target).headers['location'], '/')

    def test_restart_clears_approvals(self):
        path = self.campaign()
        self.approve('x_reads')
        with TestClient(create_app(self.settings, self.fake)) as restarted:
            restarted.cookies = self.client.cookies
            token = restarted.get(path)
            self.assertNotIn('Covered by your session approval', token.text)
            csrf = test_web.re.search(r'name="csrf" value="([^"]+)"', token.text).group(1)
            self.assertEqual(restarted.post(path + '/discover', data={'csrf': csrf}).status_code, 422)
        self.assertEqual(self.fake.calls, 0)


if __name__ == '__main__':
    unittest.main()
