"""Rated episodes carry their own ids, as watched and collected ones do: MDBList
rates the episode with that id even where the library numbers it differently
from TMDb.

Run from the repo root (kodistubs provides xbmc):
  uv run python -m unittest tests.test_rating_episode_ids
"""
import unittest

from resources.lib import ratings_sync, sync_payload


class RatingEpisodeIdsTests(unittest.TestCase):
    def test_rated_episode_is_sent_with_its_own_ids(self):
        record = {
            "dbtype": "episode", "dbid": 5, "show_ids": {"tmdb": 1429}, "episode_ids": {"tvdb": 20003},
            "season": 1, "episode": 3, "userrating": 8,
        }
        item = ratings_sync._episode_item(record)

        self.assertEqual(item["episode_ids"], {"tvdb": 20003})
        self.assertEqual(sync_payload._episode_extra(item, {"number": 3})["ids"], {"tvdb": 20003})

    def test_episode_without_own_ids_is_sent_by_number(self):
        item = ratings_sync._episode_item({
            "dbtype": "episode", "dbid": 5, "show_ids": {"tmdb": 1429}, "season": 1, "episode": 3, "userrating": 8,
        })

        self.assertNotIn("ids", sync_payload._episode_extra(item, {"number": 3}))


if __name__ == "__main__":
    unittest.main()
