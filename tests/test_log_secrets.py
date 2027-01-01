"""What the add-on logs holds no secrets: not the URL in a failed request's
error text (an API key or the login code), nor the file paths in Kodi's replies
(a network share's password).

Run from the repo root (kodistubs provides xbmc):
  uv run python -m unittest tests.test_log_secrets
"""
import json
import unittest
from unittest import mock

import requests

from resources.lib import mdblist_api, player_monitor, utils
from resources.lib.utils import request_error

SECRET = "s3cr3tkey"


def _connection_error(*args, **kwargs):
    raise requests.exceptions.ConnectionError(
        "HTTPSConnectionPool(host='api.mdblist.com', port=443): Max retries exceeded with url: "
        "/sync/watched?apikey={}".format(SECRET)
    )


class LogSecretsTests(unittest.TestCase):
    def test_request_error_names_only_the_type(self):
        try:
            _connection_error()
        except requests.exceptions.ConnectionError as exception:
            self.assertEqual(request_error(exception), "ConnectionError")

    def test_api_error_from_a_failed_request_has_no_url(self):
        with mock.patch.object(mdblist_api.oauth, "ensure_valid_token", return_value=""), \
                mock.patch.object(mdblist_api, "get_string_setting", return_value=SECRET), \
                mock.patch.object(mdblist_api.requests, "request", _connection_error):
            with self.assertRaises(mdblist_api.MDBListApiError) as raised:
                mdblist_api.request("GET", "/sync/watched")
        message = str(raised.exception)
        self.assertNotIn(SECRET, message)
        self.assertIn("/sync/watched", message)
        self.assertIn("ConnectionError", message)

    def test_failed_scrobble_request_logs_no_url(self):
        monitor = player_monitor.PlayerMonitor.__new__(player_monitor.PlayerMonitor)
        with mock.patch.object(player_monitor.requests, "post", _connection_error), \
                mock.patch.object(player_monitor.time, "sleep"), \
                mock.patch.object(player_monitor.xbmc, "log") as log:
            result = monitor.post_scrobble_request(
                "stop", "/v2/scrobble/stop", "https://api.mdblist.com/v2/scrobble/stop?apikey=" + SECRET, {}, None,
            )
        self.assertIsNone(result)
        self.assertTrue(log.called)
        for call in log.call_args_list:
            self.assertNotIn(SECRET, call.args[0])

    def test_kodis_reply_is_not_logged(self):
        movies = {"movies": [{"movieid": 1, "file": "smb://user:{}@nas/movies/a.mkv".format(SECRET)}]}
        with mock.patch.object(utils.xbmc, "executeJSONRPC", return_value=json.dumps({"result": movies})), \
                mock.patch.object(utils.xbmc, "log") as log:
            self.assertEqual(utils.jsonrpc_request("VideoLibrary.GetMovies", {"properties": ["file"]}), movies)
        self.assertTrue(log.called)
        for call in log.call_args_list:
            self.assertNotIn(SECRET, call.args[0])


if __name__ == "__main__":
    unittest.main()
