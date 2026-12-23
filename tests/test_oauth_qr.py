"""The login QR code is drawn locally into the add-on's profile folder: no
web service gets the login link, and nothing goes to the system temp folder.

Needs pyqrcode on the path (Kodi's script.module.pyqrcode); skipped without it.
Run from the repo root (kodistubs provides xbmc):
  uv run python -m unittest tests.test_oauth_qr
"""
import os
import tempfile
import unittest
from unittest import mock

from resources.lib import oauth

try:
    import pyqrcode  # noqa: F401
except ImportError:
    pyqrcode = None


@unittest.skipIf(pyqrcode is None, "pyqrcode not installed")
class OAuthQrTests(unittest.TestCase):
    def test_qr_is_drawn_in_the_profile_folder_without_a_request(self):
        with tempfile.TemporaryDirectory() as profile:
            addon = mock.Mock()
            addon.getAddonInfo.return_value = profile
            with mock.patch.object(oauth, "_addon", return_value=addon), \
                    mock.patch.object(oauth.xbmcvfs, "translatePath", side_effect=lambda p: p), \
                    mock.patch.object(oauth.requests, "get") as get:
                path = oauth._make_qr_code("https://mdblist.com/oauth/device/?user_code=AB-12", "AB-12")
            get.assert_not_called()
            self.assertEqual(os.path.dirname(path), profile)
            self.assertTrue(path.endswith("oauth_qr_AB12.png"))
            with open(path, "rb") as f:
                self.assertEqual(f.read(8), b"\x89PNG\r\n\x1a\n")


if __name__ == "__main__":
    unittest.main()
