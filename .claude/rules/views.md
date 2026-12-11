---
paths:
  - "src/delta_radar/deliver/**"
  - "src/delta_radar/briefing.py"
  - "README.md"
---
# Output views (CLI, HTML, email, README)
- Use the `delta-radar-design` skill first, then `frontend-design`. Check HTML with `webapp-testing` screenshots at 375 px and 1280 px, light and dark.
- HTML is one self-contained file: inline CSS, no external fonts/scripts/images, CSP meta tag, Jinja autoescape on, no `|safe` on paper or model text.
- Every view has loading, empty, partial, error and offline states with plain-word copy.
