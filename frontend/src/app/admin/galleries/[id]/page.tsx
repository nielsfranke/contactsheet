// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

"use client";

import { useEffect, useRef } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { markSeenInTree } from "@/lib/gallery-sort";
import { useParams, useSearchParams } from "next/navigation";
import { useTranslations } from "next-intl";
import { GalleryPageHeader, SidebarPortal, SubGalleryCard, SubGalleryRow } from "./parts";
import { useBelowMd } from "@/hooks/useMediaQuery";
import { useGalleryDetail } from "./useGalleryDetail";
import { GalleryDetailDialogs } from "./GalleryDetailDialogs";
import type { GalleryResponse } from "@/lib/types";
import { GRID_COLS, GAP, COMPACT_GRID_COLS } from "@/lib/gridLayout";
import { cn } from "@/lib/utils";
import { UploadZone } from "@/components/admin/UploadZone";
import { DuplicateUploadDialog } from "@/components/admin/DuplicateUploadDialog";
import { AdminImageGrid } from "@/components/admin/AdminImageGrid";
import { GalleryAdminSidebar } from "@/components/admin/GalleryAdminSidebar";
import { PendingReviewBanner } from "@/components/admin/PendingReviewBanner";
import { GalleryViewToolbar } from "@/components/admin/GalleryViewToolbar";
import { GalleryFooter } from "@/components/gallery/GalleryFooter";
import { useAdminMobileHeader } from "@/store/adminMobileHeader";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { OverlayPill } from "@/components/chrome/OverlayPill";
import { Image as ImageIcon, Plus, Sparkles } from "lucide-react";

export default function GalleryDetailPage() {
  const { id } = useParams<{ id: string }>();
  const t = useTranslations("admin.detail");
  const tShell = useTranslations("admin.shell");
  const belowMd = useBelowMd();

  const d = useGalleryDetail(id);
  const {
    gallery,
    isLoading,
    adminSettings,
    children,
    parentGallery,
    images,
    refetchImages,
    upload,
    collections,
    filteredSorted,
    captureSortAvailable,
    lightboxList,
    visibleIds,
    selection,
    groups,
    adminGrid,
    activeDragId,
    arrange,
    setArrange,
    searchEnabled,
    searchQuery,
    setSearchQuery,
    searchActive,
    filterActive,
    searchLoading,
    searchError,
    openSettings,
    handleDownload,
    setShareOpen,
    setCopyNamesOpen,
    setRenameValue,
    setRenameOpen,
    setMoveGalleryOpen,
    setEmptyConfirm,
    setHeaderImageOpen,
    setCoverImageOpen,
    setActivityOpen,
    setVotingOpen,
    setDeleteConfirm,
    setCreateSubOpen,
    setSharingSubId,
    activeCollection,
    setActiveCollection,
    setSaveCollectionOpen,
    setSaveCollectionName,
    setPendingCollectionIds,
    setDeleteCollectionTarget,
    adminZip,
    setHeaderFromImageMutation,
    coverMutation,
    setRenameImageValue,
    setRenameImageTarget,
    setMoveImageTarget,
    setMoveSelectionOpen,
    setBatchRenameOpen,
    setDeleteSelectionConfirm,
    setRenameCollectionTarget,
    setRenameCollectionValue,
    addSelectionToCollection,
    removeFromCollection,
  } = d;

  // Drive the admin shell's mobile top bar with a "go up" context (parent gallery, or the galleries
  // overview for a top-level one), so the bar replaces the global brand instead of stacking a
  // second up-nav row below it. Cleared on unmount so other admin pages keep the brand.
  const setMobileHeaderNav = useAdminMobileHeader((s) => s.setNav);
  const upLabel = parentGallery ? parentGallery.name : tShell("allGalleries");
  const upHref = parentGallery ? `/admin/galleries/${parentGallery.id}` : "/admin/galleries";
  useEffect(() => {
    if (!gallery) return;
    setMobileHeaderNav({ label: upLabel, href: upHref });
    return () => setMobileHeaderNav(null);
    // Primitive deps (not the translator/objects) so this only re-runs on a real context change.
  }, [gallery, upLabel, upHref, setMobileHeaderNav]);

  // Opening a gallery marks its client activity as seen (the overview's "New" mark), and so does
  // leaving it — whatever arrived while the photographer was looking at it has been seen too.
  const qc = useQueryClient();
  const galleryLoaded = !!gallery;
  useEffect(() => {
    if (!galleryLoaded) return;
    // Patch the cached tree instead of refetching it: open + leave would otherwise pull the whole
    // tree (~0.5 MB at a few hundred galleries) twice per gallery switch.
    const mark = () =>
      api.galleries.markSeen(id).then(
        () => qc.setQueryData<GalleryResponse[]>(["galleries"], (tree) => tree && markSeenInTree(tree, id)),
        () => {}, // best effort: a missed stamp only leaves the marker up
      );
    mark();
    return () => { mark(); };
  }, [id, galleryLoaded, qc]);

  // Deep-link from cross-gallery photo search (?image=…): once this gallery's photos load, open the
  // lightbox straight at the linked image. Consumed once, so paging/closing won't reopen it.
  const searchParams = useSearchParams();
  const focusImageId = searchParams.get("image");
  const focusConsumed = useRef(false);
  const openPreview = d.openPreview;
  useEffect(() => {
    if (!focusImageId || focusConsumed.current || images.length === 0) return;
    const img = images.find((i) => i.id === focusImageId);
    if (img) {
      focusConsumed.current = true;
      openPreview(img);
    }
  }, [focusImageId, images, openPreview]);

  if (isLoading || !gallery) {
    return (
      <div className="p-6 space-y-6" aria-hidden="true">
        <div className="flex items-center justify-between gap-4">
          <Skeleton className="h-7 w-56" />
          <Skeleton className="h-8 w-24" />
        </div>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-4">
          {Array.from({ length: 12 }).map((_, i) => (
            <Skeleton key={i} className="aspect-square w-full" />
          ))}
        </div>
      </div>
    );
  }

  const galleryWithChildren: GalleryResponse = { ...gallery, children };
  const isCollab = gallery.mode === "collaboration";
  // A pure container = sub-galleries but no own photos. Model B emphasis: such a gallery leads with
  // its sub-galleries and lets the photo tooling recede (an empty grid + sort toolbar over zero
  // photos is noise). A leaf or a mixed gallery (has photos) stays photo-first.
  const isContainer = images.length === 0 && children.length > 0;
  // The sub-gallery block follows the overview's view (phones: overview_mobile_layout, md+:
  // overview_layout) — one setting, no second switch on this page. "grid" keeps the photo grid's
  // density so the cards line up with the photos below.
  const subLayout = belowMd ? (adminSettings?.overview_mobile_layout ?? "grid") : (adminSettings?.overview_layout ?? "grid");
  const subListView = subLayout === "list";
  const subCompact = subLayout === "compact";
  const mosaic = adminSettings?.overview_mosaic ?? true;

  // Preview the banner the client actually gets: a manual header wins, else the auto-picked photo
  // (only present when the instance opted in). Mirrors the public layouts' `?? fallback`, so the
  // photographer sees straight away whether the automatic pick works or needs overriding.
  const headerImage = gallery.header_image_url ?? gallery.header_image_fallback_url;
  const headerIsAuto = !gallery.header_image_url && !!gallery.header_image_fallback_url;

  // The sub-galleries block — rendered at the top for a container, at the bottom otherwise.
  const subGalleriesSection = (
    <section className="pt-2">
      <div className="flex items-center justify-between mb-3">
        <h2 className="text-lg font-semibold text-foreground">{t("subGalleries")}</h2>
        <Button variant="outline" size="sm" onClick={() => setCreateSubOpen(true)}>
          <Plus size={14} className="mr-1.5" /> {t("createSubGallery")}
        </Button>
      </div>
      {children.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          {t.rich("noSubGalleries", { b: (c) => <span className="text-foreground font-medium">{c}</span> })}
        </p>
      ) : (
        subListView ? (
          <div className="divide-y divide-border">
            {children.map((child) => (
              <SubGalleryRow key={child.id} child={child} parentId={id} mosaic={mosaic} onShare={() => setSharingSubId(child.id)} />
            ))}
          </div>
        ) : (
          <div
            className={cn(
              "grid",
              subCompact
                ? cn(COMPACT_GRID_COLS, "gap-2")
                : cn(GRID_COLS[adminGrid?.presentation.previewSize ?? "medium"], GAP[adminGrid?.presentation.previewSpacing ?? "medium"]),
            )}
          >
            {children.map((child) => (
              <SubGalleryCard key={child.id} child={child} parentId={id} mosaic={mosaic} compact={subCompact} onShare={() => setSharingSubId(child.id)} />
            ))}
          </div>
        )
      )}
    </section>
  );

  return (
    <>
    <div className="min-h-full">
      {/* Shared hidden file input for both upload triggers */}
      <input {...upload.inputProps} />
      <DuplicateUploadDialog prompt={upload.duplicatePrompt} />

      <SidebarPortal>
        <GalleryAdminSidebar
          gallery={gallery}
          parentGallery={parentGallery}
          subGalleries={children}
          downloadCount={lightboxList.length}
          downloading={adminZip.preparing}
          onSettings={() => openSettings("general")}
          onPreview={() => window.open(`/g/${gallery.share_token}`, "_blank")}
          onShare={() => setShareOpen(true)}
          onUpload={upload.openPicker}
          onDownload={handleDownload}
          onCopyFilenames={() => setCopyNamesOpen(true)}
          onRename={() => { setRenameValue(gallery.name); setRenameOpen(true); }}
          onMoveGallery={() => setMoveGalleryOpen(true)}
          onEmpty={() => setEmptyConfirm(true)}
          onSetHeaderImage={() => setHeaderImageOpen(true)}
          onSetCoverImage={() => setCoverImageOpen(true)}
          onActivity={() => setActivityOpen(true)}
          onVoting={() => setVotingOpen(true)}
          onDelete={() => setDeleteConfirm(true)}
          onCreateSub={() => setCreateSubOpen(true)}
          arrange={arrange}
          collections={collections}
          selectionMode={selection.mode}
          selectedCount={selection.count}
          selectedHiddenCount={selection.count - d.selectedImages.length}
          onToggleSelectionMode={() => selection.setMode(!selection.mode)}
          onSelectAll={selection.selectAll}
          onClearSelection={selection.clear}
          onSaveSelection={() => { setPendingCollectionIds([...selection.selected]); setSaveCollectionName(""); setSaveCollectionOpen(true); }}
          onSaveFilter={() => { setPendingCollectionIds(visibleIds); setSaveCollectionName(""); setSaveCollectionOpen(true); }}
          activeCollectionId={activeCollection}
          onFilterCollection={setActiveCollection}
          onDownloadCollection={(c) => d.downloadImages(c.image_ids)}
          onDeleteCollection={(c) => setDeleteCollectionTarget(c)}
          onRenameCollection={(c) => { setRenameCollectionValue(c.name); setRenameCollectionTarget(c); }}
          onAddSelectionToCollection={addSelectionToCollection}
          onRenameSelection={() => setBatchRenameOpen(true)}
          onMoveSelection={() => setMoveSelectionOpen(true)}
          onDeleteSelection={() => setDeleteSelectionConfirm(true)}
          onCreateGalleryFromCollection={d.startGalleryFromCollection}
          onCreateGalleryFromFilter={d.startGalleryFromFilter}
          onCreateGalleryFromSelection={d.startGalleryFromSelection}
        />
      </SidebarPortal>

      {/* The mobile "go up" affordance lives in the shell's top bar (see the useEffect above), not
          a separate in-page bar, so the parent context shares one row with the menu button. */}

      {/* Full-width header strip — sits above the padded canvas */}
      {headerImage ? (
        <button
          onClick={() => setHeaderImageOpen(true)}
          className="group relative block w-full overflow-hidden"
        >
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img
            src={headerImage}
            alt="Header"
            className="w-full object-cover transition-[filter] duration-200 group-hover:brightness-75"
            style={{
              height: "clamp(160px, 25vw, 320px)",
              objectPosition: `${gallery.header_focus_x ?? 50}% ${gallery.header_focus_y ?? 50}%`,
            }}
          />
          {headerIsAuto && (
            <OverlayPill variant="badge" size="sm" shape="pill" className="absolute left-3 top-3">
              <Sparkles size={12} /> {t("autoHeader")}
            </OverlayPill>
          )}
          <div className="absolute inset-0 flex items-center justify-center opacity-0 group-hover:opacity-100 transition-opacity duration-200">
            <span className="inline-flex items-center gap-2 rounded-lg bg-black/60 px-4 py-2 text-sm font-medium text-white backdrop-blur-sm">
              <ImageIcon size={14} /> {headerIsAuto ? t("setHeaderImage") : t("editHeaderImage")}
            </span>
          </div>
        </button>
      ) : null}

      {/* Page heading — its own padded block above the canvas, so the sticky view toolbar's
          `-mt-6` bleed still lands flush under it. */}
      <div className="px-6 pt-6 pb-6">
        <GalleryPageHeader
          gallery={gallery}
          onSettings={openSettings}
          onPreview={() => window.open(`/g/${gallery.share_token}`, "_blank")}
          onShare={() => setShareOpen(true)}
          extra={
            (gallery.mode === "collaboration" || gallery.client_mode_switch_enabled) &&
            gallery.reviewed_count != null && images.length > 0 ? (
              <button
                type="button"
                onClick={() => setActivityOpen(true)}
                title={t("chipReviewedTitle")}
                className="inline-flex items-center gap-1 rounded-full border border-border px-2 py-0.5 text-xs text-muted-foreground tabular-nums outline-none transition-colors hover:border-muted-foreground hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
              >
                {t("chipReviewed", { reviewed: gallery.reviewed_count, total: images.length })}
              </button>
            ) : null
          }
        />
      </div>

      {/* Main canvas */}
      <main className={cn("px-6 pb-6 space-y-6", isContainer ? "pt-0" : "pt-6")}>
        {/* Client uploads awaiting approval (only when this gallery moderates uploads) */}
        <PendingReviewBanner galleryId={gallery.id} images={images} />

        {isContainer ? (
          <>
            {/* Container emphasis (Model B): sub-galleries lead, photo tooling recedes. */}
            <p className="text-sm text-muted-foreground">{t("containerHint")}</p>
            {subGalleriesSection}

            {/* Recessed "add photos" area — kept reachable (uploading turns this into a mixed
                gallery), but below the sub-galleries and visually quiet. */}
            <section className="space-y-3 border-t border-border/60 pt-5">
              <h2 className="text-sm font-medium text-muted-foreground">{t("addPhotosHeading")}</h2>
              <UploadZone
                uploading={upload.uploading}
                progress={upload.progress}
                onFiles={upload.uploadFiles}
                onClick={upload.openPicker}
                onCancel={upload.cancelUpload}
                compact
              />
            </section>
            {/* Header / cover are about how the folder looks, not about adding photos — own row. */}
            <section className="space-y-3">
              <h2 className="text-sm font-medium text-muted-foreground">{t("headerCoverHeading")}</h2>
              <div className="flex flex-wrap gap-2">
                {!gallery.header_image_url && (
                  <Button variant="outline" size="sm" onClick={() => setHeaderImageOpen(true)}>
                    <ImageIcon size={14} className="mr-1.5" /> {t("setHeaderImage")}
                  </Button>
                )}
                <Button variant="outline" size="sm" onClick={() => setCoverImageOpen(true)}>
                  <ImageIcon size={14} className="mr-1.5" /> {t("setCoverImage")}
                </Button>
              </div>
            </section>
          </>
        ) : (
          <>
            {/* Photo-first (leaf or mixed): view controls, grid, upload — then sub-galleries below.
                When content search is enabled it takes the toolbar's primary slot (the filename
                filter moves into the Filter sheet). */}
            <GalleryViewToolbar
              arrange={arrange}
              setArrange={setArrange}
              captureSortAvailable={captureSortAvailable}
              shownCount={filteredSorted.length}
              totalCount={images.length}
              ratingMode={adminSettings?.rating_mode ?? "flags"}
              search={
                searchEnabled && images.length > 0
                  ? {
                      query: searchQuery,
                      setQuery: setSearchQuery,
                      loading: searchLoading,
                      placeholder: t("search.placeholder"),
                    }
                  : undefined
              }
            />

            {/* Live status for an active content search (the ranked grid is below). */}
            {searchActive && (
              <p className="-mt-2 px-1 text-xs text-muted-foreground" aria-live="polite">
                {searchError
                  ? t("search.error")
                  : searchLoading
                    ? t("search.searching")
                    : t("search.resultCount", { n: filteredSorted.length })}
              </p>
            )}

            {/* Header / cover image buttons — only for an empty gallery, where there's no photo grid
                and this is the sole visible CTA (and no photo to pick a cover from). Once the gallery
                has photos these actions live solely in the sidebar/kebab. */}
            {images.length === 0 && (
              <div className="flex flex-wrap justify-center gap-2">
                {!gallery.header_image_url && (
                  <Button variant="outline" size="sm" onClick={() => setHeaderImageOpen(true)}>
                    <ImageIcon size={14} className="mr-1.5" /> {t("setHeaderImage")}
                  </Button>
                )}
                <Button variant="outline" size="sm" onClick={() => setCoverImageOpen(true)}>
                  <ImageIcon size={14} className="mr-1.5" /> {t("setCoverImage")}
                </Button>
              </div>
            )}

            {/* Photo grid — mirrors the gallery's client look by default, or an instance-wide
                admin-view override (Settings → Admin View) when set to custom. */}
            <AdminImageGrid
              images={filteredSorted}
              groups={groups}
              galleryId={id}
              onRefetch={refetchImages}
              emptyMessage={
                searchActive
                  ? t("search.noResults")
                  : images.length === 0
                    ? t("emptyNoImages")
                    : t("emptyFiltered")
              }
              draggable={arrange.sortKey === "manual" && !groups && !selection.mode && !searchActive && !filterActive}
              onOpen={d.openPreview}
              selectionMode={selection.mode}
              isSelected={selection.isSelected}
              onToggleSelect={selection.toggle}
              onRangeSelect={selection.selectRange}
              onSetHeaderImage={(img) => setHeaderFromImageMutation.mutate(img.id)}
              onSetCoverImage={(img) => coverMutation.mutate(img.id)}
              onRenameImage={(img) => { setRenameImageValue(img.original_filename); setRenameImageTarget(img); }}
              onMoveImage={(img) => setMoveImageTarget(img)}
              onRemoveFromCollection={activeCollection ? (img) => removeFromCollection(img.id) : undefined}
              dragEnabled
              activeId={activeDragId}
              layout={adminGrid?.layout ?? gallery.layout}
              presentation={adminGrid?.presentation ?? {
                previewSize: gallery.preview_size,
                previewSpacing: gallery.preview_spacing,
                previewCorners: gallery.preview_corners,
              }}
            />

            {/* Upload drop zone — a slim bar once there are photos to look at. */}
            <UploadZone
              uploading={upload.uploading}
              progress={upload.progress}
              onFiles={upload.uploadFiles}
              onClick={upload.openPicker}
              onCancel={upload.cancelUpload}
              compact={images.length > 0}
            />

            {/* A leaf with photos doesn't need an empty "Sub-galleries" block (the sidebar's "New
                sub-gallery" covers it); an empty gallery keeps it so nesting stays discoverable. */}
            {(children.length > 0 || images.length === 0) && subGalleriesSection}
          </>
        )}

        {/* Branding footer preview — mirrors what clients see (when enabled instance-wide) */}
        {adminSettings?.footer_enabled && adminSettings.footer && (
          <GalleryFooter
            footer={adminSettings.footer}
            accent={adminSettings.accent_color}
            bright={false}
            themed
          />
        )}
      </main>

      <GalleryDetailDialogs
        d={d}
        gallery={gallery}
        galleryWithChildren={galleryWithChildren}
        isCollab={isCollab}
      />
    </div>
    </>
  );
}
