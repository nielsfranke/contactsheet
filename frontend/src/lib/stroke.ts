// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import type { AnchorPoint } from "@/lib/types";

/** Most points the server takes for one freehand stroke (`MAX_FREEHAND_POINTS` in schemas/comment.py). */
export const MAX_STROKE_POINTS = 1000;

/** Half a pixel on a 1000 px wide photo: nobody sees a line move by less. */
const INVISIBLE = 0.0005;

/** Distance from `p` to the segment a–b (to the segment, not the endless line: hatching folds back on itself). */
function distance(p: AnchorPoint, a: AnchorPoint, b: AnchorPoint): number {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const length2 = dx * dx + dy * dy;
  const along = length2 === 0 ? 0 : Math.min(1, Math.max(0, ((p.x - a.x) * dx + (p.y - a.y) * dy) / length2));
  return Math.hypot(p.x - (a.x + along * dx), p.y - (a.y + along * dy));
}

/** A stretch of the stroke drawn as one straight line so far, and the point that is furthest off it. */
interface Stretch {
  from: number;
  to: number;
  at: number;
  off: number;
}

function stretch(points: AnchorPoint[], from: number, to: number): Stretch {
  let at = from;
  let off = 0;
  for (let i = from + 1; i < to; i++) {
    const d = distance(points[i], points[from], points[to]);
    if (d > off) {
      off = d;
      at = i;
    }
  }
  return { from, to, at, off };
}

/**
 * Bring a long stroke (someone hatching an area) under the server's point limit without visibly
 * changing it. Starts from a straight line and keeps adding the point that is furthest off, so the
 * turns come first and the in-between points of straight parts go. A stroke within the limit is
 * returned as it is.
 */
export function fitStroke(points: AnchorPoint[], max = MAX_STROKE_POINTS): AnchorPoint[] {
  if (points.length <= max) return points;
  const last = points.length - 1;
  const keep = new Set([0, last]);
  const open = [stretch(points, 0, last)];
  while (keep.size < max) {
    let worst = 0;
    for (let i = 1; i < open.length; i++) if (open[i].off > open[worst].off) worst = i;
    const { from, to, at, off } = open[worst];
    if (off < INVISIBLE) break;
    keep.add(at);
    open.splice(worst, 1, stretch(points, from, at), stretch(points, at, to));
  }
  return points.filter((_, i) => keep.has(i));
}
