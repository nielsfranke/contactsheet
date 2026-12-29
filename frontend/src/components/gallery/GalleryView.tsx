// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

"use client";

import { useTranslations } from "next-intl";
import Link from "next/link";
import type { ColorFlag, GalleryPublicResponse, ImageResponse } from "@/lib/types";
import { PhotoGrid } from "./PhotoGrid";
import { GalleryFooter } from "./GalleryFooter";
import { GalleryLegalStrip } from "./GalleryLegalStrip";
import { GalleryBreadcrumb } from "./GalleryBreadcrumb";
import { GalleryUpNav } from "./GalleryUpNav";
import { cn } from "@/lib/utils";
import { Lightbox } from "./Lightbox";
import { ReviewerNamePrompt } from "./ReviewerNamePrompt";
import { DownloadGalleryDialog } from "./DownloadGalleryDialog";
import { SaveCollectionDialog } from "./SaveCollectionDialog";
import { useGalleryView } from "./useGalleryView";
import { GalleryCollabLayout } from "./GalleryCollabLayout";
import { GalleryPresentationLayout } from "./GalleryPresentationLayout";
import { CoverPlaceholder } from "@/components/chrome/CoverPlaceholder";
import { FlagLabelsProvider, FlagLegend, useFlagLabel } from "@/components/chrome/FlagLabels";
import { showsFlags } from "@/lib/types";
import { Loader2 } from "lucide-react";

interface Props {
  gallery: GalleryPublicResponse;
  shareToken: string;
  galleryToken?: string;
}

/** What stands in place of the photos when there are none to show, with a way out if there is one. */
function GridNotice({
  text, action, onAction, bright,
}: { text: string; action?: string; onAction?: () => void; bright: boolean }) {
  return (
    <div className={`text-center py-16 ${bright ? "text-zinc-500" : "text-zinc-400"}`}>
      <p>{text}</p>
      {action && (
        <button
          onClick={onAction}
          className="mt-3 inline-flex items-center gap-1 rounded-md px-3 py-1.5 text-sm font-medium text-foreground bg-secondary hover:bg-secondary/80 transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          {action}
        </button>
      )}
    </div>
  );
}

export function GalleryView(props: Props) {
  return (
    <FlagLabelsProvider labels={props.gallery.flag_labels}>
      <GalleryViewContent {...props} />
    </FlagLabelsProvider>
  );
}

function GalleryViewContent({ gallery, shareToken, galleryToken }: Props) {
  const t = useTranslations("gallery");
  const flagLabel = useFlagLabel();
  const vm = useGalleryView(gallery, shareToken, galleryToken);
  const {
    collabMode,
    teamVoting,
    bright,
    features,
    presentation,
    showPrompt,
    setShowPrompt,
    downloadOpen,
    setDownloadOpen,
    saveCollectionName,
    setSaveCollectionName,
    pendingCollectionIds,
    rawImages,
    isLoading,
    imagesFailed,
    zip,
    votesByImageId,
    voteRatingByImageId,
    likedSet,
    filteredSorted,
    selection,
    groups,
    lightboxImages,
    isOpen,
    hasNav,
    isContainer,
    showSidebar,
    createCollectionMutation,
    handleVote,
    handleRatingVote,
    toggleLike,
  } = vm;

  if (isLoading) {
    return (
      <div className="min-h-screen bg-zinc-950 flex items-center justify-center">
        <Loader2 size={32} className="text-zinc-500 animate-spin" />
      </div>
    );
  }

  function renderGrid(imgs: ImageResponse[]) {
    return (
      <PhotoGrid
        images={imgs}
        layout={gallery.layout}
        collabMode={collabMode}
        shareToken={shareToken}
        galleryToken={galleryToken}
        teamVoting={teamVoting}
        reviewerVotes={votesByImageId}
        onVote={handleVote}
        reviewerRatings={voteRatingByImageId}
        onRatingVote={handleRatingVote}
        likedSet={likedSet}
        onToggleLike={toggleLike}
        features={features}
        presentation={presentation}
        selectionMode={collabMode && selection.mode}
        isSelected={selection.isSelected}
        onToggleSelect={selection.toggle}
        onRangeSelect={selection.selectRange}
        lightboxImages={lightboxImages}
      />
    );
  }

  // What the flag colors mean, above the photos, if the photographer wants it there: the names on the buttons are tooltips, which a
  // phone doesn't have.
  const flagLegend = gallery.flag_legend_enabled && features.colorFlags && showsFlags(features.ratingMode) && !isContainer && rawImages.length > 0
    ? <FlagLegend className="text-muted-foreground" />
    : null;

  const photoGrid = isContainer ? null : imagesFailed ? (
    <GridNotice text={t("view.loadFailed")} action={t("view.retry")} onAction={vm.retryImages} bright={bright} />
  ) : filteredSorted.length === 0 ? (
    rawImages.length === 0 ? (
      <GridNotice text={t("view.emptyGallery")} bright={bright} />
    ) : (
      <GridNotice text={t("view.emptyFilter")} action={t("toolbar.clearFilters")} onAction={vm.clearFilters} bright={bright} />
    )
  ) : groups ? (
    <div className="space-y-8">
      {groups.map((g) => (
        <section key={g.key}>
          <h3 className={`text-xs font-medium uppercase tracking-wide wrap-anywhere mb-2 ${bright ? "text-zinc-500" : "text-zinc-500"}`}>
            {g.key.startsWith("rating:")
              ? (g.key === "rating:0" ? t("stars.unrated") : t("stars.nStars", { count: Number(g.key.slice(7)) }))
              : flagLabel(g.key as ColorFlag)} <span className="opacity-60">({g.images.length})</span>
          </h3>
          {renderGrid(g.images)}
        </section>
      ))}
    </div>
  ) : (
    renderGrid(filteredSorted)
  );

  // Sub-gallery cover-card chrome — semantic theme tokens (resolved from the gallery scope).
  const folderCard = "bg-card border-border hover:border-muted-foreground text-card-foreground";
  const coverBg = "bg-muted";

  // Container galleries (no own photos) present their children as centered cover cards — a tidy
  // "choose a section" landing page. Content galleries surface children via the breadcrumb instead.
  const subGalleryCards = isContainer ? (
    <div className="flex flex-wrap justify-center gap-4">
      {gallery.subgalleries.map((sub) => (
        <Link
          key={sub.share_token}
          href={`/g/${sub.share_token}`}
          className={`w-[260px] max-w-full rounded-lg border overflow-hidden transition-colors ${folderCard}`}
        >
          <div className={`aspect-video ${coverBg}`}>
            {sub.cover_image_url ? (
              // eslint-disable-next-line @next/next/no-img-element
              <img src={sub.cover_image_url} alt={sub.name} draggable={false} onContextMenu={(e) => e.preventDefault()} className="w-full h-full object-cover select-none" />
            ) : (
              <CoverPlaceholder name={sub.name} />
            )}
          </div>
          <div className="p-2">
            <p className="text-sm font-medium truncate">{sub.name}</p>
            <p className="text-xs text-muted-foreground">{t("photoCount", { count: sub.image_count })}</p>
          </div>
        </Link>
      ))}
    </div>
  ) : null;

  // Mobile-only sticky "go up" bar — an obvious way out of a sub-folder on a phone, shared by both
  // layouts. Hidden at md+ (desktop keeps the breadcrumb / sidebar) and null for top-level galleries.
  const upNav = (
    <GalleryUpNav
      label={gallery.parent_name}
      href={gallery.parent_share_token ? `/g/${gallery.parent_share_token}` : null}
    />
  );

  // Breadcrumb nav (both layouts): ancestor chain → current → child links, rendered above the grid.
  // On mobile it's hidden when it has no child links (pure ancestors → current), since the sticky
  // up-nav + the heading already cover that; it stays on mobile when it carries sub-gallery links
  // the up-nav can't. Desktop always shows it.
  const breadcrumb = hasNav ? (
    <div className={gallery.subgalleries.length === 0 ? "max-md:hidden" : undefined}>
      <GalleryBreadcrumb
        ancestors={gallery.ancestors}
        current={gallery.name}
        items={gallery.subgalleries.map((s) => ({ name: s.name, share_token: s.share_token }))}
        bright={bright}
      />
    </div>
  ) : null;

  // Bottom-of-gallery slot, rendered by every layout. Two independent pieces:
  //  1. the photographer's optional branding footer (instance-wide `footer_enabled`), and
  //  2. the legal strip, which is ALWAYS rendered — an Impressum must be one click from every
  //     page and the AGPL §13 source offer is not an opt-out. So the slot is never null.
  const galleryFooter = (
    <>
      {gallery.footer && (
        <GalleryFooter footer={gallery.footer} accent={gallery.accent_color ?? "#000000"} bright={bright} />
      )}
      <GalleryLegalStrip
        sourceUrl={gallery.source_url}
        supportEnabled={gallery.support_link_enabled}
        impressumAvailable={gallery.impressum_available}
        privacyAvailable={gallery.privacy_available}
        bright={bright}
      />
    </>
  );

  return (
    <div className={cn("min-h-screen gallery-scope text-foreground", !bright && "dark", bright ? "bg-zinc-50" : "bg-zinc-950")}>
      {showPrompt && (
        <ReviewerNamePrompt onConfirmed={() => setShowPrompt(false)} />
      )}

      {saveCollectionName !== null && (
        <SaveCollectionDialog
          name={saveCollectionName}
          imageCount={pendingCollectionIds.length}
          saving={createCollectionMutation.isPending}
          onNameChange={setSaveCollectionName}
          onCancel={() => setSaveCollectionName(null)}
          onSubmit={() => {
            const name = saveCollectionName.trim();
            if (!name || pendingCollectionIds.length === 0) return;
            createCollectionMutation.mutate({ name, imageIds: pendingCollectionIds });
          }}
        />
      )}

      {showSidebar ? (
        <GalleryCollabLayout
          vm={vm}
          upNav={upNav}
          breadcrumb={breadcrumb}
          subGalleryCards={subGalleryCards}
          flagLegend={flagLegend}
          photoGrid={photoGrid}
          galleryFooter={galleryFooter}
        />
      ) : (
        <GalleryPresentationLayout
          vm={vm}
          upNav={upNav}
          breadcrumb={breadcrumb}
          subGalleryCards={subGalleryCards}
          photoGrid={photoGrid}
          galleryFooter={galleryFooter}
        />
      )}

      {/* Lightbox portal */}
      {isOpen && (
        <Lightbox
          downloadsEnabled={gallery.downloads_enabled}
          backdrop={gallery.lightbox_backdrop}
          collabMode={collabMode}
          shareToken={shareToken}
          galleryToken={galleryToken}
          teamVoting={teamVoting}
          reviewerVotes={votesByImageId}
          onVote={handleVote}
          reviewerRatings={voteRatingByImageId}
          onRatingVote={handleRatingVote}
          likedSet={likedSet}
          onToggleLike={toggleLike}
          highRes={gallery.high_res_previews}
          zoomEnabled={gallery.lightbox_zoom_enabled}
          zoomMax={gallery.lightbox_zoom_max}
          features={features}
          showFilename={gallery.show_filename_lightbox}
          showExif={gallery.show_exif}
          showIptc={gallery.show_iptc}
          protectImages
        />
      )}

      {/* Download dialog (sub-gallery selection) */}
      <DownloadGalleryDialog
        galleryName={gallery.name}
        rootCount={gallery.image_count}
        subGalleries={gallery.subgalleries.map((s) => ({ id: s.share_token, name: s.name, count: s.image_count }))}
        open={downloadOpen}
        onOpenChange={(o) => { setDownloadOpen(o); if (!o) zip.setError(null); }}
        onStart={(tokens) => zip.start(tokens, () => setDownloadOpen(false))}
        preparing={zip.preparing}
        error={zip.error}
      />
    </div>
  );
}
