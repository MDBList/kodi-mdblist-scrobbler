"""Kodi keeps playcount and lastplayed per file: a pull that writes one
episode of a multi-episode file (e.g. "S10E17-18") changes the others too,
and must not then take that for a local change to them.

Run from the repo root (kodistubs provides xbmc):
  uv run python -m unittest tests.test_multi_episode_file
"""
import unittest
from unittest import mock

from resources.lib import watched_sync

FILE = "/tv/Show/S10E17-18.mkv"
SHOW = {"tmdb": 1400}


def _episode(dbid, number):
    return {
        "dbtype": "episode",
        "dbid": dbid,
        "title": "E{}".format(number),
        "show_ids": dict(SHOW),
        "episode_ids": {},
        "season": 10,
        "episode": number,
        "playcount": 0,
        "lastplayed": None,
        "userrating": 0,
        "file": FILE,
    }


def _snapshot(records):
    snapshot = {"movie": {}, "episode": {}, "movie_records": [], "episode_records": list(records)}
    for record in records:
        snapshot["episode"]["tmdb:{}:{}:{}".format(SHOW["tmdb"], record["season"], record["episode"])] = record
    return snapshot


class FakeKodi:
    """Get/SetEpisodeDetails over one file's state, shared by its episodes."""

    def __init__(self):
        self.state = {"playcount": 0, "lastplayed": ""}
        self.writes = []

    def __call__(self, method, params=None):
        if method == "VideoLibrary.GetEpisodeDetails":
            return {"episodedetails": dict(self.state, episodeid=params["episodeid"])}
        if method == "VideoLibrary.SetEpisodeDetails":
            self.writes.append(params)
            self.state["playcount"] = params["playcount"]
            if "lastplayed" in params:
                self.state["lastplayed"] = params["lastplayed"]
            return "OK"
        raise AssertionError("unexpected call " + method)


class MultiEpisodeFileTests(unittest.TestCase):
    def test_watching_one_episode_of_a_file_keeps_the_next_from_being_skipped(self):
        e17, e18 = _episode(1, 17), _episode(2, 18)
        snapshot = _snapshot([e17, e18])
        kodi = FakeKodi()
        changes = watched_sync._new_pull_changes()

        with mock.patch.object(watched_sync, "jsonrpc_request", kodi):
            applied17, _ = watched_sync._apply_episode_entry(
                snapshot, SHOW, 10, 17, "active", "2026-01-03T12:00:00Z", changes=changes)
            applied18, key18 = watched_sync._apply_episode_entry(
                snapshot, SHOW, 10, 18, "active", "2026-01-03T12:00:00Z", changes=changes)

        self.assertTrue(applied17)
        # Same date, already in Kodi through E17's write: nothing to write,
        # but recorded as synced, so the next push doesn't send it again
        self.assertFalse(applied18)
        self.assertEqual(len(kodi.writes), 1)
        self.assertIn(key18, changes["upserts"])
        self.assertFalse(changes["remote_watch_skipped"])

    def test_unwatching_one_episode_of_a_file_records_the_next_as_unwatched(self):
        e17, e18 = _episode(1, 17), _episode(2, 18)
        for record in (e17, e18):
            record["playcount"] = 1
            record["lastplayed"] = "2026-01-01 20:00:00"
        snapshot = _snapshot([e17, e18])
        kodi = FakeKodi()
        kodi.state = {"playcount": 1, "lastplayed": "2026-01-01 20:00:00"}
        changes = watched_sync._new_pull_changes()

        with mock.patch.object(watched_sync, "jsonrpc_request", kodi):
            watched_sync._apply_episode_entry(snapshot, SHOW, 10, 17, "removed", "2026-01-03T12:00:00Z", changes=changes)
            _applied, key18 = watched_sync._apply_episode_entry(
                snapshot, SHOW, 10, 18, "removed", "2026-01-03T12:00:00Z", changes=changes)

        self.assertEqual(len(kodi.writes), 1)
        self.assertIn(key18, changes["removed"])


if __name__ == "__main__":
    unittest.main()
