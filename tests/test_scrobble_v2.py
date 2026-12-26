"""Scrobbles go to MDBList's /v2/scrobble/* endpoints, name the player, and
take a 409 (already recorded within 24 hours) as done, not as an error.

Run from the repo root (kodistubs provides xbmc):
  uv run python -m unittest tests.test_scrobble_v2
"""
import unittest
from unittest import mock

from resources.lib import player_monitor
from resources.lib.player_monitor import PlayerMonitor


class FakeResponse:
    def __init__(self, status_code, text="{}"):
        self.status_code = status_code
        self.text = text
        self.headers = {}


def _monitor():
    monitor = PlayerMonitor()
    monitor.isPlaying = lambda: True
    monitor.getTime = lambda: 50 * 60
    monitor.getTotalTime = lambda: 60 * 60
    monitor.total_time, monitor.current_time = 60 * 60, 50 * 60
    monitor.get_bool_setting = lambda setting_id, default=False: True
    monitor.video_info = {"type": "movie", "id": 3, "title": "The Matrix", "uniqueid": {"tmdb": "603", "imdb": "tt0133093"}}
    return monitor


class ScrobbleV2Tests(unittest.TestCase):
    def _send(self, monitor, event, response):
        posted = []

        def post(event_name, endpoint, url, json_data, headers):
            posted.append((endpoint, url, json_data))
            return response

        logs = []
        with mock.patch.object(player_monitor.oauth, "ensure_valid_token", return_value="token"), \
                mock.patch.object(monitor, "post_scrobble_request", post), \
                mock.patch.object(player_monitor.xbmc, "log", lambda message, level=0: logs.append((level, message))):
            monitor.send_request(event)
        return posted, logs

    def test_seeks_in_a_row_are_sent_as_one(self):
        monitor, timers, sent = _monitor(), [], []

        class HeldTimer:
            def __init__(self, interval, callback):
                self.interval, self.callback, self.stopped = interval, callback, False
                timers.append(self)

            def start(self):
                pass

            def stop(self):
                self.stopped = True

        def pass_time():
            # A tick can already be running when its timer is stopped
            for timer in [t for t in timers if t.interval == player_monitor.SEEK_QUIET_SECONDS]:
                timer.callback()

        with mock.patch.object(player_monitor, "Timer", HeldTimer), \
                mock.patch.object(monitor, "send_request", lambda event: sent.append((event, monitor.current_time))):
            monitor.playing_file = None
            monitor.start_interval_timer()
            for position in (600, 1200, 1800):
                monitor.getTime = lambda position=position: position
                monitor.onPlayBackSeek(position * 1000, 0)
            self.assertEqual(sent, [])
            pass_time()
            pass_time()
            self.assertEqual(sent, [("seek", 1800)])

            # Pausing says where it is, and so does resuming
            monitor.onPlayBackSeekChapter(2)
            monitor.onPlayBackPaused()
            monitor.onPlayBackSeek(0, 0)
            pass_time()
            self.assertEqual([event for event, _ in sent], ["seek", "pause"])

    def test_events_map_to_v2_endpoints(self):
        monitor = _monitor()
        expected = {
            "start": "/v2/scrobble/start", "resume": "/v2/scrobble/start", "seek": "/v2/scrobble/start",
            "interval": "/v2/scrobble/start", "pause": "/v2/scrobble/pause",
            "stop": "/v2/scrobble/stop", "end": "/v2/scrobble/stop",
        }
        for event, endpoint in expected.items():
            self.assertEqual(monitor.event_to_endpoint(event), endpoint, event)

    def test_payload_names_the_player(self):
        posted, _ = self._send(_monitor(), "stop", FakeResponse(200))

        endpoint, url, payload = posted[0]
        self.assertEqual(endpoint, "/v2/scrobble/stop")
        self.assertEqual(url, "https://api.mdblist.com/v2/scrobble/stop")
        self.assertEqual(payload["app_name"], "Kodi (MDBList add-on)")
        self.assertEqual(payload["progress"], 83.33)

    def test_409_already_recorded_is_not_logged_as_an_error(self):
        monitor = _monitor()
        _, logs = self._send(monitor, "stop", FakeResponse(409, '{"action": "skip"}'))

        self.assertFalse([m for level, m in logs if level == player_monitor.xbmc.LOGERROR])
        self.assertTrue([m for level, m in logs if "already recorded" in m])
        self.assertFalse(monitor.interval_skip_title)

    def test_404_on_start_still_stops_interval_ticks_for_the_title(self):
        monitor = _monitor()
        self._send(monitor, "start", FakeResponse(404, '{"error": "not found"}'))

        self.assertTrue(monitor.interval_skip_title)


if __name__ == "__main__":
    unittest.main()
