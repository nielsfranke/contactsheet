// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import { describe, expect, it } from "vitest";
import { openAfterSave } from "./flag-name-edits";

const edit = (text: string, rev: number, left = true) => ({ text, rev, left });

describe("openAfterSave", () => {
  it("closes what the request carried and keeps what was typed since", () => {
    const sent = { green: edit("A", 1) };
    expect(openAfterSave({ green: edit("A", 1), red: edit("B", 2, false) }, sent, { green: "A" }, true))
      .toEqual({ red: edit("B", 2, false) });
  });

  it("doesn't take the same text typed again for the one it sent", () => {
    expect(openAfterSave({ green: edit("A", 3, false) }, { green: edit("A", 1) }, { green: "A" }, false))
      .toEqual({ green: edit("A", 3, false) });
    // Left again, but a request with another name is still to come.
    expect(openAfterSave({ green: edit("A", 3) }, { green: edit("A", 1) }, { green: "A" }, false))
      .toEqual({ green: edit("A", 3) });
  });

  it("drops a field left as it was before, once nothing is waiting", () => {
    expect(openAfterSave({ blue: edit("", 2) }, { green: edit("A", 1) }, { green: "A" }, true)).toEqual({});
  });
});
