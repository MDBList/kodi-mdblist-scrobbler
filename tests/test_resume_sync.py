"""Resume points pulled from MDBList: which are set, and when it's asked for
them.

Run from the repo root (kodistubs provides xbmc):
  uv run python -m unittest tests.test_resume_sync
"""
import os
import time
import unittest
from unittest import mock

from resources.lib import library_snapshot, mdblist_api, resume_sync, sync_orchestrator, sync_state, utils

MOVIE = {"type": "movie", "progress": "40.00", "paused_at": "2026-12-10T12:00:00Z", "movie": {"ids": {"tmdb": 603}}, "episode": None, "show": None}
EPISODE = {
    "type": "episode", "progress": 40, "paused_at": "2026-12-10T12:00:00.123456Z", "movie": None,
    "episode": {"season": 1, "number": 2, "ids": {"tmdb": None, "tvdb": 7}}, "show": {"ids": {"tmdb": 1399}}}


def movie(**fields):
    return dict({"movieid": 1, "title": "A", "uniqueid": {"tmdb": "603"}, "runtime": 6000, "file": "a"}, **fields)


def episode(number, **fields):
    return dict({"episodeid": number, "tvshowid": 5, "season": 1, "episode": number, "title": "E", "runtime": 6000,
                 "file": "e{}".format(number)}, **fields)


class ResumeTestCase(unittest.TestCase):
    def setUp(self):
        self.movies, self.episodes, self.rows, self.writes, self.asked, self.refuse = [], [], [], [], 0, False
        self.activities = {"server_time": "2026-12-12T00:00:00Z", "paused_at": "2026-12-10T12:00:00Z"}
        self.settings, self.seen = {"sync.resume.enabled": True}, {}
        zone = os.environ.get("TZ")
        os.environ["TZ"] = "Europe/Vilnius"  # two hours ahead in winter
        time.tzset()
        self.addCleanup(time.tzset)
        self.addCleanup(lambda: os.environ.pop("TZ") if zone is None else os.environ.update(TZ=zone))
        for patch in (
                mock.patch.object(library_snapshot, "jsonrpc_request", self.kodi), mock.patch.object(resume_sync, "jsonrpc_request", self.kodi),
                mock.patch.object(mdblist_api, "request", self.mdblist), mock.patch.object(mdblist_api, "is_limited", lambda: False),
                mock.patch.object(sync_orchestrator, "_bool_setting", lambda name, default=False: self.settings.get(name, False)),
                mock.patch.object(sync_orchestrator, "_is_full_sync_due", lambda: False),
                mock.patch.multiple(
                    sync_state, get_last_activities_seen=lambda: self.seen, set_last_activities_seen=lambda seen: setattr(self, "seen", seen),
                    set_last_sync_summary=mock.DEFAULT, set_full_sync_at=mock.DEFAULT, get_known_items=lambda category: {})):
            patch.start()
            self.addCleanup(patch.stop)

    def mdblist(self, method, endpoint, **_):
        if endpoint == "/sync/last_activities":
            return dict(self.activities)
        self.assertEqual((method, endpoint), ("GET", "/sync/playback"))
        self.asked += 1
        if isinstance(self.rows, Exception):
            raise self.rows
        return self.rows

    def kodi(self, method, params=None):
        if method == "VideoLibrary.GetMovies":
            return {"movies": self.movies}
        if method == "VideoLibrary.GetEpisodes":
            return {"episodes": self.episodes}
        if method == "VideoLibrary.GetTVShows":
            return {"tvshows": [{"tvshowid": 5, "uniqueid": {"tmdb": "1399"}}]}
        kind = "movie" if "Movie" in method else "episode"
        item = next(i for i in self.movies + self.episodes if i.get(kind + "id") == params[kind + "id"])
        if method.startswith("VideoLibrary.Get"):
            # Kodi gives the length it read from the file only along with the stream details
            length = item["runtime"] or ("streamdetails" in params["properties"] and item.get("file_length")) or 0
            return {kind + "details": dict(item, runtime=length)}
        if self.refuse:
            raise utils.JSONRPCError("refused")
        self.writes.append(params)
        item.update(params)
        return "OK"

    def pull(self, *rows):
        self.rows = list(rows)
        return resume_sync.pull(library_snapshot.build_snapshot())


class PullTests(ResumeTestCase):
    def test_only_the_resume_point_and_date_are_set(self):
        # Last played at 11:59 UTC
        self.movies, self.episodes = [movie(lastplayed="2026-12-10 13:59:00")], [episode(1), episode(2)]
        self.assertEqual(self.pull(MOVIE, EPISODE), 2)
        self.assertEqual(self.writes, [
            {"movieid": 1, "resume": {"position": 2400, "total": 6000}, "lastplayed": "2026-12-10 14:00:00"}, {"episodeid": 2, "resume": {"position": 2400, "total": 6000}, "lastplayed": "2026-12-10 14:00:00"}])

    def test_the_length_a_resume_point_has_goes_before_the_scraped_one(self):
        self.movies = [movie(resume={"position": 600, "total": 5000})]
        self.assertEqual(self.pull(MOVIE), 1)
        self.assertEqual(self.writes[0]["resume"], {"position": 2000, "total": 5000})

    def test_the_length_can_be_known_only_from_the_file(self):
        self.movies = [movie(runtime=0, file_length=5000)]
        self.assertEqual(self.pull(MOVIE), 1)
        self.assertEqual(self.writes[0]["resume"], {"position": 2000, "total": 5000})

    def test_left_alone(self):
        for reason, item, row in (
                ("watched here", {"playcount": 1}, {}),
                ("played here since", {"lastplayed": "2026-12-10 14:00:01"}, {}),
                ("this device's own pause", {"resume": {"position": 2430, "total": 6000}}, {}),
                ("unknown length", {"runtime": 0}, {}),
                ("only sampled", {}, {"progress": "2.90"}),
                ("no progress", {}, {"progress": None}),
                ("no pause time", {}, {"paused_at": None}),
                ("another title", {}, {"movie": {"ids": {"tmdb": 604}}})):
            with self.subTest(reason):
                self.movies = [movie(**item)]
                self.assertEqual((self.pull(dict(MOVIE, **row)), self.writes), (0, []))

    def test_a_file_with_several_episodes_is_left_alone(self):
        self.episodes = [episode(1, file="e"), episode(2, file="e")]
        self.assertEqual((self.pull(EPISODE), self.writes), (0, []))

    def test_an_item_kodi_refuses_to_save_does_not_fail_it(self):
        self.movies, self.refuse = [movie()], True
        self.assertEqual(self.pull(MOVIE), 0)


class WhenTests(ResumeTestCase):
    def test_the_check_asks_only_when_on_and_something_changed(self):
        self.movies, self.rows = [movie()], [MOVIE]
        self.settings = {"sync.collection.enabled": True}
        sync_orchestrator.check_activity()
        self.assertEqual(self.asked, 0)
        # Just turned on: also what was paused before
        self.settings["sync.resume.enabled"] = True
        self.assertEqual(sync_orchestrator.check_activity(), {"resume_points": 1})
        self.assertIsNone(sync_orchestrator.check_activity())
        self.activities["episode_paused_at"] = "2026-12-11T00:00:00Z"
        self.assertEqual(sync_orchestrator.check_activity(), {"resume_points": 0})
        self.assertIsNone(sync_orchestrator.check_activity())
        self.assertEqual(self.asked, 2)

    def test_when_mdblist_fails_the_sync_completes_and_the_next_check_tries_again(self):
        for answer in (mdblist_api.MDBListApiError("oops"), {}, None):
            with self.subTest(answer=answer):
                self.movies, self.rows, self.seen, self.asked = [movie()], answer, {}, 0
                self.assertEqual(sync_orchestrator.run(allow_remove=True), {"resume_points": None})
                self.assertIn("resume points failed", sync_orchestrator._summary_text({"resume_points": None}))
                sync_orchestrator.check_activity()
                self.rows = [MOVIE]
                self.assertEqual(sync_orchestrator.check_activity(), {"resume_points": 1})
                self.assertEqual(self.asked, 3)
