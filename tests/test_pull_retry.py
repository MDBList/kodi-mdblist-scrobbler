"""An item a pull couldn't apply (Kodi refused it, or it changed in Kodi
during the sync) is retried alone by the next trusted run: no other title's
watched state is touched, which a full pull's removal step would do.

Run from the repo root (kodistubs provides xbmc):
  uv run python -m unittest tests.test_pull_retry
"""
import unittest
from unittest import mock

from resources.lib import watched_sync

REMOTE_WATCH = "2026-01-03T12:00:00Z"
SERVER_TIME = "2026-01-06T00:00:00Z"


def _movie(dbid, tmdb, playcount, lastplayed=None):
    return {
        "dbtype": "movie", "dbid": dbid, "title": "Movie {}".format(tmdb), "ids": {"tmdb": tmdb},
        "playcount": playcount, "lastplayed": lastplayed, "userrating": 0,
    }


def _snapshot(*records):
    return {"movie": {"tmdb:{}".format(r["ids"]["tmdb"]): r for r in records}}


def _listed(*tmdb_ids):
    return {
        "movies": [{"movie": {"ids": {"tmdb": t}}, "last_watched_at": REMOTE_WATCH} for t in tmdb_ids],
        "episodes": [],
    }


class FakeLibrary:
    """Kodi's JSON-RPC over several movies, by dbid. refuse: dbids whose writes fail."""

    def __init__(self, records, refuse=()):
        self.state = {r["dbid"]: {"playcount": r["playcount"], "lastplayed": r["lastplayed"] or ""} for r in records}
        self.refuse = set(refuse)
        self.writes = []

    def __call__(self, method, params=None):
        if method == "VideoLibrary.GetMovieDetails":
            return {"moviedetails": dict(self.state[params["movieid"]], movieid=params["movieid"])}
        if method == "VideoLibrary.SetMovieDetails":
            if params["movieid"] in self.refuse:
                raise watched_sync.JSONRPCError("database is locked")
            self.writes.append(params)
            self.state[params["movieid"]]["playcount"] = params["playcount"]
            if "lastplayed" in params:
                self.state[params["movieid"]]["lastplayed"] = params["lastplayed"]
            return "OK"
        raise AssertionError("unexpected call " + method)


class WatchedRetryTests(unittest.TestCase):
    def _retry(self, kodi, snapshot, listed, retry):
        with mock.patch.object(watched_sync, "jsonrpc_request", kodi), \
                mock.patch.object(watched_sync.mdblist_api, "fetch_sync_items", return_value=listed), \
                mock.patch.object(watched_sync, "sync_state") as state:
            applied = watched_sync._pull_retry(snapshot, SERVER_TIME, retry)
        return applied, state

    def test_retry_applies_only_the_stored_item(self):
        # 88 is watched in Kodi but not on MDBList's list (e.g. MDBList never
        # matched it): a full pull would unwatch it, the retry leaves it
        refused = _movie(1, 77, 0)
        other = _movie(2, 88, 1, "2025-12-01 20:00:00")
        kodi = FakeLibrary([refused, other])

        applied, state = self._retry(
            kodi, _snapshot(refused, other), _listed(77),
            {"movie:tmdb:77": {"unwatch": False, "reason": "refused"}},
        )

        self.assertEqual(applied, 1)
        self.assertEqual([w["movieid"] for w in kodi.writes], [1])
        self.assertEqual(kodi.state[2]["playcount"], 1)
        state.remove_retry_items.assert_called_once()
        self.assertEqual(list(state.remove_retry_items.call_args.args[1]), ["movie:tmdb:77"])

    def test_refused_unwatch_is_applied_when_the_list_no_longer_has_it(self):
        record = _movie(1, 77, 1, "2025-12-01 20:00:00")
        kodi = FakeLibrary([record])

        applied, _state = self._retry(
            kodi, _snapshot(record), _listed(), {"movie:tmdb:77": {"unwatch": True, "reason": "refused"}},
        )

        self.assertEqual(applied, 1)
        self.assertEqual(kodi.state[1]["playcount"], 0)

    def test_refused_watch_no_longer_on_the_list_is_left_alone(self):
        # Unwatched on MDBList since: that comes through the journal
        record = _movie(1, 77, 0)
        kodi = FakeLibrary([record])

        applied, _state = self._retry(
            kodi, _snapshot(record), _listed(), {"movie:tmdb:77": {"unwatch": False, "reason": "refused"}},
        )

        self.assertEqual(applied, 0)
        self.assertEqual(kodi.writes, [])

    def test_a_second_refusal_is_not_stored(self):
        record = _movie(1, 77, 0)
        kodi = FakeLibrary([record], refuse=[1])

        applied, state = self._retry(
            kodi, _snapshot(record), _listed(77), {"movie:tmdb:77": {"unwatch": False, "reason": "refused"}},
        )

        self.assertEqual(applied, 0)
        state.add_retry_items.assert_not_called()
        state.remove_retry_items.assert_called_once()

    def _pull(self, trusted, retry):
        with mock.patch.object(watched_sync, "sync_state") as state, \
                mock.patch.object(watched_sync, "_pull_retry", return_value=1) as pull_retry, \
                mock.patch.object(watched_sync, "_pull_full") as pull_full, \
                mock.patch.object(watched_sync, "_pull_incremental",
                                  return_value={"pulled_applied": 2, "mode": "incremental"}) as incremental, \
                mock.patch.object(watched_sync.mdblist_api, "fetch_journal", return_value={"entries": []}):
            state.get_synced_at.return_value = "2026-01-05T00:00:00Z"
            state.get_full_reconcile_pending.return_value = False
            state.get_retry_items.return_value = retry
            result = watched_sync.pull({}, SERVER_TIME, trusted=trusted)
        return result, pull_retry, pull_full, incremental

    def test_trusted_pull_retries_then_reads_the_journal_without_a_full_pull(self):
        retry = {"movie:tmdb:77": {"unwatch": False, "reason": "refused"}}
        result, pull_retry, pull_full, incremental = self._pull(True, retry)

        pull_retry.assert_called_once_with({}, SERVER_TIME, retry)
        pull_full.assert_not_called()
        incremental.assert_called_once()
        self.assertEqual(result["pulled_applied"], 3)

    def test_untrusted_pull_leaves_the_retry_for_a_trusted_run(self):
        _result, pull_retry, pull_full, incremental = self._pull(False, {"movie:tmdb:77": {"unwatch": True}})

        pull_retry.assert_not_called()
        pull_full.assert_not_called()
        incremental.assert_called_once()


if __name__ == "__main__":
    unittest.main()
