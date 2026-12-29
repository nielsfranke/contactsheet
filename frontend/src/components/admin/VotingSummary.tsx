// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useTranslations } from "next-intl";
import { api } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { useFlagLabel } from "@/components/chrome/FlagLabels";
import { FLAG_COLORS } from "@/lib/flags";
import { showsFlags, showsStars, type RatingMode } from "@/lib/types";
import { ChevronDown, ChevronUp, Vote } from "lucide-react";

interface Props {
  galleryId: string;
  /** Only what is in use shows: the marks of the other kind stay stored (rating-mode-both.md). */
  ratingMode: RatingMode;
  /** Render without the self-collapse header/card (e.g. inside a dialog). */
  embedded?: boolean;
}

export function VotingSummary({ galleryId, ratingMode, embedded = false }: Props) {
  const t = useTranslations("admin.voting");
  const flagLabel = useFlagLabel();
  const [expanded, setExpanded] = useState(embedded);

  const { data } = useQuery({
    queryKey: ["votes-summary", galleryId],
    queryFn: () => api.galleries.votesSummary(galleryId),
    enabled: expanded,
  });

  const flags = showsFlags(ratingMode);
  const stars = showsStars(ratingMode);
  const images = Object.entries(data?.images ?? {}).filter(([, { reviewers: given, ratings }]) =>
    (flags && Object.values(given).some((f) => f !== "none")) ||
    (stars && Object.values(ratings ?? {}).some((n) => n > 0)));
  const imageCount = images.length;
  const reviewers = (data?.reviewers ?? []).filter((r) => images.some(([, { reviewers: given, ratings }]) =>
    (flags && (given[r] ?? "none") !== "none") || (stars && (ratings?.[r] ?? 0) > 0)));

  return (
    <div className={embedded ? "" : "rounded-lg border border-border bg-card/50"}>
      {!embedded && (
        <button
          className="w-full flex items-center justify-between p-4 text-left"
          onClick={() => setExpanded((v) => !v)}
        >
          <div className="flex items-center gap-2">
            <Vote size={15} className="text-muted-foreground" />
            <span className="text-sm font-medium text-foreground">{t("title")}</span>
            {reviewers.length > 0 && (
              <Badge variant="secondary" className="text-xs">
                {t("reviewerCount", { count: reviewers.length })}
              </Badge>
            )}
          </div>
          {expanded ? (
            <ChevronUp size={16} className="text-muted-foreground" />
          ) : (
            <ChevronDown size={16} className="text-muted-foreground" />
          )}
        </button>
      )}

      {expanded && (
        <div className={`overflow-x-auto ${embedded ? "" : "border-t border-border"}`}>
          {imageCount === 0 ? (
            <p className="px-4 py-6 text-center text-sm text-muted-foreground">{t("empty")}</p>
          ) : (
            <table className="w-full text-xs">
              <thead>
                <tr className="border-b border-border">
                  <th className="text-left px-4 py-2 text-muted-foreground font-normal">{t("image")}</th>
                  {reviewers.map((r) => (
                    <th key={r} className="text-center px-3 py-2 text-muted-foreground font-medium whitespace-nowrap">
                      {r}
                    </th>
                  ))}
                  {flags && <th className="text-center px-3 py-2 text-muted-foreground font-normal">{t("totals")}</th>}
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {images.map(([imageId, data]) => {
                  const { totals, reviewers: reviewerFlags, ratings } = data;
                  return (
                    <tr key={imageId}>
                      <td className="px-4 py-2 text-muted-foreground font-mono">
                        {imageId.slice(0, 8)}…
                      </td>
                      {reviewers.map((r) => {
                        const flag = flags ? reviewerFlags[r] ?? "none" : "none";
                        const given = stars ? ratings?.[r] ?? 0 : 0;
                        return (
                          <td key={r} className="text-center px-3 py-2">
                            {given > 0 && (
                              <span className="mr-1 text-amber-500 tabular-nums" title={`${given}/5`}>★{given}</span>
                            )}
                            {flag !== "none" ? (
                              <span
                                role="img"
                                aria-label={flagLabel(flag)}
                                title={flagLabel(flag)}
                                className={`inline-block w-3 h-3 rounded-full ${FLAG_COLORS.find((f) => f.value === flag)?.bg ?? ""}`}
                              />
                            ) : given === 0 && (
                              <span className="text-muted-foreground/50">—</span>
                            )}
                          </td>
                        );
                      })}
                      {flags && <td className="text-center px-3 py-2">
                        {/* Every color counts alike: what green stands for is up to the photographer. */}
                        <span className="inline-flex items-center gap-2 tabular-nums text-foreground">
                          {FLAG_COLORS.filter((f) => totals[f.value] > 0).map((f) => (
                            <span key={f.value} title={flagLabel(f.value)} className="inline-flex items-center gap-1">
                              <span role="img" aria-label={flagLabel(f.value)} className={`h-2 w-2 rounded-full ${f.bg}`} />
                              {totals[f.value]}
                            </span>
                          ))}
                        </span>
                      </td>}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
          {imageCount > 0 && (
            <div className="px-4 py-2 border-t border-border text-xs text-muted-foreground">
              {t("summary", { images: imageCount, reviewers: reviewers.length })}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
