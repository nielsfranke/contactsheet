// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import { describe, expect, it } from "vitest";
import { withFlagLabels } from "./flags";

describe("withFlagLabels", () => {
  it("sets names and keeps the others", () => {
    expect(withFlagLabels(null, { green: "Deliver" })).toEqual({ green: "Deliver" });
    expect(withFlagLabels({ green: "Deliver" }, { red: " No \n way " })).toEqual({ green: "Deliver", red: "No way" });
  });

  it("drops a blank name, and everything once none is left", () => {
    expect(withFlagLabels({ green: "Deliver", red: "No" }, { red: "  " })).toEqual({ green: "Deliver" });
    expect(withFlagLabels({ green: "Deliver" }, { green: "" })).toBeNull();
  });

  it("doesn't touch what it was given (it is the query cache)", () => {
    const labels = { green: "Deliver" };
    withFlagLabels(labels, { green: "" });
    expect(labels).toEqual({ green: "Deliver" });
  });
});
