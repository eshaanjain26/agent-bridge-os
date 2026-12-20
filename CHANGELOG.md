# Changelog

## 0.2.0 - 2026-12-20

### Added
- Redesigned light theme, responsive down to narrow screens.
- Loading, empty and error states on every page.
- Accessibility: skip link, visible focus, keyboard-operable mesh, labelled fields,
  table captions, reduced-motion support.
- Setup wizard progress bar, numbered steps, and a linkable agent (`/setup?agent=codex`).
- Mesh legend, agent detail panel and animated busy links.
- Dashboard status filter, trace timeline, usage and model-split bars, limit meters,
  and a keys panel with a 90 day rotation reminder.
- Config validation (`abos/validate.py`) and `server.py --check`.
- Security headers on all replies, including error replies. Python version no longer advertised.
- `docs/ARCHITECTURE.md`, screenshots, and many more tests.

### Changed
- The single `static/app.js` is now small modules in `static/js/`.
- Unknown token usage shows as "unavailable" instead of 0.

### Fixed
- The failover demo could time out real leases.
- Settings accepted limits that then made task creation fail.
- A non-string agent id returned HTTP 500.
- A broken `config.json` took the app down.
- Diagram edges crossed through boxes.

## 0.1.0
- First build: setup wizard, task leases with failover, dashboard, diagrams, key storage.
