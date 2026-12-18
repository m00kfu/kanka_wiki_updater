# Localhost security hardening (review item 35)

## Context

The review UI is a single-user tool bound to `127.0.0.1:5555` (`review/web/__init__.py:main`), but a malicious
web page in the user's browser could still reach it (DNS-rebinding / CSRF posture): any origin can `fetch`
`http://127.0.0.1:5555/api/...` and drive approve/reject/apply endpoints. Hardening layers to add:

1. **CSP** — restrict script/style sources so injected inline content can't execute.
2. **`X-Frame-Options: DENY`** — page must not be embeddable in an iframe (clickjacking).
3. **`X-Content-Type-Options: nosniff`**.
4. **Host-header allowlist** — reject requests whose `Host` isn't `127.0.0.1:5555`/`localhost:5555`, which is the
   actual DNS-rebinding defense (attacker's domain resolves to 127.0.0.1, browser sends attacker's Host header).

## Approach

- A single `@app.before_request` hook in `create_app()` (`kanka_wiki_updater/review/web/__init__.py`) that:
  - rejects requests with a disallowed `Host` (allowlist: `127.0.0.1:5555`, `localhost:5555`) → 403;
  - sets `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy` (optional).
- CSP as an `@app.after_request` header (or in the same hook via `resp.headers`):
  `default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'`
  - `script-src 'unsafe-inline'` is required: `templates/index.html:80-84` has an inline `<script>` that seeds
    `window.APP_DATA` (tojson-escaped). No other inline scripts/handlers exist — frontend is DOM-API modules with
    `data-action` delegation, verified by grep (no `onclick=`, no inline handlers in templates or JS).
  - `style-src 'self'` is sufficient — only JS-set style is `tree.js:98` (`element.style.width = ...`), which
    CSP does not block (CSSOM writes are not inline style attributes). No `style=` attributes or
    `setAttribute('style', ...)` in any JS module.
  - `connect-src 'self'` covers `fetch('/api/...')` (`api.js:29`) and `EventSource('/api/sync/output...')`
    (`sync-stream.js:82`). No WebSocket, no cross-origin fetch, no dynamic `import()` — verified.
  - `img-src data:` covers the inline SVG data-URI favicon (`index.html:10`).
- Keep the Host check lenient enough for tests: pytest uses Flask's test client whose Host is `localhost`
  (no port) — allowlist matching should strip/ignore the port, i.e. allow hostnames `127.0.0.1` and `localhost`
  regardless of port.

## Files to modify

- `kanka_wiki_updater/review/web/__init__.py` — before/after-request hooks in `create_app()`.
- `tests/test_review/test_review_web.py` — new tests (see Verification).

## Reuse

- No existing security-header or Host-check code exists (grep: no `before_request`/`after_request`/CSP anywhere).
- App factory pattern already in `create_app()`; hooks go there, no new module needed.
- Existing test client setup in `tests/test_review/test_review_web.py` is reused for assertions.

## Steps

- [x] 1. Add `before_request` Host allowlist check (hostnames `127.0.0.1`/`localhost`, port-agnostic) → abort 403.
- [x] 2. Add security headers hook: `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, CSP as above.
- [x] 3. Verify frontend works with the CSP (manual check: no devtools console CSP violations).
- [x] 4. Tests: headers present on `/` and an API route; request with `Host: evil.example` → 403; Host `localhost`/`127.0.0.1` → 200; SSE route still streams.
- [x] 5. `ruff check .` + `ruff format .` + `pytest` + `bun test`; manual smoke: open UI, sync stream, apply a proposal.

## Verification

- `pytest tests/test_review/test_review_web.py -v`
- Manual: `python -m kanka_wiki_updater.review.web`, load UI, confirm no CSP violations in devtools console,
  EventSource sync stream works, apply/reject flows work.
- `curl -sI -H "Host: evil.com" http://127.0.0.1:5555/` → 403; `curl -sI http://127.0.0.1:5555/` → headers present.
