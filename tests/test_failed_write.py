"""A watched/rating write Kodi refuses skips just that item: not recorded as
synced, so the rest of the pull carries on and nothing is pushed back.

Run from the repo root (kodistubs provides xbmc):
  uv run python -m unittest tests.test_failed_write
"""
import unittest
from unittest import mock

from resources.lib import ratings_sync, watched_sync
from resources.lib.utils import JSONRPCError


def _episode(playcount=0, userrating=0):
    return {
        "dbtype": "episode",
        "dbid": 42,
        "title": "Pilot",
        "show_ids": {"tmdb": 1396},
        "episode_ids": {},
        "season": 1,
        "episode": 1,
        "playcount": playcount,
        "lastplayed": None,
        "userrating": userrating,
    }


def _refuse(method, params=None):
    raise JSONRPCError("{} failed: Invalid params".format(method))


class FailedWriteTests(unittest.TestCase):
    def test_refused_watch_is_skipped_and_not_recorded(self):
        record = _episode()
        changes = watched_sync._new_pull_changes()
        with mock.patch.object(watched_sync, "jsonrpc_request", _refuse):
            applied = watched_sync._apply_watched(record, "active", "2026-11-01T10:00:00Z", changes)
        self.assertFalse(applied)
        self.assertEqual(record["playcount"], 0)
        self.assertFalse(changes["upserts"])
        self.assertFalse(changes["removed"])

    def test_refused_unwatch_is_skipped_and_not_recorded(self):
        record = _episode(playcount=1)
        changes = watched_sync._new_pull_changes()
        with mock.patch.object(watched_sync, "jsonrpc_request", _refuse):
            applied = watched_sync._apply_watched(record, "removed", "2026-11-01T10:00:00Z", changes)
        self.assertFalse(applied)
        self.assertEqual(record["playcount"], 1)
        self.assertFalse(changes["removed"])

    def test_refused_rating_is_skipped_and_not_recorded(self):
        record = _episode()
        changes = ratings_sync._new_pull_changes()
        with mock.patch.object(ratings_sync, "jsonrpc_request", _refuse):
            applied = ratings_sync._apply_rating(record, 8, changes)
        self.assertFalse(applied)
        self.assertEqual(record["userrating"], 0)
        self.assertFalse(changes["upserts"])


if __name__ == "__main__":
    unittest.main()
