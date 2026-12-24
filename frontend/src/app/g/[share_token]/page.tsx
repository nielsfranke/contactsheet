// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

"use client";

import { useEffect, useState } from "react";
import { useParams } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { api, isTemporaryError } from "@/lib/api";
import { getGalleryToken, setGalleryToken } from "@/lib/auth";
import { requiresPassword } from "@/lib/types";
import { PasswordGate } from "@/components/gallery/PasswordGate";
import { GalleryView } from "@/components/gallery/GalleryView";
import { GalleryExpired } from "@/components/gallery/GalleryExpired";
import { GalleryStatusScreen } from "@/components/gallery/GalleryStatusScreen";
import { GalleryUnreachable } from "@/components/gallery/GalleryUnreachable";
import { ImageOff, Loader2 } from "lucide-react";
import { useTranslations } from "next-intl";

export default function PublicGalleryPage() {
  const t = useTranslations("gallery");
  const { share_token } = useParams<{ share_token: string }>();
  const [galleryToken, setLocalGalleryToken] = useState<string | null>(null);
  const [tokenLoaded, setTokenLoaded] = useState(false);

  useEffect(() => {
    // Browser-storage read must run client-side after mount (no sessionStorage during SSR).
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setLocalGalleryToken(getGalleryToken(share_token));
    setTokenLoaded(true);
  }, [share_token]);

  const { data, isLoading, error, refetch } = useQuery({
    queryKey: ["public-gallery", share_token, galleryToken],
    queryFn: () => api.public.getGallery(share_token, galleryToken ?? undefined),
    enabled: tokenLoaded,
    // "Unknown link" and "expired" are answers. A lost connection or a server that is just
    // restarting isn't: ask again a few times before saying anything.
    retry: (failures, err) => failures < 3 && isTemporaryError(err),
  });

  function handleAuthSuccess(jwt: string) {
    setGalleryToken(share_token, jwt);
    setLocalGalleryToken(jwt);
    refetch();
  }

  if (!tokenLoaded || isLoading) {
    return (
      <div className="min-h-screen bg-zinc-950 flex items-center justify-center">
        <Loader2 size={32} className="text-zinc-500 animate-spin" />
      </div>
    );
  }

  if (error && (error as { status?: number }).status === 410) {
    return <GalleryExpired />;
  }

  // Also without an error: offline, the request is on hold until the connection is back.
  if (!data && (!error || isTemporaryError(error))) {
    return <GalleryUnreachable onRetry={() => refetch()} />;
  }

  if (!data) {
    return (
      <GalleryStatusScreen>
        <div className="text-center space-y-4">
          <div className="flex justify-center">
            <ImageOff size={48} className="text-zinc-600" />
          </div>
          <h1 className="text-xl font-semibold text-zinc-200">{t("notFound.title")}</h1>
          <p className="mx-auto max-w-xs text-sm text-zinc-500">{t("notFound.body")}</p>
        </div>
      </GalleryStatusScreen>
    );
  }

  if (requiresPassword(data)) {
    // The root `dark` is dropped on /g/ (the gallery scope owns tone); the password gate predates
    // a known gallery tone, so it keeps its own dark surface here.
    return (
      <div className="dark">
        <PasswordGate shareToken={share_token} onSuccess={handleAuthSuccess} />
      </div>
    );
  }

  return <GalleryView gallery={data} shareToken={share_token} galleryToken={galleryToken ?? undefined} />;
}
