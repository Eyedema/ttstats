---
paths:
  - "ttstats/pingpong/templates/**"
  - "ttstats/pingpong/assets/**"
  - "ttstats/pingpong/static/**"
  - "ttstats/pingpong/templatetags/**"
  - "ttstats/pingpong/forms.py"
  - "ttstats/pingpong/player_hues.py"
  - "ttstats/pingpong/context_processors.py"
  - "ttstats/pingpong/error_views.py"
  - "tailwind.config.js"
  - "tests/e2e/**"
  - "scripts/perf.mjs"
  - "ttstats/ttstats/prefetch.py"
  - "scripts/e2e_server.sh"
---

# Frontend: templates, design system, htmx, CSP

How to verify any of this in a real browser: the `frontend-verification` skill.

## The design system

- **Colour resolves through CSS custom properties.** `tailwind.config.js` maps
  every colour to `rgb(var(--token) / <alpha-value>)`; `app.css` declares the
  triples. **Dark is the base, light is the override.** Surfaces flip; paddle
  red, ball amber and the eight player hues don't. Colour used **as text** does:
  `text-paddle` and `text-ball` resolve to `--paddle-ink` / `--ball-ink`, and
  `.hue-text` is mixed with the text colour in light. Green is one darker token
  there. Every pair is 4.5:1: `test_palette_contrast.py`.
- Red = the action you can take. **Amber = live right now, nowhere else** (not
  warnings, not "pending"). Green = confirmed by both sides. Amber
  comes only from `.label-live` / `.live-dot`, through `--ball` and
  `--ball-ink`: a saved copy mutes it by re-pointing both (KAN-146).
- Semantic aliases (`background`, `card`, `muted`, `primary`, ...) are remapped,
  not replaced. Don't reintroduce literal palette classes (`bg-white`,
  `blue-100`) or raw `hsl()`: they can't flip with the theme.
- **`test_template_palette.py` keeps the old style out** (KAN-185): literal or
  raw colours, emoji, shadows, gradients, rounded corners, amber outside live
  matches, unsized icons, and old names. The app says **Cup, Everyone, All
  matches, TTStats**; "championship" is for code. An exception goes in its
  allow list with a reason.
- **`consistency*.spec.js` walks the main pages** in both themes: contrast, one
  h1, named controls, focus ring, no sideways scroll at 390px or 200% text. Add
  a new page to `MORE_PAGES`.
- White on `paddle` is 3.8:1, so a red surface with text is `bg-paddle-600`;
  `.btn-paddle` already is.
- `spacing.header` is the phone header's height: `<main>` and anything pinned
  under it use it. A page adds no top gap of its own.
- **The phone header's title is the page's h1.** A page with its own `<h1>`
  empties `{% block nav_heading %}`.
- **`break-words` is `overflow-wrap: anywhere`** (app.css), so a name in a flex
  row wraps instead of widening the page. Put it on every name not truncated.
- **Radius is 0 everywhere, `rounded-full` included.** The live ball gets its
  circle from `.dot` in app.css.
- **Player hues** come from `player_hues.py`, keyed on pk. Use
  `{{ player|hue }}` / `player.hue_class` plus `.hue-bar` / `.hue-fill` /
  `.hue-text`; never an inline `style`.
- **Type comes from named specimens** (`text-display`, `text-title`,
  `text-heading`, `text-score-hero`, `.label-cap`, `.n`).
- **Archivo is self-hosted** (`npm run vendor`). Prod's CSP allows no external
  hosts, so a Google Fonts link would silently fall back to system-ui.
- **Movement is an arrow PLUS a signed number**; zero is an em dash. Colour is
  never the only signal.

## Shared page components (KAN-173)

Build pages from these before writing markup; add a missing part here, not a
one-off. All are includes in `templates/pingpong/`; `test_page_components.py`
covers their edge cases. An include sees the page's context: add `only` if the
page has its own `size`, `level`, `note` or `text`.

| Part | Inputs (optional in brackets) | Use for |
| --- | --- | --- |
| `_player_tile.html` | `player`, [`size="lg"`] | The hue square with an initial: list row, or page header with `lg`. Decoration, so print the name beside it (`player_link`). `None` gives "?". |
| `_section.html` | `title`, [`level`=2, `link_url`, `link_label`] | Every section heading. The content follows as a sibling. |
| `_match_row.html` | `match`, [`pov`, `date_format`="D d", `partner`, `details`] | One match as one 44px link, in a `divide-y divide-court-line` wrapper. With `pov=player`: opponent's hue, their score second, Won / Lost / Unfinished. Names wrap. With `details` (a history, KAN-179): whole names, "Ada beat Bob", then state, cup or non-casual type in words; needs `select_related("championship")`. |
| `_pager.html` | `page_obj`, [`label`="Pages", `previous`, `next`, `query`, `anchor`] | Previous / Next under a paginated list; pass "Newer" and "Older" for a history. `query` keeps the page's filters, already encoded. `anchor`: the list's id when it isn't at the top. One page renders nothing. |
| `_empty.html` | `title`, [`text`, `action_url`, `action_label`] | Nothing to show: a line and at most one action. |
| `_stat.html` | `label`, `value`, [`note`] | One figure, no icon or box. No value renders nothing; 0 is a value. Ratings use `_rating_value.html`. |
| `_achievement_badge.html` | `achievement`, [`earned`, `progress`, `compact`, `describe`, `to_go`] | Icon, name, tier, earned or "6 of 10". `compact` for a list that is all earned; `describe` says what it takes. |
| `_win_chance.html` | `first`, `other`, `first_pct`, `other_pct`, [`mine`, `partner`] | Each side's chance to win a match still to play, in their hues; the viewer's side first (calendar, fixture page). |
| `_match_details.html` | `form` plus `MatchFormLayoutMixin`'s context | The folded date, type, place and notes of a match form, with its script (new match, edit, record a result). |
| `_versus.html` | `player1`, `player2`, `rows` (label, one, two, [notes]) | Two players' figures as a table, player 1 left. Swapping the players mirrors it. |

- **`_match_row.html` needs `views.cache_side_players(match)`** over prefetched
  participants; then a row costs no query. `pov` is deliberately not called
  `player`: the player page has a `player` in its context.
- **A tier is a word, one to three bars, and a box that gets heavier** (thin
  outline, thick outline, solid). Never a metal colour: gold is amber.
- `{% url '...' as x %}` first, then pass `x` as `link_url` / `action_url`.
- Small text gets its 44px target from padding plus an equal negative margin
  (`-my-3.5 py-3.5`), so the layout doesn't move. `page-components*.spec.js`.

## Icons are inlined symbols, not `<img>`

`{% icon "name" %}` emits `<use href="#i-name">` against the sprite in
`pingpong/_icons.html`, included once at the top of `<body>`.

- `<img src=...svg>` can't inherit `currentColor`, so icons render black.
- **The sprite is generated but COMMITTED** (`npm run icons`) so templates render
  from a fresh clone.
- **A symbol missing from the sheet renders an empty box, silently.**
  `tests/test_navigation.py::TestIconSprite` covers literal call sites and the
  data-driven achievement glyphs.
- A page not extending `base.html` must include the sprite itself
  (`registration/base_auth.html` does).

## The navigation spine

Four tabs -- **Today, Play, Table, Cups** -- plus a tiered drawer.

- **Play is a tab because it is the only thing that starts something**; it is
  absent from the drawer.
- The active tab comes from `context_processors.TAB_FOR_URL_NAME` and the
  `{% nav_active %}` tag. `{% include with active=nav_tab == 'today' %}` passes
  a truthy *string* and lights every row.
- Non-tab destinations (Calendar, Head to head, Everyone, All matches)
  highlight nothing.
- The drawer and desktop sidebar render **the same `_nav_menu.html`**.
- `pb-tabbar` on `<main>` and the bar's height both use `spacing.tabbar`.

## What the overhauled screens promise

- **Today shows only what can need you.** "Waiting on you" excludes matches you
  already confirmed.
  Then one "Play again" card for the newest finished match.
- **Rivalries are ordered by recency, not volume**, and count confirmed matches only.
- **Leaderboard weekly movement is derived in both cache paths** via
  `_presentation_context()`, so hit, miss and htmx fragment agree.
- **"Unlocked" on match detail is absent, not empty**, and Today's "You
  unlocked ..." is only on the "Play again" card (`match_unlocks`, KAN-181).
- **The finish of a match** (KAN-182): a player who has just finished a match
  (`MatchDetailView._finish`: saved in the last 2 h, played in the last 24 h)
  sees the result land, once per match and device (`localStorage`
  `ttstats-finish`). The HTML is always the final state; an inline script adds
  `.is-finishing` or does nothing. Its CSS is inline in `match_detail.html`,
  for the byte budget. Buttons never animate. A loss is two fades, no counting.
  `ratings.favourite_sentence` words the odds. `match-finish*.spec.js`.
- **Match detail resolves the viewer's position once**, in `_viewer_context`
  (and the rating scope its figures are in).
- **Head to head opens on your latest singles opponent** (KAN-176;
  `views.recent_opponents`, shared with Today's rivalries), rendered at the
  plain URL, never by redirect: a redirect is not saved offline. Someone
  outside the pair may not see its matches, so it never says two others have
  not played.
- **The player page prints no figure twice.** All-time singles leads (doubles
  for a doubles-only player); `_rating_lists` holds the others. The form strip
  is the whole record, so it never links to a match. "Closest next" takes only
  achievements that count up, never a best-ever figure like a win streak.
- **Everyone is not a second Table** (KAN-175): by name, one link a row, no
  rank or movement. Its ratings are `ratings.scope_cells` in
  `ratings.default_scope`, the scope the Table opens on; not `glicko_readings`,
  which gives an unrated player the seed.
- **The calendar is rendered twice from the same rows** (KAN-177): a list of
  the days with matches below `lg`, a Monday-first `<table>` from `lg`; CSS
  hides one, from assistive technology too. Phone names wrap, grid names cut.
  Dates, never "tomorrow": the page is saved offline. A bad `?month=&year=` is
  this month, never a 500. `calendar*.spec.js`, `test_calendar.py`.
- **All matches is history** (KAN-179): grouped by printed month with
  `{% regroup %}` on the page's own rows, so a continued month repeats its
  heading. State comes from `is_confirmed`, never re-derived from who is
  verified today. A live match is not listed (`MatchManager`); it is on Today.
  Specs log in as `e2e-history` (`history.json`).
- **The Table** (`_leaderboard_season_results.html`) filters by season and
  format through a rendered `LeaderboardScopeForm` with
  `hx-trigger="change, submit"` (no `from:` selector to break).

## Rating components (KAN-71)

- Show the number plus a muted `±n` and sr-only "give or take n"
  (`_rating_value.html`); uncertainty is text, never opacity or colour alone.
- Every rating component carries `data-rating-system`. No "Elo" copy anywhere
  (Elo was retired by KAN-73); `tests/test_glicko_ui.py` sweeps the rendered pages.
- Chart.js bands use two datasets with `fill`, the player hue (`player.hue_hex`),
  axis colours read with `getComputedStyle` and passed as literal `rgb()`.
- E2E: `e2e-glicko` user (`glicko.json`); centre a link before tapping it when a
  fixed tab bar could cover it (`scrollIntoView({block:'center'})`).

## htmx

- **Dual-mode view** (one URL, page or fragment): `is_htmx(request)` plus
  `get_template_names()`, as in `LeaderboardView`. **Dedicated fragment view**:
  `ChampionshipParticipantsFragmentView`, `MatchValidateView`.
- **The full page `{% include %}`s the same partial the fragment returns.**
- **A fragment swapped with `hx-swap="outerHTML"` must render its own target
  `id`**, or every swap after the first silently does nothing.
- Use `hx-push-url="true"` where a full submit used to be.
- Tom Select hides the real `<select>`; re-dispatch a bubbling `change` from its
  `onChange`, and mark it `aria-hidden`: it has lost its label. Its styling is a token-only `<style>` block in `match_form.html`,
  the one page that loads it (CSS byte budget), matched to `.field-input`.
- `<body>` carries `hx-headers` with the CSRF token.
- **`from:` in `hx-trigger` takes a CSS selector.** `[value!='custom']` threw and
  killed the leaderboard's Period control. Event filters need `new Function()`,
  which the e2e `PROD_CSP` withholds.

## Forms

- `_field.html` renders label, widget, help text and **every** error. Optional
  context: `label`, `help`, `badge`, `wrapper_class`.
- `StyledFormMixin` puts `.field-input` on every widget; add it to new forms.
  Don't paste Tailwind strings into Python.
- `widget.attrs.update({"class": ...})` drops `field-input`: don't.
- Choice lists live in forms.py (`BEST_OF_CHOICES`).
- **The new-match and schedule forms open on the last match's settings**
  (`LastMatchDefaultsMixin`, KAN-129); the query string wins (`best_of`,
  `location`, `player2` = the opponent). `?live=1` and `?player2=` never open
  on doubles. Players 3 and 4 are disabled while hidden: a singles match
  that sends them is refused. `match-defaults.spec.js`.
- **Each way to save the new-match form is a `_match_action.html`** (button plus
  a line saying what it does), in a grid: in one row they overflowed the card
  to the left, which no `scrollWidth` check sees. The way chosen on Play
  (`main_action`: `?mode=games`, `?live=1`, else "Create match") comes first,
  is the red one and is what Enter presses; live ones are `singles_only`, and
  disabled while hidden. `match-form-actions*.spec.js`.
- **`_match_details.html` folds date, type, location and notes into `<details>`**
  behind one summary line (KAN-178, `MatchFormLayoutMixin`). A browser cannot
  focus a field in closed `<details>`, so it blocks the save in silence. Three
  things prevent that; copy all three when folding a required field:
  the server renders it open on an error inside or a missing date; the form is
  `novalidate` as rendered, so without JavaScript the server answers; the
  script turns validation back on and opens the section on the submit button's
  click (not on `invalid`, which htmx also fires on every change).
  The script and `_details_summary` write the same line: change both.
- **Player 1 is text for a regular member.** The field stays in the form,
  `disabled`, which is what makes Django ignore a posted one. Editing never
  changes who played: `MatchUpdateView` drops the player fields and `is_double`.
  `test_match_form.py`, `match-form*.spec.js`.
- **Scheduling and score entry follow the same order** (KAN-184): essentials,
  red button, the rest folded. A rule about one field is raised with
  `add_error` on it, so it shows beside it. `game_form.html` starts with empty
  scores (typing beside a prefilled 0 makes 110) and prints the hidden game
  number's error itself. `test_scheduling_pages.py`, `scheduling*.spec.js`.
- **Live validation is `MatchValidateView`**, which binds the real form and
  renders `_form_errors.html`. Never re-implement rules in JS.
- Filter "still unfilled" errors on the `required` **error code**, not message text.

## Templates

- `MatchParticipant.player` is `on_delete=CASCADE`; a raw `{% url %}` on an empty
  side raises `NoReverseMatch` and 500s the page for everyone. Hence `player_link`,
  or `{% player_url player "achievements" as url %}` ("" if gone) for a whole row.
- **Flash auto-dismiss keys on `[data-flash]`, not `[role="alert"]`.** A new
  flash partial must set it.
- `[x-cloak]` is declared in `app.css` (and inlined in `base.html`). Every
  `x-show` element needs it. Don't re-add per-template copies.

## CSP

- **Dev sends no CSP.** Prod's `script-src` is `'self' 'unsafe-inline'
  'unsafe-eval'`. `'unsafe-eval'` is load-bearing for Alpine 3, which compiles
  expressions with `new Function()`.
- **The mobile drawer is deliberately plain JS.** Don't move it to Alpine. The
  e2e `PROD_CSP` omits `'unsafe-eval'` on purpose so the drawer can't regress.
- Removing both unsafe directives needs `@alpinejs/csp` plus removal of inline
  `<script>` blocks (B.5).
- Keep `PROD_CSP` in `tests/e2e/helpers.js` in sync with `prod.py`, including
  `worker-src` and `manifest-src`.

## Fail-closed rule for JS-managed UI

- `[x-cloak]{display:none !important}` and `#mobile-menu-scrim.hidden{display:none}`
  are **inlined in `base.html`'s `<head>`** as well as in `app.css`. They are not
  duplicates to remove. So are the "saved copy" banner's rules (KAN-145): hidden
  unless `html[data-freshness="snapshot"]`, which only `sw.js` writes; no JS
  shows or hides it (`offline-snapshot-banner*.spec.js`, light/dark/no-JS).
  Its relative age and "Refresh" button are JS-made, so absent without JS.
- Every new overlay/drawer/modal needs a spec asserting it stays closed when
  Alpine and/or the stylesheet fail to load (`tests/e2e/mobile-drawer.spec.js`).

## Touch feedback and perceived speed

The installed PWA has no browser chrome; a tap with no visual change reads as a
tap that never registered.

- **Touch feedback is declared once in `@layer base` against element selectors**
  (`a[href]`, `button`, `summary`, `[role=button]`, `label[for]`, submit/button
  inputs) plus opt-in `.pressable`. Not a class sprinkled over call sites.
- **Opacity is the press signal**, not colour; it survives reduced motion.
- `.pressable-flat` drops the scale (tab bar, drawer rows).
- **Don't use `hover:` for this**; it latches on iOS.
- `touch-action: manipulation` removes the double-tap-zoom delay.
- **`#nav-progress` is fail-closed**: `scaleX(0)`, `opacity:0`,
  `pointer-events:none`; only the inline plain-JS handler adds `.is-loading`.
  `pointer-events:none` is load-bearing (it sits over the header controls).
  `pageshow`/`pagehide` clear it for bfcache.
- `GZipMiddleware` sits directly below WhiteNoise so static hits never reach it.

## Error pages (KAN-183)

`404.html`, `403.html`, `403_csrf.html` and `500.html` share
`pingpong/_error_base.html`; views in `pingpong/error_views.py`, wired by
`handler403/404/500` (`urls.py`) and `CSRF_FAILURE_VIEW` (`base.py`).

- **Rendered without a request**, and never extending `base.html`: no user,
  query, session, CSRF token, script or identity meta. The 500 may run with the
  database and Redis down.
- **No `{% static %}`**: the view passes `stylesheet_url`, "" if the manifest
  can't name it, and the inline styles then carry the page.
- The 404 never says whether the thing exists, and no page shows the
  exception's message.
- "Reload the page" is a GET of the checked same-origin Referer, not of the
  POST's URL (often a blank 405); a 500 after a POST does the same.
- With `DEBUG=True` (dev, e2e) Django keeps its own 404 and 500: test those in
  `test_error_pages.py`. `error-pages*.spec.js` covers the expired form.

## Motion and materials

- **The `prefers-reduced-motion` / `prefers-reduced-transparency` blocks in
  `app.css` sit outside every `@layer`.** Moving them into a layer disarms them.
- Reduced motion narrows `transition-property` to opacity/colour and clamps
  animations to one 1ms iteration.
- `.chrome-blur` + `.chrome-edge-bottom` are the translucent nav surfaces. Any
  new frosted surface must be covered by the reduced-transparency block.
- The mobile drawer enters and leaves from the left; keep the transforms mirrored.
- **Page transitions are cross-document view transitions, CSS only** (KAN-125):
  `@view-transition { navigation: auto }` in app.css; Safari 18.2+/Chrome 126+,
  ignored by Firefox (today's behaviour). Both pages must opt in, so a page
  opts out by re-declaring `navigation: none` (the scoreboard does, and clears
  every name: nothing may sit between a tap and a point).
- **Persistent chrome is named via `.vt-*` classes** (`app-header`,
  `page-title`, `tab-bar`, `app-sidebar`, `app-drawer`, `nav-progress`).
  A duplicate name aborts the transition; it is safe only because the
  mobile and desktop chrome are `display:none` at each other's widths.
  Solid bars hold the old snapshot and fade the new one over it, or WebKit
  shows content through them mid-fade.
- `::view-transition` paints the court token (no white flash in dark). Reduce
  Motion re-declares `navigation: none` in the outside-every-layer block.
- Specs: `view-transitions.*.spec.js`; `.android.spec.js` runs in the
  local-only `android-chrome` (Pixel 7) and `android-firefox` projects.

## Page weight and speed (KAN-119)

- **The e2e server serves static the way prod does** (`settings/e2e.py`:
  manifest + gzip storage, WhiteNoise, `runserver --nostatic`), so a template
  naming a file missing from the manifest 500s in e2e as it would in prod.
- **Byte budgets live in `tests/e2e/budgets.spec.js`** (WebKit, cold cache,
  compressed bytes from `request.sizes()`). A story that makes a page lighter
  tightens its row in the same commit; raising one needs a stated reason.
- **`npm run perf`** (Chromium, CDP-throttled, median of 5, cold + warm) writes
  `perf-report.md`; baseline and after-numbers go in
  `docs/decisions/kan-119-performance.md`. The key-page list is shared:
  `tests/e2e/perf-pages.js`.
- **No parser-blocking script in `<head>`.** htmx and Alpine are both `defer`,
  htmx first (defer keeps document order; Alpine's init must see htmx).
  Nothing may touch `window.htmx` at parse time: wrap it in
  `DOMContentLoaded` or listen for `htmx:*` events on `document`/`body`.
  Guarded by `test_navigation.py::TestScriptLoading` and
  `tests/e2e/script-loading.spec.js`.
- **Static is pre-compressed as `.br` and `.gz`** (`brotli` installed, so
  WhiteNoise writes both); HTML stays on `GZipMiddleware` (Brotli measured
  ~9% smaller on the dashboard, ~1 KB: not worth a custom middleware).

## Pull to refresh (KAN-126)

`static/pingpong/js/pull_to_refresh.js`, plain JS, deferred from `base.html`.

- **Standalone only**: `display-mode: standalone`/`fullscreen` or iOS's
  `navigator.standalone`. A browser tab keeps its native gesture untouched.
- While live it adds `html.ptr-on` (`overscroll-behavior-y: contain`), so a
  native pull-to-refresh (Chrome Android; Firefox Android when the user has
  enabled it) can't fire alongside ours.
- **Off for the whole page** under any `[data-no-pull-refresh]`; that's how a
  page opts out. The scoreboard root carries it: no listener at all, so a
  tap is never eaten.
- **Off per gesture** while `.overlay.is-open` exists (the drawer), while a
  POST/`hx-post` form has had `input`/`change` and is still in the DOM, when
  the touch starts in something scrolled off its top, or when the drag is
  upward or mostly horizontal.
- One non-passive `touchmove` (only `preventDefault()` stops the rubber band);
  it returns at once unless a vertical pull is underway.
- Offline (`TTStatsConnection.state() === 'offline'`, else
  `navigator.onLine === false`): "No connection", no reload. On a saved copy
  (`html[data-freshness="snapshot"]`) it always reloads: the worker retries.
  Reduced motion: `.is-static`, text only.
- The indicator is created by the script (fails closed); its CSS is outside
  `@layer` because Tailwind doesn't scan JS and would purge it. Its icons
  (`refresh-cw`, `wifi-off`) are guarded by `TestIconSprite`.
- Specs share `tests/e2e/pull-to-refresh-cases.js`: `*.pwa.spec.js`
  (iPhone), `*.android.spec.js` (`android-chrome`, `android-firefox`), plus
  `.reduced`/`.nojs`.

## Tap-intent prefetch (KAN-124)

- **`prefetch.js` fetches a tab's page on `touchstart`/`mousedown`** with
  `Purpose: prefetch`; `ttstats/prefetch.py` marks only that response
  `private, max-age=5` so the click's navigation is a cache hit. Normal
  navigations stay uncacheable; a view's own lifetime (`max-age`,
  `no-cache`, `no-store`) wins, but a bare `private` (snapshot pages) does not.
- **Allowlist: only `a[data-prefetch]`** (`_tab.html`, `_nav_row.html`). Every
  opted-in URL must be an idempotent GET page. Opt a row out with
  `data-no-prefetch` (`no_prefetch=True` on `_nav_row.html`; Admin does).
- **Code denylist in `prefetch.js`**, whatever the markup says: `/live/`,
  `confirm/`, `join/`, logout, admin, `/accounts/`, `/webauthn/`,
  `edit|delete|start|register|unregister|convert|switch/`, non-`/pingpong/`,
  cross-origin, `target`, `download`, the current page, Save-Data, and any
  connection state but `online` (KAN-135). Off entirely on a saved copy
  (KAN-146): a held click would wait behind the dead network.
- **Chromium joins an in-flight prefetch; WebKit and Gecko don't**, so on
  those (no `navigator.userAgentData`) a click mid-prefetch is held until it
  is cached. If the held navigation wasn't a cache hit (no HTTP cache, e.g.
  Safari private), prefetching turns itself off for the tab's session.
- **Playwright's default WebKit context has no HTTP cache.** Prove reuse in a
  `launchPersistentContext` (as `prefetch.spec.js` does); evidence is the
  shown document carrying `private, max-age=5`.
- No hover prefetch: it widens the one stale case (prefetch, then a POST
  redirecting to that URL inside 5 s) for pages the user may never open.

## Connection state and htmx failures (KAN-135)

`static/pingpong/js/connection.js`, plain JS, deferred after htmx and before
`pull_to_refresh.js` / `prefetch.js` / `snapshot_warm.js` (which read it). UMD: the pure machine is
unit-tested in `tests/js/connection.test.mjs`.

- **State `online | degraded | offline` from what requests did**, not from
  `navigator.onLine` (iOS says `true` on lie-fi): offline = browser offline or
  2 network errors in a row; degraded = last request >= `SLOW_MS` (2500), in
  flight past it, timed out, or one network error; online = one under
  `SLOW_MS`. Exposed as `html[data-connection]`, a `ttstats:connection` event
  on `document` and `window.TTStatsConnection.state()` (which re-reads
  `onLine === false` on every call: only `true` lies).
- **`htmx.config.timeout` = `TIMEOUT_MS` (8000)**. `htmx:sendError`,
  `htmx:timeout` and 5xx `htmx:responseError` get a toast; leftover
  `.htmx-request` / `[data-disabled-by-htmx]` are cleared. No auto-retry; a
  GET's toast has one "Try again" (`htmx.ajax` from the same source element).
- **`window.TTStatsToast.show(message, {icon, action: {label, onClick},
  duration})`** is the one toast: neutral tokens (not amber, not red), above
  the tab bar and safe area, `role=status`. Created by JS, so it fails closed.
- "Slow connection" line: only while degraded and only with
  `<meta name="ttstats-snapshots" content="on">`; toggled by `hidden`.
- **Exempt: anything under `/live/`, `#scoreboard`, `[data-live-lobby]`**: no
  htmx hooks, no timeout, no toasts (KAN-76 owns that sync).
- **Playwright WebKit can't fire an XHR timeout while a route holds the
  request**; it reports it when the route lets go. Specs: `connection*.spec.js`.
