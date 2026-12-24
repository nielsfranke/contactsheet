// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import { describe, it, expect } from "vitest";

import { sortGalleries, findGalleries, flattenTree, galleryPath, mosaicCovers, totalImageCount, hasNewActivity, subtreeHasNewActivity } from "./gallery-sort";
import type { GalleryResponse } from "./types";

function g(partial: Partial<GalleryResponse> & { id: string }): GalleryResponse {
  return {
    name: partial.id,
    image_count: 0,
    created_at: "2024-01-01T00:00:00Z",
    children: [],
    ...partial,
  } as GalleryResponse;
}

describe("sortGalleries", () => {
  it("sorts by name A→Z and reverses for desc", () => {
    const list = [g({ id: "c", name: "Charlie" }), g({ id: "a", name: "Alpha" }), g({ id: "b", name: "Bravo" })];
    expect(sortGalleries(list, "name", "asc").map((x) => x.id)).toEqual(["a", "b", "c"]);
    expect(sortGalleries(list, "name", "desc").map((x) => x.id)).toEqual(["c", "b", "a"]);
  });

  it("sorts by photo count", () => {
    const list = [g({ id: "x", image_count: 5 }), g({ id: "y", image_count: 1 }), g({ id: "z", image_count: 9 })];
    expect(sortGalleries(list, "photos", "asc").map((x) => x.id)).toEqual(["y", "x", "z"]);
    expect(sortGalleries(list, "photos", "desc").map((x) => x.id)).toEqual(["z", "x", "y"]);
  });

  it("ranks folders by their whole subtree when sorting by photos", () => {
    const folder = g({ id: "folder", image_count: 0, children: [g({ id: "a", image_count: 7 }), g({ id: "b", image_count: 4 })] });
    const list = [g({ id: "flat", image_count: 10 }), folder];
    expect(sortGalleries(list, "photos", "desc").map((x) => x.id)).toEqual(["folder", "flat"]);
  });

  it("sorts by created_at, newest-first when desc", () => {
    const list = [
      g({ id: "old", created_at: "2023-01-01T00:00:00Z" }),
      g({ id: "new", created_at: "2025-01-01T00:00:00Z" }),
    ];
    expect(sortGalleries(list, "created", "desc").map((x) => x.id)).toEqual(["new", "old"]);
  });

  it("does not mutate the input array", () => {
    const list = [g({ id: "b" }), g({ id: "a" })];
    sortGalleries(list, "name", "asc");
    expect(list.map((x) => x.id)).toEqual(["b", "a"]);
  });
});

describe("flattenTree", () => {
  it("depth-first flattens with depth tags", () => {
    const tree = [
      g({ id: "root", children: [g({ id: "child", children: [g({ id: "grandchild" })] })] }),
      g({ id: "root2" }),
    ];
    expect(flattenTree(tree).map((e) => [e.g.id, e.depth])).toEqual([
      ["root", 0],
      ["child", 1],
      ["grandchild", 2],
      ["root2", 0],
    ]);
  });
});

describe("findGalleries", () => {
  const tree = [
    g({ id: "1", name: "Weddings 2026", children: [
      g({ id: "2", name: "Miller", children: [g({ id: "3", name: "Miller — portraits" })] }),
    ] }),
    g({ id: "4", name: "Miller family" }),
  ];

  it("finds galleries on every level and says where they sit", () => {
    expect(findGalleries(tree, " MILLER ").map((e) => [e.g.id, e.parents])).toEqual([
      ["2", ["Weddings 2026"]],
      ["3", ["Weddings 2026", "Miller"]],
      ["4", []],
    ]);
  });

  it("finds nothing when no name matches", () => {
    expect(findGalleries(tree, "smith")).toEqual([]);
  });
});

describe("totalImageCount", () => {
  it("sums the gallery and every descendant", () => {
    const tree = g({ id: "r", image_count: 1, children: [g({ id: "c", image_count: 2, children: [g({ id: "gc", image_count: 3 })] })] });
    expect(totalImageCount(tree)).toBe(6);
  });
});

describe("mosaicCovers", () => {
  it("takes one cover per child, in order, capped at max", () => {
    const folder = g({
      id: "f",
      children: ["a", "b", "c", "d", "e"].map((id) => g({ id, cover_image_url: `/${id}.jpg` })),
    });
    expect(mosaicCovers(folder)).toEqual(["/a.jpg", "/b.jpg", "/c.jpg", "/d.jpg"]);
    expect(mosaicCovers(folder, 2)).toEqual(["/a.jpg", "/b.jpg"]);
  });

  it("falls back to a nested cover for a coverless child and skips empty ones + duplicates", () => {
    const folder = g({
      id: "f",
      children: [
        g({ id: "empty", cover_image_url: null }),
        g({ id: "nested", cover_image_url: null, children: [g({ id: "deep", cover_image_url: "/deep.jpg" })] }),
        g({ id: "dup", cover_image_url: "/deep.jpg" }),
      ],
    });
    expect(mosaicCovers(folder)).toEqual(["/deep.jpg"]);
  });

  it("is empty for a gallery without children", () => {
    expect(mosaicCovers(g({ id: "leaf", cover_image_url: "/x.jpg" }))).toEqual([]);
  });
});

describe("activity", () => {
  const t1 = "2026-11-01T10:00:00Z";
  const t2 = "2026-11-02T10:00:00Z";

  it("is new when client activity is newer than the last admin visit (or never visited)", () => {
    expect(hasNewActivity(g({ id: "a", last_client_activity_at: t2, admin_seen_at: t1 }))).toBe(true);
    expect(hasNewActivity(g({ id: "b", last_client_activity_at: t1, admin_seen_at: t2 }))).toBe(false);
    expect(hasNewActivity(g({ id: "c", last_client_activity_at: t1, admin_seen_at: null }))).toBe(true);
    expect(hasNewActivity(g({ id: "d", last_client_activity_at: null, admin_seen_at: null }))).toBe(false);
  });

  it("lights a folder up for a child's unseen activity", () => {
    const folder = g({ id: "f", children: [g({ id: "c", last_client_activity_at: t2, admin_seen_at: t1 })] });
    expect(hasNewActivity(folder)).toBe(false);
    expect(subtreeHasNewActivity(folder)).toBe(true);
  });

  it("sorts by the newest activity in the subtree, untouched galleries last", () => {
    const quiet = g({ id: "quiet", created_at: "2026-10-01T00:00:00Z" });
    const folder = g({ id: "folder", children: [g({ id: "kid", last_client_activity_at: t2 })] });
    const leaf = g({ id: "leaf", last_client_activity_at: t1 });
    expect(sortGalleries([quiet, leaf, folder], "activity", "desc").map((x) => x.id)).toEqual(["folder", "leaf", "quiet"]);
  });
});

describe("galleryPath", () => {
  const tree = [g({ id: "root", children: [g({ id: "child", children: [g({ id: "leaf" })] })] })];

  it("returns the path from root to the target inclusive", () => {
    expect(galleryPath(tree, "leaf").map((x) => x.id)).toEqual(["root", "child", "leaf"]);
  });

  it("returns [] for an unknown id and for null", () => {
    expect(galleryPath(tree, "missing")).toEqual([]);
    expect(galleryPath(tree, null)).toEqual([]);
  });
});
