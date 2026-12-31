"""After the daily limit was reached, syncing waits instead of asking again at
every check, and nothing is lost meanwhile.

Run from the repo root (kodistubs provides xbmc):
  uv run python -m unittest tests.test_daily_limit
"""
import unittest
from unittest import mock

from resources.lib import mdblist_api, sync_orchestrator
from tests.test_sync_scenarios import SyncTestCase


class Response:
    def __init__(self, status_code=200, retry_after=None):
        self.status_code, self.text = status_code, "Daily API limit exceeded!"
        self.headers = {} if retry_after is None else {"Retry-After": str(retry_after)}

    def json(self):
        return {"server_time": "2026-12-01T00:00:00Z"}


class RequestTests(unittest.TestCase):
    def setUp(self):
        self.clock, self.auth, self.replies = 1000.0, {"headers": None, "query": "apikey=a"}, []
        self.sent = mock.Mock(side_effect=lambda *args, **kwargs: self.replies.pop(0))
        for patch in (mock.patch.object(mdblist_api, "_limit", None), mock.patch.object(mdblist_api, "auth_params", lambda: self.auth),
                      mock.patch.object(mdblist_api.requests, "request", self.sent), mock.patch.object(mdblist_api.time, "sleep"),
                      # Of its own: this clock's times would hold back other tests' requests
                      mock.patch.object(mdblist_api, "_READ_PACER", mdblist_api._RequestPacer(0.32)),
                      mock.patch.object(mdblist_api.time, "monotonic", lambda: self.clock)):
            patch.start()
            self.addCleanup(patch.stop)

    def refused(self, endpoint="/sync/journal"):
        with self.assertRaises(mdblist_api.MDBListApiError) as raised:
            mdblist_api.request("GET", endpoint)
        self.assertEqual((raised.exception.status_code, str(raised.exception)), (429, "API Error 429: Daily API limit exceeded!"))

    def test_nothing_that_counts_is_sent_for_an_hour(self):
        self.replies = [Response(429, 40000)]
        self.refused()
        self.refused("/sync/watched")
        self.assertEqual((self.sent.call_count, mdblist_api.is_limited()), (1, True))
        self.replies = [Response(), Response()]
        mdblist_api.fetch_last_activities()  # this one is free
        self.clock += 3601
        self.assertFalse(mdblist_api.is_limited())
        mdblist_api.request("GET", "/sync/journal")
        self.assertEqual(self.sent.call_count, 3)

    def test_not_past_the_reset(self):
        self.replies = [Response(429, 600), Response()]
        self.refused()
        self.clock += 601
        mdblist_api.request("GET", "/sync/journal")

    def test_another_account_or_the_user_asking_is_not_held_back(self):
        self.replies = [Response(429, 40000), Response(), Response()]
        self.refused()
        own, self.auth = self.auth, {"headers": None, "query": "apikey=b"}
        mdblist_api.request("GET", "/sync/journal")
        self.auth = own
        mdblist_api.forget_limit()
        mdblist_api.request("GET", "/sync/journal")

    def test_the_short_limit_is_waited_out(self):
        self.replies = [Response(429, 60), Response()]
        mdblist_api.request("GET", "/sync/journal")
        self.assertFalse(mdblist_api.is_limited())


class SyncTests(SyncTestCase):
    def test_checks_wait_and_the_changes_arrive_afterwards(self):
        with self.world() as world:
            world.add("a", rating=8)
            world.add("b", "heat", rating=8)
            world.sync()
            world.change("matrix", "rating", 3)
            with mock.patch.object(mdblist_api, "is_limited", return_value=True), \
                    mock.patch.object(world.mdblist, "request", wraps=world.mdblist.request) as request:
                world.sync(sync_orchestrator.check_activity)
                world.kodi.update({"b": {"rating": 5}})
                world.sync(sync_orchestrator.check_ratings_local)
                self.assertEqual({call.args[1] for call in request.call_args_list}, {"/sync/last_activities"})
            self.assertEqual(world.sync(sync_orchestrator.check_activity), ["rate heat"])
            self.assertEqual(world.kodi.items["a"]["rating"], 3)

    def test_sync_now_tries_again(self):
        with self.world(), mock.patch.object(mdblist_api, "forget_limit") as forget:
            sync_orchestrator.run()
            forget.assert_not_called()
            sync_orchestrator.run(notify=True)
            forget.assert_called_once()
