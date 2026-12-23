"""A full watched pull unwatches only titles MDBList's list really doesn't
have: not a second library entry of a listed title, matched by another id.

Run from the repo root (kodistubs provides xbmc):
  uv run python -m unittest tests.test_full_pull_removals
"""
import unittest
from unittest import mock

from resources.lib import sync_payload, watched_sync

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

    def test_title_mdblist_could_not_identify_is_not_unwatched(self):
        unknown = _movie(1, {"tmdb": 555})
        gone = _movie(3, {"tmdb": 99})

        writes = self._pull(_snapshot(unknown, gone), {"movies": [], "episodes": []}, unmatched={"movie:tmdb:555"})

        self.assertEqual([w["movieid"] for w in writes if w.get("playcount") == 0], [3])


class PushNotFoundTests(unittest.TestCase):
    def _push(self, items, response):
        with mock.patch.object(sync_payload.mdblist_api, "push_sync_items", return_value=response), \
                mock.patch.object(sync_payload, "sync_state") as state:
            sync_payload.push_items("watched", "/sync/watched", "watched_at", items, track_unmatched=True)
        return state

    def test_movie_mdblist_answers_not_found_for_is_kept_as_unmatched(self):
        items = [
            {"type": "movie", "ids": {"tmdb": 555}, "watched_at": "x"},
            {"type": "movie", "ids": {"tmdb": 77}, "watched_at": "x"},
        ]
        state = self._push(items, {"not_found": {"movies": [{"ids": {"tmdb": "555"}}]}})

        state.merge_known_items.assert_called_once()
        state.update_unmatched.assert_called_once_with(
            "watched", added={"movie:tmdb:555"}, removed={"movie:tmdb:77"},
        )

    def test_episode_mdblist_answers_not_found_for_is_kept_as_unmatched(self):
        items = [
            {"type": "episode", "show_ids": {"tvdb": 1}, "season": 1, "episode": 2, "watched_at": "x"},
            {"type": "episode", "show_ids": {"tvdb": 1}, "season": 1, "episode": 3, "watched_at": "x"},
        ]
        response = {"not_found": {"episodes": [{"season": 1, "number": 2, "show": {"ids": {"tvdb": 1}}}]}}
        state = self._push(items, response)

        state.update_unmatched.assert_called_once_with(
            "watched", added={"episode:tvdb:1:1:2"}, removed={"episode:tvdb:1:1:3"},
        )

    def test_categories_that_do_not_track_leave_it_alone(self):
        with mock.patch.object(sync_payload.mdblist_api, "push_sync_items", return_value={}), \
                mock.patch.object(sync_payload, "sync_state") as state:
            sync_payload.push_items("ratings", "/sync/ratings", "rating", [{"type": "movie", "ids": {"tmdb": 1}, "rating": 5}])
        state.update_unmatched.assert_not_called()


if __name__ == "__main__":
    unittest.main()
