# MDBList for Kodi

This addon connects Kodi to MDBList: live scrobbling while you watch, plus two-way sync for watched status and ratings, one-way library/collection sync, watchlist add/remove/browse, and an optional post-playback rating prompt.

## Features

| Feature | Direction | Notes |
|---------|-----------|-------|
| Live scrobbling | Kodi → MDBList | Real-time progress updates while playing |
| Watched status sync | Two-way | Live push on any watched/unwatched change, remote changes pulled in the background |
| Ratings sync | Two-way | Sent within 2 minutes, remote changes pulled in the background |
| Resume points | MDBList → Kodi | Off by default: continue in Kodi what you paused on another device |
| Library/collection sync | Kodi → MDBList | Reflects what's actually in your Kodi library, including removals |
| Watchlist | Add / remove / browse | Context menu add/remove, plus a browsable watchlist directory |
| Rating prompt | Kodi → MDBList (+ Kodi library) | Optional dialog after playback |

## Installation

The recommended installation method is through the MDBList Kodi Repository, so Kodi can receive add-on updates automatically.

1. In Kodi, enable **Unknown sources** under **Settings > System > Add-ons**.
2. Open **Settings > File manager > Add source**.
3. Add this source URL:

   ```text
   https://linaspurinis.github.io/repository.mdblist/
   ```

4. Name the source `MDBList`.
5. Open **Add-ons > Install from zip file**.
6. Select the `MDBList` source and install:

   ```text
   repository.mdblist-1.0.0.zip
   ```

7. Open **Add-ons > Install from repository > MDBList Kodi Repository** and install **MDBList**.

You can also download the repository installer directly:

```text
https://linaspurinis.github.io/repository.mdblist/repository.mdblist-1.0.0.zip
```

After that, connect your MDBList account (or configure an API key) in the addon settings.

## Scrobbling

The addon sends HTTP POST requests containing a JSON payload.

A request is sent once the playback starts, pauses, resumes, seeks or stops. Several seeks in a row are sent as one, 3 seconds after the last.

Additionally, the current progress is sent at a regular interval while a movie or episode plays (i.e. not paused): every 15 minutes by default, adjustable from 5 to 60 minutes under **Settings > Scrobbling > Update interval**. MDBList runs a session's progress on from the last request, so the interval only matters when Kodi exits without sending a stop (a crash, or the device going to sleep).

Events are mapped to MDBList endpoints as follows:

| Event    | MDBList endpoint     |
|----------|----------------------|
| start    | /v2/scrobble/start   |
| pause    | /v2/scrobble/pause   |
| resume   | /v2/scrobble/start   |
| stop     | /v2/scrobble/stop    |
| end      | /v2/scrobble/stop    |
| seek     | /v2/scrobble/start   |
| interval | /v2/scrobble/start   |

Each event can be enabled or disabled individually in the addon settings.

Only a stop (or end) at or past 80% records the play in MDBList's watch history; a start or pause never does, and a pause keeps the position to resume from. A play already recorded within the last 24 hours isn't recorded again. Keep the **stop** and **end** events enabled, or plays aren't recorded by scrobbling (the watched-status sync still sends Kodi's own watched marks).

### Playback progress reporting

The `progress` property is especially useful in combination with the `interval` event as it contains the current playback progress. But the progress is also included in other events like `pause`, `seek` or `stop`.

Progress is sent as a percentage (0-100) in the `progress` field.

### Payload structure

The following examples provide the usual structure which will be used for sending the data to MDBList.

**Movies**

```json
{
  "movie": {
    "ids": {
    "imdb": "tt0088763"
    }
  },
  "progress": 0.0,
  "app_name": "Kodi (MDBList add-on)",
  "app_version": "1.3.22"
}
```

**Episodes**

```json
{
  "show": {
    "ids": {
      "tvdb": "75897"
    },
    "season": {
      "number": 20,
      "episode": {
        "number": 1
      }
    }
  },
  "progress": 0.0,
  "app_name": "Kodi (MDBList add-on)",
  "app_version": "1.3.22"
}
```

## Sync (watched status, ratings, collection)

All are configured under **Settings > Sync**, and are off by default:

| Setting | Description |
|---------|-------------|
| Sync watched status (two-way) | `sync.watched.enabled` |
| Sync ratings (two-way) | `sync.ratings.enabled` |
| Sync library/collection status (Kodi to MDBList only) | `sync.collection.enabled` |
| Also send media info (resolution, HDR, audio) | `sync.collection.media`, default off -- sends each file's media info with the collection; reading it makes full syncs slower on big libraries |
| Resume points from MDBList | `sync.resume.enabled`, default off -- see below |
| Sync after library scan finishes | `sync.on_library_scan`, default on |
| Sync now | Runs a full sync immediately |
| Last sync | Read-only status of the most recent run |

**Not everything is instant.** Watched-status changes made in Kodi push to MDBList immediately. Rating changes made through Kodi's native UI can take up to 2 minutes to reach MDBList (see why below). Changes made on MDBList, or on another device, can take up to 10 minutes to reach Kodi -- and in rare cases up to a day, if the faster check misses something. If you need it sooner, use **Sync now**.

### How changes reach MDBList (push)

- **Watched status**: any local watched/unwatched change (native Kodi "mark as watched", another addon, or finishing a play) is sent right away.
- **Ratings**: Kodi doesn't tell add-ons when a rating changes, so a lightweight local check looks for new and changed ones every 2 minutes.
- **Library/collection**: additions are sent when a Kodi library scan finishes (at most every 10 minutes: scans in between are synced together). Titles deleted from Kodi are removed only by the daily full sync or "Sync now".
- If MDBList rejects a watched change or rating in a batch, the add-on retries it once. A second rejection is logged and skipped. Rejected collection items are tried again by the daily sync or "Sync now", not after every library scan.
- **If MDBList can't be reached**, the change is kept and sent by the next check, within about 10 minutes.
- **If your MDBList account reached its daily API limit** (1000 calls for free accounts, shared by all apps, reset at midnight UTC), changes are kept and sent once it allows them again.
- **Clearing a rating in Kodi** doesn't remove it from MDBList: it comes back to Kodi within a few minutes. Kodi doesn't tell add-ons that a rating was cleared, and also loses it when you refresh a title's information. To remove a rating, clear it on MDBList.
- **Deleted titles**: removing a title from the Kodi library, or replacing its file, leaves its watched status and rating on MDBList; only the collection follows what's in the library.
- Marking a title unwatched is sent only while Kodi is running with this add-on on. A new watch or rating given without it is picked up later.

### How changes reach Kodi (pull)

- A lightweight check against MDBList's activity feed runs every 10 minutes; if watched status or ratings actually changed remotely, the affected item(s) are pulled and applied to the Kodi library.
- A full sync additionally runs when Kodi starts, on library scan, and on manual "Sync now". Once 24 hours have passed since the last complete one, the 10-minute check does it, so it also happens on a device that's switched off every night.
- A change Kodi refuses to save (e.g. its database is busy) is skipped with a warning in the log and tried again by the next sync. The rest of the sync carries on.
- A title is unwatched or un-rated in Kodi only when it was removed on MDBList. If the add-on hasn't synced for more than 30 days, removals made in that time are missed.
- A title added to the library gets the watch and rating it has on MDBList.
- A title that's in the library more than once has one watched state and rating: changing one copy changes the others.
- A change you make in Kodi while a sync is running isn't overwritten by what that sync pulls from MDBList: it's sent to MDBList on the next sync.
- Starting a watched title again and stopping partway leaves it as MDBList has it: the rewatch is sent when you finish it.
- **Resume points**, if turned on, are pulled by the same 10-minute check. Only an unwatched title gets one, along with the date it was paused, and only when it was paused after it was last played in Kodi. Left out: positions under 3 minutes in, and files with several episodes. Clearing a resume point on MDBList doesn't clear it in Kodi.
- Collection/library sync has no pull direction: MDBList reflects what's in your Kodi library, not the other way around, since Kodi can't materialize a file it doesn't have.

### Conflict resolution

- **Watched status**: the newest watch wins, comparing Kodi's date with MDBList's. If you marked it unwatched, the later of the two changes wins.
- **Ratings**: the later change wins. Kodi keeps no date for a rating, so one found by the 2-minute check counts as made then.

## Rating prompt

After finishing or stopping playback, the addon can prompt you to rate the movie or episode on a scale of 1–10.

### Configuration

| Setting | Description |
|---------|-------------|
| Enable rating prompt | Master toggle for the rating feature |
| Prompt on playback end | Show prompt when playback finishes naturally |
| Prompt on playback stop | Show prompt when playback is manually stopped |
| Prompt for movies | Enable rating prompt for movies |
| Prompt for episodes | Enable rating prompt for episodes |
| Only prompt if unrated | Skip prompt if the item already has a user rating in Kodi |
| Minimum progress (%) | Only prompt if playback reached this percentage (e.g. 80 to skip if you barely watched) |
| Save to Kodi library | Write the rating back to the Kodi library as a user rating |
| Save to MDBList | Send the rating to MDBList |

With **Settings > Sync > Sync ratings** on, a rating that can't be sent to MDBList right away is sent by the next sync.

### How it works

When playback ends or stops, a selection dialog appears with the title of the movie or episode and choices from 1 to 10 (plus Skip). Selecting a number saves the rating to the configured destinations and shows a confirmation notification. The prompt is shown at most once per playback session.

## Watchlist

Enabled via **Settings > General > Enable MDBList watchlist**.

- **Add / remove**: a context menu item ("Add to MDBList watchlist") appears on movies, TV shows, and episodes in the Kodi library.
- **Browse**: the addon also provides a video source (find it under Add-ons > Video add-ons) listing your MDBList watchlist as Movies/Shows folders. Items already in your Kodi library play directly; others are marked "Not in library". A remove action is available from the browse view too.

## Supported IDs

The addon resolves media identifiers using the following ID types:

| Media type | Supported IDs |
|------------|---------------|
| Movies | imdb, tmdb, trakt, tvdb (not for scrobbling), kitsu, mdblist |
| Shows/Episodes | imdb, tmdb, trakt, tvdb, mdblist |

Common Kodi aliases (e.g. `imdbnumber`, `themoviedb`, `tvdb_id`) are automatically mapped to their canonical forms.
