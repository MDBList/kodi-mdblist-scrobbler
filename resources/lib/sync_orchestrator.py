import contextlib
import threading

import xbmc
import xbmcaddon
import xbmcgui

from resources.lib import collection_sync, library_snapshot, sync_state, title_sync
from resources.lib.mdblist_api import MDBListApiError, fetch_last_activities
from resources.lib.utils import JSONRPCError

_lock = threading.Lock()

CATEGORIES = ("watched", "ratings", "collection")

# /sync/last_activities buckets that matter for our pull direction -- see
# check_activity(). collected_at exists too but collection sync is push-only,
# so there's nothing for us to pull in reaction to it changing.
WATCHED_ACTIVITY_KEYS = ("watched_at", "season_watched_at", "episode_watched_at")
RATING_ACTIVITY_KEYS = ("rated_at",)
# Removals (unwatch, unrate) do NOT bump the per-bucket timestamps above --
# confirmed against api.mdblist's SyncWatchedRemove/SyncRatingsRemove, which
# only clear the per-item state and separately bump journal_at via
# _bulk_write_journal. Without checking journal_at too, an unwatch/unrate
# never trips this gate and pull() never runs for it.
JOURNAL_ACTIVITY_KEYS = ("journal_at",)


@contextlib.contextmanager
def try_lock():
    """Non-blocking acquire held for the duration of the `with` block, for a
    caller that can leave its work to the sync in progress."""
    acquired = _lock.acquire(blocking=False)
    try:
        yield acquired
    finally:
        if acquired:
            _lock.release()


def wait_lock():
    """For the `with` block: held once the sync in progress, if any, is done."""
    return _lock


def _addon():
    return xbmcaddon.Addon()


def _bool_setting(setting_id, default=False):
    try:
        return _addon().getSettings().getBool(setting_id)
    except Exception:
        return default


def _notify(message, error=False):
    icon = xbmcgui.NOTIFICATION_ERROR if error else xbmcgui.NOTIFICATION_INFO
    xbmcgui.Dialog().notification("MDBList Sync", message, icon, 4000)


def _set_setting(setting_id, value):
    try:
        _addon().setSettingString(setting_id, value)
    except Exception:
        pass


def _record_summary(summary):
    try:
        sync_state.set_last_sync_summary(summary)
    except sync_state.SyncStateError as exception:
        # The sync itself worked
        xbmc.log("MDBList Sync: run summary not saved - {}".format(exception), level=xbmc.LOGWARNING)
    xbmc.log("MDBList Sync: run complete - {}".format(summary), level=xbmc.LOGDEBUG)
    try:
        _addon().setSettingString("sync_last_run", _summary_text(summary))
    except Exception:
        pass


def _sync_titles(category, snapshot, server_time, reads, summary):
    """Returns False when there was no library to sync."""
    counts = title_sync.sync(category, snapshot, server_time, reads)
    if counts is None:
        return False
    summary["{}_push".format(category)], summary["{}_pull".format(category)] = counts
    return True


def run(notify=False, allow_remove=False):
    """Full run: watched and ratings both ways (see title_sync), collection
    push-only. Rebuilds the local library snapshot unconditionally, so this is
    the expensive path. Safe to call from multiple trigger points (library
    scan, periodic timer, manual action) -- overlapping calls are skipped
    rather than queued or run concurrently.

    allow_remove: whether items gone from the library may be removed from the
    collection -- see sync_payload.diff_and_reconcile. Defaults to False; only
    main_monitor's 24h timer and manual "Sync now" pass True. Watched and
    ratings don't need it: nothing gone from the library changes those."""
    if not _lock.acquire(blocking=False):
        xbmc.log("MDBList Sync: run already in progress, skipping", level=xbmc.LOGDEBUG)
        return None

    try:
        watched_enabled = _bool_setting("sync.watched.enabled")
        ratings_enabled = _bool_setting("sync.ratings.enabled")
        collection_enabled = _bool_setting("sync.collection.enabled")

        if not (watched_enabled or ratings_enabled or collection_enabled):
            xbmc.log("MDBList Sync: nothing enabled, skipping run", level=xbmc.LOGDEBUG)
            if notify:
                _notify("Nothing to sync - enable Sync settings first")
            return None

        summary = {}

        try:
            # snapshot/server_time fetch live inside this try: a failed Kodi
            # library query must abort the whole run rather than let
            # diff-based reconciliation treat an incomplete snapshot as "the
            # library is empty" and push bulk removals.
            # Reading every file's streamdetails is slow on a big library (and
            # holds _lock meanwhile), so media info is opt-in
            snapshot = library_snapshot.build_snapshot(
                include_media=collection_enabled and _bool_setting("sync.collection.media")
            )

            # A successful-but-empty JSON-RPC response (library not yet loaded,
            # video DB just reset) isn't a JSONRPCError, but next to a
            # remembered collection it's never a real user action: treated as
            # an RPC failure, or a small collection would be removed whole.
            has_local_media = any(True for _ in library_snapshot.iter_movies(snapshot)) or \
                any(True for _ in library_snapshot.iter_episodes(snapshot))
            if not has_local_media and sync_state.get_known_items("collection"):
                xbmc.log(
                    "MDBList Sync: run aborted - Kodi library snapshot is empty but remote state is not; "
                    "treating as an unreliable read rather than a real removal", level=xbmc.LOGERROR
                )
                # Surfaced unconditionally, not gated on `notify` -- a run
                # that silently did nothing at all is the one outcome the
                # user must be able to notice even from a background timer
                # run, same reasoning as the skipped-removal note in
                # _summary_text below.
                _set_setting(
                    "sync_last_run",
                    "sync skipped - local library looks empty ({})".format(xbmc.getInfoLabel("System.Time")),
                )
                if notify:
                    _notify("Sync skipped: local library looks empty", error=True)
                return None

            # A server-provided watermark rather than the device's own clock,
            # which can drift and under-cover the next incremental window.
            # Fetched once per run and reused for both pulls below.
            server_time, reads = fetch_last_activities().get("server_time"), title_sync.Reads()

            for category, enabled in ((title_sync.WATCHED, watched_enabled), (title_sync.RATINGS, ratings_enabled)):
                if enabled:
                    _sync_titles(category, snapshot, server_time, reads, summary)

            if collection_enabled:
                summary["collection_push"] = collection_sync.push(snapshot, allow_remove=allow_remove)
        except (MDBListApiError, JSONRPCError, sync_state.SyncStateError) as exception:
            xbmc.log("MDBList Sync: run failed - {}".format(exception), level=xbmc.LOGERROR)
            if notify:
                _notify("Sync failed: {}".format(str(exception)[:60]), error=True)
            return None

        _record_summary(summary)
        if notify:
            _notify("Sync complete")

        return summary
    finally:
        _lock.release()


def _bucket_advanced(seen, current, keys):
    return any(current.get(key) and current.get(key) != seen.get(key) for key in keys)


def check_activity(notify=False):
    """Cheap poll for the fast timer: check /sync/last_activities (a single
    lightweight GET -- its own docstring recommends calling it first to
    decide which buckets changed) and only pay for the expensive library
    snapshot rebuild + pull when a relevant bucket actually advanced since
    our last check. Independent of run() -- the slower full run still
    happens on scan/periodic/manual, covering push and acting as a
    reconciliation safety net for anything this misses."""
    if not _lock.acquire(blocking=False):
        xbmc.log("MDBList Sync: activity check skipped, a run is already in progress", level=xbmc.LOGDEBUG)
        return None

    try:
        watched_enabled = _bool_setting("sync.watched.enabled")
        ratings_enabled = _bool_setting("sync.ratings.enabled")
        if not (watched_enabled or ratings_enabled):
            return None

        try:
            activities = fetch_last_activities()
        except MDBListApiError as exception:
            xbmc.log("MDBList Sync: activity check failed - {}".format(exception), level=xbmc.LOGDEBUG)
            return None

        seen = sync_state.get_last_activities_seen()
        # journal_at covers removals for both categories (it doesn't say which),
        # so an advance there is checked as a possible change for whichever
        # categories are enabled, same as an advance in their own bucket.
        journal_advanced = _bucket_advanced(seen, activities, JOURNAL_ACTIVITY_KEYS)
        watched_changed = watched_enabled and (_bucket_advanced(seen, activities, WATCHED_ACTIVITY_KEYS) or journal_advanced)
        ratings_changed = ratings_enabled and (_bucket_advanced(seen, activities, RATING_ACTIVITY_KEYS) or journal_advanced)
        # Also when a change made in Kodi couldn't be sent
        watched_changed = watched_changed or (watched_enabled and title_sync.has_queued(title_sync.WATCHED))
        ratings_changed = ratings_changed or (ratings_enabled and title_sync.has_queued(title_sync.RATINGS))

        if not (watched_changed or ratings_changed):
            # Advance the watermark only when there's nothing to follow up
            # on. If a pull below fails, the watermark must stay put so this
            # gets retried on the next check instead of silently marked
            # "seen" -- see the matching comment further down.
            sync_state.set_last_activities_seen(activities)
            xbmc.log("MDBList Sync: activity check found nothing new", level=xbmc.LOGDEBUG)
            return None

        snapshot = library_snapshot.build_snapshot()
        summary = {}
        server_time, reads = activities.get("server_time"), title_sync.Reads()

        try:
            for category, changed in ((title_sync.WATCHED, watched_changed), (title_sync.RATINGS, ratings_changed)):
                if changed and not _sync_titles(category, snapshot, server_time, reads, summary):
                    return None  # the next check looks at the same news again
        except (MDBListApiError, JSONRPCError, sync_state.SyncStateError) as exception:
            xbmc.log("MDBList Sync: activity-triggered pull failed - {}".format(exception), level=xbmc.LOGERROR)
            if notify:
                _notify("Sync failed: {}".format(str(exception)[:60]), error=True)
            return None

        # Only reached on success, so a failed pull above leaves the
        # watermark where it was and gets retried on the next check.
        sync_state.set_last_activities_seen(activities)

        _record_summary(summary)
        if notify:
            _notify("Sync complete")

        return summary
    except sync_state.SyncStateError as exception:
        # The watermark couldn't be read or saved: the next check tries again
        xbmc.log("MDBList Sync: activity check failed - {}".format(exception), level=xbmc.LOGWARNING)
        return None
    finally:
        _lock.release()


def check_ratings_local(notify=False):
    """Frequent local ratings-only poll. Kodi's native "Rate" UI (video info
    dialog) does not reliably announce VideoLibrary.OnUpdate the way marking
    watched does -- confirmed by log inspection, no notification arrives for
    a rating made that way -- so the live listener alone can't catch it.
    Uses library_snapshot.build_ratings_snapshot(), a much lighter query than
    the full snapshot, and only asks MDBList for anything when a rating did
    change here, so polling this frequently is cheap."""
    if not _lock.acquire(blocking=False):
        xbmc.log("MDBList Sync: ratings check skipped, a run is already in progress", level=xbmc.LOGDEBUG)
        return None

    try:
        if not _bool_setting("sync.ratings.enabled"):
            return None

        try:
            snapshot = library_snapshot.build_ratings_snapshot()
            if not title_sync.has_rating_changes(snapshot):
                return None
            summary = {}
            _sync_titles(title_sync.RATINGS, snapshot, fetch_last_activities().get("server_time"), title_sync.Reads(), summary)
        except (MDBListApiError, JSONRPCError, sync_state.SyncStateError) as exception:
            xbmc.log("MDBList Sync: local ratings sync failed - {}".format(exception), level=xbmc.LOGERROR)
            if notify:
                _notify("Sync failed: {}".format(str(exception)[:60]), error=True)
            return None

        _record_summary(summary)
        if notify:
            _notify("Sync complete")

        return summary
    finally:
        _lock.release()


def _summary_text(summary):
    import datetime
    parts = []
    for category in CATEGORIES:
        push = summary.get("{}_push".format(category))
        if push and (push.get("pushed_add") or push.get("pushed_remove") or push.get("skipped_remove") or push.get("rejected")):
            text = "{} push +{}/-{}".format(category, push.get("pushed_add", 0), push.get("pushed_remove", 0))
            if push.get("rejected"):
                text += " ({} rejected, see log)".format(push["rejected"])
            if push.get("skipped_remove"):
                # .get with a default everywhere -- an old last_run blob
                # persisted by a prior version of this add-on won't have
                # this key at all.
                text += " ({} skipped, see log)".format(push.get("skipped_remove", 0))
            parts.append(text)
        pull = summary.get("{}_pull".format(category))
        if pull and pull.get("pulled_applied"):
            parts.append("{} pull {}".format(category, pull["pulled_applied"]))
    return "{} ({})".format(", ".join(parts) or "no changes", datetime.datetime.now().strftime("%Y-%m-%d %H:%M"))


def run_async(notify=False, allow_remove=False):
    thread = threading.Thread(target=run, kwargs={"notify": notify, "allow_remove": allow_remove})
    thread.daemon = True
    thread.start()


def check_activity_async(notify=False):
    thread = threading.Thread(target=check_activity, kwargs={"notify": notify})
    thread.daemon = True
    thread.start()


def check_ratings_local_async(notify=False):
    thread = threading.Thread(target=check_ratings_local, kwargs={"notify": notify})
    thread.daemon = True
    thread.start()
