// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import { afterEach, describe, expect, it } from "vitest";
import { endOfLocalDay, localDay, localZone } from "./local-day";

const zone = process.env.TZ;
afterEach(() => {
  if (zone === undefined) delete process.env.TZ;
  else process.env.TZ = zone;
});

describe("local day", () => {
  it.each([
    ["Europe/Berlin", "2026-12-31T22:59:59.000Z"],
    ["Europe/Berlin", "2026-07-31T21:59:59.000Z"],
    ["America/New_York", "2027-01-01T04:59:59.000Z"],
    ["Pacific/Auckland", "2026-12-31T10:59:59.000Z"],
    ["UTC", "2026-12-31T23:59:59.000Z"],
  ])("in %s a day lasts until its last second and reads back as the same day (%s)", (tz, iso) => {
    process.env.TZ = tz;
    const day = iso.includes("-07-") ? "2026-07-31" : "2026-12-31";
    expect(endOfLocalDay(day)).toBe(iso);
    expect(localDay(iso)).toBe(day);
    const shown = new Intl.DateTimeFormat("sv", { dateStyle: "short", timeZone: localZone() });
    expect(shown.format(new Date(iso))).toBe(day);
  });

  it("keeps an empty field empty", () => {
    expect(endOfLocalDay("")).toBeNull();
    expect(localDay(null)).toBe("");
    expect(localDay(undefined)).toBe("");
  });
});
