"""A login is renewed when it's about to expire, but never brings back a
disconnected account.

Run from the repo root (kodistubs provides xbmc):
  uv run python -m unittest tests.test_login_renewal
"""
import os
import tempfile
import time
import unittest
from unittest import mock

import requests

from resources.lib import oauth


class LoginRenewalTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.answer = lambda: {"access_token": "a2", "refresh_token": "r2", "expires_in": 3600}
        self.post = mock.Mock(side_effect=lambda *args, **kwargs: mock.Mock(**{"json.return_value": self.answer()}))
        for patch in (mock.patch.object(oauth, "_token_path", return_value=os.path.join(directory.name, "oauth_tokens.json")),
                      mock.patch.object(oauth, "_addon"), mock.patch.object(oauth.requests, "post", self.post)):
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_login_about_to_expire_is_renewed(self):
        oauth.save_tokens("a", "r", time.time() + 3600)
        self.assertEqual(oauth.ensure_valid_token(), "a")
        self.post.assert_not_called()
        oauth.save_tokens("a", "r", time.time() + 200)
        self.assertEqual((oauth.ensure_valid_token(), oauth.ensure_valid_token()), ("a2", "a2"))
        self.assertEqual(self.post.call_args.kwargs["data"]["refresh_token"], "r")
        self.assertEqual((oauth.get_refresh_token(), self.post.call_count), ("r2", 1))

    def test_a_login_that_cannot_be_renewed_is_kept_and_tried_again(self):
        works = self.answer
        oauth.save_tokens("a", "r", 1)
        for answer in (lambda: {"error": "invalid_grant"}, mock.Mock(side_effect=ValueError), mock.Mock(side_effect=requests.ConnectionError)):
            self.answer = answer
            self.assertEqual((oauth.ensure_valid_token(), oauth.get_refresh_token()), ("a", "r"))
        self.answer = works
        self.assertEqual(oauth.ensure_valid_token(), "a2")

    def test_a_refused_login_is_shown_until_it_is_renewed(self):
        works, status = self.answer, oauth._addon().setSettingString
        oauth.save_tokens("a", "r", 1)
        self.answer = lambda: {"error": "invalid_grant"}
        oauth.ensure_valid_token()
        self.assertIn("expired", status.call_args.args[1])
        self.answer = works
        oauth.ensure_valid_token()
        status.assert_called_with("oauth_status", "Connected")

    def test_disconnected_while_its_login_is_renewed_stays_disconnected(self):
        works = self.answer
        self.answer = lambda: (oauth.clear_tokens(), works())[1]
        oauth.save_tokens("a", "r", 1)
        self.assertEqual(oauth.ensure_valid_token(), "")
        self.assertFalse(oauth.is_connected())

    def test_another_account_linked_while_a_login_is_renewed_is_kept(self):
        works = self.answer
        self.answer = lambda: (oauth.save_tokens("other", "other-r", time.time() + 3600), works())[1]
        oauth.save_tokens("a", "r", 1)
        self.assertEqual((oauth.ensure_valid_token(), oauth.get_refresh_token()), ("other", "other-r"))

    def test_a_login_is_kept_when_saving_a_new_one_is_interrupted(self):
        # E.g. the device loses power
        oauth.save_tokens("a", "r", time.time() + 3600)
        with mock.patch.object(oauth.json, "dump", side_effect=OSError), self.assertRaises(OSError):
            oauth.save_tokens("a2", "r2", time.time() + 3600)
        self.assertEqual((oauth.get_access_token(), oauth.get_refresh_token()), ("a", "r"))


if __name__ == "__main__":
    unittest.main()
