"""Deleting or replacing a file doesn't undo having watched or rated it:
watched and ratings mark the item missing without telling MDBList, and only an item
still in the library and cleared there is removed from MDBList.

Run from the repo root (kodistubs provides xbmc):
  uv run python -m unittest tests.test_deleted_item
"""
import json
import unittest
from unittest import mock

from resources.lib import (
    collection_sync, live_sync, main_monitor, ratings_sync, sync_orchestrator, sync_payload, sync_state, watched_sync)


def _movie(tmdb, playcount=1, rating=8, **ids):
    return {
        "dbtype": "movie", "dbid": tmdb, "title": "Movie {}".format(tmdb), "ids": dict(ids, tmdb=tmdb),
        "playcount": playcount, "lastplayed": None, "resume_position": 0.0, "userrating": rating,
        "dateadded": None, "file": "movie.mkv", "media": {},
    }


def _episode(number, playcount=1, rating=8):
    return dict(_movie(1000 + number, playcount, rating), dbtype="episode", show_ids={"tmdb": 1399}, episode_ids={},
                season=1, episode=number)


def _snapshot(*records):
    snapshot = {"movie": {}, "episode": {}, "movie_records": [], "episode_records": []}
    for record in records:
        if record["dbtype"] == "movie":
            snapshot["movie_records"].append(record)
            for provider, value in record["ids"].items():
                snapshot["movie"]["{}:{}".format(provider, value)] = record
        else:
            snapshot["episode_records"].append(record)
            snapshot["episode"]["tmdb:1399:1:{}".format(record["episode"])] = record
    return snapshot


class DeletedItemTests(unittest.TestCase):
    def setUp(self):
        self.known = {"watched": {}, "ratings": {}, "collection": {}}
        self.removals = []

        def merge(category, upserts, removed_keys=None):
            self.known[category].update(upserts or {})
            for key in removed_keys or []:
                self.known[category].pop(key, None)

        def push(endpoint, payload):
            if endpoint.endswith("/remove"):
                self.removals.append((endpoint, payload))
            return {}

        for target, name, effect in (
            (sync_state, "get_known_items", lambda category: dict(self.known[category])),
            (sync_state, "merge_known_items", merge),
            (sync_state, "update_unmatched", lambda *args, **kwargs: None),
            (sync_payload.mdblist_api, "push_sync_items", push),
        ):
            patcher = mock.patch.object(target, name, side_effect=effect)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _missing(self, category):
        return {key for key, item in self.known[category].items() if item.get("missing_since")}

    def test_items_back_from_an_offline_drive_are_not_sent_again(self):
        for module in (watched_sync, ratings_sync):
            with self.subTest(module=module.CATEGORY):
                movies = [_movie(n) for n in range(1, 13)]
                module.push(_snapshot(*movies))
                module.push(_snapshot())
                self.assertEqual(len(self._missing(module.CATEGORY)), 12)
                self.assertEqual(module.push(_snapshot(*movies))["pushed_add"], 0)
                self.assertEqual(self._missing(module.CATEGORY), set())

    def test_new_copy_that_was_never_watched_is_not_an_unwatch(self):
        for module in (watched_sync, ratings_sync):
            module.push(_snapshot(_movie(1), _movie(2)))
            module.push(_snapshot(_movie(1)))
            module.push(_snapshot(_movie(1), _movie(2, playcount=0, rating=0)), allow_remove=True)
            self.assertEqual(set(self.known[module.CATEGORY]), {"movie:tmdb:1"})
        self.assertEqual(self.removals, [])

    def test_cleared_then_deleted_before_a_trusted_run_is_still_removed(self):
        for module in (watched_sync, ratings_sync):
            with self.subTest(module=module.CATEGORY):
                self.removals.clear()
                module.push(_snapshot(_movie(1), _movie(2)))
                module.push(_snapshot(_movie(1), _movie(2, playcount=0, rating=0)))
                module.push(_snapshot(_movie(1)))
                self.assertEqual(self.removals, [])
                module.push(_snapshot(_movie(1)), allow_remove=True)
                self.assertEqual(len(self.removals), 1)

    def test_many_items_just_gone_hold_the_removal_of_the_rest(self):
        movies = [_movie(n) for n in range(1, 41)]
        watched_sync.push(_snapshot(*movies))
        left = _snapshot(_movie(1, playcount=0), *movies[1:20])
        self.assertEqual(watched_sync.push(left, allow_remove=True)["skipped_remove"], 1)
        self.assertNotIn("removal_pending", self.known["watched"]["movie:tmdb:1"])
        self.assertEqual(self.removals, [])
        # Gone for longer than an outage: deleted, and holds nothing back
        for item in self.known["watched"].values():
            if item.get("missing_since"):
                item["missing_since"] = "2020-01-01T00:00:00Z"
        self.assertEqual(watched_sync.push(left, allow_remove=True)["pushed_remove"], 1)

    def test_changed_key_is_forgotten_only_once_the_new_one_is_pushed(self):
        self.known["watched"]["movie:imdb:tt1"] = {"type": "movie", "ids": {"imdb": "tt1"}}
        with mock.patch.object(watched_sync, "_push_add", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            watched_sync.push(_snapshot(_movie(1, imdb="tt1")))
        self.assertEqual(set(self.known["watched"]), {"movie:imdb:tt1"})

    def test_corrected_match_removes_the_old_title_only_if_mdblist_took_it_for_another(self):
        # MDBList identifies a title by its IMDb id before its TMDb id
        for old_imdb, removals in (("tt1", 0), ("tt9", 1)):
            with self.subTest(old_imdb=old_imdb):
                self.removals.clear()
                self.known["watched"] = {
                    "movie:tmdb:9": {"type": "movie", "ids": {"tmdb": 9, "imdb": old_imdb, "tvdb": 5}}}
                watched_sync.push(_snapshot(_movie(1, imdb="tt1", tvdb=5)), allow_remove=True)
                self.assertEqual(len(self.removals), removals)

    def test_deleted_items_are_marked_missing_without_a_removal(self):
        for module in (watched_sync, ratings_sync):
            for allow_remove in (True, False):
                with self.subTest(module=module.CATEGORY, allow_remove=allow_remove):
                    self.known[module.CATEGORY].clear()
                    module.push(_snapshot(_movie(1), _movie(2), _episode(1), _episode(2)))
                    self.assertEqual(len(self.known[module.CATEGORY]), 4)
                    result = module.push(_snapshot(_movie(1), _episode(1)), allow_remove=allow_remove)
                    self.assertEqual(result, {"pushed_add": 0, "pushed_remove": 0, "skipped_remove": 0})
                    self.assertEqual(self._missing(module.CATEGORY), {"movie:tmdb:2", "episode:tmdb:1399:1:2"})
        self.assertEqual(self.removals, [])

    def test_cleared_item_still_in_the_library_is_removed(self):
        for module in (watched_sync, ratings_sync):
            with self.subTest(module=module.CATEGORY):
                self.removals.clear()
                module.push(_snapshot(_movie(1), _movie(2)))
                module.push(_snapshot(_movie(2, playcount=0, rating=0)), allow_remove=True)
                self.assertEqual([payload for _, payload in self.removals], [{"movies": [{"ids": {"tmdb": 2}}]}])

    def test_deleted_one_at_a_time(self):
        movies = [_movie(n) for n in range(1, 41)]
        watched_sync.push(_snapshot(*movies))
        for left in range(39, 9, -1):
            watched_sync.push(_snapshot(*movies[:left]), allow_remove=True)
        self.assertEqual(self.removals, [])

    def test_title_that_gains_a_tmdb_id_is_not_removed(self):
        # The new id changes its key (Jellyfin issue #8)
        for module in (watched_sync, ratings_sync, collection_sync):
            with self.subTest(module=module.CATEGORY):
                self.known[module.CATEGORY]["movie:imdb:tt1"] = {"type": "movie", "ids": {"imdb": "tt1"}}
                module.push(_snapshot(_movie(1, imdb="tt1")), allow_remove=True)
                self.assertEqual(self.removals, [])
                self.assertEqual(set(self.known[module.CATEGORY]), {"movie:tmdb:1"})

    def test_show_that_gains_a_tmdb_id_keeps_every_episode(self):
        # More episodes than the removal limit lets through
        records = [dict(_episode(n), show_ids={"tvdb": 7, "tmdb": 1399}) for n in range(1, 41)]
        snapshot = _snapshot(*records)
        for record in records:
            snapshot["episode"]["tvdb:7:1:{}".format(record["episode"])] = record
        for module in (watched_sync, ratings_sync, collection_sync):
            with self.subTest(module=module.CATEGORY):
                for n in range(1, 41):
                    self.known[module.CATEGORY]["episode:tvdb:7:1:{}".format(n)] = {
                        "type": "episode", "show_ids": {"tvdb": 7}, "season": 1, "episode": n}
                result = module.push(snapshot, allow_remove=True)
                self.assertEqual(result, {"pushed_add": 40, "pushed_remove": 0, "skipped_remove": 0})
                self.assertEqual(self.removals, [])
                self.assertEqual(set(self.known[module.CATEGORY]),
                                 {"episode:tmdb:1399:1:{}".format(n) for n in range(1, 41)})

    def test_most_of_the_library_missing_removes_nothing(self):
        movies = [_movie(n) for n in range(1, 41)]
        watched_sync.push(_snapshot(*movies))
        watched_sync.push(_snapshot(movies[0]), allow_remove=True)
        self.assertEqual(self.removals, [])
        self.assertEqual(len(self.known["watched"]), 40)

    def test_collection_still_removes_deleted_items(self):
        collection_sync.push(_snapshot(_movie(1), _movie(2)))
        collection_sync.push(_snapshot(_movie(1)), allow_remove=True)
        self.assertEqual(len(self.removals), 1)

    def test_file_added_unwatched_is_not_an_unwatch(self):
        for module in (watched_sync, ratings_sync):
            with self.subTest(module=module.CATEGORY):
                module.push(_snapshot(_movie(1)))
                self.assertEqual(module.push_single(_movie(1, playcount=0, rating=0), added=True), {})
                self.assertEqual(self.removals, [])
                self.assertEqual(self.known[module.CATEGORY], {})

    def test_file_replaced_while_a_sync_runs_is_not_an_unwatch(self):
        # Never seen missing, and its notification finds the lock held
        replaced = dict(_movie(1, playcount=0, rating=0), dbid=99)
        with mock.patch.object(live_sync, "_bool_setting", return_value=True), sync_orchestrator.try_lock():
            live_sync.handle_library_update("movie", 99, added=True)
        for module in (watched_sync, ratings_sync):
            with self.subTest(module=module.CATEGORY):
                module.push(_snapshot(_movie(1), _movie(2)))
                # Not in the library as this run read it: stays noted
                sync_orchestrator._forget_replaced(module.CATEGORY, _snapshot(_movie(2)))
                self.assertEqual(len(self.known[module.CATEGORY]), 2)
                snapshot = _snapshot(replaced, _movie(2))
                sync_orchestrator._forget_replaced(module.CATEGORY, snapshot)
                module.push(snapshot, allow_remove=True)
                self.assertEqual(set(self.known[module.CATEGORY]), {"movie:tmdb:2"})
                self.assertEqual(sync_orchestrator._added[module.CATEGORY], set())
        self.assertEqual(self.removals, [])

    def test_unwatching_live_still_removes(self):
        for module in (watched_sync, ratings_sync):
            module.push(_snapshot(_movie(1)))
            self.assertEqual(module.push_single(_movie(1, playcount=0, rating=0)), {"pushed_remove": 1})
        self.assertEqual([endpoint for endpoint, _ in self.removals], ["/sync/watched/remove", "/sync/ratings/remove"])

    def test_monitor_passes_kodis_added_flag(self):
        for data, added in (({"added": True}, True), ({}, False)):
            with mock.patch.object(main_monitor.live_sync, "handle_library_update") as handle:
                main_monitor.MainMonitor._handle_video_library_update(
                    mock.Mock(), json.dumps(dict(data, item={"type": "movie", "id": 5})))
            handle.assert_called_once_with("movie", 5, added=added)


if __name__ == "__main__":
    unittest.main()
