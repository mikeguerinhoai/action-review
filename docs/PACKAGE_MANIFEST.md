# Action Item Review — Package Manifest

## What's in this package

This is a self-contained export of the **Action Item Review** pipeline — a system that audits whether HOAi's AI voice agent's spoken commitments ("I've created a work order for you") actually result in action items being created in the backend.

## File Inventory

### Documentation
| File | Purpose |
|------|---------|
| `README.md` | Architecture diagram, setup guide, config reference |
| `docs/TECHNICAL_SPEC.md` | Full PRD — problem statement, classification logic, data schema, API reference |
| `docs/WALKTHROUGH.md` | Annotated source tour for team review meetings |
| `docs/PACKAGE_MANIFEST.md` | This file |

### Pipeline Code
| File | Lines | Language | Purpose |
|------|-------|----------|---------|
| `fetch-action-review.py` | 1,137 | Python | Data fetcher + promise-first classifier (7 buckets) |
| `generate-action-review.js` | 151 | Node.js | HTML dashboard injector (also triggers Excel via execSync) |
| `generate-action-review-xlsx.py` | 1,182 | Python | Internal + customer-facing Excel generator |
| `template.html` | 854 | HTML/JSX | React 18 + Chart.js 4 SPA (no build step) |
| `template-simple.html` | ~300 | HTML | Legacy (replaced by customer Excel mode) |
| `action-review-config.json` | 99 | JSON | All regex patterns, benchmarks, design tokens |

### Supabase Dependencies (shared library)
| File | Lines | Purpose |
|------|-------|---------|
| `supabase/__init__.py` | 0 | Package marker |
| `supabase/db.py` | 17 | Connection pooling (psycopg2) |
| `supabase/queries/__init__.py` | 0 | Package marker |
| `supabase/queries/call_logs.py` | 2,585 | Call data queries (get_calls, get_tool_call_results, get_transcripts) |
| `supabase/queries/proposals.py` | 105 | AI completion queries (get_summary) |
| `supabase/queries/management_companies.py` | 51 | Company name → ID resolution |

### Example Data
| File | Purpose |
|------|---------|
| `examples/hoaliving_action-review_2026-04-07.json` | Real output (101 calls, 97.2% fulfillment) |

### Example Output
| File | Purpose |
|------|---------|
| `examples/Action_Review_2026-04-07.html` | Generated dashboard (open in browser) |

## Total Size
- Source code: ~3,324 lines (pipeline) + 2,758 lines (supabase deps) = **6,082 lines**
- Package: ~2-3 MB (including example data + generated HTML)

## Prerequisites
- Python 3.10+ with `psycopg2-binary`, `openpyxl`
- Node.js 18+ (no npm deps — uses built-in modules only)
- Network access to Supabase (connection string in `supabase/db.py`)

## Quick Start
```bash
# Install Python deps
pip install psycopg2-binary openpyxl

# Fetch + classify (single day)
python fetch-action-review.py --company "HOALiving" --date 2026-04-07

# Generate HTML + Excel
node generate-action-review.js data/hoaliving_action-review_2026-04-07.json
```
