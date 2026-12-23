"""A pull decides against a library snapshot, and must not write over a
watched state the user changed in Kodi after it was taken (MDBList Emby
plugin issue #10; the same pattern applies here).

Run from the repo root (kodistubs provides xbmc):
  uv run python -m unittest tests.test_snapshot_drift
"""
import unittest
from unittest import mock

from resources.lib import watched_sync

WATCHED = "2026-01-01 20:00:00"
REWATCHED = "2026-01-05 21:00:00"
# Between the two, in UTC -- days apart, so the device timezone can't flip it
REMOVED_ON_MDBLIST = "2026-01-03T12:00:00Z"
NEWER_REMOTE_WATCH = "2026-01-03T12:00:00Z"


def _movie(playcount, lastplayed):
    return {
        "dbtype": "movie",
        "dbid": 7,
        "title": "Memento",
        "ids": {"tmdb": 77},
        "playcount": playcount,
        "lastplayed": lastplayed,
        "userrating": 0,
    }


class FakeKodi:
    """Kodi's JSON-RPC for one movie: Get/SetMovieDetails over its state.
    clear_lastplayed_on_unwatch picks how Kodi treats lastplayed on unwatch."""

    def __init__(self, playcount, lastplayed, exists=True, clear_lastplayed_on_unwatch=False):
        self.state = {"playcount": playcount, "lastplayed": lastplayed or ""}
        self.exists = exists
        self.clear_lastplayed_on_unwatch = clear_lastplayed_on_unwatch
        self.writes = []

    def __call__(self, method, params=None):
        if method == "VideoLibrary.GetMovieDetails":
            if not self.exists:
                return {}
            return {"moviedetails": dict(self.state, movieid=params["movieid"])}
        if method == "VideoLibrary.SetMovieDetails":
            self.writes.append(params)
            self.state["playcount"] = params["playcount"]
            if "lastplayed" in params:
                self.state["lastplayed"] = params["lastplayed"]
            elif params["playcount"] == 0 and self.clear_lastplayed_on_unwatch:
                self.state["lastplayed"] = ""
            return "OK"
        raise AssertionError("unexpected call " + method)


class SnapshotDriftTests(unittest.TestCase):
    def _apply(self, kodi, record, status, remote_at, changes):
        with mock.patch.object(watched_sync, "jsonrpc_request", kodi):
            return watched_sync._apply_watched(record, status, remote_at, changes)

    def test_rewatched_after_snapshot_keeps_the_rewatch_over_an_older_remote_removal(self):
        snapshot = _movie(1, WATCHED)
        kodi = FakeKodi(2, REWATCHED)
        changes = watched_sync._new_pull_changes()

        applied = self._apply(kodi, snapshot, "removed", REMOVED_ON_MDBLIST, changes)

        self.assertFalse(applied)
        self.assertEqual(kodi.writes, [])
        self.assertEqual(kodi.state["playcount"], 2)
        # Not recorded as removed: the next push diff still sees the item as
        # changed and sends the re-watch
        self.assertFalse(changes["removed"])
        self.assertFalse(changes["upserts"])

    def test_unwatched_after_snapshot_keeps_the_unwatch_over_a_remote_watch(self):
        snapshot = _movie(1, WATCHED)
        kodi = FakeKodi(0, WATCHED)
        changes = watched_sync._new_pull_changes()

        applied = self._apply(kodi, snapshot, "active", NEWER_REMOTE_WATCH, changes)

        self.assertFalse(applied)
        self.assertEqual(kodi.writes, [])
        self.assertFalse(changes["upserts"])

    def test_unchanged_since_snapshot_applies_as_before(self):
        snapshot = _movie(1, WATCHED)
        kodi = FakeKodi(1, WATCHED)
        changes = watched_sync._new_pull_changes()

        applied = self._apply(kodi, snapshot, "removed", REMOVED_ON_MDBLIST, changes)

        self.assertTrue(applied)
        self.assertEqual(len(kodi.writes), 1)
        self.assertEqual(kodi.state["playcount"], 0)
        self.assertEqual(changes["removed"], {"movie:tmdb:77"})

    def test_item_gone_since_snapshot_is_skipped_and_not_recorded(self):
        snapshot = _movie(0, None)
        kodi = FakeKodi(0, None, exists=False)
        changes = watched_sync._new_pull_changes()

        applied = self._apply(kodi, snapshot, "active", NEWER_REMOTE_WATCH, changes)

        self.assertFalse(applied)
        self.assertEqual(kodi.writes, [])
        self.assertFalse(changes["upserts"])

    def test_watch_unwatch_watch_in_one_batch_compares_against_its_own_writes(self):
        # Kodi clearing lastplayed on unwatch must not read as a local change
        # to the third entry: the record takes what Kodi kept
        record = _movie(0, None)
        kodi = FakeKodi(0, None, clear_lastplayed_on_unwatch=True)
        changes = watched_sync._new_pull_changes()

        self.assertTrue(self._apply(kodi, record, "active", "2026-01-02T12:00:00Z", changes))
        self.assertTrue(self._apply(kodi, record, "removed", "2026-01-03T12:00:00Z", changes))
        self.assertTrue(self._apply(kodi, record, "active", "2026-01-04T12:00:00Z", changes))

        self.assertEqual(len(kodi.writes), 3)
        self.assertEqual(kodi.state["playcount"], 1)
        self.assertIn("movie:tmdb:77", changes["upserts"])

    def _pull_incremental(self, kodi, record, entry):
        snapshot = {"movie": {"tmdb:77": record}}
        with mock.patch.object(watched_sync, "jsonrpc_request", kodi), \
                mock.patch.object(watched_sync, "sync_state") as state:
            watched_sync._pull_incremental_apply(snapshot, [entry], "2026-01-06T00:00:00Z", watched_sync._new_pull_changes())
        return state

    def test_incremental_pull_skipping_a_local_change_has_the_next_trusted_run_retry_it(self):
        # A partial play after the snapshot moved only lastplayed: no push
        # sends that, and the cursor moves past the remote watch -- so the
        # next trusted run retries this one item, or it's lost
        kodi = FakeKodi(0, REWATCHED)
        entry = {"category": "watched", "item_type": "movie", "ids": {"tmdb": 77},
                 "status": "active", "value_at": NEWER_REMOTE_WATCH}

        state = self._pull_incremental(kodi, _movie(0, None), entry)

        self.assertEqual(kodi.writes, [])
        state.set_synced_at.assert_called_once()
        state.add_retry_items.assert_called_once_with(
            watched_sync.CATEGORY, {"movie:tmdb:77": {"unwatch": False, "reason": "skipped", "playcount": 0, "lastplayed": REWATCHED}}
        )
        state.set_full_reconcile_pending.assert_not_called()

    def test_incremental_pull_with_a_refused_write_has_the_next_trusted_run_retry_it(self):
        class RefusingKodi(FakeKodi):
            def __call__(self, method, params=None):
                if method == "VideoLibrary.SetMovieDetails":
                    raise watched_sync.JSONRPCError("database is locked")
                return FakeKodi.__call__(self, method, params)

        entry = {"category": "watched", "item_type": "movie", "ids": {"tmdb": 77},
                 "status": "active", "value_at": NEWER_REMOTE_WATCH}

        state = self._pull_incremental(RefusingKodi(0, None), _movie(0, None), entry)

        state.add_retry_items.assert_called_once_with(
            watched_sync.CATEGORY, {"movie:tmdb:77": {"unwatch": False, "reason": "refused", "playcount": 0, "lastplayed": None}}
        )
        state.set_full_reconcile_pending.assert_not_called()

    def test_incremental_pull_skipping_a_remote_watch_for_a_local_unwatch_leaves_it_to_the_push(self):
        # Watched in the snapshot, unwatched since: the push sends the unwatch;
        # a full pull would bring the remote watch back over it
        kodi = FakeKodi(0, WATCHED)
        entry = {"category": "watched", "item_type": "movie", "ids": {"tmdb": 77},
                 "status": "active", "value_at": NEWER_REMOTE_WATCH}

        state = self._pull_incremental(kodi, _movie(1, WATCHED), entry)

        self.assertEqual(kodi.writes, [])
        state.add_retry_items.assert_called_once_with(watched_sync.CATEGORY, {})

    def test_incremental_pull_skipping_a_remote_unwatch_for_a_local_play_leaves_it_to_the_push(self):
        # Re-watched since the snapshot: the push sends the new date; a full
        # pull would unwatch it, dated by the server after the local play
        kodi = FakeKodi(2, REWATCHED)
        entry = {"category": "watched", "item_type": "movie", "ids": {"tmdb": 77},
                 "status": "removed", "value_at": REMOVED_ON_MDBLIST}

        state = self._pull_incremental(kodi, _movie(1, WATCHED), entry)

        self.assertEqual(kodi.writes, [])
        state.add_retry_items.assert_called_once_with(watched_sync.CATEGORY, {})

    def test_incremental_pull_stores_the_retry_items_before_moving_the_cursor(self):
        kodi = FakeKodi(0, REWATCHED)
        entry = {"category": "watched", "item_type": "movie", "ids": {"tmdb": 77},
                 "status": "active", "value_at": NEWER_REMOTE_WATCH}

        state = self._pull_incremental(kodi, _movie(0, None), entry)

        calls = [c[0] for c in state.mock_calls if c[0] in ("add_retry_items", "set_synced_at")]
        self.assertEqual(calls, ["add_retry_items", "set_synced_at"])

    def test_full_pull_retries_a_refused_write_alone_not_with_another_full_pull(self):
        # Another full pull would touch every item; only the refused one is retried
        class RefusingKodi(FakeKodi):
            def __call__(self, method, params=None):
                if method == "VideoLibrary.SetMovieDetails":
                    raise watched_sync.JSONRPCError("database is locked")
                return FakeKodi.__call__(self, method, params)

        data = {"movies": [{"movie": {"ids": {"tmdb": 77}}, "last_watched_at": NEWER_REMOTE_WATCH}], "episodes": []}
        snapshot = {"movie": {"tmdb:77": _movie(0, None)}}
        with mock.patch.object(watched_sync, "jsonrpc_request", RefusingKodi(0, None)), \
                mock.patch.object(watched_sync.mdblist_api, "fetch_sync_items", return_value=data), \
                mock.patch.object(watched_sync, "sync_state") as state:
            watched_sync._pull_full_apply(snapshot, "2026-01-06T00:00:00Z", True, False, watched_sync._new_pull_changes())

        state.set_full_reconcile_pending.assert_called_once_with(watched_sync.CATEGORY, False)
        state.add_retry_items.assert_called_once_with(
            watched_sync.CATEGORY, {"movie:tmdb:77": {"unwatch": False, "reason": "refused", "playcount": 0, "lastplayed": None}}
        )

    def test_incremental_pull_without_a_local_change_leaves_the_pending_flag_alone(self):
        kodi = FakeKodi(0, None)
        entry = {"category": "watched", "item_type": "movie", "ids": {"tmdb": 77},
                 "status": "active", "value_at": NEWER_REMOTE_WATCH}

        state = self._pull_incremental(kodi, _movie(0, None), entry)

        self.assertEqual(len(kodi.writes), 1)
        state.add_retry_items.assert_called_once_with(watched_sync.CATEGORY, {})
        state.set_full_reconcile_pending.assert_not_called()

    def test_changed_since_compares_to_the_second(self):
        self.assertFalse(watched_sync._changed_since((1, "2026-01-01 20:00:00"), (1, "2026-01-01 20:00:00")))
        self.assertFalse(watched_sync._changed_since((0, None), (0, "")))
        self.assertTrue(watched_sync._changed_since((1, WATCHED), (2, WATCHED)))
        self.assertTrue(watched_sync._changed_since((1, WATCHED), (1, REWATCHED)))
        self.assertTrue(watched_sync._changed_since((0, None), (1, WATCHED)))


if __name__ == "__main__":
    unittest.main()
