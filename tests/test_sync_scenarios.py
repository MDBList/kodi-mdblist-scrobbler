"""Runs sync_scenarios.json, which the Jellyfin and Emby plugins share, through
the add-on's real sync code against an in-memory Kodi library and MDBList.

Steps:
  library      add or change items by name, while the add-on isn't running;
               null deletes one (restore brings it back as it was, like an
               offline drive)
  mdblist      change titles on MDBList, as the user would on another device
  live         the item was just changed ("added": just added). Kodi says so
               only for watched: a rating is handed to the sync directly
  unsent       the same, but it can't be sent
  sync         daily (or "Sync now"), or activity (the frequent check)
  refuse       items whose changes Kodi refuses to save
  now / days   set the clock / move it on; the journal goes back 30 days
  expect       what was sent since the last expect, and both sides' state

After the last step two more syncs must send and change nothing, unless the
scenario is "loose".

Run from the repo root (kodistubs provides xbmc):
  uv run python -m unittest tests.test_sync_scenarios
"""
import contextlib
import copy
import datetime
import json
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

from resources.lib import library_snapshot, live_sync, mdblist_api, player_monitor, sync_orchestrator, sync_state, title_sync, utils

# Where Kodi ends up differently: it doesn't say when a rating is cleared, so one
# that's gone comes back from MDBList
KODI_ENDS = {
    "unwatching and un-rating while the plugin isn't running is not sent, and loses no history": {
        "library": {"a": {"watched": None, "rating": 8}}},
    "two copies rated differently between syncs, one as the other was before: both get the same": {
        "library": {"a": {"rating": 4}, "b": {"rating": 4}}, "mdblist": {"matrix": {"rating": 4}}},
}

ISO = "%Y-%m-%dT%H:%M:%SZ"
MOVIE_IDS = ("mdblist", "imdb", "tmdb", "trakt", "tvdb")
SHOW_IDS = ("mdblist", "tmdb", "trakt", "tvdb", "imdb")

with open(os.path.join(os.path.dirname(__file__), "sync_scenarios.json"), encoding="utf-8") as _file:
    DATA = json.load(_file)


def rating_fields(rating):
    """The API sends half stars rounded up, and the exact rating beside it."""
    return {"rating": int(rating + 0.5), "rating_precise": rating}


class FakeMDBList:
    def __init__(self, clock):
        self.clock, self.journal, self.sent, self.empty = clock, {}, [], False
        self.state = {name: {"watched": None, "rating": None} for name in DATA["titles"]}
        self.asked, self.writes = [], 0
        self.fails = lambda payload: False  # which payloads it fails to take
        self.on_read = None  # what happens while the changes are read

    def change(self, name, field, value):
        if value == self.state[name][field]:
            return  # nothing changed, so nothing is journaled
        if field == "watched" and value and self.state[name]["watched"] and value <= self.state[name]["watched"]:
            return  # an older play only adds history
        self.state[name][field] = value
        self.journal[(name, field)] = self.clock()

    @staticmethod
    def _by_id(field, provider, value, movie=None):
        return [name for name, title in DATA["titles"].items() if value is not None and str(title.get(field, {}).get(provider)) == str(value)
                and movie in (None, title["type"] == "movie")]

    def _find(self, ids, season=None, episode=None, episode_ids=None):
        """As the API does: an episode by its own ids, or else by its show and
        numbers; the next id if one isn't known."""
        for provider in ("tmdb", "tvdb"):
            for name in self._by_id("episode_ids", provider, (episode_ids or {}).get(provider)):
                return name
        for provider in MOVIE_IDS if season is None else SHOW_IDS:
            names = self._by_id("ids", provider, ids.get(provider), season is None)
            if names:
                numbers = (season, episode)
                return next((n for n in names if (DATA["titles"][n].get("season"), DATA["titles"][n].get("episode")) == numbers), None)
        return None

    def request(self, method, endpoint, params=None, json_data=None, expected_statuses=()):
        now = self.clock()
        if endpoint == "/sync/last_activities":
            stamp = max(self.journal.values(), default=None)
            # 5 seconds early, as the API does: our own changes come back too
            early = datetime.datetime.strptime(now, ISO) - datetime.timedelta(seconds=5)
            return {"server_time": early.strftime(ISO), "journal_at": stamp}
        if endpoint == "/sync/journal":
            if self.on_read:
                self.on_read()
            since = params.get("since")
            oldest = datetime.datetime.strptime(now, ISO) - datetime.timedelta(days=30)
            if since[:19] < oldest.strftime(ISO)[:19]:
                raise mdblist_api.MDBListApiError("expired", status_code=409)
            return {"journal": [
                self._journal_row(name, field, at) for (name, field), at in sorted(self.journal.items(), key=lambda e: e[1])
                if at > since
            ]}
        if endpoint.startswith("/sync/state/"):
            _, _, _, kind, provider = endpoint.split("/")
            self.asked += ["{} {} {}".format(kind, provider, value) for value in json_data["ids"]]
            return {"items": [
                dict(self._listed(name), id=DATA["titles"][name][field][provider])
                for field in ("ids" if kind == "movie" else "episode_ids",)
                for value in json_data["ids"] for name in self._by_id(field, provider, value, kind == "movie")]}
        if method == "GET":
            field = "watched" if endpoint == "/sync/watched" else "rating"
            result = {"movies": [], "episodes": []}
            for name, state in self.state.items():
                title = DATA["titles"][name]
                if state[field] is None or self.empty:
                    continue
                entry = self._listed(name)
                if title["type"] == "movie":
                    result["movies"].append(dict(entry, movie={"ids": title["ids"]}))
                else:
                    result["episodes"].append(dict(entry, episode={
                        "season": title["season"], "number": title["episode"], "ids": title["episode_ids"],
                        "show": {"ids": title["ids"]},
                    }))
            return result
        return self._write(endpoint, json_data)

    def _listed(self, name):
        state = self.state[name]
        return dict({
            "last_watched_at": state["watched"], "rated_at": self.journal.get((name, "rating")) if state["rating"] else None,
        }, **rating_fields(state["rating"]) if state["rating"] else {"rating": None})

    def _journal_row(self, name, field, at):
        title, value = DATA["titles"][name], self.state[name][field]
        row = {
            "category": "watched" if field == "watched" else "rated", "item_type": title["type"], "ids": title["ids"],
            "status": "removed" if value is None else "added", "action_at": at,
            "value_at": value if field == "watched" else None,
        }
        if field == "rating" and value is not None:
            row.update(rating_fields(value))
        if title["type"] == "episode":
            row.update(season=title["season"], episode=title["episode"],
                       episode_tmdb_id=title["episode_ids"].get("tmdb"), episode_tvdb_id=title["episode_ids"].get("tvdb"))
        return row

    def _write(self, endpoint, payload):
        self.writes += 1
        if self.fails(payload):
            raise mdblist_api.MDBListApiError("down")
        if "collection" in endpoint:
            self.sent.append("{} {}".format(
                "uncollect" if endpoint.endswith("/remove") else "collect", len(payload.get("movies") or payload["shows"])))
            return {}
        field = "watched" if "watched" in endpoint else "rating"
        remove = endpoint.endswith("/remove")
        verb = ("un" if remove else "") + ("watch" if field == "watched" else "rate")
        not_found = {"movies": [], "shows": []}
        entries = [(m["ids"], None, None, None, m) for m in payload.get("movies", [])]
        for show in payload.get("shows", []):
            for season in show["seasons"]:
                entries += [(show["ids"], season["number"], e["number"], e.get("ids"), e) for e in season["episodes"]]
        for ids, season, episode, episode_ids, entry in entries:
            name = self._find(ids, season, episode, episode_ids)
            if not name:
                not_found["movies" if season is None else "shows"].append({"ids": ids})
                continue
            self.sent.append("{} {}".format(verb, name))
            value = None if remove else entry["rating"] if field == "rating" else entry["watched_at"][:19] + "Z"
            self.change(name, field, value)
        return {"not_found": not_found}


class FakeKodi:
    def __init__(self, clock):
        self.clock, self.items, self.gone, self.refuse, self.next_id = clock, {}, {}, (), 0

    def update(self, changes):
        for name, change in changes.items():
            if change is None:
                self.gone[name] = self.items.pop(name)
            elif name in self.items:
                self.items[name].update(change)
                if "watched" in change:
                    self.set_watched(name, change["watched"], change.get("resume"))
            else:
                self.next_id += 1
                item = dict({"file": "file-{}".format(name), "watched": None, "rating": None}, **change)
                self.items[name] = dict(item, dbid=self.next_id, added=self.clock())

    def restore(self, name):
        self.items[name] = self.gone.pop(name)

    def in_file(self, name):
        return [other for other, item in self.items.items() if item["file"] == self.items[name]["file"]]

    def set_watched(self, name, value, resume=None):
        # Kodi keeps the playcount per file
        for other in self.in_file(name):
            self.items[other].update(watched=value, resume=resume)

    def play_partway(self, name):
        """Moves the date and leaves the playcount as it is."""
        for other in self.in_file(name):
            item = self.items[other]
            item["resume"] = self.clock()
            item["watched"] = item["watched"] and item["resume"]

    def refresh(self, name):
        """Reads the item's metadata again, which loses its rating."""
        self.items[name]["rating"] = None

    def _details(self, item):
        episode = item["type"] == "episode"
        ids = item.get("episode_ids") or {} if episode else item["ids"]
        details = {
            "title": "T", "uniqueid": {k: str(v) for k, v in ids.items()}, "playcount": 1 if item["watched"] else 0,
            "lastplayed": (item["watched"] or (item.get("resume") if isinstance(item.get("resume"), str) else "") or "").replace("T", " ")[:19],
            "userrating": item["rating"] or 0, "resume": {"position": 600 if item.get("resume") else 0},
            "file": item["file"], "dateadded": item["added"].replace("T", " ")[:19],
        }
        if episode:
            details.update(episodeid=item["dbid"], season=item["season"], episode=item["episode"], tvshowid=self._show_id(item))
        else:
            details["movieid"] = item["dbid"]
        return details

    @staticmethod
    def _show_id(item):
        return json.dumps(item["ids"], sort_keys=True)

    def request(self, method, params=None):
        kind = "episode" if "Episode" in method else "movie"
        of_kind = [item for item in self.items.values() if item["type"] == kind
                   and (params or {}).get("tvshowid") in (None, self._show_id(item))]
        if method in ("VideoLibrary.GetMovies", "VideoLibrary.GetEpisodes"):
            return {kind + "s": [self._details(item) for item in of_kind]}
        if method == "VideoLibrary.GetTVShows":
            shows = {self._show_id(i): i["ids"] for i in self.items.values() if i["type"] == "episode"}
            return {"tvshows": [
                {"tvshowid": key, "uniqueid": {k: str(v) for k, v in ids.items()}} for key, ids in shows.items()
            ]}
        if method == "VideoLibrary.GetTVShowDetails":
            return {"tvshowdetails": {"uniqueid": {k: str(v) for k, v in json.loads(params["tvshowid"]).items()}}}
        found = [(name, i) for name, i in self.items.items() if i["type"] == kind and i["dbid"] == params[kind + "id"]]
        if not found:
            raise utils.JSONRPCError("Invalid params")
        name, item = found[0]
        if method.startswith("VideoLibrary.Get"):
            return {kind + "details": self._details(item)}
        if name in self.refuse:
            raise utils.JSONRPCError("refused")
        if "userrating" in params:
            item["rating"] = int(params["userrating"]) or None
        if "playcount" in params:
            played = params.get("lastplayed") or (item["watched"] or "")
            # A resume point stays, unless cleared too
            resume = None if params.get("resume") == {"position": 0, "total": 0} else item.get("resume")
            self.set_watched(name, played.replace(" ", "T")[:19] + "Z" if params["playcount"] else None, resume)
        return "OK"


class World:
    def __init__(self):
        self.time, self.connected = datetime.datetime(2026, 12, 1), True
        self.kodi, self.mdblist = FakeKodi(self.now), FakeMDBList(self.now)

    def now(self):
        return self.time.strftime(ISO)

    def state(self):
        library = {name: {f: item[f] for f in ("watched", "rating")} for name, item in self.kodi.items.items()}
        return copy.deepcopy((library, self.mdblist.state))

    def add(self, name, title="matrix", watched=None, rating=None, **extra):
        data = DATA["titles"][title]
        numbers = {} if data["type"] == "movie" else {"season": data["season"], "episode": data["episode"]}
        self.kodi.update({name: dict({
            "type": data["type"], "ids": {"tmdb": data["ids"]["tmdb"]}, "watched": watched, "rating": rating}, **dict(numbers, **extra))})

    def sync(self, run=sync_orchestrator.run):
        """An hour later. Returns what was sent."""
        self.time += datetime.timedelta(minutes=67)
        self.mdblist.sent.clear()
        run()
        return self.mdblist.sent

    def change(self, title, field, value):
        self.time += datetime.timedelta(minutes=67)
        self.mdblist.change(title, field, value)

    def watched_event(self, *names):
        """Kodi says these were just marked watched or unwatched, or played."""
        live_sync.push({
            (self.kodi.items[name]["type"], self.kodi.items[name]["dbid"]): (1 if self.kodi.items[name]["watched"] else 0, self.now()[:19], 0)
            for name in names})

    def rating_changed(self, name):
        """As if Kodi said so."""
        snapshot, dbid = library_snapshot.build_ratings_snapshot(), self.kodi.items[name]["dbid"]
        title_sync.push(title_sync.RATINGS, [
            (record, self.now()[:19]) for record in snapshot["movie_records"] + snapshot["episode_records"] if record["dbid"] == dbid])

    @contextlib.contextmanager
    def offline(self):
        """MDBList takes nothing."""
        self.mdblist.fails = lambda payload: True
        try:
            yield
        finally:
            self.mdblist.fails = lambda payload: False


class SyncTestCase(unittest.TestCase):
    """A test with its own World, which the add-on's modules talk to."""
    maxDiff = None

    def setUp(self):
        zone = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.addCleanup(time.tzset)
        self.addCleanup(lambda: os.environ.pop("TZ") if zone is None else os.environ.update(TZ=zone))

    @contextlib.contextmanager
    def world(self, collection=False):
        world = World()
        directory = tempfile.mkdtemp(prefix="mdblist-scenario-")
        world.state_path = os.path.join(directory, "sync_state.json")
        settings = {"sync.watched.enabled": True, "sync.ratings.enabled": True, "sync.collection.enabled": collection}
        patches = [
            mock.patch.object(sync_state, "_state_path", lambda: world.state_path),
            mock.patch.object(mdblist_api, "request", lambda *args, **kwargs: world.mdblist.request(*args, **kwargs)),
            mock.patch.object(sync_orchestrator, "_bool_setting", lambda name, default=False: settings.get(name, False)),
            mock.patch.object(title_sync, "now", lambda: world.now()[:19]),
            mock.patch.object(time, "sleep"),
            mock.patch.object(live_sync.xbmc, "Monitor", return_value=mock.Mock(**{"waitForAbort.return_value": False})),
            mock.patch.object(mdblist_api, "is_connected", lambda: world.connected),
            mock.patch.object(player_monitor, "is_connected", lambda: world.connected),
            mock.patch.object(title_sync.sync_payload, "_rejected", set()),
            mock.patch.object(sync_orchestrator, "_scanned", False),
            # A daily sync is a step of its own
            mock.patch.object(sync_orchestrator, "_is_full_sync_due", return_value=False),
            mock.patch.object(sync_orchestrator, "_next_scan_sync", 0.0),
        ]
        for module in (library_snapshot, title_sync):
            patches.append(mock.patch.object(module, "jsonrpc_request", lambda *args, **kwargs: world.kodi.request(*args, **kwargs)))
        for patch in patches:
            patch.start()
        try:
            yield world
        finally:
            for patch in patches:
                patch.stop()
            shutil.rmtree(directory, True)


class SyncScenarioTests(SyncTestCase):
    def _run(self, scenario):
        with self.world() as world:
            steps = list(scenario["steps"])
            if scenario["name"] in KODI_ENDS:
                steps[-1] = {"expect": dict(steps[-1]["expect"], **KODI_ENDS[scenario["name"]])}
            for number, step in enumerate(steps, 1):
                world.time += datetime.timedelta(hours=1)
                self._step(world, step, "{}, step {}".format(scenario["name"], number))
            if not scenario.get("loose"):
                before = world.state()
                world.mdblist.sent.clear()
                for _ in range(2):
                    world.time += datetime.timedelta(hours=1)
                    self._step(world, {"sync": "daily"}, scenario["name"])
                self.assertEqual(world.mdblist.sent, [], "sent again once settled")
                self.assertEqual(world.state(), before, "changed once settled")

    def _step(self, world, step, where):
        if "library" in step:
            # While the add-on isn't running
            world.kodi.update(step["library"])
        elif "restore" in step:
            world.kodi.restore(step["restore"])
        elif "mdblist" in step:
            for name, change in step["mdblist"].items():
                for field, value in change.items():
                    if value != world.mdblist.state[name][field]:
                        world.mdblist.change(name, field, value)
        elif "mdblist_empty" in step:
            world.mdblist.empty = step["mdblist_empty"]
        elif "refuse" in step:
            world.kodi.refuse = step["refuse"]
        elif "now" in step:
            world.time = datetime.datetime.strptime(step["now"], ISO)
        elif "days" in step:
            world.time += datetime.timedelta(days=step["days"])
        elif "live" in step:
            if not step.get("added"):
                world.watched_event(step["live"])
                world.rating_changed(step["live"])
        elif "unsent" in step:
            with world.offline():
                for event in (world.watched_event, world.rating_changed):
                    with contextlib.suppress(mdblist_api.MDBListApiError):
                        event(step["unsent"])
        elif step.get("sync") == "daily":
            sync_orchestrator.run(allow_remove=True)
        elif step.get("sync") == "activity":
            sync_orchestrator.check_activity()
        else:
            self._expect(world, step["expect"], where)

    def _expect(self, world, expected, where):
        if "sent" in expected:
            self.assertEqual(sorted(world.mdblist.sent), expected["sent"], where)
        world.mdblist.sent.clear()
        library, mdblist = world.state()
        for side, actual in (("library", library), ("mdblist", mdblist)):
            for name, state in expected.get(side, {}).items():
                self.assertEqual({field: actual[name][field] for field in state}, state, "{}: {} {}".format(where, side, name))

    def test_scenarios(self):
        for scenario in DATA["scenarios"]:
            with self.subTest(scenario["name"]):
                self._run(scenario)


if __name__ == "__main__":
    unittest.main()
