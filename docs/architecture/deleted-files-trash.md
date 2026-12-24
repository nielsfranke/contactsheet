<!--
SPDX-FileCopyrightText: 2026 Niels Franke
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Deleted files: trash and retention

Status: **implemented** (2026-12-24, migration `0054`).

## Why

Deleting a photo or gallery sets `deleted_at` on the row, and every query leaves such rows out. The
files are a different matter: nginx serves `/uploads` and `/branding` straight from disk and never
asks the backend (see [access control](access-control-and-media-serving.md)). A file that stays
where it was can still be opened by anyone who kept its address, the original included.

So the files have to leave those folders when something is deleted. Erasing them on the spot would
do that, too, but then one wrong click in a delete dialog costs originals for good. Hence a trash
with a time limit: out of reach at once, erased later.

## How it works

```
uploads/.trash/{YYYYMMDD}-{random}/uploads/{gallery}/{original|thumb|small|medium}/{file}
                                  /branding/{gallery-headers|gallery-covers}/{gallery}/…
                                  /watermarks/{gallery}/…
```

- **The rows are the work list.** A sweep (`tasks/trash_task.py`) takes every row with `deleted_at`
  set and `files_trashed_at` empty, moves its files and stamps `files_trashed_at`. A delete commits
  its row, answers, and queues a sweep, so deleting stays instant even if the media disk has to spin
  up first. What a sweep misses (a crash, a restore in progress, a file that can't be moved) is
  still on the list for the next one, hourly. That is also how files of photos deleted before the
  upgrade get there.
- **The mark isn't the last word.** A file can be back at its public path although its row is ticked
  off: the media disk wasn't mounted when the sweep looked, or a restored backup brought the file
  along. So a *full* sweep goes through every deleted row again: at startup, after a restore, once a
  day.
- **Files of live photos come back.** Taking the database back to an older state (a copy of it put
  back by hand, a metadata-only backup) revives photos whose files are in the trash. A full sweep
  puts them back (`trash.recover`), always before it erases anything; if that fails, nothing is
  erased. A file's name is a random UUID, so it says which photo it is, wherever that photo lives
  today.
- **On the media volume,** because then moving a photo is a rename, whatever its size. Between two
  volumes (usually branding and watermarks) it is copied and then removed. In a folder the app may
  not write to, both fail without leaving a copy behind (`storage/files.py`; `shutil.move` left one
  with every attempt). One stuck file holds up neither the rest of its gallery nor the others; the
  log says at every attempt that it can still be opened.
- **Never served.** nginx answers 404 for `/uploads/.trash`, and so do the backend's own mounts
  (`main._MediaFiles`, used in development). An operator who runs a new image with an old
  `nginx.conf` is covered by the random part of the folder name.
- **Erased by age.** Batches older than `TRASH_RETENTION_DAYS` (default 30) are erased once a day.
  The age comes from the folder name, because a copy tool may touch the mtime. `0` erases them at
  the end of every sweep. Until then the disk space isn't free, which the delete dialogs say
  (`trash_retention_days` in the admin settings response, `TrashNote` in the frontend).
- **Not backed up.** A backup skips the trash; the photos in it are deleted.

What doesn't go through the trash:

- The **old file of a replaced photo** (duplicate upload, "Replace") is erased right away, like the
  dialog says: the photo itself lives on, with a new file.
- **Derived files** (watermarked variants, link previews) are simply removed, they can be made again.

Others that look into the trash:

- A **ZIP that is already streaming** has announced its length, so a photo deleted meanwhile has to
  be delivered. `zip_task._DownloadStream` opens it at its new place (`trash.locate`).
- **Moving or copying a photo into another gallery** (`LocalStorage.move` / `copy`) takes the files
  from there if the old gallery was deleted a moment ago. If the original is nowhere to be found, the
  photo stays where it is (409 `original_missing`): it would otherwise be moved without its file and
  turn up broken. While files and rows are on their way (`trash.in_transit`), `recover` leaves them
  alone. If the *new* gallery is deleted meanwhile, a full sweep takes the photos along
  (`_sweep_if_deleted`).
- **Restoring a backup** puts files back before the first request asks for them
  (`trash_task.recover_live_files`).

## Getting something back by hand

There is no button for it. As long as the files are in the trash:

1. Clear the mark: `UPDATE images SET deleted_at = NULL WHERE id = '…'`, or the same on `galleries`.
   Sub-galleries deleted along with their parent have rows of their own.
2. Restart the backend. The full sweep at startup puts the files back.

## Alternatives

- **Ask the backend on every media request** (nginx `auth_request`) would also cover addresses
  handed out before a gallery was locked. It was turned down before for what it costs on small NAS
  hardware, and still is.
- **Erase at once** is what `TRASH_RETENTION_DAYS=0` does, for whoever needs the space or the
  certainty.
