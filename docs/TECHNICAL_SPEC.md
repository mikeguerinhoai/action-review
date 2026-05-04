# Action Item Review — Technical Specification

> **Version:** 1.0
> **Last Updated:** 2026-04-08
> **Owner:** HOAi CX Engineering
> **Status:** Production

---

## 1. Problem Statement

HOAi's AI voice agent handles 100–300+ calls per day per management company. During these calls, the agent frequently tells callers things like:

- *"I've created a work order for you"*
- *"The team has been notified"*
- *"I've submitted a maintenance request"*

**The problem:** These spoken commitments don't always result in actual action items being created in the backend system. When the agent claims to have created an action item but didn't, the homeowner receives no follow-up — a "broken promise" that erodes trust in both the AI and the management company.

Without a systematic audit, these failures go undetected until a homeowner calls back, creating repeat calls and customer escalations.

## 2. Goals

| Goal | Metric | Target |
|------|--------|--------|
| Detect broken promises | Promise fulfillment rate | ≥95% |
| Surface tool failures | Tool failure rate | ≤5% |
| Catch missed action items | Missing XN rate | ≤10% |
| Enable daily QA workflow | Time to review | <5 min per report |

### Non-Goals
- Real-time alerting (this is a batch audit)
- Modifying the AI agent's behavior (read-only analysis)
- Replacing human QA (this surfaces candidates for human review)

## 3. Architecture

### Pipeline Overview

```
                    ┌──────────────────────────────┐
                    │         SUPABASE              │
                    │  ┌──────────┐  ┌───────────┐ │
                    │  │call_logs │  │ proposals  │ │
                    │  │ message  │  │ mgmt_co    │ │
                    │  └─────┬────┘  └─────┬─────┘ │
                    └────────┼─────────────┼───────┘
                             │             │
                    ┌────────▼─────────────▼───────┐
                    │   fetch-action-review.py      │
                    │                               │
                    │  1. Fetch calls                │
                    │  2. Fetch tool results         │
                    │  3. Fetch transcripts          │
                    │  4. Fetch AI completions       │
                    │  5. Build 7-day trend          │
                    │  6. Promise-first classify     │
                    │  7. Tier 1 reclassify (regex)  │
                    │  8. Tier 2 reclassify (LLM)    │
                    │  9. XN enrichment              │
                    └──────────────┬────────────────┘
                                   │
                    ┌──────────────▼────────────────┐
                    │  data/{slug}_action-review_    │
                    │       {date}.json              │
                    │  (~40KB – 1MB)                 │
                    └──┬──────────┬──────────┬──────┘
                       │          │          │
              ┌────────▼──┐ ┌────▼─────┐ ┌──▼────────┐
              │ generate-  │ │ generate-│ │ generate-  │
              │ action-    │ │ action-  │ │ action-    │
              │ review.js  │ │ review-  │ │ review-    │
              │            │ │ xlsx.py  │ │ xlsx.py    │
              │ (HTML)     │ │(internal)│ │(customer)  │
              └─────┬──────┘ └────┬────┘ └─────┬─────┘
                    │             │             │
                    ▼             ▼             ▼
              Action_Review  Action_Review  Commitment_
              _{date}.html   _{date}.xlsx   Review.xlsx
```

### Component Responsibilities

| Component | Language | Lines | Responsibility |
|-----------|----------|-------|----------------|
| `fetch-action-review.py` | Python | 1,137 | Data acquisition, classification, enrichment |
| `generate-action-review.js` | Node.js | 151 | HTML dashboard injection, orchestrates Excel generation |
| `generate-action-review-xlsx.py` | Python | 1,182 | Excel workbook generation (internal + customer modes) |
| `template.html` | React/JSX | 854 | Dashboard UI (React 18 + Chart.js 4, no build step) |
| `action-review-config.json` | JSON | 99 | Regex patterns, benchmarks, design tokens |

### External Dependencies

| Dependency | Used By | Purpose |
|------------|---------|---------|
| `supabase/db.py` | fetch | PostgreSQL connection via psycopg2 |
| `supabase/queries/call_logs.py` | fetch | `get_calls`, `get_tool_call_results`, `get_transcripts` |
| `supabase/queries/proposals.py` | fetch | `get_summary` (AI completions) |
| `supabase/queries/management_companies.py` | fetch | `get_id` (company name → UUID) |

## 4. Data Flow

### Stage 1: Data Acquisition

The fetcher runs 6 sequential data acquisition steps:

```
Step 1: get_calls(company, start_date, end_date)
        → Returns: call metadata, action_item_ids, summaries, topics

Step 2: get_tool_call_results(company, start_date, end_date)
        → Returns: tool invocation records from `message` table join
        → Key fields: tool_name, result, success/failure status

Step 3: get_transcripts(company, start_date, end_date)  [bulk, with caching]
        → Returns: full conversation transcripts for regex analysis
        → Cache: avoids re-fetching on reruns

Step 4: get_summary(company, start_date, end_date)  [proposals]
        → Returns: AI completion counts (approved proposals)

Step 5: 7-day trend (calls Steps 1-2 for prior 7 days)
        → Returns: daily classification counts for sparklines

Step 6: Classification + enrichment (see Section 5)
```

### Stage 2: Classification (Promise-First)

Each call is classified into exactly one of 7 buckets based on three signals:

| Signal | Source | How Detected |
|--------|--------|--------------|
| **Agent promised** | Transcript or summary | 16 regex patterns in `promise_patterns` |
| **Follow-up XN exists** | `created_action_item_ids` | `len(ids) >= 2` (index 0 is always the call log itself) |
| **Tool was invoked** | `message` table join | Tool call records with success/failure |
| **Caller requested action** | Transcript or summary | 20+ regex patterns in `caller_request_patterns` |
| **Intent signal** | Transcript or summary | 3 regex patterns in `intent_patterns` |

### Classification Decision Tree

```
                        ┌─ Agent made a promise? ─┐
                        │                         │
                       YES                        NO
                        │                         │
              ┌── XN exists? ──┐        ┌── XN exists? ──┐
              │                │        │                │
             YES              NO       YES              NO
              │                │        │                │
         CONFIRMED      BROKEN       SILENT          ┌── Tool invoked
                       PROMISE      SUCCESS          │   & failed?
                         ⚠️                          │
                                                    YES           NO
                                                     │             │
                                                 TRUST_GAP    ┌── Intent
                                                              │   signal?
                                                             YES        NO
                                                              │          │
                                                         NEEDS_      ┌── Caller
                                                         REVIEW      │   requested?
                                                                    YES        NO
                                                                     │          │
                                                                MISSING_XN   NO_ACTION
                                                                             _NEEDED
```

### Stage 3: Reclassification

**Tier 1 (regex, always on):** Re-scans calls classified as `no_action_needed` using full transcripts. Catches cases where the summary missed signals that the transcript contains.

**Tier 2 (LLM, opt-in):** Sends ambiguous calls to Claude (claude-sonnet-4-20250514, temperature=0) for classification. Currently disabled in production.

### Stage 4: XN Enrichment

After classification, a second Supabase pass fetches actual tool call results for calls with follow-up items. Adds XN IDs, types, and descriptions to the output.

## 5. Classification Logic — Detail

### 7 Buckets

| Bucket | Severity | Color | Meaning | Action |
|--------|----------|-------|---------|--------|
| `confirmed` | ✅ Good | `#22c55e` | Agent promised, XN created | None |
| `silent_success` | ✅ Good | `#86efac` | No promise, but XN created | None (tool worked quietly) |
| `broken_promise` | 🔴 Critical | `#991b1b` | Agent claimed XN, none exists | **Investigate immediately** |
| `trust_gap` | 🔴 High | `#ef4444` | Tool invoked but failed, no XN | Fix tool reliability |
| `needs_review` | 🟡 Medium | `#f59e0b` | Intent signal, no tool call | Human review |
| `missing_xn` | 🟣 Medium | `#8b5cf6` | Caller requested action, no XN | Potential AOP gap |
| `no_action_needed` | ⚪ Low | `#94a3b8` | Informational / transfer / spam | None |

### Promise Patterns (16 regexes)

These detect when the agent claims to have taken action:

```
I've created/submitted/logged/set up a [action item|request|task|work order]
The team/management has been notified
Work order/request has been created/submitted
I'm creating/submitting right now
I'll get this taken care of/documented
I've placed/put in a request/order
Someone/management will call/reach out/follow up
```

### Caller Request Patterns (20+ regexes)

These detect when the caller asks for something actionable:

```
Leave a message, report a maintenance issue
Broken/leaking/not working [anything]
Need someone to come out/fix/repair
Schedule an inspection/visit
Need a key/fob/access card
Can't log in/access portal
Reserve the clubhouse/pool
Following up on a request/application
Remove/change my account information
Resale/disclosure/estoppel request
```

### XN Count Logic

The `created_action_item_ids` array always contains at least 1 entry (the call log itself). A "follow-up XN" is any additional entry beyond the call log:

```python
has_followup = len(call['created_action_item_ids']) >= 2
xn_count = len(call['created_action_item_ids'])
```

## 6. Configuration Reference

All configuration lives in `action-review-config.json`:

| Key | Type | Default | Purpose |
|-----|------|---------|---------|
| `default_company` | string | `"HOALiving"` | Fallback company when no `--company` arg |
| `display_timezone` | string | `"America/Phoenix"` | Timestamp formatting in output |
| `promise_patterns` | string[] | 16 patterns | Regex patterns detecting agent promises |
| `caller_request_patterns` | string[] | 20+ patterns | Regex patterns detecting caller requests |
| `intent_patterns` | string[] | 3 patterns | General action intent detection |
| `no_action_patterns` | string[] | 3 patterns | Transfer/spam detection |
| `error_patterns` | string[] | 3 patterns | Tool failure detection |
| `benchmarks.trust_gap_warn_pct` | float | 5 | Trust gap % warning threshold |
| `benchmarks.trust_gap_critical_pct` | float | 10 | Trust gap % critical threshold |
| `benchmarks.tool_failure_warn_pct` | float | 5 | Tool failure % warning threshold |
| `benchmarks.tool_failure_critical_pct` | float | 10 | Tool failure % critical threshold |
| `benchmarks.promise_fulfillment_warn_pct` | float | 90 | Promise fulfillment % warning (below) |
| `benchmarks.promise_fulfillment_critical_pct` | float | 80 | Promise fulfillment % critical (below) |
| `benchmarks.broken_promise_warn_pct` | float | 3 | Broken promise % warning threshold |
| `benchmarks.broken_promise_critical_pct` | float | 5 | Broken promise % critical threshold |
| `design_tokens` | object | 7 hex colors | Color scheme per classification bucket |
| `transcript_reclassification.enabled` | bool | `true` | Tier 1 regex reclassification |
| `transcript_reclassification.target_classifications` | string[] | `["no_action_needed"]` | Which buckets to re-scan |
| `llm.enabled` | bool | `false` | Tier 2 LLM reclassification |
| `llm.model` | string | `"claude-sonnet-4-20250514"` | LLM model for Tier 2 |
| `llm.max_tokens` | int | 200 | Max tokens per LLM call |
| `llm.temperature` | float | 0 | LLM temperature (deterministic) |

## 7. Output Formats

### 7.1 JSON (Intermediate)

Written to `action-review/data/{slug}_action-review_{date}.json`. Size: 40KB–1MB depending on call volume.

**Top-level schema:**

```json
{
  "company_name": "string",
  "company_slug": "string",
  "review_date": "YYYY-MM-DD",
  "review_date_label": "Day, Month DD, YYYY",
  "generated_at": "ISO 8601",
  "summary": {
    "total_calls": 101,
    "confirmed": 35,
    "silent_success": 13,
    "trust_gaps": 5,
    "broken_promises": 1,
    "needs_review": 5,
    "missing_xn": 9,
    "no_action_needed": 33,
    "trust_gap_pct": 5.0,
    "tool_attempts": 119,
    "tool_failures": 9,
    "tool_failure_pct": 7.6,
    "promise_made_count": 36,
    "promise_fulfillment_rate": 97.2,
    "transcript_coverage_pct": 99.0,
    "reclassified_count": 0
  },
  "calls": [ "...per-call objects..." ],
  "trend": { "...7-day rolling data..." },
  "tool_reliability": { "...per-tool success/failure..." },
  "topic_breakdown": { "...classification by topic..." }
}
```

**Per-call object:**

| Field | Type | Description |
|-------|------|-------------|
| `call_id` | UUID | Unique call identifier |
| `start_time` | ISO 8601 | Call start timestamp |
| `customer_name` | string\|null | Caller name (from CRM lookup) |
| `customer_phone_number` | string | E.164 format |
| `call_title` | string | AI-generated call title |
| `call_summary` | string | AI-generated markdown summary |
| `topic` | string | One of 11 unified categories |
| `ended_reason` | string | How the call ended |
| `new_resolution_status` | string | Resolution outcome |
| `csat_value` | int\|null | 1–7 CSAT score |
| `duration_seconds` | int | Call duration |
| `created_action_item_ids` | string[] | XN IDs (index 0 = call log) |
| `recording_url` | string | Audio recording URL |
| `classification` | string | One of 7 buckets |
| `text_source` | string | `transcript`, `summary`, or `transcript+title_fallback` |
| `xn_count` | int | Total action items |
| `has_followup_items` | bool | Whether XN beyond call log exists |
| `is_transfer` | bool | Whether call was transferred |
| `tool_invocations` | object[] | Tool call records with results |
| `intent_signals` | string[] | Matched intent regex patterns |
| `error_signals` | string[] | Matched error regex patterns |
| `promise_signals` | string[] | Matched promise regex patterns |
| `promise_quote` | string\|null | Extracted promise text |
| `caller_request_signals` | string[] | Matched caller request patterns |

### 7.2 HTML Dashboard (Internal)

Self-contained SPA using React 18 + Chart.js 4 + Babel (no build step). Sections:

1. **Header** — Company, date, generation timestamp
2. **KPI Cards** — Total calls, fulfillment rate, broken promises, trust gaps, tool failures
3. **Classification Breakdown** — Doughnut chart + counts
4. **7-Day Trend** — Sparkline of daily classification distribution
5. **Alert Callouts** — Benchmark violations highlighted
6. **Call Classification Log** — Sortable/filterable table with expandable rows showing full call detail, transcript excerpts, promise quotes, tool invocation results, recording links
7. **Tool Reliability** — Per-tool success/failure breakdown
8. **Topic Breakdown** — Classification distribution by call topic

### 7.3 Excel — Internal (`Action_Review_{date}.xlsx`)

Multi-sheet workbook:

| Sheet | Content |
|-------|---------|
| Summary | Alerts, KPIs, classification breakdown, BP by topic, tool reliability, daily overview |
| All Calls | Every call sorted by severity (matches HTML log) |
| Per-Day Tabs | One tab per day with KPI block + call table |
| XN Promised, Not Created | `broken_promise` calls only |
| XN Missed | `missing_xn` calls only |
| Needs Attention | `trust_gap` + `needs_review` combined |

### 7.4 Excel — Customer-Facing (`Commitment_Review_{date}.xlsx`)

Simplified workbook showing only calls where the agent made commitments. Designed to share with management company clients for their own QA.

## 8. CLI Reference

```bash
# Single day (defaults to today)
python action-review/fetch-action-review.py --company "HOALiving"

# Specific date
python action-review/fetch-action-review.py --company "HOALiving" --date 2026-04-07

# Date range
python action-review/fetch-action-review.py --company "HOALiving" --start 2026-04-01 --end 2026-04-07

# Yesterday
python action-review/fetch-action-review.py --company "HOALiving" --date yesterday

# Generate all outputs from JSON
node action-review/generate-action-review.js action-review/data/hoaliving_action-review_2026-04-07.json

# Generate all JSONs in data/
node action-review/generate-action-review.js

# Customer-facing Excel only
node action-review/generate-action-review.js --customer action-review/data/hoaliving_action-review_2026-04-07.json
```

## 9. Metrics & Alerting

### Benchmarks

| Metric | Formula | Warn | Critical |
|--------|---------|------|----------|
| Trust Gap % | `trust_gaps / total_calls × 100` | ≥5% | ≥10% |
| Tool Failure % | `tool_failures / tool_attempts × 100` | ≥5% | ≥10% |
| Promise Fulfillment % | `(promise_made - broken_promises) / promise_made × 100` | ≤90% | ≤80% |
| Broken Promise % | `broken_promises / total_calls × 100` | ≥3% | ≥5% |

### Key Signals

- **High broken promise count on high-volume days** — Suggests tool reliability degrades under load
- **Cluster of broken promises in one topic** — Suggests AOP gap for that topic
- **Trust gap spike** — Tool invocation succeeding but no XN created = backend issue
- **Low transcript coverage** — Missing transcripts reduce classification accuracy

## 10. Supabase Query Dependencies

### Tables Accessed

| Table | Columns Used | Access Pattern |
|-------|-------------|----------------|
| `call_logs` | id, start_time, customer_name, phone, title, summary, topic, ended_reason, resolution_status, csat, duration, action_item_ids, recording_url | Filter by company + date range |
| `message` | call_id, tool_name, result, role | Join to call_logs for tool invocation records |
| `proposal` | management_company_id, status, no_op, created_at | Filter by company + date range, status='approved' |
| `management_company` | id, name, code | Name → ID lookup |

### Query Functions

```python
# All imported from supabase/queries/
call_logs.get_calls(company, start, end)           # Main call data
call_logs.get_tool_call_results(company, start, end) # Tool invocations
call_logs.get_transcripts(company, start, end)      # Full transcripts
proposals.get_summary(company, start, end)          # AI completions
management_companies.get_id(company_name)           # Name → UUID
```

## 11. Future Considerations

### Planned Enhancements
- **Real-time mode**: Stream from Supabase webhooks instead of batch
- **Tier 2 LLM at scale**: Enable Claude reclassification for high-value clients
- **Cross-company aggregation**: Roll up daily reviews into weekly/monthly quality reports
- **Automated remediation**: When a broken promise is detected, auto-create the missing action item

### Extension Points
- **New classification bucket**: Add to config → classification logic → template React components
- **New output format**: Read the JSON intermediary, transform to any format
- **New data source**: Extend fetch-action-review.py's acquisition steps
- **Scheduling**: Use Windows Task Scheduler (pattern established by other dashboards)
