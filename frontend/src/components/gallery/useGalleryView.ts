// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

"use client";

import { useCallback, useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { api, isTemporaryError } from "@/lib/api";
import type { ColorFlag, GalleryPublicResponse, ImageResponse, Vote } from "@/lib/types";
import { originalsDownloadable } from "@/lib/types";
import { type ToolbarArrange as ArrangeState } from "./GalleryToolbar";
import { resolveOpenerFont } from "@/lib/gallery-fonts";
import { loadImageList } from "@/lib/image-cache";
import { compareCaptureDate, hasCaptureDate } from "@/lib/image-sort";
import { useErrorText } from "@/hooks/useErrorText";
import { useGalleryZip } from "@/hooks/useGalleryZip";
import { useGalleryRealtime } from "@/hooks/useGalleryRealtime";
import { shownMarks, usePendingMarks } from "@/hooks/useImageMarks";
import { useImageSelection } from "@/hooks/useImageSelection";
import { useLightboxStore } from "@/store/lightbox";
import { useReviewerStore } from "@/store/reviewer";
import { useReviewSwitchStore } from "@/store/review-switch";

export const FLAG_GROUP_ORDER: ColorFlag[] = ["green", "red", "yellow", "blue", "none"];
// Rating group buckets, highest first, unrated last.
export const RATING_GROUP_ORDER: number[] = [5, 4, 3, 2, 1, 0];

/** Every photo, in the photographer's order — how a gallery opens, and all Showcase ever shows. */
function openingArrange(gallery: GalleryPublicResponse): ArrangeState {
  return {
    filterName: "",
    flagFilters: new Set<ColorFlag>(),
    ratingFilters: new Set<number>(),
    commentsOnly: false,
    sortKey: gallery.default_sort,
    sortAsc: gallery.default_sort_dir !== "desc",
    groupKey: "none",
  };
}

/**
 * Controller hook for the public gallery viewer. Owns all data fetching, collaboration state,
 * derived memos and handlers. The `GalleryView` orchestrator and its two layout components
 * (`GalleryCollabLayout` / `GalleryPresentationLayout`) are thin consumers of this view-model.
 */
export function useGalleryView(
  gallery: GalleryPublicResponse,
  shareToken: string,
  galleryToken?: string,
) {
  const t = useTranslations("gallery");
  const errorText = useErrorText();
  const photosRef = useRef<HTMLElement>(null);
  // Client review-mode switch: a Showcase gallery whose photographer opted in lets the client
  // flip into the full Review experience. The choice is client-side view state, keyed per
  // visible subtree so it survives sub-gallery navigation (the backend opens the review write
  // endpoints whenever the switch is enabled — see gallery_service.review_active).
  const canSwitchMode = gallery.mode === "presentation" && gallery.client_mode_switch_enabled;
  const switchKey = gallery.ancestors[0]?.share_token ?? shareToken;
  const reviewSwitched = useReviewSwitchStore((s) => !!s.switched[switchKey]);
  const setSwitched = useReviewSwitchStore((s) => s.setSwitched);
  const collabMode = gallery.mode === "collaboration" || (canSwitchMode && reviewSwitched);
  const teamVoting = collabMode && gallery.enable_team_voting;
  const reviewerName = useReviewerStore((s) => s.name);
  const qc = useQueryClient();
  const [showPrompt, setShowPrompt] = useState(teamVoting && !reviewerName);

  function toggleReviewMode() {
    const next = !reviewSwitched;
    setSwitched(switchKey, next);
    // Entering review with team voting needs a reviewer identity, same as a Review gallery.
    if (next && gallery.enable_team_voting && !reviewerName) setShowPrompt(true);
    // Showcase has no "Select" panel to leave the selection with: clicks have to open photos again.
    if (!next) selection.setMode(false);
  }
  const [downloadOpen, setDownloadOpen] = useState(false);
  const [toolsOpen, setToolsOpen] = useState(false); // mobile collaboration sidebar drawer
  const zip = useGalleryZip(shareToken, galleryToken);
  // Initial sort seeds from the instance-wide default (Settings → gallery_sort); the client can
  // re-sort locally for their session but never writes back.
  const [arrange, setArrange] = useState<ArrangeState>(() => openingArrange(gallery));
  // Filters, sort and collections belong to the review layout, the only one with the controls to
  // undo them. In Showcase they rest: the client sees every photo, and finds the filter again when
  // switching back to review.
  const applied = useMemo(() => (collabMode ? arrange : openingArrange(gallery)), [collabMode, arrange, gallery]);
  const collectionsEnabled = gallery.sets_enabled;
  const [activeCollection, setActiveCollection] = useState<string | null>(null);
  const [saveCollectionName, setSaveCollectionName] = useState<string | null>(null); // non-null = dialog open
  const [pendingCollectionIds, setPendingCollectionIds] = useState<string[]>([]);

  const bright = gallery.bg_brightness === "bright";
  const openerFont = resolveOpenerFont(gallery.opener_font);
  // Collaboration features gated by per-gallery toggles. Presentation mode is delivery-only —
  // no flags/likes/comments — so everything collapses to false there. Memoized so the identity
  // only moves with the underlying data — the grid tiles are React.memo'd on these props.
  const features = useMemo(
    () => ({
      colorFlags: collabMode && gallery.color_flags_enabled,
      ratingMode: gallery.rating_mode,
      likes: collabMode && gallery.likes_enabled,
      comments: collabMode && gallery.comments_enabled,
      annotations: collabMode && gallery.comments_enabled && gallery.annotations_enabled,
    }),
    [collabMode, gallery],
  );
  const presentation = useMemo(
    () => ({
      previewSize: gallery.preview_size,
      previewSpacing: gallery.preview_spacing,
      previewCorners: gallery.preview_corners,
      showFilename: gallery.show_filename,
      bright,
      highRes: gallery.high_res_previews,
    }),
    [gallery, bright],
  );

  const { data: loadedImages, isLoading, refetch: refetchImages } = useQuery({
    queryKey: ["public-images", shareToken, galleryToken],
    queryFn: () => loadImageList(() => api.public.images(shareToken, galleryToken)),
    retry: (failures, err) => failures < 3 && isTemporaryError(err),
  });
  const rawImages = useMemo(() => loadedImages ?? [], [loadedImages]);
  // No list although nothing is on its way: the request failed (or we are offline). That is not an
  // empty gallery and must not look like one.
  const imagesFailed = !loadedImages && !isLoading;
  function retryImages() {
    refetchImages();
    // If it was the gallery password that ran out, the gallery itself has to ask for it again.
    qc.invalidateQueries({ queryKey: ["public-gallery", shareToken] });
  }

  // Live updates: refresh on comments/flags/votes/collections/uploads from any other viewer.
  useGalleryRealtime({ kind: "public", shareToken, galleryToken: galleryToken ?? null });

  const { data: votes = [] } = useQuery({
    queryKey: ["public-votes", shareToken, reviewerName],
    queryFn: () => api.public.getVotes(shareToken, reviewerName!, galleryToken),
    enabled: teamVoting && !!reviewerName,
  });

  // Per-reviewer likes (one like per person). The set drives the filled-when-mine heart.
  const { data: likedIds = [] } = useQuery({
    queryKey: ["public-likes", shareToken, reviewerName],
    queryFn: () => api.public.getLikes(shareToken, reviewerName!, galleryToken),
    enabled: features.likes && !!reviewerName,
  });
  const likedSet = useMemo(() => new Set(likedIds), [likedIds]);

  const toggleLike = useCallback(
    (imageId: string) => {
      if (!reviewerName) {
        setShowPrompt(true); // need a name to dedupe the like — re-tap after confirming
        return;
      }
      // The heart responds at once — and goes back, with a message, if the server didn't take it.
      const likes = ["public-likes", shareToken, reviewerName];
      const show = (liked: boolean) =>
        qc.setQueryData<string[]>(likes, (prev = []) => [
          ...prev.filter((id) => id !== imageId),
          ...(liked ? [imageId] : []),
        ]);
      const before = qc.getQueryData<string[]>(likes)?.includes(imageId) ?? false;
      show(!before);
      api.public
        .likeImage(shareToken, imageId, reviewerName, galleryToken)
        .then(() => qc.invalidateQueries({ queryKey: ["public-images"] }))
        .catch((err) => {
          show(before);
          qc.invalidateQueries({ queryKey: likes }); // it may have arrived after all
          toast.error(errorText(err));
        });
    },
    [reviewerName, shareToken, galleryToken, qc, errorText],
  );

  const { data: collections = [] } = useQuery({
    queryKey: ["public-collections", shareToken, galleryToken],
    queryFn: () => api.public.collections(shareToken, galleryToken),
    enabled: collectionsEnabled,
  });

  const createCollectionMutation = useMutation({
    mutationFn: ({ name, imageIds }: { name: string; imageIds: string[] }) =>
      api.public.createCollection(shareToken, name, imageIds, reviewerName ?? "Guest", galleryToken),
    onSuccess: (c) => {
      qc.invalidateQueries({ queryKey: ["public-collections", shareToken, galleryToken] });
      selection.setMode(false);
      setSaveCollectionName(null);
      toast.success(t("collections.saved", { name: c.name }));
    },
    onError: (err) => toast.error(errorText(err)),
  });

  const deleteCollectionMutation = useMutation({
    mutationFn: (collectionId: string) =>
      api.public.deleteCollection(shareToken, collectionId, reviewerName ?? "Guest", galleryToken),
    onSuccess: (_d, collectionId) => {
      qc.invalidateQueries({ queryKey: ["public-collections", shareToken, galleryToken] });
      setActiveCollection((cur) => (cur === collectionId ? null : cur));
    },
    onError: (err) => toast.error(errorText(err)),
  });

  const renameCollectionMutation = useMutation({
    mutationFn: ({ collectionId, name }: { collectionId: string; name: string }) =>
      api.public.updateCollection(shareToken, collectionId, { name, actor: reviewerName ?? "Guest" }, galleryToken),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["public-collections", shareToken, galleryToken] });
    },
    onError: (err) => toast.error(errorText(err)),
  });

  const votesByImageId = useMemo(
    () => Object.fromEntries(votes.map((v) => [v.image_id, v.color_flag])),
    [votes],
  );
  const voteRatingByImageId = useMemo(
    () => Object.fromEntries(votes.map((v) => [v.image_id, v.rating])),
    [votes],
  );

  // In team voting the displayed flag is the reviewer's vote, otherwise the photo's shared one. Marks
  // still on their way count like on the tiles: "mark ten, filter, download" has to have all ten.
  const pendingMarks = usePendingMarks();
  const flagOf = useMemo(
    () => (img: ImageResponse): ColorFlag =>
      teamVoting ? ((votesByImageId[img.id] as ColorFlag) ?? "none") : shownMarks(img, pendingMarks).flag,
    [teamVoting, votesByImageId, pendingMarks],
  );
  // Star-mode parallel to flagOf: per-reviewer star under team voting, else the shared image rating.
  const ratingOf = useMemo(
    () => (img: ImageResponse): number =>
      teamVoting ? (voteRatingByImageId[img.id] ?? 0) : shownMarks(img, pendingMarks).rating,
    [teamVoting, voteRatingByImageId, pendingMarks],
  );

  // "Capture Date" sort is only offered when at least one photo carries EXIF capture metadata;
  // without it the sort falls back to filename so the order is still meaningful.
  const captureSortAvailable = useMemo(() => rawImages.some(hasCaptureDate), [rawImages]);

  // The open collection — none any more if it was deleted meanwhile (here or by someone else).
  const openCollection = collabMode ? collections.find((c) => c.id === activeCollection) : undefined;

  // Filter → sort.
  const filteredSorted = useMemo(() => {
    let list = rawImages;
    const q = applied.filterName.trim().toLowerCase();
    if (q) list = list.filter((img) => img.original_filename.toLowerCase().includes(q));
    if (applied.flagFilters.size > 0) list = list.filter((img) => applied.flagFilters.has(flagOf(img)));
    if (applied.ratingFilters.size > 0) list = list.filter((img) => applied.ratingFilters.has(ratingOf(img)));
    if (applied.commentsOnly) list = list.filter((img) => img.comment_count > 0);
    if (openCollection) {
      const member = new Set(openCollection.image_ids);
      list = list.filter((img) => member.has(img.id));
    }

    const dir = applied.sortAsc ? 1 : -1;
    const sortKey = applied.sortKey === "captured" && !captureSortAvailable ? "filename" : applied.sortKey;
    return [...list].sort((a, b) => {
      switch (sortKey) {
        case "filename": return a.original_filename.localeCompare(b.original_filename) * dir;
        case "date": return (a.created_at < b.created_at ? -1 : 1) * dir;
        case "captured": return compareCaptureDate(a, b, dir);
        case "rating": return (ratingOf(a) - ratingOf(b)) * dir;
        default: return (a.sort_order - b.sort_order) * dir;
      }
    });
  }, [rawImages, applied, flagOf, ratingOf, openCollection, captureSortAvailable]);

  const visibleIds = useMemo(() => filteredSorted.map((img) => img.id), [filteredSorted]);
  const selection = useImageSelection(visibleIds);

  // Group (by color flag or by star rating) when requested.
  const groups = useMemo(() => {
    if (applied.groupKey === "flag") {
      return FLAG_GROUP_ORDER
        .map((value) => ({ key: value as string, images: filteredSorted.filter((img) => flagOf(img) === value) }))
        .filter((g) => g.images.length > 0);
    }
    if (applied.groupKey === "rating") {
      return RATING_GROUP_ORDER
        .map((value) => ({ key: `rating:${value}`, images: filteredSorted.filter((img) => ratingOf(img) === value) }))
        .filter((g) => g.images.length > 0);
    }
    return null;
  }, [filteredSorted, applied.groupKey, flagOf, ratingOf]);

  // One lightbox sequence across the whole (filtered) gallery, in display order — so paging
  // in the lightbox spans every image even when the grid is split into flag groups.
  const lightboxImages = useMemo(() => {
    const order = groups ? groups.flatMap((g) => g.images) : filteredSorted;
    // Include "no_preview" (e.g. PSB without a thumbnail) so it's navigable in the lightbox.
    return order.filter(
      (img) => img.processing_status === "done" || img.processing_status === "no_preview",
    );
  }, [groups, filteredSorted]);

  const isOpen = useLightboxStore((s) => s.isOpen);

  // Optimistic per-reviewer vote: the tile reads its flag/stars from the `public-votes` query, so
  // patch that cache first (the pick shows instantly, not after two round-trips on a slow link)
  // and roll it back with a toast if the server refuses.
  const patchVote = useCallback(
    (imageId: string, patch: Partial<Pick<Vote, "color_flag" | "rating">>) => {
      const key = ["public-votes", shareToken, reviewerName];
      const before = qc.getQueryData<Vote[]>(key)?.find((v) => v.image_id === imageId);
      qc.setQueryData<Vote[]>(key, (cur = []) => {
        const existing = cur.find((v) => v.image_id === imageId);
        if (existing) return cur.map((v) => (v.image_id === imageId ? { ...v, ...patch } : v));
        return [
          ...cur,
          {
            id: `optimistic-${imageId}`,
            image_id: imageId,
            gallery_id: gallery.id,
            reviewer_name: reviewerName ?? "",
            color_flag: "none",
            rating: 0,
            updated_at: new Date().toISOString(),
            ...patch,
          } as Vote,
        ];
      });
      // Takes back this photo only: other votes may have come in since.
      return () => {
        qc.setQueryData<Vote[]>(key, (cur = []) =>
          before
            ? cur.map((v) => (v.image_id === imageId ? before : v))
            : cur.filter((v) => v.image_id !== imageId),
        );
        qc.invalidateQueries({ queryKey: key }); // it may have arrived after all
      };
    },
    [qc, shareToken, reviewerName, gallery.id],
  );

  const handleVote = useCallback(
    (imageId: string, flag: string) => {
      if (!reviewerName) return;
      const rollback = patchVote(imageId, { color_flag: flag as Vote["color_flag"] });
      api.public
        .setVote(shareToken, imageId, reviewerName, flag, galleryToken)
        .then(() => {
          qc.invalidateQueries({ queryKey: ["public-votes", shareToken, reviewerName] });
        })
        // Without feedback a failed vote silently reverts and the reviewer never learns their
        // pick didn't stick.
        .catch((err) => {
          rollback();
          toast.error(errorText(err));
        });
    },
    [reviewerName, shareToken, galleryToken, qc, errorText, patchVote],
  );

  const handleRatingVote = useCallback(
    (imageId: string, rating: number) => {
      if (!reviewerName) return;
      const rollback = patchVote(imageId, { rating: rating as Vote["rating"] });
      api.public
        .setRatingVote(shareToken, imageId, reviewerName, rating, galleryToken)
        .then(() => {
          qc.invalidateQueries({ queryKey: ["public-votes", shareToken, reviewerName] });
        })
        .catch((err) => {
          rollback();
          toast.error(errorText(err));
        });
    },
    [reviewerName, shareToken, galleryToken, qc, errorText, patchVote],
  );

  const hasNav = gallery.subgalleries.length > 0 || !!gallery.parent_share_token;
  // A "container" gallery has sub-galleries but no photos of its own — show its children as cover
  // cards (a landing page). Galleries with their own photos surface children via the breadcrumb.
  const isContainer = gallery.image_count === 0 && gallery.subgalleries.length > 0;
  const canDownload = originalsDownloadable(gallery) && (gallery.image_count > 0 || gallery.subgalleries.length > 0);
  const toolbarFiltered =
    applied.filterName.trim() !== "" || applied.flagFilters.size > 0 ||
    applied.ratingFilters.size > 0 || applied.commentsOnly;
  // An open collection narrows the photos just like the toolbar's filters do.
  const filterActive = toolbarFiltered || !!openCollection;
  function clearFilters() {
    setArrange({ ...arrange, filterName: "", flagFilters: new Set(), ratingFilters: new Set(), commentsOnly: false });
    setActiveCollection(null);
  }
  async function handleDownload() {
    // Active filter → download exactly the visible photos. Otherwise offer the sub-gallery
    // picker (or download everything directly when there are no sub-galleries).
    if (!filterActive && gallery.subgalleries.length > 0) {
      setDownloadOpen(true);
      return;
    }
    const failed = await (filterActive ? zip.startImages(lightboxImages.map((i) => i.id)) : zip.start([]));
    // The review sidebar shows the reason below its button; Showcase has no such place.
    if (failed && !collabMode) toast.error(failed);
  }
  // Show the sidebar (review experience) based on the gallery's own mode. A sub-gallery inherits
  // its parent's mode on creation, but an explicit Showcase override must win — so we follow this
  // gallery's mode, not the parent's, otherwise a Showcase sub-gallery of a Review parent would be
  // stuck in the review layout.
  const showSidebar = collabMode;

  return {
    // inputs
    gallery,
    shareToken,
    galleryToken,
    // refs
    photosRef,
    // mode flags
    collabMode,
    canSwitchMode,
    reviewSwitched,
    teamVoting,
    reviewerName,
    bright,
    openerFont,
    features,
    presentation,
    collectionsEnabled,
    // UI state
    showPrompt,
    setShowPrompt,
    downloadOpen,
    setDownloadOpen,
    toolsOpen,
    setToolsOpen,
    arrange,
    setArrange,
    activeCollection,
    setActiveCollection,
    saveCollectionName,
    setSaveCollectionName,
    pendingCollectionIds,
    setPendingCollectionIds,
    // data
    rawImages,
    isLoading,
    imagesFailed,
    retryImages,
    collections,
    zip,
    // derived
    votesByImageId,
    voteRatingByImageId,
    ratingOf,
    likedSet,
    filteredSorted,
    captureSortAvailable,
    visibleIds,
    selection,
    groups,
    lightboxImages,
    isOpen,
    hasNav,
    isContainer,
    canDownload,
    filterActive,
    toolbarFiltered,
    clearFilters,
    showSidebar,
    // mutations + handlers
    createCollectionMutation,
    deleteCollectionMutation,
    renameCollectionMutation,
    handleVote,
    handleRatingVote,
    toggleLike,
    handleDownload,
    toggleReviewMode,
  };
}

export type GalleryViewModel = ReturnType<typeof useGalleryView>;
