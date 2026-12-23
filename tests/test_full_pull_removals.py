"""A full watched pull unwatches only titles MDBList's list really doesn't
have: not a second library entry of a listed title, matched by another id.

Run from the repo root (kodistubs provides xbmc):
  uv run python -m unittest tests.test_full_pull_removals
"""
import unittest
from unittest import mock

from resources.lib import watched_sync

SERVER_TIME = "2026-01-06T00:00:00Z"
WATCHED = "2025-12-01 20:00:00"


def _movie(dbid, ids):
    return {
        "dbtype": "movie", "dbid": dbid, "title": "Movie {}".format(dbid), "ids": ids,
        "playcount": 1, "lastplayed": WATCHED, "userrating": 0, "file": "/m/{}.mkv".format(dbid),
    }


def _snapshot(*records):
    bucket = {}
    for record in records:
        for provider, value in record["ids"].items():
            bucket["{}:{}".format(provider, value)] = record
    return {"movie": bucket, "episode": {}}


class FullPullRemovalTests(unittest.TestCase):
    def _pull(self, snapshot, listed, unmatched=()):
        writes = []

        def kodi(method, params=None):
            if method == "VideoLibrary.GetMovieDetails":
                return {"moviedetails": {"playcount": 1, "lastplayed": WATCHED}}
            writes.append(params)
            return "OK"

        with mock.patch.object(watched_sync, "jsonrpc_request", kodi), \
                mock.patch.object(watched_sync.mdblist_api, "fetch_sync_items", return_value=listed), \
                mock.patch.object(watched_sync, "sync_state") as state:
            state.get_unmatched.return_value = set(unmatched)
            watched_sync._pull_full_apply(snapshot, SERVER_TIME, True, False, watched_sync._new_pull_changes())
        return writes

    def test_second_entry_of_a_listed_title_is_not_unwatched(self):
        by_tmdb = _movie(1, {"tmdb": 77})
        by_imdb = _movie(2, {"imdb": "tt0209144"})
        gone = _movie(3, {"tmdb": 99})
        listed = {"movies": [{"movie": {"ids": {"tmdb": 77, "imdb": "tt0209144"}},
                              "last_watched_at": "2025-12-01T20:00:00Z"}], "episodes": []}

        writes = self._pull(_snapshot(by_tmdb, by_imdb, gone), listed)

        self.assertEqual([w["movieid"] for w in writes if w.get("playcount") == 0], [3])


if __name__ == "__main__":
    unittest.main()
