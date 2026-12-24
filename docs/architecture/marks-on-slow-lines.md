<!--
SPDX-FileCopyrightText: 2026 Niels Franke
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Marks and comments on a slow or broken line

Status: **implemented** (2026-12-24).

## Why

Clients choose photos on phones, on trains and in crowded venues. A flag that gets lost there, or
lands on another photo, is the worst thing this app can do to them: nobody notices, and the wrong
photos get edited. So a mark shows at once, reaches the server however long that takes, and belongs
to the photo it was made on. Where that can't be promised, the page says so.

## How it works

Flags and stars, in the grid and the lightbox, for clients and the photographer: `useImageMarks`.

- **The photo travels with the write.** A waiting write runs later, when another photo may be open.
  React Query makes this easy to get wrong: `useMutation` hands a waiting call the options of the
  *latest* render. Hence the ids in the variables, and an observer of its own per write.
- **One queue per photo** (`scope`). Marks on the same photo arrive in the order they were made.
  Marks on different photos never wait for each other: with a single queue, eight quick flags at a
  round trip of 1.2 s took 20 seconds, and those still waiting were gone with the closed tab.
- **What is on its way counts** (`usePendingMarks` + `shownMarks`): on the tiles, and for filter, sort,
  groups and "Download 8 files" as well.
- **Small writes finish without the page.** They are sent with `keepalive`, and a line that has gone
  silent is given up after 30 seconds. Short outages are tried again by themselves, a rate limit is
  waited out. Only then does the mark go back, with a message.
- **Closing the page asks first** while anything is unsaved (`useUnsavedGuard`). Phones close pages
  without asking, so after four seconds a notice asks to keep it open (`UnsavedNotice`). It can stay
  for minutes, so it lets every tap through and keeps off the buttons; ordinary messages sit above the
  lightbox's toolbar for the same reason. Any mutation whose key starts with `REVIEW_WRITE` takes part.
- **Text is never lost** (`useSendDraft`: comments, notes on a drawing). A failed one stays in its
  form. If the viewer has paged on and the form is gone, the message holds the text and offers to
  send it again.
- **The server's echo** of an own mark doesn't reload the list (`asOwnImageWrite`). It can arrive long
  before the answer to the write itself.
- **A list on its way takes no mark back** (`loadImageList`). The server may have read it before a mark
  that is confirmed by the time it arrives, so rows confirmed meanwhile are kept.
- **Marks of others don't restart a running load** (`createRefetchGuard`). It finishes, and one more
  follows. With a restart for each of them the list never arrived while others were busy: at a round
  trip of 1.2 s and a mark every 0.7 s, theirs appeared 22 seconds after the last one, now after 3.

Two quick clicks on a flag set and clear it, which looks like a lost mark. `isDoubleClick` drops the
second one. The lightbox has the same buttons for every photo, so its store says when the viewer has
paged (`setPaged`): "flag, next, flag" is two marks at any speed.

The same rule holds for what the photographer does to several photos: moving, deleting, approving or
"gallery from selection" take the photos of the click, not those on screen when the line is back.

## Limits

- Marks made without a connection live in the page. If it is closed anyway, they are gone.
- Team votes and likes are sent once (with `keepalive`). A failed one is taken back with a message.

## Alternatives

- **Keep unsent marks in the browser's storage** and send them on the next visit. More reliable still,
  but it needs rules for marks that are days old by the time they arrive, on photos others have
  marked since.
- **Collect marks and send them together.** Fewer requests, but the last ones would always be at risk
  when the page is closed.

## Checking a change

A fast local server hides all of this. `e2e/test_photo_choices.py` holds answers back, cuts the
connection and closes the page; by hand, use the browser's network throttling and page on quickly.
