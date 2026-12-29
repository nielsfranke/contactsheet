# MISTAKES

Log of what broke and why. The agent appends entries here (newest first) when it
breaks something or is corrected. Repeat entries graduate into hard rules in CLAUDE.md.

## 2026-12-29 — Settings that share one JSON column overwrote each other (caught before release)

**What happened.** The four flag names were saved field by field, each request with all four built from
the query cache. When one failed or two overlapped, names already typed were gone, and the page said
"Saved" while requests were still waiting.

**Root cause.** The cache is optimistic: it can show what was never stored, and a rollback takes later
input with it. The new E2E test set the names through the API and never touched the fields.

**Prevention.** Text that shares a column with other text stays in the form until the server has
confirmed it, and every request carries all that is unconfirmed (`FlagNamesEditor`). Test a form
through its fields, with one request failing and one held back.

## 2026-12-24 — The guards for marks lost marks themselves (caught before release)

**What happened.** Two fixes for lost flags lost some of their own. One queue kept all marks in order,
but on a slow line eight quick flags took 20 seconds to save, and those still waiting were gone with
the closed tab. Then the guard against double clicks took "flag, next photo, flag" for one: of 150
photos marked at a quick pace, one flag was stored. Two smaller ones: the "still saving" message lay on
the flag buttons of a phone for as long as the line was down, and every own mark restarted the loading
of the photo list, so that marks by others took 22 seconds to appear.

**Root cause.** Both were tried on a fast local server at the pace of a script that waits for every
answer. The queue was as wide as the page instead of as wide as the problem (order matters per photo).
The guard recognised a click by its button, and in the lightbox that is the same one for every photo.

**Prevention.** Try writes at 1 to 2 seconds round trip, quickly one after the other, and close the
page right after; then compare *every* photo with what was picked. Once more with a second person marking
at the same time, and once on a phone screen with the line down. In the lightbox the photo tells two
actions apart, never the element.

## 2026-12-24 — The new trash could lose live photos (caught before release)

**What happened.** The first version of the trash moved a photo's files "if they exist". Take photos
out of a gallery that is being deleted, and their files were already in the trash: the rows moved
without them, the photos were broken, and 30 days later the originals would have been erased. An older
copy of the database, put back by hand, would have ended the same way. In a folder the app may not
write to, `shutil.move` left another copy with every attempt.

**Root cause.** "Not there" was taken for "nothing to do". It was harmless as long as nothing else moved
files around; the trash changed that. And a mark in the database ("files are gone") was believed
although only the disk knows.

**Prevention.** Code that moves a file together with a row says what happens when the file is missing:
look in the trash, otherwise refuse. Before anything is erased for good, check once more that nobody
live owns it. Test with the other side deleted in the middle, a read-only folder and an unmounted disk
(`tests/test_trash.py`).

## 2026-12-24 — Deleted photos were still reachable by their file address

**What happened.** A photo or gallery deleted in the admin was gone from every page and every API
answer, but its files, the original included, could still be opened by anyone who had kept their
direct URL. Since the first release. The delete dialog promised the opposite.

**Root cause.** Deleting only sets `deleted_at`, and the repositories leave such rows out. nginx
serves `/uploads` and `/branding` from disk and never asks the repositories. The rule "soft delete
on Gallery and Image" was written for the database, nobody followed it through to the files.

**Prevention.** Whatever takes something away from the public (delete, expire, lock, un-share) has
to be checked at the *file URL*, not just at the API: fetch the static address before and after.
`tests/test_trash.py` does that for deleting.

## 2026-12-24 — Slow downloads used up all database connections

**What happened.** Every running ZIP, video or original download kept a database connection until
the last byte was sent. About 60 slow ones, one shared link at an event with many guests, and all
other requests failed after 30 seconds.

**Root cause.** The code never changed, the framework did. Before 0.118 FastAPI ended a dependency
with `yield` *before* sending the response, since then *after* it. The update went 0.115 → 0.138 in
one step in June; nothing in the suite looks at how long a session lives.

**Prevention.** Read the release notes for changed lifecycles when a framework update skips many
versions, not just for removed names. What the app relies on needs a test of its own:
`tests/test_downloads.py` counts connections while bodies go out.

## 2026-12-24 — A flag set offline was stored on the next photo

**What happened.** A client flags a photo in the lightbox, the connection drops for a moment, the
client pages on: once it is back, the flag was saved on whichever photo was open by then. Stars and
drawings, too. Nobody notices, the client's selection is just wrong.

**Root cause.** The mutation functions read "the current photo" from the component. React Query hands
a waiting mutation the options of the *latest* render, so a paused or repeated call runs with a
newer closure than the one that was clicked.

**Prevention.** Everything a mutation needs travels in its variables: `mutate({ imageId, … })`, never
a `mutationFn` that looks at the current index, id or token. Try such writes offline
(`e2e/test_photo_choices.py`), a fast local server hides this.

## 2026-12-24 — A restart gave up on every photo being processed

**What happened.** Photos whose previews weren't finished when the backend stopped were marked as
failed at the next start and never tried again, although the originals were complete. Any deploy
during an upload could do that.

**Root cause.** A clean-up for rows stuck in `pending` for ever took "not finished" for "broken".

**Prevention.** Unfinished background work is resumed at startup, with a counter against work that
takes the process down. Marking it as failed is only right where resuming makes no sense (ZIP and
backup jobs, whose user is gone).

## 2026-12-24 — nginx was pinned to a branch without security fixes

**What happened.** `nginx:1.27-alpine` had not been updated upstream for a year and a half, and
nobody noticed.

**Root cause.** The pin was meant to keep surprises out. But odd minor versions of nginx are the
*mainline* branch, which ends the day the next one starts. And Dependabot was set up for Dockerfiles,
not for the image in `docker-compose.yml`.

**Prevention.** Pin nginx to an even minor (stable). When adding an image, a lockfile or an action,
check that `.github/dependabot.yml` covers the file it is named in.

## 2026-11-16 — Lightbox rating badge painted under the photo

**What happened.** While refreshing the documentation screenshots, Niels spotted that the flag dot
and star row in the Review/admin lightbox were half hidden: a wide landscape photo reached into the
top-right corner and covered the badge. Present since star ratings (June).

**Root cause.** The badge was `absolute top-3 right-16` on the slide with no z-index, while the
photo is `relative z-10` (to sit above its thumbnail underlay) and the annotation layer `z-20`.
Positioned siblings without a z-index paint below those, so the photo won wherever it overlapped.
It only shows with photos wide enough to reach the corner, which the portrait-ish test photos never
were.

**Prevention.** Any chrome overlaid on a lightbox slide (badges, counters) needs an explicit z-index
above the photo/annotation layers (`z-30` now). When adding a `z-*` to one layer of a stack, check
its positioned siblings. Eyeball lightbox UI with a wide landscape photo, not just one that fits.

## 2026-10-26 — Client links ignored the "Capture Date" sort when EXIF display was off

**What happened.** An external operator sorted a gallery by capture date in the admin; the client
link showed the photos "shuffled". The sort setting *was* shared — but the public payload strips
`exif_data` unless `show_exif` is on (default off), so the client's comparator had nothing to sort
on and silently fell back to file name.

**Root cause.** The privacy gate on the public serializer (EXIF carries GPS) and the sort feature
(which reads EXIF on the client) were built independently; nobody checked that the sort's input
survives the gate. Tests covered the comparator with full EXIF only.

**Prevention.** When a client-side feature reads a field the public serializer can null out, either
derive a privacy-neutral signal server-side (here: `capture_rank`) or gate the feature on it
visibly — never let it fall back silently. Test public-surface features with the gates at their
*defaults*, not the admin payload.

## 2026-10-23 — "Pillow reads PSD" was only true for 8-bit files

**What happened.** An external operator's client uploaded a `.psd` into a large-files gallery; the
upload returned 201 but processing failed with `PIL.UnidentifiedImageError: cannot identify image
file`. Every 16-bit PSD (the usual photographer export) failed this way — admin uploads too.

**Root cause.** The format-support design assumed Pillow's `PsdImagePlugin` reads PSD. Its `MODES`
table only has 1- and 8-bit entries; any other depth is a `KeyError` that `Image.open` turns into
"cannot identify". The test fixtures were all 8-bit (or PSB, which takes the thumbnail path), so
the gap never showed.

**Prevention.** When relying on a library decoder for a format, check its supported *variants*
(bit depth, colour mode, compression), not just the extension, and build at least one fixture at
the variant real users produce (16-bit for photo work). Any decode path for a user-supplied format
needs a terminal fallback (`no_preview`) rather than `error`.

## 2026-09-07 — Realtime rooms were per-gallery only, so API-created galleries never showed up

**What happened.** Galleries and sub-galleries created through the REST API (a desktop app on an
API token) didn't appear in an open admin overview until a manual refresh. The user retried
"because it didn't work" and got a real duplicate gallery — the writes always succeeded, only the
UI was stale.

**Root cause.** The realtime feature (2026-06-15) keyed every hub room by `gallery_id` and emitted
signals only for things *inside* a gallery (`image`, `flag`, `comment`, …). A freshly created
gallery has no room anyone could be watching, and no `gallery` event type existed. Creating in the
web UI masked the gap: `CreateGalleryDialog` invalidates `["galleries"]` locally, so the only
path that exercised "someone else changed the list" was an out-of-band client — which the feature
was never tested against.

**Prevention.** When adding a "live update" transport, enumerate the mutations by *who else can
cause them* (API tokens, second tab, background jobs), not by which screen the developer was
looking at. Any React Query key that a page reads but only its own mutations invalidate is a
staleness bug waiting for the first out-of-band writer — the local `invalidateQueries` in a
dialog is not proof the list is live.

## 2026-09-07 — Reimplemented SigLIP pre-processing with the wrong float order

**What happened.** Replacing `transformers` in the ML sidecar, the first `ImagePreprocessor` did
`np.asarray(img, dtype=np.float32) * (1/255)`. The tensor looked right (max deviation 1.2e-7, one
ULP) but the resulting *embeddings* drifted to cosine 0.985–0.993 against the old build's vectors
for the same photo — enough to silently degrade every already-indexed image, since old and new
vectors share one search space.

**Root cause.** `transformers.image_transforms.rescale` multiplies the `uint8` array by a Python
float, so NumPy promotes to float64 and rounds to float32 *once*. Multiplying in float32 rounds at a
different point. The INT8 quantized ONNX graph amplifies that one-ULP input difference into a
visible output difference — a magnitude that "obviously equivalent" float arithmetic doesn't suggest.

**Prevention.** When replacing a library's numeric pipeline whose output is *persisted and compared
later* (embeddings, hashes, checksums), the acceptance criterion is **bit-identical output**, never
"close enough" — and it must be checked on the real end-to-end output, not just the intermediate
tensor. Run old and new side by side over varied inputs and require max difference 0.0. Quantized
graphs make the usual float-tolerance intuition wrong.
