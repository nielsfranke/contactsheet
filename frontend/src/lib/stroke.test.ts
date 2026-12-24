// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import { describe, expect, it } from "vitest";
import { fitStroke, MAX_STROKE_POINTS } from "./stroke";

/** Back-and-forth hatching, sampled every 0.4 % of the photo like the pen does. */
function hatching(lines: number) {
  const points = [];
  for (let line = 0; line < lines; line++) {
    for (let step = 0; step <= 100; step++) {
      const along = step / 250;
      points.push({ x: 0.3 + (line % 2 ? 0.4 - along : along), y: 0.2 + (line + step / 100) * 0.01 });
    }
  }
  return points;
}

describe("fitStroke", () => {
  it("leaves a stroke within the limit alone", () => {
    const stroke = hatching(5);
    expect(fitStroke(stroke)).toBe(stroke);
  });

  it("brings heavy hatching under the server's limit and keeps every turn", () => {
    const stroke = hatching(40);
    expect(stroke.length).toBeGreaterThan(4000);
    const fitted = fitStroke(stroke);
    expect(fitted.length).toBeLessThanOrEqual(MAX_STROKE_POINTS);
    expect(fitted[0]).toEqual(stroke[0]);
    expect(fitted.at(-1)).toEqual(stroke.at(-1));
    // The far end of each line is still there, to within half a pixel at 1000 px.
    for (let line = 0; line < 40; line++) {
      const turn = stroke[line * 101 + 100];
      const nearest = Math.min(...fitted.map((p) => Math.hypot(p.x - turn.x, p.y - turn.y)));
      expect(nearest).toBeLessThan(0.0011);
    }
  });

  it("thins a scribble without any straight part, but keeps it all over the photo", () => {
    let seed = 1;
    const random = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
    const scribble = Array.from({ length: 5000 }, () => ({ x: random(), y: random() }));
    const fitted = fitStroke(scribble);
    expect(fitted).toHaveLength(MAX_STROKE_POINTS);
    expect(fitted.every((p) => scribble.includes(p))).toBe(true);
    for (const inQuarter of [
      (p: { x: number; y: number }) => p.x < 0.5 && p.y < 0.5,
      (p: { x: number; y: number }) => p.x >= 0.5 && p.y < 0.5,
      (p: { x: number; y: number }) => p.x < 0.5 && p.y >= 0.5,
      (p: { x: number; y: number }) => p.x >= 0.5 && p.y >= 0.5,
    ]) {
      expect(fitted.filter(inQuarter).length).toBeGreaterThan(150);
    }
  });

  it("copes with a stroke that ends where it began", () => {
    const circle = Array.from({ length: 1500 }, (_, i) => ({
      x: 0.5 + 0.3 * Math.cos((2 * Math.PI * i) / 1499),
      y: 0.5 + 0.3 * Math.sin((2 * Math.PI * i) / 1499),
    }));
    const fitted = fitStroke(circle);
    expect(fitted.length).toBeLessThanOrEqual(MAX_STROKE_POINTS);
    // Still round: no kept piece is long enough to look like a corner.
    const longest = Math.max(...fitted.slice(1).map((p, i) => Math.hypot(p.x - fitted[i].x, p.y - fitted[i].y)));
    expect(longest).toBeLessThan(0.06);
  });
});
