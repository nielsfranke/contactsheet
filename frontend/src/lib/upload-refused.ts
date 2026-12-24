// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import { getErrorCode } from "./api";

/** A file that was not uploaded, and why (a code from `errors.*`). */
export interface RefusedFile {
  name: string;
  code: string;
}

/** The files of a refused request that were the reason: position → code. Empty if it was something else. */
function refusedIn(err: unknown, files: unknown[]): Map<number, string> {
  const { status, body } = (err ?? {}) as { status?: number; body?: { rejected?: unknown } };
  const named = new Map<number, string>();
  if (Array.isArray(body?.rejected)) {
    for (const { index, code } of body.rejected as { index: number; code?: string }[]) {
      if (index in files) named.set(index, code ?? "upload_unsupported_type");
    }
  } else if (files.length === 1 && (status === 413 || status === 415)) {
    // Turned away before anyone looked inside (request size limit) — with one file it's clear which.
    named.set(0, getErrorCode(err) ?? "upload_too_large");
  }
  return named;
}

/**
 * Upload one batch, minus the files the server won't take. It stores a request completely or not at
 * all and names the files that were in the way, so leaving out exactly those and sending the rest
 * again can't produce duplicates. Any other failure is thrown as it is.
 */
export async function uploadAccepted<F extends { name: string }, T>(
  batch: F[],
  send: (files: F[]) => Promise<T[]>,
): Promise<{ stored: T[]; refused: RefusedFile[] }> {
  const refused: RefusedFile[] = [];
  let files = batch;
  while (files.length > 0) {
    try {
      return { stored: await send(files), refused };
    } catch (err) {
      const named = refusedIn(err, files);
      if (named.size === 0) throw err;
      for (const [index, code] of named) refused.push({ name: files[index].name, code });
      files = files.filter((_, index) => !named.has(index));
    }
  }
  return { stored: [], refused };
}

/** One entry per reason, with the first few names — a wrong folder can bring in hundreds. */
export function refusedByReason(refused: RefusedFile[], show = 3): { code: string; count: number; names: string }[] {
  const groups = new Map<string, string[]>();
  for (const { name, code } of refused) groups.set(code, [...(groups.get(code) ?? []), name]);
  return [...groups].map(([code, names]) => ({
    code,
    count: names.length,
    names: names.slice(0, show).join(", ") + (names.length > show ? ", …" : ""),
  }));
}
