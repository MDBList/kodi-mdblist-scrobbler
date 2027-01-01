# Changelog

## [1.3.23] - 2027-01-01

* Fixed the debug log including file paths from your library, which could contain the user name and password of a network share. If you posted a debug log publicly and your share's path has a password in it, change that password.
* Fixed the sync stopping with an error at a file whose name isn't valid UTF-8.
* Closing Kodi no longer waits for a watched change that's still being retried.

## [1.3.22] - 2026-12-31

* New option in Settings > Sync, off by default: resume points from MDBList, to continue in Kodi what you paused on another device.
* Watched and ratings sync is rewritten and simpler. A change that can't be sent is kept, also when Kodi is closed, and sent once MDBList can be reached.
* Clearing a rating in Kodi no longer removes it from MDBList, as Kodi also loses ratings when a title's information is refreshed. To remove one, clear it on MDBList.
* Several copies of a title in your library now share the same watched status and rating.
* A title finished on another device no longer keeps its resume point.
* Skipping through a video is sent as one seek.
* The daily full sync also happens on devices that are switched off every night.
* Fixed a power loss while the login is saved disconnecting the account. The Status setting now shows when the login has expired.

## [1.3.21] - 2026-12-25

* Fixed a rating given after playback being lost without a message, and the next playlist item possibly not being scrobbled, when the add-on's sync data file couldn't be read or written, for example while a backup had it locked.
* In the same case, checking MDBList for changes no longer stops with an error, and a sync that worked is still shown as complete.
* Disconnecting now clears the old account's sync data even if the file can't be read.

## [1.3.20] - 2026-12-25

* Deleting a title from Kodi, or replacing its file, no longer removes its watched status and rating from MDBList. Only the collection follows what's in your library.
* A title whose metadata gains an id, such as a TMDb id, is no longer removed from MDBList.
* Starting a watched title again and stopping partway is no longer sent to MDBList as a new watch.
* Rated episodes are now sent with their own TMDb/TVDB ids, so MDBList rates the right episode where your library numbers them differently from TMDb.
* A sync state file that can't be read is no longer replaced by an empty one.

## [1.3.19] - 2026-12-23

* Fixed one watched or rating change Kodi refused making the next sync re-check everything, which could unwatch titles MDBList doesn't list and undo rating changes not sent to MDBList yet. Only that item is tried again now.
* A rating you change in Kodi is no longer overwritten by MDBList's before it's sent, including one changed while a sync runs. It's sent on the next sync.
* A full sync (for example after Kodi was off for over a month) no longer unwatches titles MDBList couldn't identify, or a second copy of a title in your library.
* Fixed a finished playlist item being sent with the next item's position when Kodi had already started it, which could lose that item's watch.
* The login QR code is now drawn by Kodi itself instead of an online QR service, and is kept in the add-on's own folder.
* Errors in the log no longer include request addresses, which could contain your API key or login code.

## [1.3.18] - 2026-12-23

* Fixed the rating prompt and the stop/end scrobble going by a playback position up to 15 minutes old. The position is now refreshed every few seconds, and playback that reaches the end counts as the whole runtime (#5). A stream that drops early isn't counted as watched to the end.
* Fixed the next item in a playlist, or the same file playing again (repeat), having its position taken for the item that just finished, which could lose that item's watch.
* A change you make in Kodi while a sync runs is no longer overwritten by what that sync pulls from MDBList; it's sent on the next sync.
* Fixed a watch pulled from MDBList for one episode of a multi-episode file (e.g. S10E17-18) making the next sync send the file's other episodes back with the wrong date.
* An item Kodi refuses a watched or rating change for is tried once more by the next full sync.
* Scrobbling moved to MDBList's v2 scrobble API, and sessions show as "Kodi (MDBList add-on)" on MDBList.
* Fixed one movie or episode Kodi refuses a watched or rating change for (e.g. removed from the library during a sync) failing the whole sync. That item is now skipped with a warning in the log and the rest of the sync carries on.

## [1.3.17] - 2026-10-30

* Fixed watch times being off by an hour for anything watched on the other side of a daylight-saving change, which made every such watch be sent to MDBList again after each switch.

## [1.3.16] - 2026-10-28

* Interval scrobbles are now sent every 15 minutes by default instead of every 10 seconds, which used up the daily API limit for some users. The interval is now set in minutes (5 to 60), and existing settings are reset to the new default.

## [1.3.15] - 2026-10-22

* New: optionally send your files' media info (resolution, HDR, audio, channels, 3D) with collection sync. Off by default; turn it on under Settings > Sync.
* Fixed interval scrobbles leaking timers on rapid playback changes (e.g. skipping through a playlist), which kept sending scrobbles until Kodi restarted and could use up the daily API limit (#4).
* Interval scrobbles now pause when MDBList's rate limit is hit, until it resets, and stop for the rest of a playback when MDBList doesn't recognize the title. The interval setting now has a 10-second minimum.
* Fixed every sync failing once the addon hadn't synced for 30 days. It now runs a full sync instead.

## [1.3.14] - 2026-10-01

* Fixed the background sync failing every 10 minutes after the addon's settings or Sync now had been used, which kept retrying the same changes from MDBList.

## [1.3.13] - 2026-10-01

* Fixed the daily or manual sync unwatching episodes stored as one multi-episode file (e.g. S10E17-18), which MDBList counts as one episode or numbers differently. Since Kodi keeps one play count per file, this could unwatch both episodes.
* Fixed the first watched sync sending the whole Kodi history to MDBList if something was marked watched before it ran.
* Live sync log lines now show the item title instead of 'None'.

## [1.3.12] - 2026-09-30

* Fixed every sync check that saw new activity running a slow full watched sync, after a sync that held back unwatching items (e.g. right after an update). Regular checks now stay incremental; held items are rechecked on the daily or manual sync.
* Fixed full watched syncs rewriting every already-synced item in the Kodi library, which was slow and put heavy load on shared MySQL libraries.
* The debug log now names each item whose unwatch is held back, and each watched/unwatched change sent to MDBList right away.

## [1.3.11] - 2026-09-30

* Fixed the first two-way watched sync sending your whole Kodi watch history to MDBList, which re-dated watches and could un-drop dropped shows. It now pulls MDBList's history first and only sends what MDBList doesn't have.
* Fixed watched dates pulled from MDBList sometimes being saved in Kodi one second early, which made later syncs send them back as new watches.
* Watched dates that differ from the last synced value by a minute or less are no longer sent as new watches, so installs upgraded from older versions stop re-sending their history.
* Fixed live TV being scrobbled as a movie and showing the rating prompt when stopped.
* Fixed PVR recordings possibly being scrobbled or rated as an unrelated movie.

## [1.3.10] - 2026-09-29

* Fixed a watch then unwatch (or rating then removal) pulled from MDBList in the same sync only applying the first change.
* Fixed changes pulled before a failed sync being pushed back on the next sync; they are now recorded as synced even when a later item fails.
* The rating prompt now reports when saving to MDBList failed instead of showing a plain success.

## [1.3.9] - 2026-09-29

* Fixed ratings changed or removed in MDBList being pushed back: after a sync pulled a rating from MDBList, the next sync sent it back as a new local rating, which could undo a later change there. Pulled ratings are now recorded as synced.

## [1.3.8] - 2026-09-29

* Fixed an item unwatched in MDBList staying watched: after a sync pulled a watched state from MDBList, the next sync pushed it back as a new local watch, undoing a later unwatch in MDBList. Pulled changes are now recorded as synced.

## [1.3.7] - 2026-09-29

* Scrobbles and watched sync now send each episode's own tvdb/tmdb id, so MDBList records the exact episode even when the library numbers it differently from TMDb (common for anime with TheTVDB metadata). Season/episode numbers remain the fallback.

## [1.3.6] - 2026-09-13

* Fixed the rating prompt's "Save to MDBList" being controlled by the Sync settings' ratings toggle (unrelated to the prompt, and off by default) -- it's now its own "Save to MDBList" setting in the Rating category, alongside "Save to Kodi library", so enabling the rating prompt is enough on its own.
* Fixed the rating prompt showing no feedback at all when nothing could actually be saved (no supported provider IDs on a non-library/plugin-streamed item, an API error, or a sync running at the same moment) -- it now shows an error notification and logs the specific reason.

## [1.3.5] - 2026-09-09

* Fixed the addon taking 5+ seconds to stop on every Kodi quit, forcing Kodi to kill it instead of a clean shutdown -- its background sync/activity/ratings polling threads are now stopped as soon as shutdown begins.

## [1.3.4] - 2026-09-09

* Fixed watched/ratings sync missing episodes for shows where a different season/episode numbering is used than MDBList's own data (a common mismatch for anime, e.g. between TheTVDB and TMDb). Episodes are now matched by their own tmdb/tvdb id first, before falling back to season/episode number.
* Disconnecting from MDBList now wipes local sync bookkeeping, so reconnecting (same or a different account) does a clean full resync instead of diffing against a stale or foreign baseline.
* Added Debug-level logging of the full-vs-incremental pull decision, cursor value, and fetched/skipped item counts for watched and ratings pulls, to make sync behavior easier to diagnose.

## [1.3.3] - 2026-09-07

* Fixed a rare failure mode where a sync running right after Kodi starts, a library scan/clean finishes, or a temporarily unreadable video library could be misread as "everything was removed" and push that as a mass removal to MDBList (or, in the reverse direction, unwatch a batch of items locally). Removals are now only ever applied on a deliberate sync (the 24-hour background sync or manual "Sync now"), and a suspiciously empty or oversized removal batch is held and retried on the next sync instead of applied.

## [1.3.2] - 2026-09-05

* Fixed hitting MDBList's rate limit on a large first sync: requests are now paced under the server's short-window write budget, and a 429 is retried using the server's own requested wait instead of aborting the whole sync.
* Fixed losing sync progress if a run is interrupted: push progress is now saved per-batch instead of only at the end, so a later failure no longer forces redoing already-pushed items.

## [1.3.1] - 2026-09-04

* Fixed watched sync: a rewatch that only updated the watched date (without changing membership) could be silently dropped by the scheduled full sync, and would only reach MDBList via the live push on stop.

## [1.3.0] - 2026-09-02

* Renamed from "MDBList Scrobbler" to "MDBList" -- the addon now does a lot more than scrobble.
* Added two-way watched status sync between Kodi and MDBList.
* Added two-way ratings sync between Kodi and MDBList.
* Added library/collection sync: MDBList reflects exactly what's in your Kodi library, including when you remove something (Kodi to MDBList only).
* Watched/rating changes made in Kodi (native "mark as watched", the rate dialog, another addon) now reach MDBList right away instead of waiting for the next scheduled sync.
* Changes made on MDBList, or on another device, are checked for and pulled into Kodi in the background.
* New **Settings > Sync** category: a toggle per feature (all off by default), a "Sync now" action, and a "Last sync" status field.
* The rating prompt's "Save to MDBList" is now controlled by the Sync settings' ratings toggle instead of its own separate setting.

## [1.0.0] - pending

* Initial release