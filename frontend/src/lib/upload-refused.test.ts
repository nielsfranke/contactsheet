// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import { describe, expect, it, vi } from "vitest";
import { refusedByReason, uploadAccepted } from "./upload-refused";

const file = (name: string) => ({ name });
const refusal = (status: number, body: object) => Object.assign(new Error("refused"), { status, body });

/** A server that takes a request completely or not at all, and names what it won't take. */
function server(bad: Record<string, string>) {
  const stored: string[] = [];
  const send = vi.fn(async (files: { name: string }[]) => {
    const rejected = files.flatMap((f, index) => (bad[f.name] ? [{ index, file: f.name, code: bad[f.name] }] : []));
    if (rejected.length) throw refusal(415, { code: rejected[0].code, rejected });
    stored.push(...files.map((f) => f.name));
    return files.map((f) => f.name);
  });
  return { send, stored };
}

describe("uploadAccepted", () => {
  it("sends a clean batch once", async () => {
    const { send, stored } = server({});
    const result = await uploadAccepted([file("a.jpg"), file("b.jpg")], send);
    expect(result).toEqual({ stored: ["a.jpg", "b.jpg"], refused: [] });
    expect(send).toHaveBeenCalledTimes(1);
    expect(stored).toEqual(["a.jpg", "b.jpg"]);
  });

  it("leaves out the named files and stores every other one exactly once", async () => {
    const { send, stored } = server({ "b.txt": "upload_unsupported_type", "d.tif": "upload_too_large" });
    const result = await uploadAccepted(["a.jpg", "b.txt", "c.jpg", "d.tif", "e.jpg"].map(file), send);
    expect(stored).toEqual(["a.jpg", "c.jpg", "e.jpg"]);
    expect(result.stored).toHaveLength(3);
    expect(result.refused).toEqual([
      { name: "b.txt", code: "upload_unsupported_type" },
      { name: "d.tif", code: "upload_too_large" },
    ]);
    expect(send).toHaveBeenCalledTimes(2);
  });

  it("doesn't send an empty request when nothing is left", async () => {
    const { send } = server({ "a.txt": "upload_unsupported_type" });
    const result = await uploadAccepted([file("a.txt")], send);
    expect(result).toEqual({ stored: [], refused: [{ name: "a.txt", code: "upload_unsupported_type" }] });
    expect(send).toHaveBeenCalledTimes(1);
  });

  it("knows the culprit when a lone file is over the request limit", async () => {
    const send = async () => { throw refusal(413, { code: "upload_too_large" }); };
    expect((await uploadAccepted([file("huge.jpg")], send)).refused).toEqual([
      { name: "huge.jpg", code: "upload_too_large" },
    ]);
  });

  it("passes on anything that isn't about single files", async () => {
    const full = refusal(507, { code: "storage_full" });
    await expect(uploadAccepted([file("a.jpg")], async () => { throw full; })).rejects.toBe(full);
    const tooMuch = refusal(413, { code: "upload_too_large" });
    await expect(uploadAccepted([file("a.jpg"), file("b.jpg")], async () => { throw tooMuch; })).rejects.toBe(tooMuch);
    const cancelled = Object.assign(new Error("Upload cancelled"), { aborted: true });
    await expect(uploadAccepted([file("a.jpg")], async () => { throw cancelled; })).rejects.toBe(cancelled);
  });
});

describe("refusedByReason", () => {
  it("groups by reason and shortens long lists", () => {
    const wrong = ["1", "2", "3", "4"].map((n) => ({ name: `${n}.txt`, code: "upload_unsupported_type" }));
    expect(refusedByReason([...wrong, { name: "big.jpg", code: "upload_too_large" }])).toEqual([
      { code: "upload_unsupported_type", count: 4, names: "1.txt, 2.txt, 3.txt, …" },
      { code: "upload_too_large", count: 1, names: "big.jpg" },
    ]);
  });
});
