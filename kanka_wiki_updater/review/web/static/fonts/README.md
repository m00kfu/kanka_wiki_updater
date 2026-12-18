# Self-hosted fonts

Latin-subset **variable** woff2 files fetched from the Google Fonts `css2` API
(2026-12-17). Google serves the same variable file for every requested weight of
these families, so one file per family covers all weights in use:

| File | Family | wght axis | Weights used by the UI | Size |
|---|---|---|---|---|
| `playfair-display-latin-var.woff2` | Playfair Display | 400–900 | 600, 700 (header) | ~38 KB |
| `source-sans-3-latin-var.woff2` | Source Sans 3 | 200–900 | 400, 500, 600, 700 (body) | ~29 KB |

- Source URLs (css2 API, woff2 UA):
  - Playfair Display: `fonts.gstatic.com/s/playfairdisplay/v40/nuFiD-vYSZviVYUb_rj3ij__anPXDTzYgA.woff2`
  - Source Sans 3: `fonts.gstatic.com/s/sourcesans3/v20/nwpStKy2OAdR1K-IwhWudF-R3w8aZQ.woff2`
- Declared `@font-face` blocks live in `../css/style.css` (`font-display: swap`,
  latin `unicode-range`; non-latin text falls through to the `--font-display` /
  `--font-body` fallback stacks).
- License: SIL Open Font License 1.1 — see `OFL.txt` (bundled per OFL condition 2).