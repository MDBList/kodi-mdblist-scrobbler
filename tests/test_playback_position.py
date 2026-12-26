"""The cached playback position a stop, an end and the rating prompt go by
(issue #5): Kodi can't report the position once playback has stopped or
ended, so the cache has to be fresh, and an end means the whole runtime.

Run from the repo root (kodistubs provides xbmc):
  uv run python -m unittest tests.test_playback_position
"""
import time
import unittest
from unittest import mock

from resources.lib import player_monitor
from resources.lib.player_monitor import PlayerMonitor

EPISODE_SECONDS = 42 * 60


class FakePlayback:
    """Kodi's player for one title: playing until stopped, at a position the
    test moves; reads after the end raise, as Kodi's do."""

    def __init__(self, total=EPISODE_SECONDS, position=0, file="/tv/show/s01e01.mkv"):
        self.total = total
        self.position = position
        self.file = file
        self.playing = True

    def is_playing(self):
        return self.playing

    def get_time(self):
        if not self.playing:
            raise RuntimeError("Kodi is not playing any media file")
        return self.position

    def get_playing_file(self):
        if not self.playing:
            raise RuntimeError("Kodi is not playing any media file")
        return self.file

    def get_total_time(self):
        if not self.playing:
            raise RuntimeError("Kodi is not playing any media file")
        return self.total


def _monitor(playback, prompt_progress=90):
    monitor = PlayerMonitor()
    monitor.isPlaying = playback.is_playing
    monitor.getTime = playback.get_time
    monitor.getTotalTime = playback.get_total_time
    monitor.getPlayingFile = playback.get_playing_file
    settings = {"rating.prompt.progress": prompt_progress, "interval_minutes": 15}
    monitor.get_int_setting = lambda setting_id, default=0: settings.get(setting_id, default)
    monitor.get_bool_setting = lambda setting_id, default=False: setting_id != "rating.prompt.unrated_only"
    monitor.video_info = {"type": "episode", "id": 7, "title": "Pilot"}
    return monitor


class PlaybackPositionTests(unittest.TestCase):
    def test_end_counts_the_whole_runtime(self):
        # Last read 20 seconds before the end, then playback ran to the end
        playback = FakePlayback(position=EPISODE_SECONDS - 20)
        monitor = _monitor(playback)
        monitor.update_time()
        playback.playing = False

        sent = []
        monitor.send_request = lambda event: sent.append((event, monitor.get_progress_percent()))
        with mock.patch.object(monitor, "prompt_for_rating") as prompt:
            monitor.onPlayBackEnded()

        self.assertEqual(sent, [("end", 100.0)])
        prompt.assert_called_once_with("end")

    def test_rating_prompt_on_end_is_not_held_back_by_the_last_seconds(self):
        playback = FakePlayback(position=EPISODE_SECONDS - 20)
        monitor = _monitor(playback, prompt_progress=100)
        monitor.update_time()
        playback.playing = False

        self.assertFalse(monitor.should_prompt_for_rating("end"))  # 99.21%
        monitor.mark_played_to_end()
        self.assertTrue(monitor.should_prompt_for_rating("end"))

    def test_end_far_from_the_end_is_not_a_watch(self):
        # A stream that drops at 40% also ends playback
        playback = FakePlayback(position=int(EPISODE_SECONDS * 0.4))
        monitor = _monitor(playback, prompt_progress=90)
        monitor.update_time()
        playback.playing = False

        sent = []
        monitor.send_request = lambda event: sent.append((event, monitor.get_progress_percent()))
        monitor.onPlayBackEnded()

        self.assertEqual(sent, [("end", 40.0)])

    def test_position_of_the_next_playlist_item_is_not_taken_for_this_one(self):
        # Episode A read near its end; Kodi has already opened episode B
        playback = FakePlayback(position=EPISODE_SECONDS - 3)
        monitor = _monitor(playback)
        monitor.update_time()
        playback.file, playback.total, playback.position = "/tv/show/s01e02.mkv", 44 * 60, 1
        monitor.update_time()

        self.assertEqual((monitor.total_time, monitor.current_time), (EPISODE_SECONDS, EPISODE_SECONDS - 3))

    def test_end_sent_while_the_next_playlist_item_plays_goes_by_this_items_position(self):
        # The real send path: Kodi already plays episode B when A's end is
        # handled, so asking Kodi would give B's first seconds
        playback = FakePlayback(position=EPISODE_SECONDS - 20)
        monitor = _monitor(playback)
        monitor.video_info = {"type": "movie", "id": 7, "title": "A", "uniqueid": {"tmdb": "77"}}
        monitor.update_time()
        playback.file, playback.total, playback.position = "/tv/show/s01e02.mkv", 44 * 60, 5

        posted = []
        with mock.patch.object(player_monitor.oauth, "ensure_valid_token", return_value="token"), \
                mock.patch.object(monitor, "post_scrobble_request",
                                  lambda event, endpoint, url, json_data, headers: posted.append(json_data)), \
                mock.patch.object(monitor, "prompt_for_rating"):
            monitor.onPlayBackEnded()

        self.assertEqual([p["progress"] for p in posted], [100.0])

    def test_seeking_back_still_refreshes_the_position(self):
        playback = FakePlayback(position=30 * 60)
        monitor = _monitor(playback)
        monitor.update_time()
        playback.position = 5 * 60
        monitor.update_time()

        self.assertEqual(monitor.current_time, 5 * 60)

    def test_seeking_back_in_a_growing_recording_still_refreshes_the_position(self):
        # An in-progress recording: its runtime has grown since the last read
        playback = FakePlayback(total=60 * 60, position=50 * 60, file="pvr://recordings/1")
        monitor = _monitor(playback)
        monitor.update_time()
        playback.total, playback.position = 60 * 60 + 5, 10 * 60
        monitor.update_time()

        self.assertEqual((monitor.total_time, monitor.current_time), (60 * 60 + 5, 10 * 60))

    def test_end_of_a_file_whose_runtime_kodi_overstated_counts_the_whole_runtime(self):
        # Reported as 62:00, the recording really ends at 61:00
        playback = FakePlayback(total=62 * 60, position=60 * 60 + 58)
        monitor = _monitor(playback)
        monitor.update_time()
        playback.playing = False

        monitor.mark_played_to_end()

        self.assertEqual(monitor.current_time, 62 * 60)

    def test_a_new_item_opening_stops_the_position_refresh(self):
        monitor = _monitor(FakePlayback())
        monitor.send_request = lambda event: None
        monitor.start_interval_timer()
        self.addCleanup(monitor.stop_interval_timer)  # never leave a timer thread running

        monitor.onPlayBackStarted()

        self.assertIsNone(monitor.position_timer)
        self.assertIsNone(monitor.interval_timer)

    def test_position_is_refreshed_locally_while_playing_without_scrobbling(self):
        playback = FakePlayback(position=60)
        monitor = _monitor(playback)
        sent = []
        monitor.send_request = lambda event: sent.append(event)

        with mock.patch.object(player_monitor, "POSITION_REFRESH_SECONDS", 0.02):
            monitor.start_interval_timer()
            try:
                playback.position = 40 * 60
                deadline = time.monotonic() + 2
                while monitor.current_time != 40 * 60 and time.monotonic() < deadline:
                    time.sleep(0.01)
            finally:
                monitor.stop_interval_timer()

        self.assertEqual(monitor.current_time, 40 * 60)
        self.assertEqual(sent, [])  # the network interval is still 15 minutes away
        self.assertIsNone(monitor.position_timer)

    def test_stop_goes_by_the_last_refreshed_position(self):
        # Refreshed at 40 of 42 minutes; the user stops there
        playback = FakePlayback(position=40 * 60)
        monitor = _monitor(playback)
        monitor.update_time()
        playback.playing = False

        sent = []
        monitor.send_request = lambda event: sent.append((event, monitor.get_progress_percent()))
        with mock.patch.object(monitor, "prompt_for_rating"):
            monitor.onPlayBackStopped()

        self.assertEqual(sent, [("stop", 95.24)])

    def test_update_time_keeps_the_last_position_when_playback_ends_mid_read(self):
        playback = FakePlayback(position=41 * 60)
        monitor = _monitor(playback)
        monitor.update_time()

        monitor.isPlaying = lambda: True  # Kodi still said playing...
        playback.playing = False          # ...but the read raises
        monitor.update_time()

        self.assertEqual(monitor.current_time, 41 * 60)
        self.assertEqual(monitor.total_time, EPISODE_SECONDS)

    def test_a_read_still_running_when_the_next_item_starts_does_not_pin_the_previous_file(self):
        # A timer tick has read A's file; before it stores the position, B
        # opens and onAVStarted resets the state (Timer.stop() doesn't wait)
        playback = FakePlayback(position=EPISODE_SECONDS - 3)
        monitor = _monitor(playback)
        read_time = playback.get_time

        def get_time_while_b_opens():
            position = read_time()
            monitor.onPlayBackStarted()
            monitor.reset_playback_state()
            return position

        monitor.getTime = get_time_while_b_opens
        monitor.update_time()
        self.assertIsNone(monitor.playing_file)

        monitor.getTime = read_time
        playback.file, playback.total, playback.position = "/tv/show/s01e02.mkv", 44 * 60, 60
        monitor.update_time()

        self.assertEqual((monitor.playing_file, monitor.current_time), ("/tv/show/s01e02.mkv", 60))

    def test_a_timer_read_of_the_same_file_restarting_is_not_taken_for_this_play(self):
        # Repeat-one: A ended and Kodi restarted it; a timer tick reads the
        # new play before onPlayBackStarted runs
        playback = FakePlayback(position=EPISODE_SECONDS - 3)
        monitor = _monitor(playback)
        monitor.update_time()
        playback.position = 1
        monitor.update_time(from_timer=True)

        self.assertEqual(monitor.current_time, EPISODE_SECONDS - 3)

        sent = []
        monitor.send_request = lambda event: sent.append((event, monitor.get_progress_percent()))
        with mock.patch.object(monitor, "prompt_for_rating"):
            monitor.finalize_previous_playback_on_transition()

        self.assertEqual(sent, [("stop", 99.88)])

    def test_a_seek_back_from_the_end_still_refreshes_the_position(self):
        playback = FakePlayback(position=EPISODE_SECONDS - 3)
        monitor = _monitor(playback)
        monitor.update_time()
        playback.position = 60
        monitor.send_request = lambda event: None
        monitor.onPlayBackSeek(60 * 1000, 0)

        self.assertEqual(monitor.current_time, 60)

    def test_a_seek_goes_by_where_it_goes_and_a_resume_by_where_it_is(self):
        # Kodi announces a seek before its own position has moved
        playback, sent = FakePlayback(position=60), []
        monitor = _monitor(playback)
        monitor.video_info = {"type": "movie"}
        monitor.update_time()
        monitor.send_request = lambda event: sent.append((event, monitor.current_time))
        with mock.patch.object(monitor, "prompt_for_rating"):
            monitor.onPlayBackSeek(1200 * 1000, 0)
            playback.playing = False
            monitor.onPlayBackStopped()
            self.assertEqual(sent, [("stop", 1200)])

            playback.playing, playback.position, monitor.video_info = True, 1500, {"type": "movie"}
            with mock.patch.object(monitor, "start_interval_timer"):
                monitor.onPlayBackResumed()
            self.assertEqual(sent[1:], [("resume", 1500)])

    def test_end_without_a_known_runtime_leaves_the_prompt_fallback_alone(self):
        playback = FakePlayback()
        playback.playing = False
        monitor = _monitor(playback)

        monitor.mark_played_to_end()

        self.assertIsNone(monitor.get_progress_percent())
        self.assertTrue(monitor.should_prompt_for_rating("end"))  # None counts as 100%


if __name__ == "__main__":
    unittest.main()
