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

from resources.lib import sync_state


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


if __name__ == "__main__":
    unittest.main()
