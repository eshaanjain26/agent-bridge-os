# Console design notes

Describes the UI as it is in `static/style.css`, `static/index.html` and `static/app.js`.
It records what exists. It does not propose changes. Update it when those files change.

Scope is the console only, not `static/` at the repository root or `dashboard/`.

## Principles visible in the code

- Plain system UI. No web fonts, images, icons, framework or build step.
- Light and dark come from the browser (`color-scheme: light dark`). There are no
  background or text colour tokens and no theme switch.
- All data is inserted as text nodes, never as HTML.
- The server sends `Content-Security-Policy: default-src 'self'`, so styles and scripts
  stay in their own files. Do not add inline `style` attributes or inline scripts.

## Colour tokens

Defined on `:root`. One value serves both light and dark.

| Token | Value | Used by |
| --- | --- | --- |
| `--line` | `#8884` (grey, about 27% opacity) | header rule, table rows, tiles, chart baseline, `pre` border |
| `--ok` | `#2e8b57` | `.ok`, `.up`, `.bar-ok` |
| `--bad` | `#c0392b` | `.dead_letter`, `.down`, `.tile.warn`, `.bar-bad` |
| `--run` | `#2874c7` | `.running`, `button.link` |

Contrast of the status colours as text, calculated with the WCAG formula. The page
background is the browser's, so `#121212` for dark is an assumption.

| Token | On `#ffffff` | On `#121212` |
| --- | --- | --- |
| `--ok` | 4.25 | 4.41 |
| `--bad` | 5.44 | 3.44 |
| `--run` | 4.76 | 3.94 |

WCAG AA asks for 4.5 on normal text. `--ok` is under it on both, `--bad` and `--run`
are under it on dark.

## Type

| Use | Value |
| --- | --- |
| Body | `14px/1.45 system-ui, sans-serif` |
| Inputs and buttons | `font: inherit` |
| Badge | `12px` |
| Tile number | `1.6rem` |
| Headings, `pre` | browser defaults |

## Spacing and shape

There are no spacing tokens. Values are written in each rule.

| Use | Value |
| --- | --- |
| Page side padding | `1rem` (`main`, `#filters`, `#notice`, login) |
| Header padding, gap | `.7rem 1rem`, `1rem` |
| Nav gap | `.8rem` |
| Input and button padding | `.35rem .6rem` |
| Table cell padding | `.4rem .6rem` |
| Grid and filter gaps | `.5rem` to `.6rem` |
| Radius | tile `.5rem`, `pre` `.4rem`, badge `1rem` (pill) |
| Border | `1px solid` |

## Layout

- Header: app name, nav (takes the free space), bridge state, Sign out. Wraps when narrow.
- Below it: notice line, filter form (Jobs, Queue and Dead letters only), then the view.
- Login: centred, `max-width: 20rem`, `15vh` from the top.
- Detail: native `<dialog>`, `min(60rem, 95vw)` wide, `90vh` max height.
- No media queries. Narrow screens rely on flex wrap, the tile grid's `auto-fill`
  and horizontal scroll on tables (`.scroll`).

## Components

| Component | Markup and class | Notes |
| --- | --- | --- |
| Login form | `form#login` | password input, `role="alert"` error line |
| Header and nav | `header`, `nav a` | hash links, default link style, no active state |
| Bridge state | `span#bridge-state.up` / `.down` | "bridge up" or "bridge DOWN", set by the Overview view |
| Notice | `p#notice.up` / `.down` | `role="status"`, action results and errors |
| Filters | `form#filters` | `#search`, `#agent`; re-renders on every input |
| Stat tiles | `.tiles > .tile > b + span` | `.warn` adds a red border when a dead-letter, stale-parent or expired-lease count is above zero |
| Hourly chart | `svg.bars` with `rect.bar-ok`, `rect.bar-bad` | 24 stacked bars, `7rem` tall, stretched to width; `aria-label` on the chart, `<title>` on each bar |
| Table | `div.scroll > table` | last column wraps long strings |
| Badge | `span.badge.<status>` | pill outlined in the text colour |
| Link button | `button.link` | job ids |
| Pager | `p.pager` | Newer and Older, 50 per page; `.pager` has no CSS rule |
| Job detail | `dialog#detail` | badge, meta line, `.actions`, chunks table, `pre` blocks, events table |
| Empty or muted text | `p.empty` | 70% opacity |

### Badge colours by status

| Status | Colour |
| --- | --- |
| `ok` | `--ok` |
| `dead_letter` | `--bad` |
| `running` | `--run` |
| `queued`, `waiting`, `cancelled`, `skipped` | inherited text colour, no rule |

The status name is always printed, so colour is not the only signal.

## Behaviour

- The view refreshes every 5 seconds. It pauses while the dialog is open, the tab is
  hidden or the app is signed out.
- Cancel and Retry ask with `window.confirm` first.
- `[hidden]` is forced to `display: none` so it wins over `display: grid` and `flex`.

## Gaps seen while reading the code

Not checked in a browser and not changed here.

- No custom focus, hover or disabled styles. Browser defaults apply.
- Nav does not mark the current page.
- Each refresh replaces the view's nodes, so keyboard focus inside the view is likely lost.
- The contrast shortfalls listed above.
- There is no favicon, so a browser's `/favicon.ico` request will get a 401 or 404.
