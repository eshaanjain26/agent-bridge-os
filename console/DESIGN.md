# Console design notes

Describes the UI as it is in `static/style.css`, `static/index.html` and `static/app.js`.
It records what exists. Update it when those files change.

Scope is the console only, not `static/` at the repository root or `dashboard/`.

## Principles visible in the code

- Plain system UI. No web fonts, images, framework or build step. The only icon is the
  favicon, a blue square written into `index.html` as a `data:` URI.
- Light and dark come from the browser (`color-scheme: light dark`). There are no
  background or text colour tokens and no theme switch.
- All data is inserted as text nodes, never as HTML.
- The server sends `Content-Security-Policy: default-src 'self'` (plus `data:` for
  images only, for the favicon), so styles and scripts stay in their own files. Do not add inline `style` attributes or inline scripts.

## Colour tokens

Defined on `:root`. The status colours have a second set under
`@media (prefers-color-scheme: dark)`, because no single value reaches 4.5 on both
white and a near-black page.

| Token | Light | Dark | Used by |
| --- | --- | --- | --- |
| `--line` | `#8884` (grey, about 27% opacity) | same | header rule, table rows, tiles, chart baseline, `pre` border |
| `--ok` | `#257a4a` | `#4cc27f` | `.ok`, `.up`, `.bar-ok` |
| `--bad` | `#c0392b` | `#ff7b6e` | `.dead_letter`, `.down`, `.tile.warn`, `.bar-bad` |
| `--run` | `#2874c7` | `#62a8f0` | `.running`, `button.link` |

Contrast of the status colours as text, calculated with the WCAG formula. The page
and dialog backgrounds are the browser's, so `#121212` and `#1e1e1e` for dark are
assumptions.

| Token | On `#ffffff` | On `#121212` | On `#1e1e1e` |
| --- | --- | --- | --- |
| `--ok` | 5.30 | 8.32 | 7.41 |
| `--bad` | 5.44 | 7.41 | 6.60 |
| `--run` | 4.76 | 7.47 | 6.65 |

WCAG AA asks for 4.5 on normal text. `tests/test_console.py` checks every value above.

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
| Header and nav | `header`, `nav a` | hash links, default link style; the current page has `aria-current="page"`, bold with a thicker underline |
| Bridge state | `span#bridge-state.up` / `.down` | "bridge up" or "bridge DOWN", set by the Overview view |
| Notice | `p#notice.up` / `.down` | `role="status"`, successful action results and load errors |
| Action error | `p#action-error.down` | `role="alert"`, a failed Cancel, Retry or job open, with the action and job id |
| Dismiss | `button#dismiss-error` | "Dismiss error", outside the alert so it is not read as part of it; hidden while the line is empty |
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
- A refresh keeps keyboard focus on the same job link, pager button or table, matched
  by `data-focus`. If that element is gone or disabled, focus moves to `main`.
- A refresh keeps each table's horizontal scroll position, matched by `data-table` (its
  column names). Changing view starts at the left.
- `main` is not a live region. A visually hidden `p#summary` (`role="status"`) carries a
  short summary of the view (counts, and bridge state on Overview). It is written only when
  the text changes. A repeated refresh error is also written once to the notice line.
- Cancel and Retry ask with `window.confirm` first.
- A failed Cancel, Retry or job open stays in `p#action-error` until it is dismissed, a
  view change (nav), a new sign in or one of the cases below. A refresh, including a
  failing one, leaves it alone. Clicking the current view's nav link is not a view change.
- A job that opens clears an earlier open failure. It does not clear a failed Cancel or
  Retry.
- A successful Cancel or Retry clears a failed one from the same job open or an earlier one,
  not from a newer one. A newer failure of the same kind replaces the last.
- A Cancel or Retry that fails late (after a newer open or a view change) is shown beside
  the other messages, separated by `; `. Only a success for the same job and action, Dismiss,
  a new sign in or a view change clears it. A view change keeps it if it arrived under a
  dialog that is still open.
- One job and action has at most one failure on the line, from its newest attempt.
- A failed open from a parent or chunk link closes the dialog, so the line can be seen.
- Closing the dialog returns focus to the link for the job that was first opened, even if a
  refresh replaced it, or to `main` if that link is gone. A parent or chunk link moves focus
  to Close, because the link itself is replaced.
- Only the latest open renders. A response is dropped, with no error line, after a newer
  open, a view change, a sign-out, or closing the dialog that held the link.
- A view change, including browser Back and Forward, closes an open job dialog.
- A Cancel or Retry that returns after a newer job open leaves the dialog and focus alone. Its
  failure still goes to the error line, which an open dialog covers until it closes. The line
  is then written again so that it is announced.
- Dismiss clears only that line, then moves focus to `main`.
- `[hidden]` is forced to `display: none` so it wins over `display: grid` and `flex`.

## Gaps seen while reading the code

Not checked in a browser and not changed here.

- No custom focus, hover or disabled styles. Browser defaults apply.
- A refresh moves focus to a new copy of the focused element, which a screen reader may
  read again.
