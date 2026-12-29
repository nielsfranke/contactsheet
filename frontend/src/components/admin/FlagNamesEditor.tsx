// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

"use client";

import { useTranslations } from "next-intl";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { FLAG_COLORS, FLAG_LABEL_MAX, withFlagLabels } from "@/lib/flags";
import { useFlagNameEdits, type FlagNameEditMap } from "@/store/flag-name-edits";
import type { AppSettingsUpdate, FlagColor, FlagLabels } from "@/lib/types";

interface Props {
  labels: FlagLabels | null;
  save: (patch: AppSettingsUpdate) => Promise<boolean>;
}

const textOf = (edits: FlagNameEditMap) =>
  Object.fromEntries(Object.entries(edits).map(([flag, edit]) => [flag, edit.text]));

/**
 * The photographer's own names for the flags. A field is saved when it is left; an empty one keeps
 * the built-in name. A PATCH replaces all four names, so what was typed is held (see the store)
 * until the server has confirmed it: every request carries all names still unconfirmed, and one that
 * fails neither empties a field nor takes a name typed meanwhile with it.
 */
export function FlagNamesEditor({ labels, save }: Props) {
  const t = useTranslations("settings.galleryDefaults");
  const tg = useTranslations("gallery");
  const { edits, sending, failed, type, set, sent, answered } = useFlagNameEdits();

  const send = async (carried: FlagNameEditMap) => {
    const names = withFlagLabels(labels, textOf(carried));
    sent();
    answered(carried, names, await save({ flag_labels: names }));
  };

  const leave = (flag: FlagColor) => {
    const edit = edits[flag];
    if (!edit) return;
    const text = withFlagLabels(null, { [flag]: edit.text })?.[flag] ?? "";
    const next = { ...edits, [flag]: { ...edit, text, left: true } };
    const changed = failed || text !== (labels?.[flag] ?? "");
    // While a request runs, `labels` already shows what it carries: not confirmed yet, so keep it.
    if (!changed && sending === 0) delete next[flag];
    set({ edits: next });
    if (changed) void send(next);
  };

  return (
    <div className="space-y-2">
      <Label>{t("flagLabels")}</Label>
      <div className="grid gap-2 sm:grid-cols-2">
        {FLAG_COLORS.map((f) => (
          <div key={f.value} className="flex items-center gap-2">
            <span className={`h-3 w-3 shrink-0 rounded-full ${f.bg}`} aria-hidden />
            <Input
              value={edits[f.value]?.text ?? labels?.[f.value] ?? ""}
              onChange={(e) => type(f.value, e.target.value)}
              onBlur={() => leave(f.value)}
              maxLength={FLAG_LABEL_MAX}
              aria-label={tg(`flags.${f.value}`)}
              placeholder={tg(`lightbox.flagLabels.${f.value}`)}
            />
          </div>
        ))}
      </div>
      {failed && sending === 0 && (
        <div role="alert" className="flex flex-wrap items-center gap-2 text-xs text-destructive">
          {t("flagLabelsNotSaved")}
          <Button variant="outline" size="sm" onClick={() => void send(edits)}>{t("flagLabelsRetry")}</Button>
        </div>
      )}
      <p className="text-xs text-muted-foreground">{t("flagLabelsHint")}</p>
    </div>
  );
}
