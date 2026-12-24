// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { useModeLabels } from "@/lib/mode-labels";
import { DEFAULT_WATERMARK, type GalleryResponse, type ModeType, type WatermarkSettings } from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  LookFields,
  type LookValues,
  OpenerFields,
  type OpenerValues,
  ReviewFields,
  type ReviewValues,
  Toggle,
  WatermarkFields,
} from "./gallery-settings-fields";
import { HeaderImageUpload } from "./HeaderImageUpload";
import { SubgalleryPresetsSection } from "./SubgalleryPresetsSection";
import { SaveStatus } from "./SaveStatus";
import { ConfirmDialog } from "@/components/chrome/ConfirmDialog";
import { useGallerySettingsAutosave } from "@/hooks/useGallerySettingsAutosave";
import { endOfLocalDay, localDay } from "@/lib/local-day";
import { Icons } from "@/lib/ui-icons";
import {
  ImageIcon,
  Shield,
  SlidersHorizontal,
  Sparkles,
  type LucideIcon,
} from "lucide-react";

export type SettingsTab = "general" | "look" | "review" | "security";

interface Props {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  gallery: GalleryResponse;
  initialTab?: SettingsTab;
}

export function GallerySettingsModal({
  open,
  onOpenChange,
  gallery,
  initialTab,
}: Props) {
  const { save, status } = useGallerySettingsAutosave(gallery.id);
  const t = useTranslations("settings.gallery");
  const modeLabels = useModeLabels();
  const tNotif = useTranslations("settings.notifications");
  const tc = useTranslations("common");
  const [tab, setTab] = useState<SettingsTab>(initialTab ?? "general");

  // Jump to the requested tab each time the modal transitions to open (no effect needed).
  const [prevOpen, setPrevOpen] = useState(open);
  if (open !== prevOpen) {
    setPrevOpen(open);
    if (open && initialTab) setTab(initialTab);
  }

  // General / identity
  const [name, setName] = useState(gallery.name);
  const [headline, setHeadline] = useState(gallery.headline ?? "");
  const [mode, setMode] = useState<ModeType>(gallery.mode);
  const [clientModeSwitch, setClientModeSwitch] = useState(gallery.client_mode_switch_enabled);
  const [downloads, setDownloads] = useState(gallery.downloads_enabled);
  const [notificationsEnabled, setNotificationsEnabled] = useState(gallery.notifications_enabled);

  // Look — grid + lightbox appearance (both modes)
  const [look, setLook] = useState<LookValues>({
    layout: gallery.layout,
    preview_size: gallery.preview_size,
    preview_spacing: gallery.preview_spacing,
    preview_corners: gallery.preview_corners,
    bg_brightness: gallery.bg_brightness,
    show_filename: gallery.show_filename,
    show_filename_lightbox: gallery.show_filename_lightbox,
    show_exif: gallery.show_exif,
    show_iptc: gallery.show_iptc,
  });

  // Opener — full-bleed cover heading (Showcase only)
  const [opener, setOpener] = useState<OpenerValues>({
    opener_font: gallery.opener_font,
    opener_font_size: gallery.opener_font_size,
    opener_title_position: gallery.opener_title_position,
    opener_scrim: gallery.opener_scrim,
    opener_title_shadow: gallery.opener_title_shadow,
  });

  // Review — client feedback interactions (Review only)
  const [review, setReview] = useState<ReviewValues>({
    color_flags_enabled: gallery.color_flags_enabled,
    likes_enabled: gallery.likes_enabled,
    enable_team_voting: gallery.enable_team_voting,
    comments_enabled: gallery.comments_enabled,
    annotations_enabled: gallery.annotations_enabled,
    sets_enabled: gallery.sets_enabled,
  });

  const [clientUpload, setClientUpload] = useState(gallery.client_upload_enabled);
  const [clientUploadModeration, setClientUploadModeration] = useState(gallery.client_upload_moderation);
  const [clientUploadLargeFiles, setClientUploadLargeFiles] = useState(gallery.client_upload_large_files);
  const [subgalleryPresets, setSubgalleryPresets] = useState(gallery.subgallery_presets);

  // Security
  const [password, setPassword] = useState("");
  const [expiresAt, setExpiresAt] = useState(localDay(gallery.expires_at));
  const [hideParentNav, setHideParentNav] = useState(gallery.hide_parent_nav);

  const hasChildren = gallery.children.length > 0;
  // The cascade rewrites the whole subtree, not just direct children — confirm with the real count.
  const descendantCount = (function count(gs: GalleryResponse[]): number {
    return gs.reduce((n, g) => n + 1 + count(g.children), 0);
  })(gallery.children);
  const [confirmApplyOpen, setConfirmApplyOpen] = useState(false);
  const [wmSettings, setWmSettings] = useState<WatermarkSettings>(() => {
    try {
      const parsed = gallery.watermark_settings ? JSON.parse(gallery.watermark_settings) : {};
      return { ...DEFAULT_WATERMARK, ...parsed };
    } catch {
      return { ...DEFAULT_WATERMARK };
    }
  });

  // --- autosave wiring -----------------------------------------------------
  // Discrete controls update local state (instant UI) and fire `save` with just their delta.
  // Text/date fields commit on blur, only when the value actually changed and is valid.

  // The gallery stays open through the chosen day. An untouched field keeps the stored moment, which
  // may be a time of day set through the API.
  const expiryToSave = () =>
    expiresAt === localDay(gallery.expires_at) ? gallery.expires_at : endOfLocalDay(expiresAt);

  function commitName() {
    const v = name.trim();
    if (v && v !== gallery.name) save({ name: v });
  }
  function commitHeadline() {
    const v = headline.trim();
    // Send the empty string, not null: the API reads `headline: ""` as "clear" and treats null as
    // "field omitted, no change" — so `v || null` made an emptied subtitle silently unsaveable.
    if (v !== (gallery.headline ?? "")) save({ headline: v });
  }
  function commitExpiry() {
    const next = expiryToSave();
    if (next !== gallery.expires_at) save({ expires_at: next });
  }

  function pickMode(next: ModeType) {
    setMode(next);
    save({ mode: next });
    // Leaving Review mode hides the Review tab (unless the client switch keeps it visible) —
    // fall back so the body isn't blank.
    if (next === "presentation" && !clientModeSwitch && tab === "review") setTab("look");
  }

  function patchLook(patch: Partial<LookValues>) {
    setLook((s) => ({ ...s, ...patch }));
    save(patch);
  }
  function patchOpener(patch: Partial<OpenerValues>) {
    setOpener((s) => ({ ...s, ...patch }));
    save(patch);
  }
  function patchReview(patch: Partial<ReviewValues>) {
    setReview((s) => ({ ...s, ...patch }));
    save(patch);
  }
  // Text / colour / opacity fire per input event (a slider drag is ~30 events) — the local state
  // follows immediately, the PATCH is debounced so the server isn't hit (and its watermark cache
  // invalidated) thirty times, and "last response wins" can't land on a stale value.
  const wmWaiting = useRef<{ settings: WatermarkSettings; timer: ReturnType<typeof setTimeout> } | null>(null);
  function saveWatermarkNow() {
    if (!wmWaiting.current) return;
    const { settings, timer } = wmWaiting.current;
    clearTimeout(timer);
    wmWaiting.current = null;
    save({ watermark_settings: JSON.stringify(settings) });
  }
  function patchWatermark(patch: Partial<WatermarkSettings>) {
    const next = { ...wmSettings, ...patch };
    setWmSettings(next);
    if (wmWaiting.current) clearTimeout(wmWaiting.current.timer);
    wmWaiting.current = { settings: next, timer: setTimeout(saveWatermarkNow, 300) };
  }
  // Closing the dialog right after typing unmounts it: save what is still waiting instead of dropping it.
  const saveOnLeave = useRef(saveWatermarkNow);
  useEffect(() => { saveOnLeave.current = saveWatermarkNow; });
  useEffect(() => () => saveOnLeave.current(), []);

  // Blur-committed text fields: closing the modal (Escape) unmounts the input without a blur, so
  // flush whatever is pending first — a typed-but-unblurred rename must not be dropped.
  function handleOpenChange(next: boolean) {
    if (!next) {
      commitName();
      commitHeadline();
      commitExpiry();
    }
    onOpenChange(next);
  }
  const blurOnEnter = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter") e.currentTarget.blur();
  };

  function setPasswordNow() {
    if (password) {
      save({ password });
      setPassword("");
    }
  }

  // Removing is explicit and confirmed: `password: ""` clears the hash server-side, which reopens
  // the gallery to anyone holding the link (outstanding gallery tokens stop matching the pw tag).
  const [confirmRemovePwOpen, setConfirmRemovePwOpen] = useState(false);
  function removePassword() {
    setConfirmRemovePwOpen(false);
    save({ password: "" });
    setPassword("");
  }

  // Explicit cascade: re-apply the current look & behaviour to the whole subtree in one PATCH (the
  // backend filters to its cascade-eligible field set). Never part of an autosave patch. Confirmed
  // first: it overwrites every descendant, and what it leaves out (mode, password, large files)
  // isn't otherwise visible.
  function applyToSubgalleries() {
    setConfirmApplyOpen(false);
    save({
      mode,
      ...look,
      ...opener,
      ...review,
      downloads_enabled: downloads,
      client_mode_switch_enabled: clientModeSwitch,
      client_upload_enabled: clientUpload,
      client_upload_moderation: clientUploadModeration,
      hide_parent_nav: hideParentNav,
      expires_at: expiryToSave(),
      apply_to_subgalleries: true,
    });
  }

  const MODE_CARDS: { value: ModeType; label: string; icon: LucideIcon; hint: string }[] = [
    { value: "collaboration", label: modeLabels.collaboration, icon: Icons.modeReview, hint: t("collaborationHint") },
    { value: "presentation", label: modeLabels.presentation, icon: Icons.modeShowcase, hint: t("presentationHint") },
  ];

  // The Review tab applies in Review mode — and for Showcase galleries whose clients may
  // switch to review (the photographer still configures the review features there).
  const reviewConfigurable = mode === "collaboration" || clientModeSwitch;
  const tabs: { value: SettingsTab; label: string; icon: LucideIcon }[] = [
    { value: "general", label: t("tabGeneral"), icon: SlidersHorizontal },
    { value: "look", label: t("tabLook"), icon: ImageIcon },
    ...(reviewConfigurable
      ? [{ value: "review" as const, label: modeLabels.collaboration, icon: Icons.modeReview }]
      : []),
    { value: "security", label: t("tabSecurity"), icon: Shield },
  ];

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      {/* Taller than many laptop viewports (the Allgemein/Aussehen tabs) — cap the height and
          scroll inside, or the header incl. the close button ends up above the viewport. */}
      <DialogContent className="sm:max-w-2xl max-h-[calc(100dvh-2rem)] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{t("title")}</DialogTitle>
          <DialogDescription>
            {t.rich("description", {
              link: (chunks) => (
                <Link href="/admin/settings/gallery-defaults" onClick={() => handleOpenChange(false)}>
                  {chunks}
                </Link>
              ),
            })}
          </DialogDescription>
        </DialogHeader>

        {/* Start client view in: hero mode selector */}
        <div>
          <p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground mb-1.5">
            {t("startClientView")}
          </p>
          <div className="grid grid-cols-2 gap-2">
            {MODE_CARDS.map((m) => {
              const active = mode === m.value;
              const Icon = m.icon;
              return (
                <button
                  key={m.value}
                  type="button"
                  onClick={() => pickMode(m.value)}
                  className={`flex items-center gap-3 rounded-lg border px-4 py-3 text-left transition-colors ${
                    active
                      ? "border-primary bg-primary/10"
                      : "border-border hover:border-foreground/30"
                  }`}
                >
                  <Icon
                    size={20}
                    className={active ? "text-primary" : "text-muted-foreground"}
                  />
                  <div className="min-w-0">
                    <p className={`text-sm font-medium ${active ? "text-foreground" : "text-foreground"}`}>
                      {m.label}
                    </p>
                    <p className="text-xs text-muted-foreground truncate">{m.hint}</p>
                  </div>
                </button>
              );
            })}
          </div>
          {/* Showcase-only: let clients flip this gallery into the review experience themselves */}
          {mode === "presentation" && (
            <Toggle
              label={t("clientModeSwitchLabel")}
              hint={t("clientModeSwitchHint")}
              checked={clientModeSwitch}
              onChange={(v) => {
                setClientModeSwitch(v);
                save({ client_mode_switch_enabled: v });
                if (!v && tab === "review") setTab("look");
              }}
            />
          )}
        </div>

        {/* Tabs */}
        {/* A real tablist: arrow keys move between tabs (roving tabindex), screen readers hear
            "tab, 2 of 4, selected". */}
        <div
          className="flex gap-1 border-b border-border"
          role="tablist"
          aria-label={t("tabsLabel")}
          onKeyDown={(e) => {
            if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
            e.preventDefault();
            const i = tabs.findIndex((x) => x.value === tab);
            const next = tabs[(i + (e.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length];
            setTab(next.value);
            document.getElementById(`gs-tab-${next.value}`)?.focus();
          }}
        >
          {tabs.map((t) => {
            const Icon = t.icon;
            const active = tab === t.value;
            return (
              <button
                key={t.value}
                id={`gs-tab-${t.value}`}
                type="button"
                role="tab"
                aria-selected={active}
                aria-controls="gs-tabpanel"
                tabIndex={active ? 0 : -1}
                onClick={() => setTab(t.value)}
                className={`flex items-center gap-1.5 px-3 py-2 text-sm -mb-px border-b-2 transition-colors ${
                  active
                    ? "border-primary text-primary"
                    : "border-transparent text-muted-foreground hover:text-foreground"
                }`}
              >
                <Icon size={15} />
                {t.label}
              </button>
            );
          })}
        </div>

        {/* Tab content — a fixed height, so switching tabs doesn't make the dialog (and its tab
            bar) jump; long tabs scroll inside. */}
        <div
          id="gs-tabpanel"
          role="tabpanel"
          aria-labelledby={`gs-tab-${tab}`}
          className="h-[55vh] overflow-y-auto pr-1"
        >
          {tab === "general" && (
            <div className="divide-y divide-border/60">
              <div className="space-y-1 py-2.5">
                <Label>
                  {t("nameLabel")} <span className="text-muted-foreground font-normal">{t("nameHintParen")}</span>
                </Label>
                <Input
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  onBlur={commitName}
                  onKeyDown={blurOnEnter}
                  required
                />
              </div>
              <div className="space-y-1 py-2.5">
                <Label>
                  {t("subtitleLabel")} <span className="text-muted-foreground font-normal">{t("optional")}</span>
                </Label>
                <Input
                  value={headline}
                  onChange={(e) => setHeadline(e.target.value)}
                  onBlur={commitHeadline}
                  onKeyDown={blurOnEnter}
                  placeholder={t("subtitlePlaceholder")}
                />
              </div>
              <Toggle
                label={t("downloadsLabel")}
                hint={t("downloadsHint")}
                checked={downloads}
                onChange={(v) => { setDownloads(v); save({ downloads_enabled: v }); }}
              />
              <Toggle
                label={t("clientUploadLabel")}
                hint={t("clientUploadHint")}
                checked={clientUpload}
                onChange={(v) => { setClientUpload(v); save({ client_upload_enabled: v }); }}
              />
              {clientUpload && (
                <div className="pl-4 border-l-2 border-border/60">
                  <Toggle
                    label={t("clientUploadModerationLabel")}
                    hint={t("clientUploadModerationHint")}
                    checked={clientUploadModeration}
                    onChange={(v) => { setClientUploadModeration(v); save({ client_upload_moderation: v }); }}
                  />
                  <Toggle
                    label={t("clientUploadLargeFilesLabel")}
                    hint={t("clientUploadLargeFilesHint")}
                    checked={clientUploadLargeFiles}
                    onChange={(v) => { setClientUploadLargeFiles(v); save({ client_upload_large_files: v }); }}
                  />
                </div>
              )}
              <Toggle
                label={tNotif("galleryToggle")}
                hint={tNotif("galleryToggleHint")}
                checked={notificationsEnabled}
                onChange={(v) => { setNotificationsEnabled(v); save({ notifications_enabled: v }); }}
              />
              <SubgalleryPresetsSection
                presets={subgalleryPresets}
                onSave={(next) => { setSubgalleryPresets(next); save({ subgallery_presets: next }); }}
              />
            </div>
          )}

          {tab === "look" && (
            <div className="divide-y divide-border/60">
              {/* Showcase-only opener (the full-bleed cover); hidden in Review mode. */}
              {mode === "presentation" && (
                <div className="space-y-2 py-2.5">
                  <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
                    <Sparkles size={13} /> {t("openerIntro", { mode: modeLabels.presentation })}
                  </p>
                  <Label className="font-medium">{t("openerHeaderImage")}</Label>
                  <HeaderImageUpload galleryId={gallery.id} headerImageUrl={gallery.header_image_url} />
                  <OpenerFields value={opener} onChange={patchOpener} />
                </div>
              )}
              <div className="pb-1">
                <LookFields value={look} onChange={patchLook} />
              </div>
            </div>
          )}

          {tab === "review" && reviewConfigurable && (
            <div className="divide-y divide-border/60">
              <p className="flex items-center gap-1.5 py-2.5 text-xs text-muted-foreground">
                <Icons.modeReview size={13} /> {t("reviewIntro", { mode: modeLabels.collaboration })}
              </p>
              <div className="pb-1">
                <ReviewFields value={review} onChange={patchReview} />
              </div>
            </div>
          )}

          {tab === "security" && (
            <div className="divide-y divide-border/60">
              <div className="space-y-1 py-2.5">
                <Label>{t("password")}</Label>
                <div className="flex gap-2">
                  <Input
                    type="password"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    placeholder={gallery.has_password ? t("passwordKeep") : t("passwordNone")}
                    autoComplete="new-password"
                  />
                  <Button size="sm" variant="outline" onClick={setPasswordNow} disabled={!password}>
                    {t("passwordSet")}
                  </Button>
                  {gallery.has_password && (
                    <Button
                      size="sm"
                      variant="outline"
                      className="text-destructive hover:text-destructive"
                      onClick={() => setConfirmRemovePwOpen(true)}
                    >
                      {t("passwordRemove")}
                    </Button>
                  )}
                </div>
              </div>
              {(gallery.parent_id || hasChildren) && (
                <Toggle
                  label={t("standaloneLabel")}
                  hint={gallery.parent_id ? t("standaloneHintChild") : t("standaloneHintParent")}
                  checked={hideParentNav}
                  onChange={(v) => { setHideParentNav(v); save({ hide_parent_nav: v }); }}
                />
              )}
              <div className="space-y-1 py-2.5">
                <Label>
                  {t("expiresLabel")} <span className="text-muted-foreground font-normal">{t("optional")}</span>
                </Label>
                <Input
                  type="date"
                  max="9999-12-31"
                  value={expiresAt}
                  onChange={(e) => setExpiresAt(e.target.value)}
                  onBlur={commitExpiry}
                />
                <p className="text-xs text-muted-foreground">{t("expiresHint")}</p>
              </div>
              <WatermarkFields
                galleryId={gallery.id}
                value={wmSettings}
                onChange={patchWatermark}
              />
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex items-center justify-between gap-4 pt-2 border-t border-border">
          {hasChildren ? (
            <Button variant="outline" size="sm" onClick={() => setConfirmApplyOpen(true)}>
              {t("applyToSub")}
            </Button>
          ) : (
            <span />
          )}
          <div className="flex items-center gap-3">
            <SaveStatus status={status} />
            <Button size="sm" onClick={() => handleOpenChange(false)}>
              {tc("close")}
            </Button>
          </div>
        </div>
      </DialogContent>
      <ConfirmDialog
        open={confirmApplyOpen}
        onOpenChange={setConfirmApplyOpen}
        title={t("applyToSubConfirmTitle", { count: descendantCount })}
        description={t("applyToSubConfirmBody")}
        confirmLabel={t("applyToSubConfirm")}
        onConfirm={applyToSubgalleries}
      />
      <ConfirmDialog
        open={confirmRemovePwOpen}
        onOpenChange={setConfirmRemovePwOpen}
        title={t("passwordRemoveConfirmTitle")}
        description={t("passwordRemoveConfirmBody")}
        confirmLabel={t("passwordRemove")}
        destructive
        onConfirm={removePassword}
      />
    </Dialog>
  );
}
