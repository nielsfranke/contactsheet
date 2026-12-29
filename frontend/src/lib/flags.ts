// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import type { FlagColor, FlagLabels } from "@/lib/types";

/** The color flags in the order of the flag buttons. */
export const FLAG_COLORS: { value: FlagColor; bg: string }[] = [
  { value: "green",  bg: "bg-green-500" },
  { value: "red",    bg: "bg-red-500" },
  { value: "yellow", bg: "bg-yellow-400" },
  { value: "blue",   bg: "bg-blue-400" },
];

/** Same limit as the backend (schemas.settings.FlagLabels). */
export const FLAG_LABEL_MAX = 40;

/** What was typed for some of the colors. */
export type FlagNameEdits = Partial<Record<FlagColor, string>>;

/** The names with these edits applied. A blank name is dropped (the built-in one is back);
 *  null = none left. */
export function withFlagLabels(labels: FlagLabels | null, edits: FlagNameEdits): FlagLabels | null {
  const next = { ...labels };
  for (const { value } of FLAG_COLORS) {
    const name = edits[value];
    if (name === undefined) continue;
    const clean = name.trim().replace(/\s+/g, " ");
    if (clean) next[value] = clean;
    else delete next[value];
  }
  return Object.keys(next).length > 0 ? next : null;
}
