"""A state file that can't be read is never replaced by an empty state: that
would lose what was synced, and a pull would then bring back an unwatch or
un-rate not sent yet.

Run from the repo root (kodistubs provides xbmc):
  uv run python -m unittest tests.test_sync_state_file
"""
import glob
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from resources.lib import player_monitor, ratings_sync, sync_orchestrator, sync_state


class SyncStateFileTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp(prefix="mdblist-state-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.path = os.path.join(self.directory, "sync_state.json")
        patcher = mock.patch.object(sync_state, "_state_path", return_value=self.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        sleep = mock.patch.object(sync_state.time, "sleep")
        sleep.start()
        self.addCleanup(sleep.stop)

    def test_missing_file_starts_empty(self):
        self.assertIsNone(sync_state.get_synced_at("watched"))

    def test_unreadable_file_fails_the_change_and_is_not_written_over(self):
        sync_state.set_synced_at("watched", "2026-11-17T00:00:00Z")
        real_open = open

        def failing_open(path, *args, **kwargs):
            if path == self.path and (not args or args[0] == "r"):
                raise PermissionError(13, "Permission denied")
            return real_open(path, *args, **kwargs)

        with mock.patch("builtins.open", failing_open):
            with self.assertRaises(sync_state.SyncStateUnreadable):
                sync_state.set_synced_at("ratings", "2026-11-18T00:00:00Z")

        with open(self.path) as f:
            self.assertEqual(json.load(f)["watched"]["synced_at"], "2026-11-17T00:00:00Z")

    def test_corrupt_file_is_kept_aside_and_sync_starts_over(self):
        with open(self.path, "w") as f:
            f.write('{"watched": {')

        self.assertIsNone(sync_state.get_synced_at("watched"))

        aside = glob.glob(self.path + ".corrupt-*")
        self.assertEqual(len(aside), 1)
        with open(aside[0]) as f:
            self.assertEqual(f.read(), '{"watched": {')

    def _unreadable(self):
        real_open = open

        def failing_open(path, *args, **kwargs):
            if path == self.path and (not args or args[0] == "r"):
                raise PermissionError(13, "Permission denied")
            return real_open(path, *args, **kwargs)

        return mock.patch("builtins.open", failing_open)

    def _unwritable(self):
        return mock.patch.object(sync_state.os, "replace", side_effect=PermissionError(13, "Permission denied"))

    def test_failed_write_is_a_sync_state_error_and_keeps_the_old_file(self):
        sync_state.set_synced_at("watched", "2026-11-17T00:00:00Z")
        with self._unwritable(), self.assertRaises(sync_state.SyncStateError):
            sync_state.set_synced_at("watched", "2026-11-18T00:00:00Z")
        self.assertEqual(sync_state.get_synced_at("watched"), "2026-11-17T00:00:00Z")

    def test_disconnect_wipes_a_file_that_cant_be_read(self):
        sync_state.set_synced_at("watched", "2026-11-17T00:00:00Z")
        with self._unreadable():
            sync_state.reset_all()
        self.assertIsNone(sync_state.get_synced_at("watched"))

    def test_disconnect_keeps_migration_markers(self):
        sync_state.set_migration_done("m")
        sync_state.set_synced_at("watched", "2026-11-17T00:00:00Z")
        sync_state.reset_all()
        self.assertTrue(sync_state.get_migration_done("m"))
        self.assertIsNone(sync_state.get_synced_at("watched"))

    def test_rating_prompt_reports_the_error_instead_of_ending_the_callback(self):
        for failure in (self._unreadable, self._unwritable):
            with self.subTest(failure.__name__):
                player = player_monitor.PlayerMonitor()
                player.video_info = {"type": "movie", "uniqueid": {"tmdb": "603"}, "title": "The Matrix"}
                with failure(), \
                        mock.patch.object(player, "should_prompt_for_rating", return_value=True), \
                        mock.patch.object(player, "get_bool_setting", return_value=True), \
                        mock.patch.object(player, "save_kodi_rating", return_value=False), \
                        mock.patch.object(player, "show_message") as message, \
                        mock.patch.object(player_monitor.xbmcgui, "Dialog") as dialog, \
                        mock.patch.object(ratings_sync, "_push_add",
                                          side_effect=lambda items: sync_state.merge_known_items("ratings", {"k": {}})):
                    dialog.return_value.select.return_value = 8
                    player.prompt_for_rating("stop")
                message.assert_called_once()
                self.assertIn("Could not save rating", message.call_args[0][0])

    def _check_activity(self, seen):
        sync_state.set_last_activities_seen(seen)
        with mock.patch.object(sync_orchestrator, "_bool_setting", return_value=True), \
                mock.patch.object(sync_orchestrator, "fetch_last_activities", return_value={"journal_at": "2"}), \
                mock.patch.object(sync_orchestrator.library_snapshot, "build_snapshot", return_value={}), \
                mock.patch.object(sync_orchestrator.watched_sync, "pull", return_value={}), \
                mock.patch.object(sync_orchestrator.ratings_sync, "pull", return_value={}):
            for failure in (self._unreadable, self._unwritable):
                with self.subTest(failure.__name__), failure():
                    self.assertIsNone(sync_orchestrator.check_activity())
                    self.assertFalse(sync_orchestrator._lock.locked())
        self.assertEqual(sync_state.get_last_activities_seen(), seen)

    def test_activity_check_with_nothing_new_survives(self):
        self._check_activity({"journal_at": "2"})

    def test_activity_check_after_a_pull_survives_and_is_retried(self):
        self._check_activity({"journal_at": "1"})

    def test_sync_that_worked_is_still_reported_when_its_summary_cant_be_saved(self):
        with self._unreadable(), mock.patch.object(sync_orchestrator, "_addon") as addon:
            sync_orchestrator._record_summary({})
        addon.return_value.setSettingString.assert_called_once()


if __name__ == "__main__":
    unittest.main()
