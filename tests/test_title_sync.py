"""What sync_scenarios.json can't express: what Kodi says and does, changes made
while a sync runs, a sync that fails partway, state left by older versions, and
random edits on both sides.

Run from the repo root (kodistubs provides xbmc):
  uv run python -m unittest tests.test_title_sync

SYNC_STORIES sets how many random stories are told, 1000 by default.
"""
import contextlib
import datetime
import json
import multiprocessing
import os
import random
import tempfile
import time
from unittest import mock

from resources.lib import (
    collection_sync, library_snapshot, live_sync, main_monitor, mdblist_api, oauth, player_monitor, sync_core, sync_orchestrator,
    sync_state, title_sync, utils, watchlist_context)
from tests.test_sync_scenarios import FakeKodi, SyncTestCase

is_full_sync_due = sync_orchestrator._is_full_sync_due

W1, W2, W3 = "2026-11-01T20:00:00Z", "2026-11-20T20:00:00Z", "2026-11-30T20:00:00Z"
FIELDS = {"watched": "watched", "ratings": "rating"}


def seen(category):
    return sync_state.get_titles_state(category)[0]


def queue(category):
    return sync_state.get_titles_state(category)[1]


def notify(world, name, **data):
    """Kodi's VideoLibrary.OnUpdate for an item, to the real monitor."""
    item = world.kodi.items[name]
    monitor = mock.Mock(_bool_setting=lambda *args: True)
    main_monitor.MainMonitor._handle_video_library_update(monitor, json.dumps(dict(data, item={"type": item["type"], "id": item["dbid"]})))


def wait_for_worker():
    deadline = time.monotonic() + 10
    while live_sync._running and time.monotonic() < deadline:
        time.sleep(0)
    assert not live_sync._running


class ResumePointTests(SyncTestCase):
    def test_a_title_finished_elsewhere_has_nothing_left_to_continue(self):
        for played, left in ((W1, None), (W3, W3)):  # before the watch, and since
            with self.subTest(played=played), self.world() as world:
                world.add("a", resume=played)
                world.change("matrix", "watched", W2)
                world.sync()
                self.assertTrue(world.kodi.items["a"]["watched"])
                self.assertEqual(world.kodi.items["a"]["resume"], left)


class DuringSyncTests(SyncTestCase):
    def test_a_change_made_during_a_sync_is_kept_and_sent_on_the_next(self):
        for field, change, remote, sent in (("watched", W3, W2, "watch matrix"), ("watched", None, W2, "unwatch matrix"),
                                            ("rating", 10, 3, "rate matrix")):
            with self.subTest(field=field, change=change), self.world() as world:
                world.add("a", watched=W1, rating=8)
                world.sync()
                world.change("matrix", field, remote)
                world.mdblist.on_read = lambda: world.kodi.update({"a": {field: change}})
                self.assertEqual(world.sync(), [])
                self.assertEqual(world.kodi.items["a"][field], change)
                world.mdblist.on_read = None
                if change is None:
                    world.watched_event("a")  # it waited for the sync
                    self.assertEqual(world.mdblist.sent, [sent])
                    world.sync()
                else:
                    self.assertEqual(world.sync(), [sent])
                self.assertEqual((world.mdblist.state["matrix"][field], world.kodi.items["a"][field]), (change, change))

    def test_an_item_deleted_during_a_sync_does_not_fail_it(self):
        with self.world() as world:
            world.add("a", watched=W1)
            world.add("b", "heat")
            world.sync()
            world.change("matrix", "watched", W2)
            world.change("heat", "watched", W2)
            world.mdblist.on_read = lambda: world.kodi.items.pop("a", None)
            world.sync()
            self.assertEqual(world.kodi.items["b"]["watched"], W2)

    def test_a_sync_that_ends_after_a_disconnect_leaves_nothing_behind(self):
        with self.world() as world:
            world.add("a", watched=W1)
            world.sync()
            world.mdblist.on_read = sync_state.reset_all
            self.assertIsNone(sync_orchestrator.run())
            self.assertEqual((seen("watched"), queue("watched")), ({}, {}))


class SendingTests(SyncTestCase):
    def test_partial_write_retries_only_the_rejected_movie_once(self):
        reply = {"errors": [{"type": "movie", "ids": {"tmdb": 2}, "error": "Movie not found"}]}
        with self.world(), mock.patch.object(mdblist_api, "push_sync_items", return_value=reply) as push:
            engine = title_sync._sync("ratings")
            changes = [engine.queue_rating({"type": "movie", "ids": {"tmdb": str(i)}, "episode_ids": {}}, 8, W1)
                       for i in (1, 2)]
            engine.send(changes)
            pending = list(queue("ratings").values())
            self.assertEqual([change["ids"] for change in pending], [{"tmdb": "2"}])
            title_sync._sync("ratings").send(pending)
            self.assertEqual(push.call_args.args[1]["movies"], [{"ids": {"tmdb": "2"}, "rating": 8}])
            self.assertFalse(queue("ratings"))

    def test_collection_remembers_only_accepted_writes(self):
        items = [{"type": "movie", "ids": {"tmdb": n}, "collected_at": W1} for n in (1, 2)]
        reply = {"errors": [{"field": "resolution", "ids": {"tmdb": 1}}, {"type": "movie", "ids": {"tmdb": 2}}]}
        with self.world(collection=True), mock.patch.object(mdblist_api, "push_sync_items", return_value=reply) as push:
            payload = title_sync.sync_payload
            self.assertEqual(payload.push_items("collection", "/sync/collection", "collected_at", items), 1)
            self.assertEqual(list(sync_state.get_known_items("collection")), ["movie:tmdb:1"])
            push.return_value = {"errors": [{"type": "movie", "ids": {"tmdb": 1}}]}
            self.assertEqual(payload.push_items_remove("collection", "/sync/collection/remove", items[:1]), 1)
            self.assertEqual(list(sync_state.get_known_items("collection")), ["movie:tmdb:1"])

    def test_a_rejected_collection_item_is_tried_again_only_by_a_trusted_run(self):
        movie = {"type": "movie", "ids": {"imdb": "tt2", "tmdb": 2}, "collected_at": W1}
        record = {"dbtype": "movie", "ids": movie["ids"]}
        reply = {"errors": [{"type": "movie", "ids": {"tmdb": 2}}]}
        payload = title_sync.sync_payload

        def run(allow_remove):
            payload.diff_and_reconcile(
                "collection", {"movie:tmdb:2": movie}, collection_sync._push_add, collection_sync._push_remove,
                allow_remove=allow_remove, find_in_library=lambda item: record)
            return list(sync_state.get_known_items("collection"))

        with self.world(collection=True), \
                mock.patch.object(mdblist_api, "push_sync_items", return_value=reply) as push:
            sync_state.merge_known_items("collection", {"movie:imdb:tt2": {"type": "movie", "ids": {"imdb": "tt2"}}})
            self.assertEqual(run(False), ["movie:imdb:tt2"])
            self.assertEqual(run(False), ["movie:imdb:tt2"])
            self.assertEqual(push.call_count, 1)
            run(True)
            self.assertEqual(push.call_count, 2)
            # MDBList knows it now
            push.return_value = {}
            self.assertEqual(run(False), ["movie:imdb:tt2"])
            self.assertEqual(run(True), ["movie:tmdb:2"])
            self.assertEqual(push.call_count, 3)

    def test_a_rejected_rating_that_cannot_be_recorded_is_only_logged(self):
        title = {"type": "movie", "ids": {"tmdb": 2}, "episode_ids": {}}
        reply = {"errors": [{"type": "movie", "ids": title["ids"]}]}
        with self.world(), mock.patch.object(mdblist_api, "push_sync_items", return_value=reply), \
                mock.patch.object(sync_state, "save_titles_state", side_effect=[None, sync_state.SyncStateError("disk full")]) as save:
            self.assertFalse(title_sync.rate(title, 8, True))
            self.assertEqual(save.call_count, 2)

    def test_missing_episode_only_rejects_its_number(self):
        batch = [{"show_ids": {"tmdb": 42}, "season": 2, "episode": n} for n in (3, 4)]
        reply = {"not_found": {"episodes": [{"show": {"ids": {"tmdb": 42}}, "season": 2, "number": 3}]}}
        self.assertEqual(title_sync.sync_payload.rejected_items(reply, batch), batch[:1])

    def test_prompt_reports_a_rejected_rating(self):
        title = {"type": "movie", "ids": {"tmdb": 2}, "episode_ids": {}}
        reply = {"not_found": {"movies": [{"ids": title["ids"]}]}}
        with self.world(), mock.patch.object(mdblist_api, "push_sync_items", return_value=reply):
            self.assertFalse(title_sync.rate(title, 8, True))
            self.assertTrue(queue("ratings"))
            with self.assertRaises(mdblist_api.MDBListApiError):
                title_sync.rate(title, 8, False)

    def test_what_was_sent_before_a_failure_is_not_sent_again(self):
        with self.world() as world:
            world.add("a", watched=W1)
            world.add("e", "s1e1", W1)
            world.mdblist.fails = lambda payload: "shows" in payload
            self.assertEqual(world.sync(), ["watch matrix"])
            world.mdblist.fails = lambda payload: False
            self.assertEqual(world.sync(), ["watch s1e1"])

    def test_a_send_that_fails_does_not_hold_back_what_mdblist_has(self):
        with self.world() as world:
            world.add("a", watched=W1)
            world.add("b", "heat")
            world.sync()
            world.kodi.update({"a": {"watched": W2}})
            world.change("heat", "watched", W3)
            with world.offline():
                self.assertEqual(world.sync(), [])
            self.assertEqual(world.kodi.items["b"]["watched"], W3)
            self.assertEqual(world.sync(), ["watch matrix"])

    def test_an_episode_is_sent_with_its_own_ids(self):
        with self.world() as world:
            world.add("e", "s1e1", W1, 9, ids={"tvdb": 81189}, episode_ids={"tvdb": 349232}, season=7, episode=3)
            world.sync()
            self.assertEqual(world.mdblist.state["s1e1"], {"watched": W1, "rating": 9})

    def test_a_movie_with_only_a_tvdb_id_is_synced_but_not_scrobbled(self):
        with self.world(), mock.patch.object(mdblist_api, "push_sync_items", return_value={}) as push:
            title_sync.rate({"type": "movie", "ids": {"tvdb": 169}, "season": None, "episode": None, "episode_ids": {}}, 8, False)
            push.assert_called_once_with("/sync/ratings", {"movies": [{"ids": {"tvdb": 169}, "rating": 8}]})
            record = library_snapshot.movie_record({"movieid": 1, "uniqueid": {"tvdb": "169"}})
            self.assertEqual(sync_core.title_key({"type": "movie", "ids": record["ids"]}), "movie:tvdb:169")
            player = player_monitor.PlayerMonitor()
            player.video_info, player.total_time, player.current_time = {"type": "movie", "uniqueid": {"tvdb": "169"}, "title": "T"}, 6000, 60
            self.assertIsNone(player.build_payload("start"))
            player.video_info["uniqueid"]["tmdb"] = "603"
            self.assertEqual(player.build_payload("start")["movie"]["ids"], {"tmdb": 603})

    def test_the_collection_follows_the_library(self):
        with self.world(collection=True) as world:
            world.add("a", ids={"imdb": "tt0133093"})
            world.add("b", "heat")
            sync_orchestrator.run(allow_remove=True)
            world.kodi.update({"a": {"ids": {"imdb": "tt0133093", "tmdb": 603}}})
            world.mdblist.sent.clear()
            sync_orchestrator.run(allow_remove=True)
            self.assertEqual(world.mdblist.sent, ["collect 1"])  # under its new key, not removed
            world.kodi.update({"b": None})
            world.mdblist.sent.clear()
            sync_orchestrator.run()
            self.assertEqual(world.mdblist.sent, [])
            sync_orchestrator.run(allow_remove=True)
            self.assertEqual(world.mdblist.sent, ["uncollect 1"])

    def test_the_activity_check_sends_what_could_not_be_sent(self):
        with self.world() as world:
            world.add("a", watched=W1)
            world.sync()
            world.sync(sync_orchestrator.check_activity)
            world.kodi.update({"a": {"watched": None}})
            with world.offline():
                world.watched_event("a")
            self.assertEqual(world.sync(sync_orchestrator.check_activity), ["unwatch matrix"])
            self.assertEqual(queue("watched"), {})
            world.sync(sync_orchestrator.check_activity)  # reports our own unwatch
            with mock.patch.object(library_snapshot, "build_snapshot", side_effect=AssertionError("nothing is new")):
                world.sync(sync_orchestrator.check_activity)


class KodiEventTests(SyncTestCase):
    def test_a_playcount_is_sent_right_away(self):
        with self.world() as world:
            world.add("a")
            world.add("b", "heat", rating=5)
            world.sync()
            for value, sent in ((W3, ["watch matrix"]), (None, ["unwatch matrix"])):
                world.mdblist.sent.clear()
                world.time += datetime.timedelta(minutes=1)
                world.kodi.update({"a": {"watched": value}})
                notify(world, "a", playcount=1 if value else 0)
                wait_for_worker()
                self.assertEqual(world.mdblist.sent, sent)
            self.assertEqual(world.sync(), [])

    def test_other_notifications_do_nothing(self):
        for data in ({}, {"added": True}, {"added": True, "playcount": 1}, {"transaction": True}):
            with self.subTest(data), self.world() as world, mock.patch.object(live_sync, "handle_playcount") as handle:
                world.add("a", watched=W1)
                notify(world, "a", **data)
                handle.assert_not_called()

    def test_the_syncs_own_changes_are_not_sent_back(self):
        with self.world() as world:
            world.add("a", watched=W1)
            world.add("b", "heat")
            world.sync()
            world.change("matrix", "watched", None)
            world.change("heat", "watched", W3)
            world.sync()
            world.mdblist.writes = 0
            for name, playcount in (("a", 0), ("b", 1)):
                notify(world, name, playcount=playcount)
            wait_for_worker()
            self.assertEqual((world.mdblist.writes, queue("watched")), (0, {}))

    def test_a_change_kodi_has_not_saved_yet_is_waited_for(self):
        with self.world() as world:
            world.add("a", watched=W1)
            world.sync()
            world.mdblist.sent.clear()
            waits = []

            def wait(seconds):
                if seconds == live_sync.GATHER_SECONDS:
                    waits.append(seconds)
                if len(waits) == 50 and world.kodi.items["a"]["watched"]:
                    sync_orchestrator.run()  # it changes nothing about it
                    world.kodi.update({"a": {"watched": None}})
                    sync_orchestrator.run()
            with mock.patch.object(live_sync.xbmc.Monitor(), "waitForAbort", wait):
                notify(world, "a", playcount=0)
                wait_for_worker()
            self.assertEqual((world.mdblist.sent, len(waits)), (["unwatch matrix"], 51))

    def test_a_change_that_never_shows_is_given_up(self):
        with self.world() as world:
            world.add("a", watched=W1)
            world.add("b", "heat")
            world.sync()
            world.mdblist.sent.clear()
            notify(world, "a", playcount=0)
            world.kodi.update({"b": {"watched": W3}})
            notify(world, "b", playcount=1)
            wait_for_worker()
            self.assertEqual((world.mdblist.sent, queue("watched")), (["watch heat"], {}))

    def test_closing_kodi_ends_the_wait_and_sends_what_is_saved(self):
        with self.world() as world:
            world.add("a", watched=W1)
            world.add("b", "heat", W1)
            world.sync()
            world.mdblist.sent.clear()
            waits = []

            def wait(seconds):
                waits.append(seconds)
                if len(waits) == 1:  # a second one while it waits; Kodi never saves the first
                    world.kodi.update({"b": {"watched": None}})
                    notify(world, "b", playcount=0)
                return len(waits) > 1
            with mock.patch.object(live_sync.xbmc.Monitor(), "waitForAbort", wait):
                notify(world, "a", playcount=0)
                wait_for_worker()
            self.assertEqual((world.mdblist.sent, len(waits)), (["unwatch heat"], 3))

    def test_changes_are_sent_in_the_order_they_were_made(self):
        # The first one is saved last
        with self.world() as world:
            world.add("a", watched=W1)
            world.add("b", watched=W1)
            world.sync()
            now = world.now()
            world.kodi.update({"b": {"watched": now}})
            changes = {("movie", world.kodi.items[name]["dbid"]): (playcount, now[:19], 0) for name, playcount in (("a", 0), ("b", 1))}
            self.assertEqual(live_sync.push(changes), changes)
            world.kodi.update({"a": {"watched": None}})
            self.assertEqual(live_sync.push(changes), {})
            world.sync()
            self.assertEqual([world.kodi.items[n]["watched"] for n in "ab"] + [world.mdblist.state["matrix"]["watched"]], [now] * 3)

    def test_an_unwatch_the_sync_saw_first_is_still_sent(self):
        with self.world() as world:
            world.add("a", watched=W1)
            world.sync()
            world.kodi.update({"a": {"watched": None}})
            self.assertEqual(world.sync(), [])
            world.watched_event("a")
            self.assertEqual(world.mdblist.sent, ["unwatch matrix"])
            self.assertEqual(world.sync(), [])
            self.assertIsNone(world.kodi.items["a"]["watched"])

    def test_a_change_is_not_lost_when_the_state_cannot_be_saved(self):
        with self.world() as world:
            world.add("a", watched=W1)
            world.sync()
            world.mdblist.sent.clear()
            world.kodi.update({"a": {"watched": None}})
            real, failures = sync_state._write, [sync_state.SyncStateError("locked")] * 3
            with mock.patch.object(sync_state, "_write", side_effect=lambda data: real(data) if not failures else mock.Mock(side_effect=failures.pop())()):
                notify(world, "a", playcount=0)
                wait_for_worker()
            self.assertEqual(world.mdblist.sent, ["unwatch matrix"])

    def test_nothing_is_kept_without_an_account(self):
        with self.world() as world:
            world.add("a")
            world.connected = False
            for value in (W3, None):
                world.kodi.update({"a": {"watched": value}})
                world.watched_event("a")
            world.connected = True
            world.mdblist.change("matrix", "watched", W1)
            self.assertEqual(world.sync(), [])
            self.assertEqual(world.kodi.items["a"]["watched"], W1)

    def test_a_whole_show_is_one_request(self):
        with self.world() as world:
            world.add("a", "s1e1")
            world.add("b", "s1e2")
            world.sync()
            world.mdblist.writes = 0
            for name in "ab":
                world.kodi.update({name: {"watched": W3}})
            world.mdblist.sent.clear()
            world.watched_event("a", "b")
            self.assertEqual((sorted(world.mdblist.sent), world.mdblist.writes), (["watch s1e1", "watch s1e2"], 1))

    def test_both_episodes_of_a_file_are_sent(self):
        for value, verb in ((W3, "watch"), (None, "unwatch")):
            with self.subTest(verb), self.world() as world:
                for name in ("s1e1", "s1e2"):
                    world.add(name, name, W1, file="both")
                world.sync()
                world.mdblist.sent.clear()
                world.kodi.set_watched("s1e1", value)
                world.watched_event("s1e1")
                self.assertEqual(sorted(world.mdblist.sent), [verb + " s1e1", verb + " s1e2"])
                self.assertEqual(world.sync(), [])

    def test_an_item_deleted_since_does_not_hold_back_the_others(self):
        with self.world() as world:
            world.add("a")
            world.add("b", "heat", W3)
            world.add("e", "s1e1")
            gone = [("movie", world.kodi.items["a"]["dbid"]), ("episode", world.kodi.items["e"]["dbid"])]
            world.kodi.update({"a": None, "e": None})
            changes = {key: (1, world.now()[:19], 0) for key in gone + [("movie", world.kodi.items["b"]["dbid"])]}
            live_sync.push(changes)
            self.assertEqual(world.mdblist.sent, ["watch heat"])

    def test_the_worker_goes_on_after_a_failure(self):
        with self.world() as world:
            world.add("a", watched=W3)
            with mock.patch.object(live_sync, "push", side_effect=[OSError("unexpected"), {}, {}]) as push:
                for count in (2, 3):
                    notify(world, "a", playcount=1)
                    wait_for_worker()
                    self.assertEqual(push.call_count, count)

    def ratings(self, world):
        return world.kodi.items["a"]["rating"], world.mdblist.state["matrix"]["rating"]

    def test_a_rating_lost_in_kodi_comes_back(self):
        """Cleared there, or lost by a refresh: Kodi doesn't say which."""
        for run in (sync_orchestrator.check_ratings_local, sync_orchestrator.run):
            with self.subTest(run.__name__), self.world() as world:
                world.add("a", watched=W1, rating=8)
                world.add("e", "s1e1", W1, 6, episode_ids={"tvdb": 349232})
                world.sync()
                world.sync()
                for name in "ae":
                    world.kodi.refresh(name)
                self.assertEqual(world.sync(run), [])
                self.assertEqual([world.kodi.items[name]["rating"] for name in "ae"], [8, 6])
                world.mdblist.asked.clear()
                world.sync()
                self.assertEqual(world.mdblist.asked, [])

    def test_a_lost_rating_comes_back_after_a_failure(self):
        for refused in (True, False):
            with self.subTest(refused=refused), self.world() as world:
                world.add("a", rating=8)
                world.sync()
                world.kodi.refresh("a")
                if refused:
                    world.kodi.refuse = ["a"]
                    world.sync()
                    world.kodi.refuse = ()
                else:
                    with mock.patch.object(world.mdblist, "request", side_effect=mdblist_api.MDBListApiError("down")):
                        world.sync()
                world.sync()
                self.assertEqual(self.ratings(world), (8, 8))

    def test_a_rating_changed_after_it_was_lost_is_sent(self):
        with self.world() as world:
            world.add("a", rating=8)
            world.sync()
            world.kodi.update({"a": {"rating": None}})
            world.mdblist.on_read = lambda: world.kodi.update({"a": {"rating": 9}})
            world.sync()
            world.mdblist.on_read = lambda: None
            world.sync()
            self.assertEqual(self.ratings(world), (9, 9))

    def test_a_rating_removed_on_mdblist_does_not_come_back(self):
        with self.world() as world:
            world.add("a", rating=8)
            world.sync()
            world.sync()
            world.change("matrix", "rating", None)
            world.kodi.refresh("a")
            for run in (sync_orchestrator.run, sync_orchestrator.check_ratings_local, sync_orchestrator.run):
                self.assertEqual(world.sync(run), [])
            self.assertEqual(self.ratings(world), (None, None))


class DailySyncTests(SyncTestCase):
    @contextlib.contextmanager
    def daily_world(self):
        """Its clock is self.clock, at first a day after the last full sync."""
        self.clock = 1000000.0
        with self.world(collection=True) as world, mock.patch.object(sync_orchestrator, "_is_full_sync_due", is_full_sync_due), \
                mock.patch.object(sync_orchestrator.time, "time", lambda: self.clock):
            world.add("a")
            world.add("b", "heat")
            sync_orchestrator.run(allow_remove=True)
            world.kodi.update({"b": None})
            self.clock += 24 * 3600
            yield world

    def test_the_check_does_the_full_sync_once_a_day(self):
        with self.daily_world() as world:
            self.clock -= 60
            self.assertEqual(world.sync(sync_orchestrator.check_activity), [])
            self.clock += 60
            self.assertEqual(world.sync(sync_orchestrator.check_activity), ["uncollect 1"])
            world.kodi.update({"a": None})
            world.add("c", "s1e1")
            self.clock += 600
            self.assertEqual(world.sync(sync_orchestrator.check_activity), [])

    def test_a_scan_does_not_count_as_the_daily_sync(self):
        with self.daily_world() as world:
            self.assertEqual(world.sync(sync_orchestrator.run), [])
            self.assertEqual(world.sync(sync_orchestrator.check_activity), ["uncollect 1"])

    def test_one_that_cannot_run_is_done_by_the_next_check(self):
        with self.daily_world() as world:
            with sync_orchestrator.try_lock():
                self.assertEqual(world.sync(sync_orchestrator.check_activity), [])
            with mock.patch.object(mdblist_api, "is_limited", return_value=True):
                self.assertEqual(world.sync(sync_orchestrator.check_activity), [])
            with world.offline():
                self.assertEqual(world.sync(sync_orchestrator.check_activity), [])
            self.assertEqual(world.sync(sync_orchestrator.check_activity), ["uncollect 1"])

    def test_a_clock_that_was_ahead_does_not_stop_it(self):
        with self.daily_world() as world:
            self.clock -= 10 * 24 * 3600
            self.assertEqual(world.sync(sync_orchestrator.check_activity), ["uncollect 1"])

    def test_sync_now_says_when_a_sync_is_already_running(self):
        with self.world(), mock.patch.object(sync_orchestrator, "_notify") as said, sync_orchestrator.try_lock():
            sync_orchestrator.run()
            said.assert_not_called()
            sync_orchestrator.run(notify=True)
            said.assert_called_once_with("A sync is already running")


class ConnectedTests(SyncTestCase):
    def test_a_login_that_cannot_be_read_is_still_one(self):
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(oauth, "_token_path", return_value=os.path.join(directory, "tokens.json")), \
                mock.patch.object(mdblist_api, "get_string_setting", return_value="") as apikey:
            self.assertFalse(mdblist_api.is_connected())
            open(oauth._token_path(), "w").close()
            self.assertTrue(mdblist_api.is_connected())
            oauth.clear_tokens()
            self.assertFalse(mdblist_api.is_connected())
            apikey.return_value = "key"
            self.assertTrue(mdblist_api.is_connected())


class WatchlistTests(SyncTestCase):
    def test_a_movies_tvdb_id_is_sent_only_without_a_better_one(self):
        for ids, sent in (({"tmdb": 603, "tvdb": 169}, {"tmdb": 603}), ({"tvdb": 169, "kitsu": 5}, {"tvdb": 169, "kitsu": 5})):
            with mock.patch.object(watchlist_context, "bool_setting", return_value=True), \
                    mock.patch.object(watchlist_context, "notify"), \
                    mock.patch.object(watchlist_context, "selected_item_ids", return_value=("movie", "T", ids)), \
                    mock.patch.object(watchlist_context, "modify_watchlist") as modify:
                watchlist_context.run()
            modify.assert_called_once_with("add", "movie", sent)


class RatingTests(SyncTestCase):
    MATRIX = {"type": "movie", "ids": {"tmdb": "603"}, "season": None, "episode": None, "episode_ids": {}}

    def test_the_ratings_check_asks_mdblist_only_when_a_rating_changed(self):
        with self.world() as world:
            world.add("a", rating=8)
            self.assertIsNone(sync_orchestrator.check_ratings_local())
            world.sync()
            with mock.patch.object(world.mdblist, "request", side_effect=AssertionError("asked")):
                self.assertIsNone(sync_orchestrator.check_ratings_local())
            world.kodi.update({"a": {"rating": 9}})
            self.assertEqual(world.sync(sync_orchestrator.check_ratings_local), ["rate matrix"])
            self.assertEqual(world.sync(sync_orchestrator.check_ratings_local), [])

    def test_a_prompted_rating_for_a_title_outside_the_library(self):
        with self.world() as world:
            world.add("b", "heat")
            world.sync()
            self.assertTrue(title_sync.rate(self.MATRIX, 7, True))
            self.assertEqual((world.mdblist.state["matrix"]["rating"], queue("ratings")), (7, {}))
            self.assertEqual(world.sync(), [])

    def test_a_prompted_rating_that_cannot_be_sent_is_by_the_next_sync(self):
        for send in (True, False):
            with self.subTest(send=send), self.world() as world:
                world.add("a", rating=5)
                world.sync()
                world.time += datetime.timedelta(minutes=1)
                world.kodi.update({"a": {"rating": 7}})
                with world.offline():
                    self.assertFalse(title_sync.rate(self.MATRIX, 7, True, send=send))
                self.assertEqual(world.sync(), ["rate matrix"])
                self.assertEqual(world.mdblist.state["matrix"]["rating"], 7)

    def test_without_ratings_sync_a_prompted_rating_is_sent_or_fails(self):
        with self.world() as world:
            with world.offline(), self.assertRaises(mdblist_api.MDBListApiError):
                title_sync.rate(self.MATRIX, 7, False)
            self.assertTrue(title_sync.rate(self.MATRIX, 7, False))
            self.assertEqual((world.mdblist.state["matrix"]["rating"], queue("ratings")), (7, {}))

    def test_the_prompt_sends_the_episode_that_was_played(self):
        cases = (
            ({"uniqueid": {"tvdb": "349232"}, "tvshow": {"uniqueid": {"tmdb": "1396"}}}, "s1e1"),
            ({"uniqueid": {"tvdb": "4639459"}, "tvshow": {"uniqueid": {"tmdb": "1396"}}}, "s5e9"),  # numbered differently
        )
        for info, title in cases:
            with self.subTest(title), self.world() as world:
                player = player_monitor.PlayerMonitor()
                player.video_info = dict(info, type="episode", season=1, episode=1)
                with mock.patch.object(player, "get_bool_setting", return_value=True):
                    self.assertTrue(player.save_mdblist_rating(9))
                self.assertEqual(world.mdblist.state[title]["rating"], 9)

    def test_the_prompt_says_when_mdblist_cannot_look_a_title_up(self):
        with self.world() as world:
            player = player_monitor.PlayerMonitor()
            player.video_info = {"type": "movie", "uniqueid": {"kitsu": "5"}, "title": "T"}
            with mock.patch.object(player, "get_bool_setting", return_value=True):
                self.assertFalse(player.save_mdblist_rating(9))
            self.assertEqual((player.rating_save_error, world.mdblist.writes), ("no supported IDs for MDBList", 0))

    def test_the_prompt_during_a_sync_leaves_the_rating_to_the_next(self):
        with self.world() as world:
            world.add("a")
            world.sync()
            player = player_monitor.PlayerMonitor()
            player.video_info = {"type": "movie", "uniqueid": {"tmdb": "603"}, "title": "T"}
            with mock.patch.object(player, "get_bool_setting", return_value=True), sync_orchestrator.wait_lock():
                self.assertTrue(player.save_mdblist_rating(9))
            self.assertTrue(player.rating_sent_later)
            self.assertEqual(world.sync(sync_orchestrator.check_activity), ["rate matrix"])
            self.assertEqual(world.kodi.items["a"]["rating"], 9)


class EdgeCaseTests(SyncTestCase):
    def test_titles_sharing_one_id_but_not_another_have_their_own_entries(self):
        # MDBList goes by the IMDb id first, or the TMDb id if it doesn't know
        # that: both are one title there and get the rating it has
        for other in ({"imdb": "tt0133093", "tmdb": 77}, {"imdb": "tt77", "tmdb": 603}):
            with self.subTest(other), self.world() as world:
                world.add("a", rating=5, ids={"imdb": "tt0133093", "tmdb": 603})
                world.add("b", rating=9, ids=other)
                world.sync()
                world.mdblist.writes = 0
                world.sync()
                world.sync()
                self.assertEqual(world.mdblist.writes, 0)
                self.assertEqual([world.kodi.items[n]["rating"] for n in "ab"], [9, 9])
                self.assertEqual(len(seen("ratings")), 2)

    def test_episodes_given_the_same_id_by_mistake_keep_their_own_watches(self):
        with self.world() as world:
            world.add("a", "s1e1", W1, episode_ids={"tvdb": 1})
            world.add("b", "s1e2", episode_ids={"tvdb": 1})
            self.assertEqual(world.sync(), ["watch s1e1"])
            self.assertEqual(world.sync(), [])
            self.assertIsNone(world.kodi.items["b"]["watched"])

    def test_a_title_with_only_an_id_mdblist_does_not_use_is_left_out(self):
        with self.world() as world:
            world.add("a", watched=W1, rating=8, ids={"kitsu": 5})
            world.add("b", "heat")
            world.sync()
            world.sync()
            world.watched_event("a")
            self.assertIsNone(sync_orchestrator.check_ratings_local())
            self.assertEqual(world.mdblist.writes, 0)

    def test_a_full_list_that_misses_titles_clears_nothing(self):
        with self.world() as world:
            world.add("a", watched=W1, rating=8)
            world.sync()
            world.time += datetime.timedelta(days=40)
            world.mdblist.empty = True
            self.assertEqual(world.sync(), [])
            self.assertEqual((world.kodi.items["a"]["watched"], world.kodi.items["a"]["rating"]), (W1, 8))

    def test_a_title_is_asked_about_once(self):
        with self.world() as world:
            world.add("a")
            world.sync()
            self.assertEqual(world.mdblist.asked, [])  # the first sync reads the full list
            world.add("b", "heat")
            world.sync()
            world.sync()
            self.assertEqual(world.mdblist.asked, ["movie tmdb 949"])  # for watched and rating both

    def test_scans_close_together_are_synced_together_and_none_is_missed(self):
        clock = [1000.0]
        with self.world() as world, mock.patch.object(sync_orchestrator.time, "monotonic", lambda: clock[0]), \
                mock.patch.object(sync_orchestrator, "run_async", sync_orchestrator.run), \
                mock.patch.object(sync_orchestrator, "_sync_titles", wraps=sync_orchestrator._sync_titles) as synced:
            def scan(name, title):
                world.add(name, title, watched=W1)
                sync_orchestrator.library_scanned()

            scan("a", "matrix")
            self.assertEqual(world.mdblist.sent, ["watch matrix"])
            scan("b", "heat")
            clock[0] += 590
            scan("e", "s1e1")
            sync_orchestrator.check_local()
            self.assertEqual(world.mdblist.sent, ["watch matrix"])
            clock[0] += 20
            sync_orchestrator.check_local()
            self.assertEqual(world.mdblist.sent, ["watch matrix", "watch heat", "watch s1e1"])
            clock[0] += 1000
            synced.reset_mock()
            sync_orchestrator.check_local()  # nothing scanned since
            synced.assert_not_called()

            # One that ends during a run is synced after it
            with sync_orchestrator.try_lock():
                scan("f", "s1e2")
            self.assertEqual(world.mdblist.sent[3:], [])
            sync_orchestrator.check_local()
            self.assertEqual(world.mdblist.sent[3:], ["watch s1e2"])

    def test_watched_and_ratings_share_what_one_run_reads(self):
        with self.world() as world:
            world.add("a")
            world.sync()
            # The ratings were synced later than the watches
            world.kodi.update({"a": {"rating": 4}})
            world.sync(sync_orchestrator.check_ratings_local)
            world.change("matrix", "watched", W1)
            world.change("matrix", "rating", 6)
            with mock.patch.object(world.mdblist, "request", wraps=world.mdblist.request) as request:
                world.sync(sync_orchestrator.check_activity)
            self.assertEqual([call.args[1] for call in request.call_args_list], ["/sync/last_activities", "/sync/journal"])
            self.assertEqual((world.kodi.items["a"]["watched"], world.kodi.items["a"]["rating"]), (W1, 6))

    def test_a_long_list_that_fails_halfway_changes_nothing_and_is_read_again(self):
        def paged(world, broken):
            """One title to a page, and maybe none after the first."""
            whole = world.mdblist.request

            def request(method, endpoint, params=None, **kwargs):
                reply, page = whole(method, endpoint, params, **kwargs), int((params or {}).get("cursor") or 0)
                if method == "POST" or endpoint == "/sync/last_activities":
                    return reply
                if page and broken:
                    raise mdblist_api.MDBListApiError("down", status_code=500)
                rows = [(key, row) for key, value in reply.items() for row in value]
                return dict({key: [row] for key, row in rows[page:page + 1]}, pagination={"next_cursor": str(page + 1) if page + 1 < len(rows) else None})
            # The journal's next pages are asked for by the cursor alone
            return mock.patch.object(world.mdblist, "request", lambda method, endpoint, params=None, **kwargs: request(
                method, endpoint, dict({"since": self.since}, **params) if params else params, **kwargs))

        with self.world() as world:
            for name, title in (("a", "heat"), ("b", "matrix"), ("c", "s1e1")):
                world.add(name, title, rating=8)
                world.mdblist.change(title, "rating", 8)
            # The full list, of a first sync, and then the changes since
            for rating in (8, 5):
                self.since = sync_state.get_titles_state("ratings")[2]
                for name, title in (("a", "heat"), ("b", "matrix"), ("c", "s1e1")):
                    world.kodi.update({name: {"rating": rating}})
                    world.change(title, "rating", rating)
                before = world.state()
                with paged(world, broken=True):
                    self.assertEqual(world.sync(), [])
                self.assertEqual((sync_state.get_titles_state("ratings")[2], world.state()), (self.since, before))
                # MDBList has the same already, on every page
                with paged(world, broken=False):
                    self.assertEqual(world.sync(), [])
                self.assertEqual(world.state(), before)
                self.assertNotEqual(sync_state.get_titles_state("ratings")[2], self.since)

    def test_an_older_reading_of_the_changes_gives_only_those_since(self):
        reads, entries = title_sync.Reads(), [{"action_at": "2026-12-0{}T00:00:00.5Z".format(day)} for day in (1, 2, 3)]
        with mock.patch.object(mdblist_api, "fetch_journal", return_value={"requires_full_sync": False, "entries": entries}) as fetch:
            self.assertEqual(reads.journal("2026-12-01T00:00:00Z"), entries)
            self.assertEqual(reads.journal("2026-12-02T00:00:00Z"), entries[1:])
            self.assertEqual(fetch.call_count, 1)
            reads.journal("2026-11-30T00:00:00Z")
            self.assertEqual(fetch.call_count, 2)
        # One that goes back too far says nothing about a later one
        reads = title_sync.Reads()
        with mock.patch.object(mdblist_api, "fetch_journal", side_effect=[
                {"requires_full_sync": True, "entries": []}, {"requires_full_sync": False, "entries": entries}]) as fetch:
            self.assertIsNone(reads.journal("2026-10-01T00:00:00Z"))
            self.assertIsNone(reads.journal("2026-10-01T00:00:00Z"))
            self.assertEqual(reads.journal("2026-12-03T00:00:00Z"), entries[2:])
            self.assertEqual(fetch.call_count, 2)

    def test_the_full_list_gives_an_episode_its_own_watch_not_that_of_its_numbers(self):
        # MDBList's S05E10 has nothing to tell it's another episode by
        with self.world() as world:
            world.add("b", "heat")
            world.sync()
            world.change("s1e1", "watched", W1)
            world.change("s5e10", "watched", W3)
            world.sync()
            world.add("a", "s5e10", episode_ids={"tvdb": 349232})
            with mock.patch.object(sync_core, "MAX_ASKED", 0):
                world.sync()
            self.assertEqual(world.kodi.items["a"]["watched"], W1)

    def test_a_removal_kodi_refused_for_a_new_copy_is_made_later(self):
        with self.world() as world:
            world.add("a", watched=W1, rating=8)
            world.sync()
            world.kodi.update({"a": None})
            world.add("b", watched=W1, rating=8)
            world.change("matrix", "watched", None)
            world.change("matrix", "rating", None)
            world.kodi.refuse = ["b"]
            self.assertEqual(world.sync(), [])
            world.kodi.refuse = []
            self.assertEqual(world.sync(), [])
            self.assertEqual((world.kodi.items["b"]["watched"], world.kodi.items["b"]["rating"]), (None, None))

    def test_a_library_that_reads_back_empty_misses_nothing(self):
        for run in (sync_orchestrator.run, sync_orchestrator.check_activity):
            with self.subTest(run.__name__), self.world() as world:
                world.add("a")
                world.sync()
                world.change("matrix", "watched", W3)
                world.kodi.update({"a": None})
                world.sync(run)
                world.kodi.restore("a")
                world.sync(run)
                self.assertEqual(world.kodi.items["a"]["watched"], W3)

    def test_a_change_that_replaces_a_waiting_one_reaches_other_copies(self):
        # MDBList never got the waiting one, so nothing changes there
        for before, waiting, after in ((None, W2, None), (W1, None, W3)):
            with self.subTest(after=after), self.world() as world:
                world.add("a", watched=before)
                world.add("b", watched=before)
                world.sync()
                world.kodi.update({"a": {"watched": waiting}})
                with world.offline():
                    world.watched_event("a")
                world.time += datetime.timedelta(minutes=1)
                world.kodi.update({"a": {"watched": after}})
                world.watched_event("a")
                world.sync()
                self.assertEqual([world.kodi.items[n]["watched"] for n in "ab"] + [world.mdblist.state["matrix"]["watched"]], [after] * 3)

    def test_a_corrected_episode_is_sent_without_the_old_ones_ids(self):
        with self.world() as world:
            world.add("a", "s1e1", rating=8, episode_ids={"tmdb": 62085, "tvdb": 349232})
            world.sync()
            world.kodi.update({"a": {"episode_ids": {"tvdb": 4639459}, "rating": 4}})
            world.rating_changed("a")
            self.assertEqual([world.mdblist.state[n]["rating"] for n in ("s1e1", "s5e9")], [8, 4])

    def test_a_rewatch_an_hour_later_is_sent(self):
        with self.world() as world:
            world.add("a", watched=W1)
            world.sync()
            world.kodi.update({"a": {"watched": "2026-11-01T21:00:20Z"}})
            self.assertEqual(world.sync(), [])  # what versions up to 1.3.16 saved on the other side of DST
            world.kodi.update({"a": {"watched": "2026-11-01T21:02:00Z"}})
            self.assertEqual(world.sync(), ["watch matrix"])

    def test_titles_with_contradicting_ids_stay_apart(self):
        titles = sync_core.group_titles([
            {"type": "movie", "ids": ids, "episode_ids": {}, "copies": [n]} for n, ids in enumerate((
                {"imdb": "tt1", "tmdb": 1}, {"imdb": "tt1", "tmdb": 2}, {"tmdb": 2}, {"imdb": "tt3", "tvdb": 3}, {"imdb": "tt3", "tvdb": 4}))])
        self.assertEqual([t["copies"] for t in titles], [[0], [1, 2], [3, 4]])


class PartwayTests(SyncTestCase):
    def test_a_watched_title_played_partway_is_not_a_watch(self):
        with self.world() as world:
            world.add("a", watched=W1)
            world.sync()
            world.kodi.play_partway("a")
            self.assertEqual(world.sync(), [])
            self.assertEqual(world.sync(), [])
            self.assertEqual(world.mdblist.state["matrix"]["watched"], W1)
            now = world.now()
            world.kodi.update({"a": {"watched": now}})
            world.watched_event("a")
            self.assertEqual(world.mdblist.state["matrix"]["watched"], now)

    def test_a_title_played_partway_but_never_watched_gets_mdblists_watch(self):
        with self.world() as world:
            world.add("a")
            world.kodi.play_partway("a")
            world.sync()
            world.change("matrix", "watched", W1)
            self.assertEqual(world.sync(), [])
            self.assertEqual(world.kodi.items["a"]["watched"], W1)
            self.assertEqual(world.sync(), [])


class FileTests(SyncTestCase):
    """Two episodes in one file: Kodi has one playcount for both."""

    @contextlib.contextmanager
    def file(self, watched=None):
        with self.world() as world:
            for name in ("s1e1", "s1e2"):
                world.add(name, name, watched, file="both")
            world.sync()
            yield world

    def test_an_episode_watched_again_keeps_its_watch_when_its_files_other_one_is_unwatched(self):
        for first, second in (("s1e1", "s1e2"), ("s1e2", "s1e1")):
            with self.subTest(first), self.file(W1) as world:
                world.change(first, "watched", None)
                world.mdblist.change(second, "watched", W3)
                for _ in range(3):
                    self.assertEqual(world.sync(), [])
                self.assertEqual(world.kodi.items["s1e1"]["watched"], W3)
                self.assertEqual([world.mdblist.state[n]["watched"] for n in (first, second)], [None, W3])

    def test_a_rewatch_of_a_file_is_sent_for_both_episodes_also_after_a_failure(self):
        with self.file(W1) as world:
            world.kodi.set_watched("s1e1", W2)
            world.change("s1e1", "watched", W3)
            with world.offline():
                world.sync()
            self.assertEqual(world.sync(), ["watch s1e2"])
            self.assertEqual(world.sync(), [])

    def test_a_watch_of_one_episode_on_mdblist_is_not_sent_for_the_other(self):
        for watched, other in (("s1e1", "s1e2"), ("s1e2", "s1e1")):
            with self.subTest(watched), self.file() as world:
                world.change(watched, "watched", W3)
                self.assertEqual(world.sync(), [])
                self.assertEqual(world.sync(), [])
                self.assertEqual(world.kodi.items[other]["watched"], W3)
                self.assertIsNone(world.mdblist.state[other]["watched"])

    def test_a_file_whose_episodes_have_no_ids_is_unwatched_with_the_last_one(self):
        with self.file(W1) as world:
            world.change("s1e1", "watched", None)
            world.sync()
            self.assertEqual(world.kodi.items["s1e1"]["watched"], W1)
            world.change("s1e2", "watched", None)
            self.assertEqual(world.sync(), [])
            self.assertIsNone(world.kodi.items["s1e1"]["watched"])

    def test_episodes_in_a_file_have_their_own_ratings(self):
        with self.file() as world:
            world.change("s1e1", "rating", 8)
            world.sync()
            self.assertEqual([world.kodi.items[n]["rating"] for n in ("s1e1", "s1e2")], [8, None])


class OlderStateTests(SyncTestCase):
    """State as 1.3.21 and earlier saved it."""

    @contextlib.contextmanager
    def older(self, category="watched", value=W1[:19], there=W1, marks=(), **bucket):
        with self.world() as world:
            known = dict({"type": "movie", "ids": {"tmdb": "603"}, "watched_at" if category == "watched" else "rating": value}, **dict(marks))
            state = {category: dict({"synced_at": "2026-11-30T00:00:00Z", "known_items": {"movie:tmdb:603": known}}, **bucket)}
            with open(world.state_path, "w") as f:
                json.dump(state, f)
            world.mdblist.state["matrix"][FIELDS[category]] = there
            yield world

    def test_nothing_is_sent_again(self):
        with self.older(unmatched=["movie:tmdb:1"]) as world:
            world.add("a", watched=W1)
            self.assertEqual(world.sync(), [])
            with open(world.state_path) as f:
                self.assertEqual(set(json.load(f)["watched"]), {"seen", "queue", "synced_at"})
            self.assertNotIn("movie:tmdb:603", seen("watched"))

    def test_an_unwatched_copy_does_not_clear_the_title(self):
        with self.older() as world:
            world.add("a", watched=W1)
            world.add("b")
            self.assertEqual(world.sync(), [])
            self.assertEqual(world.kodi.items["b"]["watched"], W1)

    def test_an_unwatch_still_to_be_sent_is_sent(self):
        with self.older(marks={"removal_pending": True}) as world:
            world.add("a")
            self.assertEqual(world.sync(), ["unwatch matrix"])

    def test_very_many_unwatches_still_to_be_sent_are_not(self):
        known = {"movie:tmdb:{}".format(5000 + n): {
            "type": "movie", "ids": {"tmdb": str(5000 + n)}, "watched_at": W1[:19], "removal_pending": True} for n in range(1, 21)}
        with self.older(known_items=known):
            self.assertEqual(queue("watched"), {})

    def test_a_watch_sent_live_is_not_undone_by_an_unwatch_still_to_be_sent(self):
        with self.older(marks={"removal_pending": True}) as world:
            world.add("a", watched=W3)
            world.add("b")
            world.watched_event("a")
            world.sync()
            self.assertEqual(world.mdblist.state["matrix"]["watched"], W3)
            self.assertEqual([world.kodi.items[n]["watched"] for n in "ab"], [W3, W3])

    def test_a_change_sent_live_is_not_undone_by_another_copy(self):
        for category, before, after in (("ratings", 8, 9), ("watched", W1, W3), ("watched", W1, None)):
            for other in (before, None):
                value = before[:19] if category == "watched" else before
                with self.subTest(category=category, after=after, other=other), self.older(category, value, before) as world:
                    field = FIELDS[category]
                    world.add("a", **{field: after})
                    world.add("b", **{field: other})
                    (world.watched_event if field == "watched" else world.rating_changed)("a")
                    self.assertEqual(len(world.mdblist.sent), 1)
                    self.assertEqual(world.sync(), [])
                    self.assertEqual([world.kodi.items[n][field] for n in "ab"], [after, after])
                    self.assertEqual(world.mdblist.state["matrix"][field], after)

    def test_changes_kodi_refused_are_made(self):
        with self.older(there=W2, retry_items={"movie:tmdb:603": {"unwatch": False}}) as world:
            world.add("a", watched=W1)
            self.assertEqual(world.sync(), [])
            self.assertEqual(world.kodi.items["a"]["watched"], W2)

    def test_an_unwatch_kodi_refused_is_made(self):
        with self.older(there=None, retry_items={"movie:tmdb:603": {"unwatch": True}}) as world:
            world.add("a", watched=W1)
            self.assertEqual(world.sync(), [])
            self.assertIsNone(world.kodi.items["a"]["watched"])
            self.assertEqual(world.sync(), [])

    def test_a_title_being_played_again_is_left_alone(self):
        with self.older() as world:
            world.add("a")
            world.kodi.play_partway("a")
            for _ in range(2):
                self.assertEqual(world.sync(), [])
                self.assertIsNone(world.kodi.items["a"]["watched"])


# --- random edits ------------------------------------------------------------

# Every pair of a title's id sets shares one: copies that don't can't be known
# to be the same title
IDS = {
    "matrix": ({"tmdb": 603}, {"imdb": "tt0133093", "tmdb": 603}),
    "heat": ({"tmdb": 949}, {"imdb": "tt0113277", "tmdb": 949}),
    "s1e1": ({"tmdb": 1396}, {"tmdb": 1396, "tvdb": 81189}),
    "s1e2": ({"tmdb": 1396}, {"tmdb": 1396, "tvdb": 81189}),
}
EPISODE_IDS = {"s1e1": {"tmdb": 62085, "tvdb": 349232}, "s1e2": {"tvdb": 349235}}


class Story:
    """Random edits on both sides, and what the sync isn't meant to bring back
    together."""

    def __init__(self, world, seed):
        self.world, self.rng, self.log = world, random.Random(seed), ["seed {}".format(seed)]
        self.cleared, self.removed, self.missed, self.deleted, self.partway = set(), set(), set(), set(), set()
        self.synced_at = None
        both = {"file": "both"} if seed % 2 == 0 else {}
        world.add("i0")
        world.add("i1", "heat")
        world.add("i2", "s1e1", **both)
        world.add("i3", "s1e2", **both)

    def title_of(self, name):
        item = self.world.kodi.items[name]
        return "s1e{}".format(item["episode"]) if item["type"] == "episode" else "matrix" if item["ids"]["tmdb"] == 603 else "heat"

    def with_ids(self, name, which):
        # A file's episodes are of one show
        for other in self.world.kodi.in_file(name):
            title, change = self.title_of(other), {}
            change["ids"] = IDS[title][which]
            if which and title in EPISODE_IDS:
                change["episode_ids"] = EPISODE_IDS[title]
            self.world.kodi.update({other: change})

    def reads_all(self):
        """The first sync, and one after more than 30 days, read the full list,
        which has no removals."""
        if self.synced_at is None or self.world.time - self.synced_at > datetime.timedelta(days=29, hours=23):
            self.missed |= self.removed

    def sync(self, run, faults=True):
        world, rng = self.world, self.rng
        self.reads_all()
        if faults and rng.random() < 0.25:
            world.mdblist.fails = lambda payload: rng.random() < 0.5
        if faults and rng.random() < 0.2:
            world.kodi.refuse = [rng.choice(sorted(world.kodi.items))]
        done = run()
        failed = world.mdblist.writes and done is None
        world.mdblist.fails, world.kodi.refuse = (lambda payload: False), ()
        if done and "watched_push" in done and "ratings_push" in done:
            self.removed.clear()
            self.synced_at = world.time
        return failed

    def step(self):
        world, rng = self.world, self.rng
        world.time += datetime.timedelta(minutes=67)
        action = rng.choice(("library", "live", "live", "unsent", "rate", "rate", "prompt", "mdblist", "mdblist", "add", "delete", "ids",
                             "play", "refresh", "daily", "daily", "activity", "days"))
        names = sorted(world.kodi.items)
        name, title, now = rng.choice(names), rng.choice(sorted(IDS)), world.now()
        value, rating = rng.choice((None, now)), rng.choice((None, rng.randint(1, 10)))
        in_file = world.kodi.in_file(name)
        if action in ("library", "live", "unsent"):
            world.kodi.set_watched(name, value)
            if value is None:
                (self.cleared if action == "library" else self.removed).update((self.title_of(n), "watched") for n in in_file)
            if action == "live":
                world.watched_event(name)
            elif action == "unsent":
                with world.offline():
                    world.watched_event(name)
        elif action == "rate":
            world.kodi.update({name: {"rating": rating}})
            if rng.random() < 0.5:
                self.reads_all()
                sync_orchestrator.check_ratings_local()
        elif action == "prompt" and rating:
            title, item = self.title_of(name), world.kodi.items[name]
            world.kodi.update({name: {"rating": rating}})
            title_sync.rate({
                "type": item["type"], "ids": item["ids"], "season": item.get("season"), "episode": item.get("episode"),
                "episode_ids": item.get("episode_ids") or {}}, rating, True, send=rng.random() < 0.5)
        elif action == "mdblist":
            field, new = rng.choice((("watched", value), ("rating", rating)))
            if new is None and world.mdblist.state[title][field] is not None:
                self.removed.add((title, field))
            world.mdblist.change(title, field, new)
        elif action == "add":
            name = "i{}".format(world.kodi.next_id)
            world.add(name, title)
            self.with_ids(name, rng.randrange(2))
        elif action == "delete" and len(names) > len(in_file):
            for other in in_file:
                self.deleted.add((self.title_of(other), world.kodi.items[other]["rating"]))
                world.kodi.update({other: None})
        elif action == "ids":
            self.with_ids(name, 1)
        elif action == "play":
            world.kodi.play_partway(name)
            self.partway.add(now)
        elif action == "refresh":
            world.kodi.refresh(name)
        elif action in ("daily", "activity"):
            self.sync(sync_orchestrator.run if action == "daily" else sync_orchestrator.check_activity)
        elif action == "days" and rng.random() < 0.2:
            world.time += datetime.timedelta(days=40)
        self.log.append("{} {} {} {} {} {}\n  {}\n  {}".format(now[5:19], action, name, title, value, rating, *self.state()))

    def state(self):
        library, mdblist = self.world.state()
        return ({name: (self.title_of(name), values["watched"], values["rating"]) for name, values in library.items()},
                {title: tuple(mdblist[title].values()) for title in IDS})

    def agrees(self, item, title, field):
        there, here = self.world.mdblist.state[title][field], item[field]
        return (
            here == there
            # Cleared while the add-on wasn't running
            or (here is None and (title, field) in self.cleared)
            # Removed on MDBList, but the next sync read the full list: another
            # copy's earlier watch can have been sent since
            or ((title, field) in self.missed and (there is None or (field == "watched" and (here or "") > there)))
            # The same as a deleted copy had: it can have been restored
            or (field == "rating" and there is None and (title, here) in self.deleted)
            # Keeps the date of a later play stopped partway
            or (field == "watched" and there is not None and here in self.partway)
            # Being played again
            or (field == "watched" and here is None and isinstance(item.get("resume"), str) and item["resume"] > (there or "")))

    def tell(self):
        """Returns what went wrong, if anything."""
        world = self.world
        for _ in range(self.rng.randint(5, 30)):
            self.step()
        for _ in range(3):
            world.time += datetime.timedelta(minutes=67)
            self.sync(sync_orchestrator.run, faults=False)
        world.mdblist.writes = 0
        if world.sync() or world.mdblist.writes:
            return self._failure("{} sent once settled".format(world.mdblist.sent))
        for name, item in world.kodi.items.items():
            for field in ("watched", "rating"):
                # A file is unwatched only if all its episodes are. It keeps what
                # one had for as long as another has something.
                shared = field == "watched" and item[field] is not None
                titles = {self.title_of(other) for other in (world.kodi.in_file(name) if shared else [name])}
                if not any(self.agrees(item, title, field) for title in titles) \
                        and not (len(titles) > 1 and any(world.mdblist.state[title][field] for title in titles)):
                    return self._failure("{} {} {}".format(name, field, item[field]))
        return None

    def _failure(self, reason):
        return "\n".join([reason] + self.log + [str(side) for side in self.state()])


def tell_stories(seeds):
    """Returns the stories that went wrong."""
    failures, test, memory = [], SyncTestCase(), {}
    test.setUp()
    try:
        # Kept as JSON, as the file is
        with mock.patch.object(sync_state, "_load", lambda: json.loads(memory["state"])), \
                mock.patch.object(sync_state, "_write", lambda data: memory.update(state=json.dumps(data))), \
                mock.patch.object(sync_orchestrator, "_set_setting"), mock.patch.object(sync_orchestrator, "_addon"):
            for seed in seeds:
                memory["state"] = "{}"
                with test.world() as world:
                    failures.append(Story(world, seed).tell())
    finally:
        test.doCleanups()
    return [failure for failure in failures if failure]


class RandomEditsTests(SyncTestCase):
    def test_both_sides_agree_in_the_end(self):
        count, size = int(os.environ.get("SYNC_STORIES", "1000")), 500
        parts = [range(start, min(start + size, count)) for start in range(0, count, size)]
        if count <= 2 * size:
            failures = [failure for part in parts for failure in tell_stories(part)]
        else:
            with multiprocessing.get_context("spawn").Pool() as pool:
                failures = [failure for part in pool.imap_unordered(tell_stories, parts) for failure in part]
        if failures:
            self.fail("{} stories failed, the shortest: {}".format(len(failures), min(failures, key=len)))

    def test_two_kodis_with_one_account_agree_in_the_end(self):
        """Or one, and the plugin on a server."""
        for seed in range(int(os.environ.get("SYNC_STORIES", "1000")) // 5):
            with self.world() as world:
                failure = self.two_kodis(world, random.Random(seed))
            if failure:
                self.fail("seed {}: {}".format(seed, failure))

    def two_kodis(self, world, rng):
        # Each has its own library and files, and remembers its own
        homes = [[world.kodi, world.state_path], [FakeKodi(world.now), world.state_path + "-2"]]
        log = []

        def state():
            return [[(name, item["watched"], item["rating"]) for name, item in home[0].items.items()] for home in homes] + [
                [(name, *world.mdblist.state[name].values()) for name in IDS]]

        def wait():
            world.time += datetime.timedelta(minutes=rng.randint(2, 120))

        def at(home, do, *args):
            world.kodi, world.state_path = home
            do(*args)

        def edit(title, field, value, action):
            world.kodi.update({title: {field: value}})
            with world.offline() if action == "unsent" else contextlib.nullcontext():
                if action != "closed" and field == "watched":
                    world.watched_event(title)
                elif action != "closed":
                    sync_orchestrator.check_ratings_local()

        # The first sync reads the full list, which has no removals
        for home in homes:
            at(home, lambda: [world.add(title, title) for title in IDS])
            wait()
            at(home, sync_orchestrator.run)
        for _ in range(rng.randint(5, 30)):
            wait()
            home, title, field = rng.choice(homes), rng.choice(sorted(IDS)), rng.choice(("watched", "rating"))
            action = rng.choice(("live", "live", "live", "unsent", "closed", "mdblist", "daily", "daily", "activity", "activity"))
            value = None if rng.random() < 0.5 and action != "closed" else world.now() if field == "watched" else rng.randint(1, 10)
            if action == "mdblist":
                at(home, world.mdblist.change, title, field, value)
            elif action in ("daily", "activity"):
                world.mdblist.fails = (lambda payload: rng.random() < 0.5) if rng.random() < 0.25 else (lambda payload: False)
                at(home, sync_orchestrator.run if action == "daily" else sync_orchestrator.check_activity)
                world.mdblist.fails = lambda payload: False
            else:
                at(home, edit, title, field, value, action)
            log.append("{} Kodi {} {} {} {} {}\n  {}".format(world.now(), homes.index(home), action, title, field, value, state()))
        for home in homes * 3:
            wait()
            at(home, sync_orchestrator.run)
        settled, world.mdblist.writes = state(), 0
        for home in homes * 2:
            wait()
            at(home, sync_orchestrator.run)
        # Dates an hour apart are the same watch, see sync_core.is_newer
        agree = all(
            (watched is None) == (there is None) and rating == rated
            and not sync_core.is_newer(watched, there) and not sync_core.is_newer(there, watched)
            for library in settled[:2] for (_, watched, rating), (_, there, rated) in zip(library, settled[2]))
        if world.mdblist.writes or state() != settled or not agree:
            return "\n".join(["{} writes once settled".format(world.mdblist.writes)] + log + [str(settled), str(state())])
        return None
