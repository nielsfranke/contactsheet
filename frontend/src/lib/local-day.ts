// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

// A date field (<input type="date">) holds a day, the API a moment. Both ways go through the
// browser's time zone: the photographer means their own day, not the one in Greenwich.

/** The browser's time zone, for `useFormatter`: next-intl goes by the server's otherwise. */
export function localZone(): string {
  return Intl.DateTimeFormat().resolvedOptions().timeZone;
}

/** The day a moment falls on here, as a date field wants it ("2026-12-31"). */
export function localDay(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  const pad = (n: number, width = 2) => String(n).padStart(width, "0");
  return `${pad(d.getFullYear(), 4)}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** The last second of a day here: "expires on the 31st" includes the 31st. */
export function endOfLocalDay(day: string): string | null {
  return day ? new Date(`${day}T23:59:59`).toISOString() : null;
}
