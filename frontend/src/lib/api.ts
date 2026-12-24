// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import { clearAuthenticated } from "./auth";
import type {
  ActivityPage,
  ApiToken,
  ApiTokenCreated,
  ApiTokenScope,
  GalleryAnalytics,
  InstanceAnalytics,
  AppSettings,
  AppSettingsUpdate,
  BackupJob,
  Collection,
  Comment,
  CommentCreate,
  CommentUpdate,
  DuplicateAction,
  GalleryCreate,
  GalleryResponse,
  GalleryUpdate,
  ImageResponse,
  ImageUpdate,
  GlobalSearchResult,
  PhotoPage,
  PublicGalleryResult,
  SemanticSearchStatus,
  UploadResponse,
  Vote,
  VoteSummary,
  ZipFilterType,
  ZipJob,
} from "./types";

const API_BASE = "";

/** Readable message from a FastAPI error body. `detail` is a string for raised HTTPExceptions but a
 *  list of `{loc, msg}` objects for 422 validation errors — stringifying that gives "[object Object]". */
function errorDetail(body: { detail?: unknown }, fallback: string): string {
  const d = body?.detail;
  if (typeof d === "string") return d;
  if (Array.isArray(d)) {
    const msgs = d.map((e) => (e && typeof e === "object" ? (e as { msg?: string }).msg : null)).filter(Boolean);
    if (msgs.length) return msgs.join("; ");
  }
  return fallback;
}

function handleUnauthorized(status: number): void {
  if (status === 401 && typeof window !== "undefined" && window.location.pathname.startsWith("/admin")) {
    clearAuthenticated();
    // eslint-disable-next-line @next/next/no-location-assign-relative-destination -- runs outside React (no router); a full reload also drops stale admin caches
    window.location.href = "/login";
  }
}

/** No answer at all (offline, connection dropped). `fetch` reports that as a TypeError whose text
 *  depends on the browser ("Failed to fetch", "Load failed"), so it gets a code of its own. */
function networkError(): Error {
  return Object.assign(new Error("Network error"), { code: "network_error" });
}

async function send(path: string, init: RequestInit): Promise<Response> {
  try {
    return await fetch(`${API_BASE}${path}`, { credentials: "include", ...init });
  } catch {
    throw networkError();
  }
}

/** For the small writes that come one per click: the browser finishes sending them even if the page is
 *  closed meanwhile, and a line that has gone silent is given up, so that they can be tried again. */
function brief(): RequestInit {
  return { keepalive: true, signal: AbortSignal.timeout(30_000) };
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await send(path, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
  });
  if (!res.ok) throw await apiError(res);
  if (res.status === 204) return undefined as T;
  return res.json();
}

/** Build the thrown error for a failed fetch response: the admin 401 clear+redirect, the JSON body
 *  attached (so `getErrorCode` can map a `CodedHTTPException` code), and a message that is never
 *  blank — `res.statusText` is the empty string over HTTP/2, which turned a proxy 413/502/504 into
 *  an empty toast. */
async function apiError(res: Response): Promise<Error> {
  handleUnauthorized(res.status);
  const body = await res.json().catch(() => ({}));
  return Object.assign(new Error(errorDetail(body, statusFallback(res.status, res.statusText))), {
    status: res.status,
    body,
  });
}

function statusFallback(status: number, statusText: string): string {
  return statusText || `HTTP ${status}`;
}

/** Multipart POST through fetch (no progress needed): same error shape + 401 handling as request(). */
async function sendForm<T>(path: string, form: FormData): Promise<T> {
  const res = await send(path, { method: "POST", body: form });
  if (!res.ok) throw await apiError(res);
  return res.json();
}

/**
 * Shared promise wiring for the XHR upload paths (multipart + progress, where fetch won't do):
 * resolves parsed JSON, rejects with the same error shape as `request()` (message via
 * `errorDetail`, `status`, `code`, `body`), applies the admin 401 clear+redirect, and detaches the
 * external abort listener once the request settles so a long-lived AbortSignal doesn't
 * accumulate dead listeners across uploads.
 */
function sendXhr<T>(
  xhr: XMLHttpRequest,
  form: FormData,
  opts: { signal?: AbortSignal; onProgress?: (pct: number) => void } = {},
): Promise<T> {
  return new Promise((resolve, reject) => {
    const { signal, onProgress } = opts;
    if (signal?.aborted) {
      reject(Object.assign(new Error("Upload cancelled"), { aborted: true }));
      return;
    }
    if (onProgress) {
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable) onProgress(Math.round((e.loaded / e.total) * 100));
      };
    }
    // Cancel support: aborting the signal aborts the in-flight request (onabort rejects below).
    const onExternalAbort = () => xhr.abort();
    signal?.addEventListener("abort", onExternalAbort);
    const settle = (fn: () => void) => {
      signal?.removeEventListener("abort", onExternalAbort);
      fn();
    };
    xhr.onabort = () =>
      settle(() => reject(Object.assign(new Error("Upload cancelled"), { aborted: true })));
    xhr.onerror = () => settle(() => reject(networkError()));
    xhr.onload = () =>
      settle(() => {
        if (xhr.status >= 200 && xhr.status < 300) {
          // A 2xx whose body isn't JSON (e.g. a proxy interposing an HTML page) must reject —
          // an exception thrown inside onload would leave the promise pending forever.
          try {
            resolve(JSON.parse(xhr.responseText || "{}"));
          } catch {
            reject(Object.assign(new Error("Invalid server response"), { status: xhr.status }));
          }
          return;
        }
        handleUnauthorized(xhr.status);
        let body: { detail?: unknown; code?: unknown } = {};
        try {
          body = JSON.parse(xhr.responseText || "{}");
        } catch {
          /* non-JSON error body */
        }
        const code = typeof body.code === "string" ? body.code : undefined;
        reject(
          Object.assign(new Error(errorDetail(body, statusFallback(xhr.status, xhr.statusText))), {
            status: xhr.status,
            code,
            body,
          }),
        );
      });
    xhr.send(form);
  });
}

function authHeaders(token?: string): HeadersInit {
  return token ? { Authorization: `Bearer ${token}` } : {};
}

/**
 * Pull the backend's stable machine-readable error `code` out of a thrown API error, if any.
 * `request()` attaches the full JSON body (so `body.code`); the XHR upload paths attach `code`
 * directly. Returns undefined for network errors or untagged (English-detail-only) failures, so
 * callers fall back to the raw `error.message` detail.
 */
export function getErrorCode(err: unknown): string | undefined {
  if (err && typeof err === "object") {
    const direct = (err as { code?: unknown }).code;
    if (typeof direct === "string") return direct;
    const code = (err as { body?: { code?: unknown } }).body?.code;
    if (typeof code === "string") return code;
    // The rate limiter (slowapi) returns a 429 with no detail/code — surface a stable code so
    // callers can show a localized "slow down" message. Same for a server (or the proxy in front
    // of one that is just restarting) that fails without telling why, and for a photo, comment or
    // collection somebody else has deleted since the page was loaded.
    const status = (err as { status?: unknown }).status;
    if (status === 404) return "not_found";
    if (status === 429) return "rate_limited";
    if (typeof status === "number" && status >= 500) return "server_error";
  }
  return undefined;
}

/**
 * Worth another try: no answer at all, a server that is down or restarting, or the rate limit.
 * Any other 4xx is a decision and will not change by asking again.
 */
export function isTemporaryError(err: unknown): boolean {
  const status = (err as { status?: unknown } | null | undefined)?.status;
  return typeof status !== "number" || status >= 500 || status === 429;
}

export const api = {
  setup: {
    status: () =>
      request<{
        setup_complete: boolean;
        admin_theme: "light" | "dark";
        accent_color: string;
        accent_gradient: boolean;
        logo_url: string | null;
        source_url: string | null;
        support_link_enabled: boolean;
        impressum_available: boolean;
        privacy_available: boolean;
      }>("/api/setup/status"),
    complete: (username: string, password: string) =>
      request<{ ok: boolean }>("/api/setup", {
        method: "POST",
        body: JSON.stringify({ username, password }),
      }),
  },

  auth: {
    login: (username: string, password: string, remember = false) =>
      request<{ access_token: string; token_type: string }>("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ username, password, remember }),
      }),
    logout: () => request<void>("/api/auth/logout", { method: "POST" }),
    logoutAll: () =>
      request<{ ok: boolean; token_version: number }>("/api/auth/logout-all", { method: "POST" }),
    changePassword: (current_password: string, new_password: string) =>
      request<{ ok: boolean }>("/api/auth/change-password", {
        method: "POST",
        body: JSON.stringify({ current_password, new_password }),
      }),
    changeUsername: (new_username: string, current_password: string) =>
      request<{ ok: boolean; username: string }>("/api/auth/change-username", {
        method: "POST",
        body: JSON.stringify({ new_username, current_password }),
      }),
    me: () => request<{ username: string }>("/api/auth/me"),
  },

  // Instance-wide semantic photo search (admin). Hits span every gallery, each tagged with its
  // gallery name + share token. 503 when the feature is off / the ML sidecar is unreachable.
  search: {
    photos: (q: string, threshold?: number) => {
      const params = new URLSearchParams({ q });
      if (threshold !== undefined) params.set("threshold", String(threshold));
      return request<GlobalSearchResult[]>(`/api/search?${params.toString()}`);
    },
  },

  // Cross-gallery "All Photos" browser — every photo, sorted + paginated (load-more). Optional `q`
  // filters by filename (the fallback search when semantic content search is off).
  photos: {
    list: (params: { sort: "date" | "name"; dir: "asc" | "desc"; limit: number; offset: number; q?: string }) => {
      const qs = new URLSearchParams({
        sort: params.sort,
        dir: params.dir,
        limit: String(params.limit),
        offset: String(params.offset),
      });
      if (params.q) qs.set("q", params.q);
      return request<PhotoPage>(`/api/photos?${qs.toString()}`);
    },
  },

  galleries: {
    list: () => request<GalleryResponse[]>("/api/galleries"),
    get: (id: string) => request<GalleryResponse>(`/api/galleries/${id}`),
    create: (data: GalleryCreate) =>
      request<GalleryResponse>("/api/galleries", {
        method: "POST",
        body: JSON.stringify(data),
      }),
    update: (id: string, data: GalleryUpdate) =>
      request<GalleryResponse>(`/api/galleries/${id}`, {
        method: "PATCH",
        body: JSON.stringify(data),
      }),
    delete: (id: string) => request<void>(`/api/galleries/${id}`, { method: "DELETE" }),
    empty: (id: string) => request<void>(`/api/galleries/${id}/contents`, { method: "DELETE" }),
    setCover: (id: string, imageId: string | null) =>
      request<GalleryResponse>(`/api/galleries/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ cover_image_id: imageId }),
      }),
    images: (id: string) => request<ImageResponse[]>(`/api/galleries/${id}/images`),
    // Semantic content search within this gallery + its sub-galleries. `threshold` (0..1)
    // overrides the configured accuracy cutoff for this query. 503 = feature unavailable.
    search: (id: string, q: string, threshold?: number) => {
      const params = new URLSearchParams({ q });
      if (threshold !== undefined) params.set("threshold", String(threshold));
      return request<ImageResponse[]>(`/api/galleries/${id}/search?${params.toString()}`);
    },
    reorder: (id: string, imageIds: string[]) =>
      request<void>(`/api/galleries/${id}/reorder`, {
        method: "POST",
        body: JSON.stringify({ image_ids: imageIds }),
      }),
    // The photographer opened this gallery: clears its "new client activity" marker.
    markSeen: (id: string) => request<void>(`/api/galleries/${id}/seen`, { method: "POST" }),
    // Reparent a gallery: targetParentId = null moves it to the top level.
    move: (id: string, targetParentId: string | null) =>
      request<GalleryResponse>(`/api/galleries/${id}/move`, {
        method: "POST",
        body: JSON.stringify({ target_parent_id: targetParentId }),
      }),
    // Create a new gallery from a set of this gallery's images (collection / filter / selection).
    // parent_id = null → top-level, or the source gallery id → sub-gallery.
    derive: (
      id: string,
      body: { name: string; image_ids: string[]; parent_id: string | null; operation: "copy" | "move" },
    ) =>
      request<GalleryResponse>(`/api/galleries/${id}/derive`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
    // Copy or move a set of this gallery's images into an existing target gallery.
    transferImages: (
      id: string,
      body: { image_ids: string[]; target_gallery_id: string; operation: "copy" | "move" },
    ) =>
      request<{ count: number; target_gallery_id: string }>(`/api/galleries/${id}/images/transfer`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
    activity: (id: string, page = 1, limit = 20) =>
      request<ActivityPage>(`/api/galleries/${id}/activity?page=${page}&limit=${limit}`),
    votesSummary: (id: string) => request<VoteSummary>(`/api/galleries/${id}/votes/summary`),
    createZip: (id: string, filterType: ZipFilterType) =>
      request<ZipJob>(`/api/galleries/${id}/export/zip`, {
        method: "POST",
        body: JSON.stringify({ filter_type: filterType }),
      }),
    createMultiZip: (id: string, subgalleryIds: string[]) =>
      request<ZipJob>(`/api/galleries/${id}/export/zip`, {
        method: "POST",
        body: JSON.stringify({ subgallery_ids: subgalleryIds }),
      }),
    createFilteredZip: (id: string, imageIds: string[]) =>
      request<ZipJob>(`/api/galleries/${id}/export/zip`, {
        method: "POST",
        body: JSON.stringify({ image_ids: imageIds }),
      }),
    zipDownloadUrl: (id: string, jobId: string) => `/api/galleries/${id}/export/zip/${jobId}/download`,
    listCollections: (id: string) => request<Collection[]>(`/api/galleries/${id}/collections`),
    createCollection: (id: string, name: string, imageIds: string[]) =>
      request<Collection>(`/api/galleries/${id}/collections`, {
        method: "POST",
        body: JSON.stringify({ name, image_ids: imageIds }),
      }),
    updateCollection: (id: string, collectionId: string, data: { name?: string; image_ids?: string[] }) =>
      request<Collection>(`/api/galleries/${id}/collections/${collectionId}`, {
        method: "PATCH",
        body: JSON.stringify(data),
      }),
    deleteCollection: (id: string, collectionId: string) =>
      request<void>(`/api/galleries/${id}/collections/${collectionId}`, { method: "DELETE" }),
    listZips: (id: string) => request<ZipJob[]>(`/api/galleries/${id}/export/zip`),
    getZip: (id: string, jobId: string) => request<ZipJob>(`/api/galleries/${id}/export/zip/${jobId}`),
    deleteZip: (id: string, jobId: string) =>
      request<void>(`/api/galleries/${id}/export/zip/${jobId}`, { method: "DELETE" }),
    imageComments: (galleryId: string, imageId: string) =>
      request<Comment[]>(`/api/galleries/${galleryId}/images/${imageId}/comments`),
    addImageComment: (galleryId: string, imageId: string, data: CommentCreate) =>
      request<Comment>(`/api/galleries/${galleryId}/images/${imageId}/comments`, {
        method: "POST",
        body: JSON.stringify(data),
      }),
    updateImageComment: (galleryId: string, imageId: string, commentId: string, data: CommentUpdate) =>
      request<Comment>(`/api/galleries/${galleryId}/images/${imageId}/comments/${commentId}`, {
        method: "PATCH",
        body: JSON.stringify(data),
      }),
    deleteImageComment: (galleryId: string, imageId: string, commentId: string) =>
      request<void>(`/api/galleries/${galleryId}/images/${imageId}/comments/${commentId}`, {
        method: "DELETE",
      }),
    exportUrl: (id: string, options?: { flag?: string; include_flag?: boolean }) => {
      const params = new URLSearchParams();
      if (options?.flag) params.set("flag", options.flag);
      if (options?.include_flag) params.set("include_flag", "true");
      const qs = params.toString();
      return `/api/galleries/${id}/export${qs ? `?${qs}` : ""}`;
    },
    uploadHeaderImage: (id: string, file: File): Promise<GalleryResponse> => {
      const form = new FormData();
      // A file dragged from the browser (e.g. an existing gallery photo) can arrive with an empty
      // name; without a filename the multipart part is parsed as a plain string field and FastAPI
      // rejects it with a 422. Always carry a filename so the part is treated as an upload.
      form.append("file", file, file.name || "header.jpg");
      return sendForm<GalleryResponse>(`/api/galleries/${id}/header-image`, form);
    },
    deleteHeaderImage: (id: string) =>
      request<void>(`/api/galleries/${id}/header-image`, { method: "DELETE" }),
    uploadCoverImage: (id: string, file: File): Promise<GalleryResponse> => {
      const form = new FormData();
      // See uploadHeaderImage: a nameless dropped file must still carry a filename or FastAPI 422s.
      form.append("file", file, file.name || "cover.jpg");
      return sendForm<GalleryResponse>(`/api/galleries/${id}/cover-image`, form);
    },
    uploadWatermark: (id: string, file: File): Promise<{ filename: string }> => {
      const form = new FormData();
      form.append("file", file, file.name || "watermark.png");
      return sendForm<{ filename: string }>(`/api/galleries/${id}/watermark`, form);
    },
    deleteWatermark: (id: string) =>
      request<void>(`/api/galleries/${id}/watermark`, { method: "DELETE" }),
    deleteCoverImage: (id: string) =>
      request<void>(`/api/galleries/${id}/cover-image`, { method: "DELETE" }),
    setFocusPoint: (id: string, x: number, y: number) =>
      request<GalleryResponse>(`/api/galleries/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ header_focus_x: x, header_focus_y: y }),
      }),
    setHeaderImageFromGalleryImage: (galleryId: string, imageId: string) =>
      request<GalleryResponse>(`/api/galleries/${galleryId}/header-image/from-image`, {
        method: "POST",
        body: JSON.stringify({ image_id: imageId }),
      }),
    setShareToken: (id: string, body: { strategy: "named" | "random" | "custom"; value?: string }) =>
      request<GalleryResponse>(`/api/galleries/${id}/share-token`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
  },

  adminSettings: {
    get: () => request<AppSettings>("/api/admin/settings"),
    update: (data: AppSettingsUpdate) =>
      request<AppSettings>("/api/admin/settings", {
        method: "PATCH",
        body: JSON.stringify(data),
      }),
    uploadLogo: (file: File): Promise<AppSettings> => {
      const form = new FormData();
      form.append("file", file);
      return sendForm<AppSettings>("/api/admin/settings/logo", form);
    },
    deleteLogo: () => request<void>("/api/admin/settings/logo", { method: "DELETE" }),
    // Semantic-search index progress + ML sidecar health (for the settings panel).
    semanticStatus: () =>
      request<SemanticSearchStatus>("/api/admin/settings/semantic-search/status"),
    // Re-queue every image that still needs indexing (manual nudge after errors).
    reindexSemantic: () =>
      request<SemanticSearchStatus>("/api/admin/settings/semantic-search/reindex", {
        method: "POST",
      }),
    testNotification: (data: {
      channel_id?: string;
      type?: string;
      params?: Record<string, string>;
      url?: string;
    }) =>
      request<{ ok: boolean }>("/api/admin/settings/notifications/test", {
        method: "POST",
        body: JSON.stringify(data),
      }),
    reset: (password: string) =>
      request<{ ok: boolean }>("/api/admin/settings/reset", {
        method: "POST",
        body: JSON.stringify({ password }),
      }),
    // Rebuild missing/outdated image previews (thumb/small/medium) from originals, in the background.
    regeneratePreviews: () =>
      request<{ ok: boolean }>("/api/admin/settings/regenerate-previews", { method: "POST" }),
    // Backup & restore (see docs/architecture/backup-restore.md).
    backupCreate: (scope: "full" | "metadata", include_renditions: boolean) =>
      request<BackupJob>("/api/admin/settings/backup", {
        method: "POST",
        body: JSON.stringify({ scope, include_renditions }),
      }),
    backupGet: (id: string) => request<BackupJob>(`/api/admin/settings/backup/${id}`),
    backupList: () => request<BackupJob[]>("/api/admin/settings/backup"),
    backupDownloadUrl: (id: string) => `${API_BASE}/api/admin/settings/backup/${id}/download`,
    backupDelete: (id: string) =>
      request<void>(`/api/admin/settings/backup/${id}`, { method: "DELETE" }),
    // Restore streams a (potentially large) archive upload; XHR gives progress + a typed
    // error code. On success the server has rotated the runtime key, so the caller must
    // re-login (hard redirect) — this session's cookie is already dead.
    restore: (file: File, password: string, onProgress?: (pct: number) => void): Promise<{ ok: boolean }> => {
      const form = new FormData();
      form.append("file", file);
      form.append("password", password);
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${API_BASE}/api/admin/settings/restore`);
      xhr.withCredentials = true;
      return sendXhr(xhr, form, { onProgress });
    },
  },

  // Personal access tokens for third-party API clients (e.g. the Capture One export plugin).
  // The plaintext secret is returned only from `create`; the list never includes it.
  apiTokens: {
    list: () => request<ApiToken[]>("/api/admin/api-tokens"),
    create: (name: string, scopes: ApiTokenScope[], expires_at: string | null) =>
      request<ApiTokenCreated>("/api/admin/api-tokens", {
        method: "POST",
        body: JSON.stringify({ name, scopes, expires_at }),
      }),
    revoke: (id: string) => request<void>(`/api/admin/api-tokens/${id}`, { method: "DELETE" }),
  },

  images: {
    // Pre-flight before uploading bytes: which candidate filenames already exist (live) in the
    // gallery, mapped to how many copies. Only colliding names come back.
    checkDuplicates: (galleryId: string, filenames: string[]) =>
      request<{ duplicates: Record<string, number> }>(
        `/api/galleries/${galleryId}/images/check-duplicates`,
        { method: "POST", body: JSON.stringify({ filenames }) },
      ),
    upload: (
      galleryId: string,
      files: File[],
      onProgress?: (pct: number) => void,
      signal?: AbortSignal,
      duplicateActions?: Record<string, DuplicateAction>,
    ): Promise<UploadResponse[]> => {
      const form = new FormData();
      files.forEach((f) => form.append("files", f));
      if (duplicateActions && Object.keys(duplicateActions).length) {
        form.append("duplicate_actions", JSON.stringify(duplicateActions));
      }
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${API_BASE}/api/galleries/${galleryId}/images`);
      xhr.withCredentials = true;
      return sendXhr(xhr, form, { signal, onProgress });
    },
    update: (id: string, data: ImageUpdate) =>
      request<ImageResponse>(`/api/images/${id}`, {
        ...brief(),
        method: "PATCH",
        body: JSON.stringify(data),
      }),
    delete: (id: string) => request<void>(`/api/images/${id}`, { method: "DELETE" }),
    // Try a photo again whose previews could not be made.
    reprocess: (id: string) => request<ImageResponse>(`/api/images/${id}/reprocess`, { method: "POST" }),
    move: (id: string, targetGalleryId: string) =>
      request<ImageResponse>(`/api/images/${id}/move`, {
        method: "POST",
        body: JSON.stringify({ target_gallery_id: targetGalleryId }),
      }),
    approve: (galleryId: string, imageId: string) =>
      request<ImageResponse>(`/api/galleries/${galleryId}/images/${imageId}/approve`, {
        method: "POST",
      }),
    approveBulk: (galleryId: string, imageIds: string[]) =>
      request<{ approved: number }>(`/api/galleries/${galleryId}/images/approve`, {
        method: "POST",
        body: JSON.stringify({ image_ids: imageIds }),
      }),
  },

  public: {
    /** Impressum / privacy body. Throws a 404 ApiError when the page isn't set. */
    legal: (doc: "impressum" | "privacy") =>
      request<{ doc: "impressum" | "privacy"; content: string }>(`/api/public/legal/${doc}`),
    getGallery: (token: string, galleryToken?: string) =>
      request<PublicGalleryResult>(`/api/public/g/${token}`, {
        headers: authHeaders(galleryToken),
      }),
    auth: (token: string, password: string) =>
      request<{ access_token: string; token_type: string }>(`/api/public/g/${token}/auth`, {
        method: "POST",
        body: JSON.stringify({ password }),
      }),
    images: (token: string, galleryToken?: string) =>
      request<ImageResponse[]>(`/api/public/g/${token}/images`, {
        headers: authHeaders(galleryToken),
      }),
    uploadImages: (
      token: string,
      files: File[],
      uploader: string,
      galleryToken?: string,
      onProgress?: (pct: number) => void,
      signal?: AbortSignal,
    ): Promise<UploadResponse[]> => {
      const form = new FormData();
      files.forEach((f) => form.append("files", f));
      form.append("uploader", uploader);
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${API_BASE}/api/public/g/${token}/images`);
      if (galleryToken) xhr.setRequestHeader("Authorization", `Bearer ${galleryToken}`);
      return sendXhr(xhr, form, { signal, onProgress });
    },
    collections: (token: string, galleryToken?: string) =>
      request<Collection[]>(`/api/public/g/${token}/collections`, {
        headers: authHeaders(galleryToken),
      }),
    createCollection: (token: string, name: string, imageIds: string[], creator: string, galleryToken?: string) =>
      request<Collection>(`/api/public/g/${token}/collections`, {
        method: "POST",
        body: JSON.stringify({ name, image_ids: imageIds, creator }),
        headers: authHeaders(galleryToken),
      }),
    updateCollection: (
      token: string,
      collectionId: string,
      data: { name?: string; image_ids?: string[]; actor: string },
      galleryToken?: string,
    ) =>
      request<Collection>(`/api/public/g/${token}/collections/${collectionId}`, {
        method: "PATCH",
        body: JSON.stringify(data),
        headers: authHeaders(galleryToken),
      }),
    deleteCollection: (token: string, collectionId: string, reviewer: string, galleryToken?: string) =>
      request<void>(`/api/public/g/${token}/collections/${collectionId}?reviewer=${encodeURIComponent(reviewer)}`, {
        method: "DELETE",
        headers: authHeaders(galleryToken),
      }),
    flagImage: (token: string, imageId: string, flag: string, galleryToken?: string) =>
      request<ImageResponse>(`/api/public/g/${token}/images/${imageId}/flag`, {
        ...brief(),
        method: "POST",
        body: JSON.stringify({ flag }),
        headers: authHeaders(galleryToken),
      }),
    rateImage: (token: string, imageId: string, rating: number, galleryToken?: string) =>
      request<ImageResponse>(`/api/public/g/${token}/images/${imageId}/rate`, {
        ...brief(),
        method: "POST",
        body: JSON.stringify({ rating }),
        headers: authHeaders(galleryToken),
      }),
    likeImage: (token: string, imageId: string, reviewer: string, galleryToken?: string) =>
      request<ImageResponse>(`/api/public/g/${token}/images/${imageId}/like`, {
        ...brief(),
        method: "POST",
        body: JSON.stringify({ reviewer }),
        headers: authHeaders(galleryToken),
      }),
    getLikes: (token: string, reviewer: string, galleryToken?: string) =>
      request<string[]>(`/api/public/g/${token}/likes?reviewer=${encodeURIComponent(reviewer)}`, {
        headers: authHeaders(galleryToken),
      }),
    getComments: (token: string, imageId: string, galleryToken?: string) =>
      request<Comment[]>(`/api/public/g/${token}/images/${imageId}/comments`, {
        headers: authHeaders(galleryToken),
      }),
    addComment: (token: string, imageId: string, data: CommentCreate, galleryToken?: string) =>
      request<Comment>(`/api/public/g/${token}/images/${imageId}/comments`, {
        method: "POST",
        body: JSON.stringify(data),
        headers: authHeaders(galleryToken),
      }),
    deleteComment: (token: string, imageId: string, commentId: string, reviewer: string, galleryToken?: string) =>
      request<void>(
        `/api/public/g/${token}/images/${imageId}/comments/${commentId}?reviewer=${encodeURIComponent(reviewer)}`,
        { method: "DELETE", headers: authHeaders(galleryToken) },
      ),
    getVotes: (token: string, reviewerName: string, galleryToken?: string) =>
      request<Vote[]>(`/api/public/g/${token}/votes?reviewer=${encodeURIComponent(reviewerName)}`, {
        headers: authHeaders(galleryToken),
      }),
    setVote: (token: string, imageId: string, reviewerName: string, colorFlag: string, galleryToken?: string) =>
      request<Vote>(`/api/public/g/${token}/images/${imageId}/vote`, {
        ...brief(),
        method: "PUT",
        body: JSON.stringify({ reviewer_name: reviewerName, color_flag: colorFlag }),
        headers: authHeaders(galleryToken),
      }),
    setRatingVote: (token: string, imageId: string, reviewerName: string, rating: number, galleryToken?: string) =>
      request<Vote>(`/api/public/g/${token}/images/${imageId}/vote`, {
        ...brief(),
        method: "PUT",
        body: JSON.stringify({ reviewer_name: reviewerName, rating }),
        headers: authHeaders(galleryToken),
      }),
    // Step 1 of a download: hand the selection over and get a short key for it. The ids can't ride
    // in the download link itself — nginx refuses a URL from about 200 photos on. The server runs
    // the same gates here as for the download (token, downloads on, non-empty selection), so a
    // stale token surfaces as an error in the page instead of the browser navigating away to JSON.
    // `images` left out = the whole gallery (plus `subs`).
    zipPrepare: (
      token: string,
      selection: { subs?: string[]; images?: string[] },
      galleryToken?: string,
    ) =>
      request<{ selection: string }>(`/api/public/g/${token}/zip/check`, {
        method: "POST",
        body: JSON.stringify(selection),
        headers: authHeaders(galleryToken),
      }),
    // Step 2: one GET the browser navigates to — no job, no poll, no "preparing". The gallery JWT
    // rides in ?token= because a navigation can't set an Authorization header.
    zipStreamUrl: (token: string, selection: string, galleryToken?: string) => {
      const p = new URLSearchParams({ selection });
      if (galleryToken) p.set("token", galleryToken);
      return `/api/public/g/${token}/zip/stream?${p.toString()}`;
    },
  },

  analytics: {
    gallery: (id: string, days = 30) =>
      request<GalleryAnalytics>(
        `/api/galleries/${id}/analytics?days=${days}&tz_offset_minutes=${-new Date().getTimezoneOffset()}`,
      ),
    instance: (days = 30) =>
      request<InstanceAnalytics>(
        `/api/admin/analytics?days=${days}&tz_offset_minutes=${-new Date().getTimezoneOffset()}`,
      ),
  },
};
