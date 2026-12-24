// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import type { GalleryResponse, OverviewSort, SortDir } from "@/lib/types";

/**
 * The direction each sort field starts in when first selected (before the user flips it):
 * Name A→Z, Photos most-first, Created keeps the manual/API order.
 */
export const NATURAL_SORT_DIR: Record<OverviewSort, SortDir> = {
  created: "asc",
  name: "asc",
  photos: "desc",
  activity: "desc",
};

/**
 * Order a list of sibling galleries by the instance-wide `overview_sort` + direction.
 * The base comparator is ascending; `desc` reverses it. `created` orders by `created_at`
 * (newest-first when `dir === "desc"`, the default).
 * Shared by the overview grid (`/admin/galleries`) and the left nav tree.
 */
export function sortGalleries(list: GalleryResponse[], sort: OverviewSort, dir: SortDir): GalleryResponse[] {
  let out: GalleryResponse[];
  if (sort === "name") out = [...list].sort((a, b) => a.name.localeCompare(b.name));
  // A folder's own image_count is usually 0 — rank by the whole subtree so containers sort by
  // what they actually hold.
  else if (sort === "photos") out = [...list].sort((a, b) => totalImageCount(a) - totalImageCount(b));
  // Most recent client activity anywhere in the subtree; galleries nobody touched yet sort as the
  // oldest, among themselves by creation date.
  else if (sort === "activity")
    out = [...list].sort(
      (a, b) =>
        (lastClientActivity(a) ?? "").localeCompare(lastClientActivity(b) ?? "") ||
        a.created_at.localeCompare(b.created_at),
    );
  else out = [...list].sort((a, b) => a.created_at.localeCompare(b.created_at));
  return dir === "desc" ? out.reverse() : out;
}

/** Newest client activity in a gallery or any descendant (ISO string), or null. */
export function lastClientActivity(g: GalleryResponse): string | null {
  return g.children.reduce<string | null>((best, c) => {
    const v = lastClientActivity(c);
    return v && (!best || v > best) ? v : best;
  }, g.last_client_activity_at ?? null);
}

/** Client activity the photographer hasn't seen yet — on this gallery itself. */
export function hasNewActivity(g: GalleryResponse): boolean {
  const last = g.last_client_activity_at;
  if (!last) return false;
  return !g.admin_seen_at || new Date(last).getTime() > new Date(g.admin_seen_at).getTime();
}

/**
 * The tree with `id` stamped as seen — the local mirror of `POST /api/galleries/{id}/seen`, so the
 * "New" marker clears without refetching the whole tree. Never earlier than the gallery's newest
 * client activity, so a browser clock behind the server's can't leave the marker lit.
 */
export function markSeenInTree(tree: GalleryResponse[], id: string, now: Date = new Date()): GalleryResponse[] {
  return tree.map((g) => {
    if (g.id === id) {
      const last = g.last_client_activity_at;
      const seen = last && new Date(last).getTime() > now.getTime() ? last : now.toISOString();
      return { ...g, admin_seen_at: seen };
    }
    if (g.children.length === 0) return g;
    const children = markSeenInTree(g.children, id, now);
    return children.some((c, i) => c !== g.children[i]) ? { ...g, children } : g;
  });
}

/** Unseen client activity on this gallery or anywhere below it (a folder lights up for its children). */
export function subtreeHasNewActivity(g: GalleryResponse): boolean {
  return hasNewActivity(g) || g.children.some(subtreeHasNewActivity);
}

/** Photos in a gallery plus all its descendants — the count a folder tile / tree row shows. */
export function totalImageCount(g: GalleryResponse): number {
  return g.children.reduce((n, c) => n + totalImageCount(c), g.image_count);
}

/**
 * Up to `max` cover URLs for a folder's mosaic: one per direct child, in tree order. A child with
 * no cover of its own contributes the first cover found in its own subtree, so nested folders
 * still show a photo. Duplicates are skipped (a cover can't appear twice in one mosaic).
 */
export function mosaicCovers(g: GalleryResponse, max = 4): string[] {
  const firstCover = (n: GalleryResponse): string | null => {
    if (n.cover_image_url) return n.cover_image_url;
    for (const c of n.children) {
      const u = firstCover(c);
      if (u) return u;
    }
    return null;
  };
  const out: string[] = [];
  for (const c of g.children) {
    const u = firstCover(c);
    if (u && !out.includes(u)) out.push(u);
    if (out.length >= max) break;
  }
  return out;
}

/** A gallery out of the flattened tree: how deep it sits, and the names of the galleries above it. */
export interface TreeEntry {
  g: GalleryResponse;
  depth: number;
  parents: string[];
}

/**
 * Depth-first flatten of a gallery tree into a flat list. Shared by the image "Move to gallery…"
 * picker and the overview's tree-wide pinned shelf and search.
 */
export function flattenTree(tree: GalleryResponse[], parents: string[] = []): TreeEntry[] {
  return tree.flatMap((g) => [{ g, depth: parents.length, parents }, ...flattenTree(g.children, [...parents, g.name])]);
}

/** Galleries whose name contains `term`, on every level: a photographer rarely knows by heart which
 *  folder a job went into. */
export function findGalleries(tree: GalleryResponse[], term: string): TreeEntry[] {
  const q = term.trim().toLowerCase();
  return flattenTree(tree).filter(({ g }) => g.name.toLowerCase().includes(q));
}

/**
 * Path from a root down to (and including) the gallery with `id`, or `[]` if not found.
 * Used for the overview breadcrumb and to auto-expand the nav tree to the current folder.
 */
export function galleryPath(roots: GalleryResponse[], id: string | null | undefined): GalleryResponse[] {
  if (!id) return [];
  const path: GalleryResponse[] = [];
  const walk = (nodes: GalleryResponse[]): boolean => {
    for (const n of nodes) {
      path.push(n);
      if (n.id === id || walk(n.children)) return true;
      path.pop();
    }
    return false;
  };
  walk(roots);
  return path;
}
