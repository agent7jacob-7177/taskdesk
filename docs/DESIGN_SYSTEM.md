# Task Desk design system

The shell, tokens and shared pieces every screen uses (task 3.1). The visual spec is the design archive (kept privately, not in this repository); the rules for files and front end are in `docs/ARCHITECTURE.md`.
The living reference is `taskdesk/templates/styleguide.html`: it has no route; the tests render it, and so can you:

```sh
uv run python -c "from taskdesk.ui import templates; print(templates.get_template('styleguide.html').render(section='board', csrf_token='', grafana_url=None, user='owner'))" > /tmp/sg.html
```

## Files

| File | What it holds |
|---|---|
| `taskdesk/static/css/tokens.css` | every colour, radius, shadow, size, timing and font stack; dark and light; `.s-*` and `[data-pc]` mappings |
| `taskdesk/static/css/wall_tokens.css` | the two wall screens' own copy of the values they use; `tokens.css` does not reach them (`docs/PAGES.md`) |
| `taskdesk/static/css/base.css` | reset, typography, shell layout (sidebar; top bar and bottom nav below 720px), focus ring, keyframes, reduced motion |
| `taskdesk/static/css/components.css` | the components below; the surfaces of the page sheets |
| `taskdesk/static/fonts/` | Atkinson Hyperlegible Next and Mono (woff2, weights 200-800) with `OFL.txt`; the text face is preloaded |
| `taskdesk/static/js/theme.js` | loaded in `<head>` without `defer`; applies the saved theme before first paint |
| `taskdesk/static/js/app.js` | deferred; theme switch, CSRF header, toasts, overlays, `/` shortcut |
| `taskdesk/static/vendor/` | htmx, minified, with its licence (SortableJS removed in task 973) |
| `taskdesk/templates/base.html` | the shell; blocks `title`, `head`, `content` |
| `taskdesk/templates/components/macros.html` | macros (below) |
| `taskdesk/templates/components/icons.html` | `icon(name, size=16)` with the mockup's line icons |
| `taskdesk/ui.py` | `templates`, `page_context`, helpers |

## Theme

Three settings, Auto (default), Dark, Light. Dark tokens sit on `:root`. Light tokens sit under
`:root[data-theme="light"]` and, for Auto, under `@media (prefers-color-scheme: light) { :root:not([data-theme="dark"]) }`;
the two light blocks are identical (a test checks it). `theme.js` reads `localStorage["taskdesk-theme"]`
(`auto` | `dark` | `light`) and sets `data-theme` on `<html>` for dark/light or removes it for auto. The switch is
`theme_switch()`: buttons with `data-theme-set="auto|dark|light"`; `app.js` stores the choice, sets the attribute and
`aria-pressed`. It lives inside the More menu in both the sidebar and the phone bottom bar. The login page loads `theme.js`
so it follows the same setting.

## Tokens

Screen CSS uses only these custom properties: no new hex colours in screen files. "same" means the value does not
change with the theme.

| Token | Dark | Light | Use |
|---|---|---|---|
| `--font-sans` | `"Atkinson Next", system-ui, -apple-system, "Segoe UI", sans-serif` | same | body text: Atkinson Hyperlegible Next (static/fonts/) |
| `--font-mono` | `"Atkinson Mono", ui-monospace, "SFMono-Regular", Menlo, Consolas, monospace` | same | ids, code, kbd, time, costs: Atkinson Hyperlegible Mono |
| `--fs-2xs` | `10.5px` | same | size badge |
| `--fs-xs` | `11.5px` | same | nav labels, card meta, section heads, project pill |
| `--fs-sm` | `12.5px` | same | labels, state pill, code |
| `--fs-md` | `13.5px` | same | card title, table cells, panel field values, toasts |
| `--fs-base` | `14px` | same | body, buttons |
| `--fs-lg` | `17px` | same | dialog title (h3) |
| `--fs-xl` | `20px` | same | panel title (h2) |
| `--fs-2xl` | `24px` | same | page title (h1) |
| `--fs-3xl` | `27px` | same | login title |
| `--r-xs` | `5px` | same | kbd, size badge, code |
| `--r-sm` | `7px` | same | notes on cards, skeleton |
| `--r-md` | `9px` | same | inputs, icon buttons, segmented |
| `--r-btn` | `10px` | same | buttons, search, nav items |
| `--r-card` | `12px` | same | task cards, markdown box, toast |
| `--r-lg` | `16px` | same | columns, table wrap, empty state |
| `--r-xl` | `18px` | same | dialog, project cards |
| `--r-2xl` | `20px` | same | login card |
| `--r-pill` | `99px` | same | pills, chips, toggles |
| `--sidebar-w` | `76px` | same | desktop sidebar |
| `--panel-w` | `600px` | same | slide-in panel |
| `--dialog-w` | `560px` | same | dialog |
| `--dialog-wide-w` | `760px` | same | wide dialog |
| `--control-h` | `36px` | same | buttons, inputs, search |
| `--chip-h` | `28px` | same | filter chips |
| `--ease-out` | `cubic-bezier(.2, .8, .2, 1)` | same | rise, slide |
| `--ease-pop` | `cubic-bezier(.2, .9, .3, 1.1)` | same | dialog pop, toast |
| `--t-fast` | `.15s` | same | hover transitions |
| `--t-rise` | `.5s` | same | card entrance |
| `--t-pop` | `.45s` | same | dialog / toast entrance |
| `--t-slide` | `.55s` | same | panel slide-in |
| `--t-fade` | `.35s` | same | scrim fade |
| `--stagger` | `38ms` | same | per-card entrance delay × --i |
| `--on-acc` | `#ffffff` | same | text on --acc-bg buttons, avatars, toggle knob |
| `--logo-a` | `#9d8cff` | same | logo gradient |
| `--logo-b` | `#5b46e8` | same | logo gradient |
| `--logo-c` | `#35c9c0` | same | logo gradient |
| `--logo-shadow` | `rgba(110, 90, 255, .4)` | same | logo shadow |
| `--pcs-0` | `#5b46e8` | same | project hue 0, solid: avatar background (white text) |
| `--pcs-1` | `#1f63c4` | same | project hue 1, solid: avatar background (white text) |
| `--pcs-2` | `#0b6b96` | same | project hue 2, solid: avatar background (white text) |
| `--pcs-3` | `#0d7a4a` | same | project hue 3, solid: avatar background (white text) |
| `--pcs-4` | `#836300` | same | project hue 4, solid: avatar background (white text) |
| `--pcs-5` | `#b04f12` | same | project hue 5, solid: avatar background (white text) |
| `--pcs-6` | `#bb2672` | same | project hue 6, solid: avatar background (white text) |
| `--pcs-7` | `#565f75` | same | project hue 7, solid: avatar background (white text) |
| `--g-0` | `#8d7df0` | same | chart fill, project hue 0: bars, rings (no text on it) |
| `--g-1` | `#5b97e6` | same | chart fill, project hue 1: bars, rings (no text on it) |
| `--g-2` | `#49aed0` | same | chart fill, project hue 2: bars, rings (no text on it) |
| `--g-3` | `#4fb98a` | same | chart fill, project hue 3: bars, rings (no text on it) |
| `--g-4` | `#d2b04e` | same | chart fill, project hue 4: bars, rings (no text on it) |
| `--g-5` | `#dd8a5d` | same | chart fill, project hue 5: bars, rings (no text on it) |
| `--g-6` | `#d873a3` | same | chart fill, project hue 6: bars, rings (no text on it) |
| `--g-7` | `#8b899c` | same | chart fill, project hue 7: bars, rings (no text on it) |
| `--i` | `0` | same | stagger index (set per element) |
| `--p` | `0` | same | percent of a progress ring (set per element) |
| `--c` | `var(--hold)` | same | current state colour (set by .s-*) |
| `--pc` | `var(--pc-7)` | same | current project colour, text-safe (set by data-pc) |
| `--pcs` | `var(--pcs-7)` | same | current project colour, solid (set by data-pc) |
| `--g` | `var(--g-7)` | same | current project's chart fill (set by data-pc) |
| `--bg` | `#14131a` | `#f3f2f7` | page background, input background |
| `--surf` | `#1c1b24` | `#ffffff` | sidebar, cards, dialogs, panel |
| `--surf2` | `#24232e` | `#f7f6fb` | buttons, notes, table head, markdown box |
| `--surf3` | `#2d2b39` | `#ebe9f2` | code, labels, selected segment, counts |
| `--bd` | `#2f2d3c` | `#e3e0ec` | borders and dividers |
| `--tx` | `#eceaf3` | `#24222e` | main text |
| `--mut` | `#aba8bb` | `#5d5a6e` | secondary text, labels, placeholders |
| `--acc` | `#b3a6ff` | `#5846d6` | accent text, links, focus ring, selected nav |
| `--acc-bg` | `#6a58de` | `#5846d6` | primary button top, toggle on |
| `--acc-bg2` | `#5b4ac9` | `#4a39c0` | primary button bottom |
| `--needs` | `#f3bb6c` | `#8a5200` | state: Needs you |
| `--todo` | `#86b8f7` | `#1a5fbf` | state: To do |
| `--prog` | `#b3a6ff` | `#5846d6` | state: In progress, running note |
| `--hold` | `#a4a1b5` | `#5a586b` | state: On hold / Cancelled |
| `--prob` | `#f8938d` | `#b62d2d` | state: Problem, danger button, errors |
| `--done` | `#78d5a7` | `#0b7547` | state: Done, good button, cost |
| `--pc-0` | `#b3a6ff` | `#5846d6` | project hue 0: pill text and dot (data-pc="0") |
| `--pc-1` | `#86b8f7` | `#1a5fbf` | project hue 1: pill text and dot (data-pc="1") |
| `--pc-2` | `#7dcdec` | `#0a6a94` | project hue 2: pill text and dot (data-pc="2") |
| `--pc-3` | `#83dcb0` | `#0b7547` | project hue 3: pill text and dot (data-pc="3") |
| `--pc-4` | `#e9cf7e` | `#7d6000` | project hue 4: pill text and dot (data-pc="4") |
| `--pc-5` | `#f1ab84` | `#a84d14` | project hue 5: pill text and dot (data-pc="5") |
| `--pc-6` | `#f3a0c5` | `#b8236f` | project hue 6: pill text and dot (data-pc="6") |
| `--pc-7` | `#b6b4c6` | `#5a586b` | project hue 7: pill text and dot (data-pc="7") |
| `--colbg` | `rgba(255, 255, 255, .02)` | `rgba(40, 34, 80, .035)` | board column background |
| `--shadow` | `0 18px 50px rgba(0, 0, 0, .45)` | `0 18px 50px rgba(40, 34, 80, .18)` | dialogs, menus, toasts, login card |
| `--shadow-card` | `0 1px 2px rgba(0, 0, 0, .25)` | `0 1px 2px rgba(40, 34, 80, .07), 0 4px 14px rgba(40, 34, 80, .05)` | every box that no longer has an outline |
| `--shadow-panel` | `-24px 0 60px rgba(0, 0, 0, .45)` | `-24px 0 60px rgba(30, 35, 60, .22)` | slide-in panel |
| `--scrim` | `rgba(5, 6, 10, .62)` | `rgba(20, 24, 40, .5)` | dialog scrim |
| `--scrim-soft` | `rgba(5, 6, 10, .45)` | `rgba(30, 35, 60, .28)` | panel scrim |
| `--glow` | `rgba(125, 105, 255, .22)` | `rgba(90, 73, 224, .16)` | login background glow |

State colour: put `s-<key>` on an element (`s-needs`, `s-todo`, `s-prog`, `s-hold`, `s-prob`, `s-done`,
`s-cancelled`) and use `var(--c)`. Project colour: put `data-pc="{{ project_colour(key) }}"` on an element and use
`var(--pc)` for text and tints, `var(--pcs)` for solid fills under white text. Eight hues; the index is a CRC32 of the
project key modulo 8, so two projects can share a hue.

## Contrast

WCAG 2 contrast of every text colour on the surface it is used on, computed from `tokens.css` by
`tests/test_ui.py::test_text_colours_have_at_least_4_5_contrast_in_both_themes` (it fails below 4.5). "X N% on Y"
is `color-mix(in srgb, X N%, Y)`, which is how pills, notes and tinted buttons are drawn (they mix onto an opaque
surface, so the ratio is exact; for a radial tint it is the ratio at its strongest point). Lowest ratio: 4.56.
The calendar has its own table in `docs/CALENDAR.md`.

The palette is the redesign's as it came: no value was changed to pass. Avatar colours stay the `--pcs-*` scale
(white text). The chart fills `--g-*` carry no text.

| Text | Background | Dark | Light |
|---|---|---|---|
| `--tx` | --bg | 15.49 | 14.04 |
| `--tx` | --surf | 14.31 | 15.63 |
| `--tx` | --surf2 | 13.01 | 14.54 |
| `--tx` | --surf3 | 11.63 | 13.01 |
| `--mut` | --bg | 7.95 | 5.98 |
| `--mut` | --surf | 7.35 | 6.66 |
| `--mut` | --surf2 | 6.68 | 6.19 |
| `--mut` | --surf3 | 5.97 | 5.54 |
| `--acc` | --surf | 7.97 | 6.44 |
| `--acc` | --bg | 8.63 | 5.78 |
| `--acc` | --acc 16% on --surf | 5.84 | 5.05 |
| `--on-acc` | --acc-bg | 5.17 | 6.44 |
| `--on-acc` | --acc-bg2 | 6.43 | 7.96 |
| `--bg` | --tx | 15.49 | 14.04 |
| `--needs` | --needs 14% on --surf | 7.28 | 5.20 |
| `--todo` | --todo 14% on --surf | 6.31 | 4.97 |
| `--prog` | --prog 14% on --surf | 6.10 | 5.21 |
| `--hold` | --hold 14% on --surf | 5.33 | 5.63 |
| `--prob` | --prob 14% on --surf | 6.01 | 4.94 |
| `--done` | --done 14% on --surf | 7.16 | 4.70 |
| `--needs` | --needs 15% on --surf | 7.11 | 5.12 |
| `--todo` | --todo 15% on --surf | 6.17 | 4.90 |
| `--prog` | --prog 15% on --surf | 5.97 | 5.13 |
| `--prob` | --prob 15% on --surf | 5.88 | 4.86 |
| `--done` | --done 15% on --surf | 6.99 | 4.63 |
| `--tx` | --hold 30% on --surf | 8.11 | 9.88 |
| `--prob` | --prob 12% on --surf | 6.26 | 5.10 |
| `--prog` | --prog 12% on --surf | 6.36 | 5.38 |
| `--done` | --done 9% on --surf | 8.05 | 5.06 |
| `--done` | --surf | 9.64 | 5.75 |
| `--prob` | --surf | 7.75 | 6.17 |
| `--prob` | --bg | 8.39 | 5.54 |
| `--needs` | --surf | 9.85 | 6.39 |
| `--needs` | --surf2 | 8.96 | 5.94 |
| `--pc-0` | --pc-0 13% on --surf | 6.23 | 5.30 |
| `--pc-1` | --pc-1 13% on --surf | 6.45 | 5.05 |
| `--pc-2` | --pc-2 13% on --surf | 7.29 | 4.96 |
| `--pc-3` | --pc-3 13% on --surf | 7.81 | 4.77 |
| `--pc-4` | --pc-4 13% on --surf | 8.22 | 4.94 |
| `--pc-5` | --pc-5 13% on --surf | 6.83 | 4.67 |
| `--pc-6` | --pc-6 13% on --surf | 6.69 | 4.86 |
| `--pc-7` | --pc-7 13% on --surf | 6.50 | 5.71 |
| `--on-acc` | --pcs-0 | 6.02 | 6.02 |
| `--on-acc` | --pcs-1 | 5.77 | 5.77 |
| `--on-acc` | --pcs-2 | 5.90 | 5.90 |
| `--on-acc` | --pcs-3 | 5.38 | 5.38 |
| `--on-acc` | --pcs-4 | 5.60 | 5.60 |
| `--on-acc` | --pcs-5 | 5.29 | 5.29 |
| `--on-acc` | --pcs-6 | 5.78 | 5.78 |
| `--on-acc` | --pcs-7 | 6.38 | 6.38 |
| `--needs` | --surf3 | 8.00 | 5.31 |
| `--todo` | --surf3 | 6.74 | 5.09 |
| `--prog` | --surf3 | 6.47 | 5.36 |
| `--hold` | --surf3 | 5.50 | 5.74 |
| `--prob` | --surf3 | 6.30 | 5.13 |
| `--done` | --surf3 | 7.83 | 4.79 |
| `--done` | --done 16% on --surf | 6.82 | 4.56 |
| `--tx` | --needs 17% on --surf | 9.82 | 12.15 |
| `--mut` | --needs 17% on --surf | 5.04 | 5.18 |
| `--needs` | --needs 17% on --surf | 6.76 | 4.96 |
| `--tx` | --todo 17% on --surf | 10.18 | 12.14 |
| `--mut` | --todo 17% on --surf | 5.23 | 5.17 |
| `--todo` | --todo 17% on --surf | 5.90 | 4.75 |
| `--tx` | --prog 17% on --surf | 10.26 | 12.08 |
| `--mut` | --prog 17% on --surf | 5.26 | 5.15 |
| `--prog` | --prog 17% on --surf | 5.71 | 4.97 |
| `--tx` | --needs 11% on --surf2 | 10.24 | 12.43 |
| `--mut` | --needs 11% on --surf2 | 5.26 | 5.30 |
| `--needs` | --needs 11% on --surf2 | 7.05 | 5.08 |
| `--tx` | --todo 11% on --surf2 | 10.47 | 12.42 |
| `--mut` | --todo 11% on --surf2 | 5.37 | 5.29 |
| `--todo` | --todo 11% on --surf2 | 6.06 | 4.86 |
| `--tx` | --prog 11% on --surf2 | 10.51 | 12.39 |
| `--mut` | --prog 11% on --surf2 | 5.40 | 5.28 |
| `--prog` | --prog 11% on --surf2 | 5.85 | 5.10 |
| `--tx` | --hold 11% on --surf2 | 10.75 | 12.45 |
| `--mut` | --hold 11% on --surf2 | 5.52 | 5.30 |
| `--hold` | --hold 11% on --surf2 | 5.09 | 5.50 |
| `--tx` | --prob 11% on --surf2 | 10.64 | 12.26 |
| `--mut` | --prob 11% on --surf2 | 5.46 | 5.22 |
| `--prob` | --prob 11% on --surf2 | 5.76 | 4.84 |
| `--tx` | --done 11% on --surf2 | 10.28 | 12.47 |
| `--mut` | --done 11% on --surf2 | 5.28 | 5.31 |
| `--done` | --done 11% on --surf2 | 6.92 | 4.59 |
| `--tx` | --needs 9% on --surf | 11.92 | 13.72 |
| `--mut` | --needs 9% on --surf | 6.12 | 5.84 |
| `--needs` | --needs 9% on --surf | 8.20 | 5.60 |
| `--tx` | --needs 12% on --surf | 11.11 | 13.11 |
| `--mut` | --needs 12% on --surf | 5.70 | 5.59 |
| `--needs` | --needs 12% on --surf | 7.65 | 5.36 |

## Type scale

Body `var(--fs-base)/1.45 var(--font-sans)` (14px; 14.5px on a phone). Monospace (`--font-mono`) for ids, code, kbd,
time, costs. Counts and table figures use tabular figures, so they do not shift when they change.

| Use | Size / weight |
|---|---|
| Page title `h1` | 24px / 680, letter-spacing -.4px (20px in the phone bar) |
| Panel title `h2`, `.ptitle` | 20px / 680 |
| Dialog title `h3` | 17px / 650 |
| Login title | 27px / 700 |
| Card title `.card .t` | 13.5px / 560, line-height 1.36 |
| Body, buttons | 14px; buttons 600 |
| Table cells | 13.5px |
| Labels, state pill | 12.5px / 600-650 |
| Section heads `h4`, table heads, field labels | 11.5px / 600-650, uppercase, letter-spacing .6px |
| Card meta, nav labels, project pill | 11.5px |
| Size badge | 10.5px mono / 600 |

The font files are a subset (Latin, digits, punctuation); a glyph they lack (arrows, ⚑ ◆ ▷) comes from the next
font in the stack.

## Surfaces

A box is a tone and, where it lifts off the page, `--shadow-card`. An outline means something: "selected" or
"problem" (also the accent ring of focus, the dashed ghost chip, and a state colour at a card's left edge).

- Page sheets load after `components.css`. The block "surfaces of the page sheets" at its end takes their box
  outlines off with `:root:root :where(...)`: stronger than a page's plain `.box { border }`, weaker than its state
  rules (`.box.problem`). Name a box there with a selector no utility class shares (`section.col`, not `.col`).
- Work glows: a running task card and a Live box at work carry a radial tint of their state colour; idle is plain.
- Charts: project fills are `--g` (bars, rings), ribbons and arcs are quiet until pointed at, bar ends are round.

## Layout

- Desktop (720px and wider): `.shell` = 76px `.sidebar` (logo, Live, Usage, Calendar, Tasks, Wiki, and the More
  `<details>` menu holding Money, System, and Appearance with the theme switch and Sign out) + `.main` (padding
  18px 20px 0). The current section has `aria-current="page"` via `ui.nav_key(section)`.
- Phone (below 720px): the sidebar is hidden; `.mbar` (logo, page title from the `title` block, and `[data-find]` search button) on top and `.bnav`
  (Live, Usage, Calendar, Tasks, Wiki, and More) fixed at the bottom. `.topbar .ttl` is hidden because `.mbar` shows
  the title.
- Overlays: `#panel` and `#dialog` (class `overlay`, hidden while empty) sit after the shell; `#toasts`
  (`role="status"`, `aria-live="polite"`) at the bottom centre.
- Motion: the page eases in once (.28 s), bars grow once (.6 s), cards rise (`--t-rise`, staggered by `--i` × 38ms,
  at most five steps), dialogs pop, the panel slides in from the right, scrims fade. `prefers-reduced-motion: reduce` turns every animation and transition off.
- Focus: `:focus-visible` draws a 2px `--acc` outline; inputs show a 3px accent glow instead.

## Components

Every macro escapes its arguments (Jinja autoescape); `attrs` dicts go through `xmlattr`. Import with
`{% from "components/macros.html" import task_card, state_pill %}`.

| Component | Classes | Macro |
|---|---|---|
| Page header | `.topbar`, `.ttl` (h1 + small), `.search` (contains `input[data-search]`) | (markup; see style guide) |
| Button | `.btn` + `.primary` / `.good` / `.danger` / `.ghost`, size `.sm` / `.full`; icon button `.ib` | `button(label, variant=None, icon_name=None, type="button", size=None, attrs={})` |
| Chip | `.chips` row, `.chip`, `.on` or `aria-pressed="true"`, `.ghost` | `chip(label, on=False, ghost=False, href=None, icon_name=None, attrs={})` |
| State pill | `.state.s-<key>` with `<i>` dot; tag `.tg.s-<key>` | `state_pill(state, label=None)`; state is the `agent_task_dash.state` text or a short key |
| Project pill | `.proj[data-pc]` with `<i>` dot | `project_pill(key, name=None)` |
| Size badge | `.sz` | `size_badge(size)` (nothing when empty) |
| Avatar | `.av[data-pc]`, `.lg` | `avatar(assignee, large=False)` |
| Task card | `.card.s-<key>` + `.running` (claimed/running, `data-locked="1"`), `.problem`, `.is-done`, `.selected`; rows `.r1`, `.t` (link, whole card clickable), `.note` (`.run`, `.manual`, `.err`), `.r3`, `.cph`, `.cost` | `task_card(task, i=0, href=None, selected=False, attrs={})`; `task` is a row dict: `id, title, project, project_name?, phase?, assignee, size?, state, status?, worker?, waiting_on?, hold_reason?, attempt?, max_attempts?, cost_usd?` |
| Question card (task 975) | `.card.qcard.s-needs[data-question]` (amber border and tint from `--needs`); `.qwho` ("<agent> asks"), `.t` (first 120 characters, whole card clickable), `.qon` (`#id title` or the project) | `question_card(q, i=0)`; `q` from `views.board._question` |
| Nav badge (task 975) | `.nbic` > icon + `.nbadge` (`--needs` background, `--bg` text, hidden at 0, `99+` cap); the accessible name gets `<span class="sr-only">, N need you</span>` | (markup in `base.html`, `needs_count` from `page_context`) |
| Agent question in a thread (task 974) | `.nitem.asked.ask` with `.nq.open` and `form.nanswer`; tray `.nitem.done.ask` with `.nq.answered` and `.nans` (`.nal` label); project page count `.nqn#pnotes-qn` | `ask_item`, `question_count(n, oob=False)` in `notes/_item.html` |
| Dialog with scrim | `.scrim`, `.dialog` (`.wide`), `.dialog-in`, `.dh`, `h3`, `.actions`; `[data-close]` closes | `{% call dialog(label, heading=None, state="todo", icon_name=None, wide=False, id="dlg") %}body{% endcall %}` |
| Slide-in panel | `.scrim.soft`, `.panel` (`role="dialog"`), `.ph1`, `.ptitle`, `.acts`, `.pbody`, `.sec` + `h4`, `.fields` / `.f`, `.md`, `.none` | `{% call prop(label) %}value{% endcall %}` for a field |
| Form field | `.fld`, `label` + `.hint`, `.in` (`.title`, `.sm`, `.mono`), `.ta` (`.mono`, `.tall`), `.sel`, `.err-msg`, `aria-invalid`; grids `.row2`, `.row4`, `.span2` | `field(label, name, value="", kind="text", hint=None, error=None, options=None, required=False, placeholder=None, mono=False, cls="", attrs={})`; kind `text`/`number`/`url`/`password`/`textarea`/`select` |
| Segmented control | `.seg` with `label > input[type=radio]` or `button[aria-pressed]` | `segmented(name, options, value=None, label=None)` |
| Theme switch | `.seg.theme-switch`, `button[data-theme-set]` | `theme_switch(compact=False)` |
| Tasks view switcher | `.tviews`, `.tv-l`, `.tv-n` | `tasks_views(view, needs_count=0)` |
| Toggle | `.tog`, `input[type=checkbox]` + `.track` | `toggle(label, name, checked=False, value="1")` |
| Label | `.lab`, `.lab.add` | (markup) |
| Tabs | `.tabsbar` > `a` / `button` with `aria-current="page"` or `aria-selected="true"`; count `.n` | (markup) |
| Table | `.tablewrap` > `table.tbl`, `td.tt` (title), `td.id`, `tr.selected`, `.sort` | (markup) |
| Markdown | `.md` | `{{ task.brief\|markdown }}` |
| External link | `a[rel=noopener]` | `ext_link(url, text=None)`: a link only for http(s) URLs |
| Empty state | `.empty` (icon, `b`, text) | `empty_state(title, text=None, icon_name="inbox")` |
| Skeleton | `.skel` + `.line` / `.short` / `.card` | (markup) |
| Toast | `#toasts` > `.toast.s-<key>` > `.msg` + `.x` | `window.taskdesk.toast(text, state)` from JS |
| Icon | `svg.ic` | `icon(name, size=16)` from `components/icons.html` |

## Python helpers (`taskdesk/ui.py`)

| Name | Jinja | Does |
|---|---|---|
| `templates` | | one shared `Jinja2Templates`, autoescape on; screens render with it |
| `page_context(request, section)` | | `request, section, csrf_token` (from `auth.csrf_token`), `grafana_url` (only if http(s)), `user` (or None) |
| `project_colour(key) -> int` | global, filter | CRC32 of the key mod 8; stable across processes |
| `initials(assignee) -> str` | global, filter | `owner` → `O`, `alpha-main` → `AM`, `Claude Code` → `CC`, a key with a number (`beta2`) → its number (`2`), empty → `?` |
| `state_class(state) -> str` | global, filter | `needs owner` → `needs`, `in progress` → `prog`, `waiting` → `hold`, `problem` → `prob` |
| `state_label(state) -> str` | global | `needs owner` → `Needs you`, `waiting` → `On hold` |
| `safe_url(text) -> str \| None` | global, filter | the URL if it starts with `http://` or `https://` and has no spaces, else None |
| `render_markdown(text) -> Markup` | global, filter `markdown` | markdown-it-py, `html=False`, linkify off, tables and strikethrough on |

`render_markdown` returns `RenderedMarkdown`, a `Markup` subclass built only from markdown-it output: ruff's S704
flags `Markup(<non-literal>)`, and this repo does not add `noqa`. The clean fix is to allow the call in
`pyproject.toml` (`[tool.ruff.lint.flake8-bandit] allowed-markup-calls`), which the skeleton task owns.

## htmx conventions

- Forms post with `hx-post`. `app.js` adds `X-CSRF-Token` (from `<meta name="csrf-token">`) to every htmx request
  in `htmx:configRequest`. Plain forms (logout) post the `csrf_token` field.
- Panel: `hx-get="/task/{{id}}" hx-target="#panel"`. Dialog: `hx-target="#dialog"`. When a swap fills `#panel` or
  `#dialog`, `app.js` focuses the first control (or `[autofocus]`), locks page scroll, and remembers the element that
  asked for it. Escape, a click on the scrim, or any `[data-close]` empties the container and returns focus. Swapping
  empty content into it closes it too. Tab is kept inside an open dialog. An `overlay-closed` event bubbles from the
  container.
- `409`, `422`, `423` responses show a toast with the response text (or `detail` of a JSON body), set with
  `textContent`. `428` (confirm needed) is left to the screen.
- Read-only screens (task 973): the board, list, projects, project page and task panel have no write controls (no
  action buttons, Edit, New task, dependency forms or drag and drop). The only input is the notes thread (project
  page) and the comments thread (task panel). Do not add write controls to a screen; agents change tasks.
- The board polls every 10 s; `task-changed` on `<body>` forces a refresh (no server route sends it any more).
- `Cmd+K`, `Ctrl+K` and `/` (unless the focus is in a field or a dialog is open) open the `#find` search dialog (`static/js/find.js`, `static/css/find.css`); keys `1` to `5` open the five main pages under the same guard.
- No inline `<script>`, no `eval`, no HTML strings from the server inserted by JS.

## Vendored libraries

Downloaded once on 2026-12-02 from unpkg.com (the npm packages published by the projects). The app loads nothing
from the internet.

| File | Version | Source | sha256 |
|---|---|---|---|
| `htmx.min.js` | htmx 2.0.11 | unpkg.com/htmx.org@2.0.11/dist/htmx.min.js | `d6fdc75f204e6bdefa99b69bf1e6d4ac69b8a364f77929f45c13476b4000f717` |
| `htmx-LICENSE` | 0BSD | unpkg.com/htmx.org@2.0.11/LICENSE | `d3d2456f76414f2456104660ebd65aff1c04cd7966b942bdabd63f3cdb316a38` |
| `mermaid.min.js` | mermaid 13.0.0 | unpkg.com/mermaid@13.0.0/dist/mermaid.min.js | `bf855332d909c8a5ec994c173e012110dea009ff1fc5d562cd736a76d4971bc5` |
| `mermaid-LICENSE` | MIT | unpkg.com/mermaid@13.0.0/LICENSE | `15df3015b013b1cf80d70fcc108c59d5acb281dac7571379dc45c4e4e5be4aaf` |

## Screens and their files (from docs/ARCHITECTURE.md)

| Path | Owner task | Purpose |
|---|---|---|
| `taskdesk/templates/base.html`, `templates/components/`, `static/css/tokens.css`, `base.css`, `components.css`, `static/js/app.js`, `static/vendor/`, `docs/DESIGN_SYSTEM.md` | 3.1 design system | Shell, tokens, shared pieces |
| `taskdesk/views/board.py`, `templates/board/`, `static/css/board.css`, `static/js/board.js`, `tests/test_view_board.py` | 3.2 board | |
| `taskdesk/views/list.py`, `templates/list/`, `static/css/list.css`, `tests/test_view_list.py` | 3.3 list | |
| `taskdesk/views/task.py`, `templates/task/`, `static/css/task.css`, `static/js/task.js`, `tests/test_view_task.py` | 3.4 task panel | |
| `views/projects.py`, `templates/projects/`, `static/css/projects.css`, `tests/test_view_projects.py` | 3.5 forms | new-task dialog removed in task 973 |
| `tests/e2e/` | 3.6 walk | Playwright walk and screenshots |

Task 3.1 also owns `taskdesk/ui.py`, `static/js/theme.js`, `templates/styleguide.html`, `templates/login.html`
(restyle only) and `tests/test_ui.py`. A screen page looks like this:

```jinja
{% extends "base.html" %}
{% from "components/macros.html" import task_card %}
{% block title %}Board{% endblock %}
{% block head %}<link rel="stylesheet" href="/static/css/board.css"><script src="/static/js/board.js" defer></script>{% endblock %}
{% block content %}...{% endblock %}
```

rendered with `ui.templates.TemplateResponse(request, "board/page.html", {**ui.page_context(request, "board"), ...})`.

## Logo (task 954)

Desk-and-tick mark on the `--logo-a/b/c` gradient tile, picked by the owner on 2026-12-12 from four concepts
(in the design archive). Files in `taskdesk/static/img/`:
`logo.svg` (tile + mark, also the SVG favicon), `logo-mark.svg` (white mark only, drawn by `.logo i` over the CSS
gradient tile), `favicon-32.png`, `apple-touch-icon.png` (180 px, square, iOS rounds it). The PNGs were rendered
from the SVGs with cairosvg (`uvx --with cairosvg python -c "import cairosvg; cairosvg.svg2png(...)"`).
