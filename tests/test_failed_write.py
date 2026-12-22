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
        self.assertTrue(changes["retry_in_full_pull"])

    def test_refused_unrate_is_not_left_for_a_full_pull(self):
        # The full pull only lists the ratings MDBList has: it couldn't apply it
        record = _episode(userrating=8)
        changes = ratings_sync._new_pull_changes()
        with mock.patch.object(ratings_sync, "jsonrpc_request", _refuse):
            ratings_sync._apply_rating(record, 0, changes)
        self.assertFalse(changes["retry_in_full_pull"])

    def _movie_snapshot(self):
        return dict(_episode(), dbtype="movie", ids={"tmdb": 77})

    def test_incremental_ratings_pull_with_a_refused_rating_has_the_next_run_pull_in_full(self):
        record = self._movie_snapshot()
        entry = {"category": ratings_sync.JOURNAL_CATEGORY, "item_type": "movie", "ids": {"tmdb": 77}, "rating": 8}
        with mock.patch.object(ratings_sync, "jsonrpc_request", _refuse), \
                mock.patch.object(ratings_sync.library_snapshot, "find_movie_match", return_value=record), \
                mock.patch.object(ratings_sync, "sync_state") as state:
            ratings_sync._pull_incremental({}, [entry], "2026-12-22T10:00:00Z")
        state.set_synced_at.assert_called_once()
        state.set_full_reconcile_pending.assert_called_once_with(ratings_sync.CATEGORY, True)

    def test_incremental_ratings_pull_that_saves_everything_leaves_the_flag_alone(self):
        record = self._movie_snapshot()
        entry = {"category": ratings_sync.JOURNAL_CATEGORY, "item_type": "movie", "ids": {"tmdb": 77}, "rating": 8}
        with mock.patch.object(ratings_sync, "jsonrpc_request", return_value="OK"), \
                mock.patch.object(ratings_sync.library_snapshot, "find_movie_match", return_value=record), \
                mock.patch.object(ratings_sync, "sync_state") as state:
            ratings_sync._pull_incremental({}, [entry], "2026-12-22T10:00:00Z")
        state.set_full_reconcile_pending.assert_not_called()

    def test_pending_ratings_retry_runs_a_full_pull_and_clears_the_flag_once_saved(self):
        record = self._movie_snapshot()
        data = {"movies": [{"movie": {"ids": {"tmdb": 77}}, "rating": 8}], "episodes": []}
        with mock.patch.object(ratings_sync, "jsonrpc_request", return_value="OK") as rpc, \
                mock.patch.object(ratings_sync.library_snapshot, "find_movie_match", return_value=record), \
                mock.patch.object(ratings_sync.mdblist_api, "fetch_sync_items", return_value=data), \
                mock.patch.object(ratings_sync.mdblist_api, "fetch_journal") as journal, \
                mock.patch.object(ratings_sync, "sync_state") as state:
            state.get_synced_at.return_value = "2026-12-21T10:00:00Z"
            state.get_full_reconcile_pending.return_value = True
            result = ratings_sync.pull({}, "2026-12-22T10:00:00Z")
        self.assertEqual(result["mode"], "full")
        journal.assert_not_called()
        rpc.assert_called_once()
        state.set_full_reconcile_pending.assert_called_once_with(ratings_sync.CATEGORY, False)


if __name__ == "__main__":
    unittest.main()
