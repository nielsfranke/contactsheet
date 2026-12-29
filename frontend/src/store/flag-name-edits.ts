// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import { create } from "zustand";
import { FLAG_COLORS } from "@/lib/flags";
import type { FlagColor, FlagLabels } from "@/lib/types";

/** What was typed for one color. `rev` is new with every keystroke: typing A, B and A again is not
 *  the first A, so an answer to that one must not count for this. */
export interface FlagNameEdit {
  text: string;
  rev: number;
  /** The field has been left since: nobody is in the middle of typing. */
  left: boolean;
}

export type FlagNameEditMap = Partial<Record<FlagColor, FlagNameEdit>>;

/** The edits still open once the server has stored `stored` for a request that carried `sent`. With
 *  other requests still waiting, only what this one carried is settled. */
export function openAfterSave(now: FlagNameEditMap, sent: FlagNameEditMap, stored: FlagLabels | null, last: boolean): FlagNameEditMap {
  const open: FlagNameEditMap = {};
  for (const { value } of FLAG_COLORS) {
    const edit = now[value];
    if (!edit || edit.rev === sent[value]?.rev) continue;
    if (last && edit.left && edit.text === (stored?.[value] ?? "")) continue;
    open[value] = edit;
  }
  return open;
}

interface FlagNameEditsState {
  edits: FlagNameEditMap;
  /** Requests on their way. */
  sending: number;
  failed: boolean;
  type: (flag: FlagColor, text: string) => void;
  set: (patch: Partial<Pick<FlagNameEditsState, "edits" | "failed">>) => void;
  sent: () => void;
  answered: (sent: FlagNameEditMap, stored: FlagLabels | null, ok: boolean) => void;
}

let rev = 0;

/**
 * Names of the color flags that the server hasn't confirmed yet. Kept outside the settings page, so
 * that they are still there after a look at another page or a switch to stars and back.
 */
export const useFlagNameEdits = create<FlagNameEditsState>()((set) => ({
  edits: {},
  sending: 0,
  failed: false,
  type: (flag, text) => set((s) => ({ edits: { ...s.edits, [flag]: { text, rev: ++rev, left: false } } })),
  set: (patch) => set(patch),
  sent: () => set((s) => ({ sending: s.sending + 1 })),
  answered: (sent, stored, ok) => set((s) => ({
    sending: s.sending - 1,
    failed: !ok,
    edits: ok ? openAfterSave(s.edits, sent, stored, s.sending === 1) : s.edits,
  })),
}));
