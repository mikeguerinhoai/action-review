# Action Review

Daily action item promise-vs-delivery review. Classifies calls into 7 buckets based on whether promised actions were completed.

## Pipeline

`fetch-action-review.py --company X --date YYYY-MM-DD` queries Supabase (call_logs + proposals) → `data/{slug}_action-review_{date}.json` → `generate-action-review.js` injects into template → `output/{slug}/{date}/Action_Review_{date}.html`. Optional Excel export via `generate-action-review-xlsx.py`.

## Commands

```bash
# Default (HOALiving, today):
npm run action-review
# Specific date:
npm run action-review:date 2026-04-07
# Step by step:
python action-review/fetch-action-review.py --company "HOALiving" --date 2026-04-07
python action-review/fetch-action-review.py --company "Lang Management" --start 2026-04-01 --end 2026-04-07
node action-review/generate-action-review.js
# Excel export:
python action-review/generate-action-review-xlsx.py
```

## Key Files

| File | Role |
|------|------|
| `fetch-action-review.py` | CLI with `--company` (required), `--date` (today/yesterday/YYYY-MM-DD), `--start`/`--end` for ranges. Promise-first classification into 7 buckets |
| `generate-action-review.js` | Injects JSON into template, writes self-contained HTML |
| `generate-action-review-xlsx.py` | Excel export with detailed sheets |
| `template.html` | Full interactive React dashboard template |
| `template-simple.html` | Simplified template variant |
| `action-review-config.json` | Promise keywords, action intent keywords, benchmark settings |

## Classification Buckets

1. **confirmed** — promise made and delivered
2. **broken_promise** — promise made but NOT delivered (PRIMARY alert)
3. **silent_success** — no promise but action completed
4. **trust_gap** — action needed but neither promised nor completed
5. **needs_review** — ambiguous, requires human review
6. **missing_xn** — transaction ID missing, can't verify
7. **no_action_needed** — informational call, no action required

## Config

`action-review-config.json` — Promise keywords, action intent keywords, benchmark settings.

## Data Paths

| Path | Contents |
|------|----------|
| `data/` | Per-company action review JSON payloads (gitignored) |
| `output/` | Generated HTML and Excel reports (gitignored) |

## Dependencies

- `supabase/queries/call_logs.py` — Call data with action items
- `supabase/queries/proposals.py` — Proposal completion status
