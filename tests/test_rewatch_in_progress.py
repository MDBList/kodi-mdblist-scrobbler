"""A watched title started again and stopped partway keeps the watch MDBList
has: Kodi moves lastplayed on that stop and leaves playcount as it was, so the
push would otherwise send it as a new watch.

Run from the repo root (kodistubs provides xbmc):
  uv run python -m unittest tests.test_rewatch_in_progress
"""
import unittest
from unittest import mock

from resources.lib import library_snapshot, watched_sync

SYNCED = {"type": "movie", "ids": {"tmdb": 77}, "watched_at": "2026-01-01T20:00:00"}


def _movie(playcount, lastplayed, resume=0.0):
    return {
        "dbtype": "movie", "dbid": 1, "title": "Movie 77", "ids": {"tmdb": 77},
        "playcount": playcount, "lastplayed": lastplayed, "resume_position": resume, "userrating": 0,
    }


def _utc(value):
    # Kodi's lastplayed is local time: these tests run it as UTC
    return value.replace(" ", "T")


class RewatchInProgressTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(watched_sync, "_to_api_datetime", side_effect=lambda v: _utc(v) if v else None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _current(self, record, known):
        snapshot = {"movie_records": [record], "episode_records": []}
        with mock.patch.object(library_snapshot, "iter_movies", return_value=[record]), \
                mock.patch.object(library_snapshot, "iter_episodes", return_value=[]):
            return watched_sync._current_watched_items(snapshot, known)

    def test_rewatch_stopped_partway_keeps_the_synced_watch(self):
        current = self._current(_movie(1, "2026-01-05 21:00:00", resume=600.0), {"movie:tmdb:77": SYNCED})
        self.assertIs(current["movie:tmdb:77"], SYNCED)

    def test_rewatch_finished_is_a_new_watch(self):
        # A finished play clears the resume point
        current = self._current(_movie(2, "2026-01-05 21:00:00"), {"movie:tmdb:77": SYNCED})
        self.assertEqual(current["movie:tmdb:77"]["watched_at"], "2026-01-05T21:00:00")

    def test_never_synced_title_is_sent_as_it_is(self):
        current = self._current(_movie(1, "2026-01-05 21:00:00", resume=600.0), {})
        self.assertEqual(current["movie:tmdb:77"]["watched_at"], "2026-01-05T21:00:00")

    def test_live_push_of_a_partial_rewatch_sends_nothing(self):
        record = _movie(1, "2026-01-05 21:00:00", resume=600.0)
        with mock.patch.object(watched_sync, "sync_state") as state, \
                mock.patch.object(watched_sync, "_push_add") as push_add:
            state.get_known_items.return_value = {"movie:tmdb:77": SYNCED}
            self.assertEqual(watched_sync.push_single(record), {})
        push_add.assert_not_called()

    def test_resume_position_reads_kodis_resume_property(self):
        self.assertEqual(library_snapshot.resume_position({"resume": {"position": 612.5, "total": 7200}}), 612.5)
        self.assertEqual(library_snapshot.resume_position({}), 0.0)


if __name__ == "__main__":
    unittest.main()
