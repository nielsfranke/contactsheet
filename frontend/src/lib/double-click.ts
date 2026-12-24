// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

const DOUBLE_TAP_MS = 400;

let last: { button: EventTarget; at: number } | null = null;
let paged = false;

/**
 * For the lightbox, whose buttons stay the same from photo to photo. Once the viewer has paged (true),
 * the next click is meant for the new photo, however soon it comes: "flag, next, flag" is not a double
 * click. Opening the lightbox starts over (false), as the second click on a tile may land on a button.
 */
export function setPaged(value: boolean): void {
  paged = value;
}

/**
 * Whether this click is the second half of a double click. For buttons that take back on the second
 * press what the first one set (flags, stars, likes): without this, a double click sets and clears.
 * `detail` counts the clicks of a mouse, the time covers double taps, which browsers count differently.
 * It is 0 for the keyboard, where two presses are always meant as two.
 */
export function isDoubleClick(e: Pick<React.MouseEvent, "detail" | "timeStamp" | "currentTarget">): boolean {
  if (e.detail === 0) return false;
  const again = last?.button === e.currentTarget && e.timeStamp - last.at < DOUBLE_TAP_MS;
  const forNewPhoto = paged;
  last = { button: e.currentTarget, at: e.timeStamp };
  paged = false;
  return !forNewPhoto && (e.detail > 1 || again);
}
