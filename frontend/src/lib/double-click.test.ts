// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import { describe, expect, it } from "vitest";
import { isDoubleClick, setPaged } from "./double-click";

const button = () => ({}) as EventTarget & Element;
const click = (currentTarget: EventTarget & Element, timeStamp: number, detail = 1) =>
  isDoubleClick({ currentTarget, timeStamp, detail });

describe("isDoubleClick", () => {
  it("spots the second click of a mouse, also when the page changed under it", () => {
    expect(click(button(), 1000)).toBe(false);
    expect(click(button(), 1150, 2)).toBe(true);
  });

  it("spots a double tap, which counts as two single clicks", () => {
    const green = button();
    expect(click(green, 5000)).toBe(false);
    expect(click(green, 5200)).toBe(true);
  });

  it("lets a change of mind through", () => {
    const green = button();
    expect(click(green, 9000)).toBe(false);
    expect(click(button(), 9200)).toBe(false); // another flag right after
    expect(click(green, 9400)).toBe(false); // back to the first
    expect(click(green, 10_000)).toBe(false); // and off again
  });

  it("lets the next photo's flag through, however fast it comes", () => {
    const green = button(); // the lightbox has one for all photos
    expect(click(green, 12_000)).toBe(false);
    setPaged(true);
    expect(click(green, 12_100, 2)).toBe(false);
    expect(click(green, 12_250, 3)).toBe(true); // a double click there counts once, too
  });

  it("stops the rest of the double click that opened the lightbox", () => {
    setPaged(true); // in the lightbox before
    setPaged(false);
    expect(click(button(), 15_000, 2)).toBe(true);
  });

  it("never stops the keyboard", () => {
    const green = button();
    expect(click(green, 20_000, 0)).toBe(false);
    expect(click(green, 20_050, 0)).toBe(false);
  });
});
