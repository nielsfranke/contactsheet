<!--
SPDX-FileCopyrightText: 2026 Niels Franke
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Own names for the color flags, and the legend

GitHub issue #77. Photographers use the same four colors for different things, and a client on a
phone saw four dots without a name: the names were tooltips.

## How it works

- `app_settings.flag_labels` is JSON, `{"green": "…", "red": "…", "yellow": "…", "blue": "…"}`, or
  null. A missing color keeps its translated built-in name. `schemas.settings.FlagLabels` accepts
  only these four keys, one line, at most 40 characters. A PATCH replaces the whole object.
- `GET /api/public/g/{token}` hands it to clients as `flag_labels`, next to `rating_mode`.
- `FlagLabelsProvider` wraps the public gallery and the admin shell; `useFlagLabel()` is the only
  source of a flag's name. `FlagLegend` lists all four, with the color itself for screen readers.
- The legend is always behind the "?" beside the flag buttons in the photo viewer. There it takes its
  own row, so it never lies on the photo or on a button. No legend with stars only.
- Above the photos of review galleries it is up to the photographer: `app_settings.flag_legend_enabled`,
  instance-wide, off by default so that an update changes no gallery.
- A PATCH carries all four names, so the editor (`FlagNamesEditor`) keeps what was typed until the
  server has confirmed it, and every request carries all names still unconfirmed. Built from the
  query cache alone, a failed or overtaken request took the other names with it. The edits live in
  `store/flag-name-edits.ts` (they outlast the page) and are told apart by a number, not by their
  text: A, B, A again is not the first A.
- A name can be 40 characters without a space: `wrap-anywhere` plus `min-w-0` wherever one is shown,
  and the legend in the photo viewer scrolls instead of taking the photo's room. On a phone it hides the
  comments while it is open.

## Decisions

- **Display only.** Stored values, API, CSV/text exports and the Lightroom plugin keep the color names.
- **As typed in every language.** One name per color; translating them is the photographer's business.
- **No color has a built-in meaning any more.** The team voting summary therefore counts all of them.

## Left out on purpose

- **Names per gallery.** Useful, but needs rules for sub-galleries, presets and "apply to
  sub-galleries" first. A gallery's own names would simply win over the instance's.
- **Hiding colors.** Photos may already carry them; those marks must stay visible, filterable and
  removable.
- **A fifth color.** Would touch the API and the Lightroom plugin.
