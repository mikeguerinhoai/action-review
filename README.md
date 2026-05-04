# Action Item Review Pipeline

**Audits whether HOAi's AI voice agent's spoken commitments actually result in action items being created.**

When the agent tells a caller *"I've created a work order for you"* — did it actually happen? This pipeline finds out.

---

## Architecture

```
┌─────────────────────────────────────────────────────────────────────────┐
│                      ACTION ITEM REVIEW PIPELINE                        │
│                                                                         │
│   SUPABASE                                                              │
│   ┌─────────────────┐                                                   │
│   │ call_logs        │──┐                                               │
│   │ message (tools)  │  │    ┌──────────────────────┐                   │
│   │ proposals        │──┼───▶│ fetch-action-review.py│                  │
│   │ management_co    │──┘    │                      │                   │
│   └─────────────────┘       │ • 6-step fetch        │                   │
│                              │ • 7-bucket classify   │                   │
│                              │ • Tier 1/2 reclass    │                   │
│                              │ • XN enrichment       │                   │
│                              └──────────┬───────────┘                   │
│                                         │                               │
│                              ┌──────────▼───────────┐                   │
│                              │ data/{slug}_action-   │                   │
│                              │ review_{date}.json    │                   │
│                              │ (40KB – 1MB)          │                   │
│                              └──┬────────┬────────┬─┘                   │
│                                 │        │        │                     │
│                        ┌────────▼──┐ ┌───▼────┐ ┌─▼──────────┐        │
│                        │generate-  │ │generate│ │ generate-   │        │
│                        │action-    │ │action- │ │ action-     │        │
│                        │review.js  │ │review- │ │ review-     │        │
│                        │(HTML inj.)│ │xlsx.py │ │ xlsx.py     │        │
│                        └─────┬─────┘ │(intern)│ │ (customer)  │        │
│                              │       └───┬────┘ └──────┬──────┘        │
│                              ▼           ▼             ▼               │
│                        Action_Review  Action_Review  Commitment_       │
│                        _{date}.html   _{date}.xlsx   Review.xlsx       │
│                                                                         │
│   OUTPUT: OneDrive/.../Ad Hoc Analyses/{Company}/Action Item Review/   │
└─────────────────────────────────────────────────────────────────────────┘
```

## Quick Start

```bash
# 1. Install Python dependencies
pip install psycopg2-binary openpyxl

# 2. Ensure supabase/ library is at repo root (connection string in supabase/db.py)

# 3. Fetch + classify
python action-review/fetch-action-review.py --company "HOALiving" --date 2026-04-07

# 4. Generate HTML dashboard + Excel workbooks
node action-review/generate-action-review.js action-review/data/hoaliving_action-review_2026-04-07.json

# 5. Open the dashboard
start "OneDrive - Vantaca, LLC/HOAi - Documents/Voice/Ad Hoc Analyses/HOALiving/Action Item Review/2026-04-07/Action_Review_2026-04-07.html"
```

## File Inventory

| File | Lines | Language | Purpose |
|------|-------|----------|---------|
| `fetch-action-review.py` | 1,137 | Python | Data fetcher + promise-first classifier |
| `generate-action-review.js` | 151 | Node.js | HTML dashboard injector (triggers Excel too) |
| `generate-action-review-xlsx.py` | 1,182 | Python | Internal + customer-facing Excel generator |
| `template.html` | 854 | HTML/JSX | React 18 + Chart.js 4 SPA template |
| `template-simple.html` | ~300 | HTML | Legacy (replaced by customer Excel) |
| `action-review-config.json` | 99 | JSON | Regex patterns, benchmarks, design tokens |
| `data/` | — | — | JSON output directory (gitignored) |
| `examples/` | — | — | Example output for reference |
| `docs/` | — | — | Technical spec, walkthrough, manifest |

### Supabase Dependencies (shared library at repo root)

| File | Lines | Purpose |
|------|-------|---------|
| `supabase/__init__.py` | 0 | Package marker |
| `supabase/db.py` | 17 | PostgreSQL connection (psycopg2, read-only) |
| `supabase/queries/__init__.py` | 0 | Package marker |
| `supabase/queries/call_logs.py` | 2,585 | `get_calls`, `get_tool_call_results`, `get_transcripts` |
| `supabase/queries/proposals.py` | 105 | `get_summary` (AI completions) |
| `supabase/queries/management_companies.py` | 51 | `get_id` (company name → UUID) |

## Classification Buckets

The pipeline classifies every call into exactly one of 7 buckets using a **promise-first** approach:

| # | Bucket | Color | Meaning | Severity |
|---|--------|-------|---------|----------|
| 1 | `confirmed` | 🟢 `#22c55e` | Agent promised + XN exists | Good |
| 2 | `silent_success` | 🟢 `#86efac` | No promise but XN created | Good |
| 3 | `broken_promise` | 🔴 `#991b1b` | Agent claimed XN, none exists | **Critical** |
| 4 | `trust_gap` | 🔴 `#ef4444` | Tool invoked but failed + no XN | High |
| 5 | `needs_review` | 🟡 `#f59e0b` | Intent signal, no tool call | Medium |
| 6 | `missing_xn` | 🟣 `#8b5cf6` | Caller requested action, no XN | Medium |
| 7 | `no_action_needed` | ⚪ `#94a3b8` | Informational / transfer / spam | Low |

**Primary output:** `broken_promise` — these are the calls where the agent told the homeowner something was done, but it wasn't.

## CLI Reference

```bash
# Today (default)
python action-review/fetch-action-review.py --company "HOALiving"

# Specific date
python action-review/fetch-action-review.py --company "HOALiving" --date 2026-04-07

# Yesterday
python action-review/fetch-action-review.py --company "HOALiving" --date yesterday

# Date range (multi-day JSON)
python action-review/fetch-action-review.py --company "HOALiving" --start 2026-04-01 --end 2026-04-07

# Generate from specific JSON
node action-review/generate-action-review.js action-review/data/hoaliving_action-review_2026-04-07.json

# Generate from ALL JSONs in data/
node action-review/generate-action-review.js

# Customer-facing Excel only
node action-review/generate-action-review.js --customer
```

## Output Files

Each run produces 3 files in `OneDrive/.../Ad Hoc Analyses/{Company}/Action Item Review/{date}/`:

| File | Audience | Content |
|------|----------|---------|
| `Action_Review_{date}.html` | Internal | Interactive dashboard (KPIs, charts, call log, tool reliability) |
| `Action_Review_{date}.xlsx` | Internal | Full workbook: Summary, All Calls, Per-Day, BP, Missed XN, Needs Attention |
| `Commitment_Review_{date}.xlsx` | Customer | Simplified: only calls where agent made commitments |

### Slug → OneDrive Folder Mapping

| Slug | Folder |
|------|--------|
| `hoa-living` / `hoaliving` | `HOALiving` |
| `ace-property-management` | `ACE PM` |
| `cmgt` | `CMGT` |
| `kentuckiana` | `Kentuckiana` |
| *(unmapped)* | slug as-is |

## Configuration

All tunable parameters live in `action-review-config.json` — **no code changes needed** to adjust sensitivity.

### Regex Patterns
- **`promise_patterns`** (16) — Detect agent claims: *"I've created a work order"*, *"the team has been notified"*
- **`caller_request_patterns`** (20+) — Detect caller asks: *"report maintenance"*, *"broken/leaking"*, *"need a key"*
- **`intent_patterns`** (3) — General action intent
- **`no_action_patterns`** (3) — Transfers, spam
- **`error_patterns`** (3) — Tool failures

### Benchmarks

| Metric | Warn | Critical |
|--------|------|----------|
| Trust Gap % | ≥5% | ≥10% |
| Tool Failure % | ≥5% | ≥10% |
| Promise Fulfillment % | ≤90% | ≤80% |
| Broken Promise % | ≥3% | ≥5% |

### Reclassification
- **Tier 1** (regex, always on): Re-scans `no_action_needed` calls for missed signals in transcripts
- **Tier 2** (LLM, opt-in): Claude-based reclassification for ambiguous calls. Set `llm.enabled: true` to activate.

## Prerequisites

| Requirement | Version | Notes |
|-------------|---------|-------|
| Python | 3.10+ | `psycopg2-binary`, `openpyxl` |
| Node.js | 18+ | No npm deps (built-in `fs`, `path`, `child_process`) |
| Supabase | — | Read-only access via connection string in `supabase/db.py` |

## Further Reading

- [`docs/TECHNICAL_SPEC.md`](docs/TECHNICAL_SPEC.md) — Full PRD with data schema, classification decision tree, API reference
- [`docs/WALKTHROUGH.md`](docs/WALKTHROUGH.md) — Annotated source tour for team review meetings
- [`docs/PACKAGE_MANIFEST.md`](docs/PACKAGE_MANIFEST.md) — Package contents for self-contained distribution
