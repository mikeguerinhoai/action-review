# Action Item Review — Engineering Walkthrough

> A step-by-step tour of the pipeline for team review meetings.
> Read time: ~20 minutes.

---

## Part 1: The Problem

HOAi's AI voice agent handles hundreds of calls daily. During these calls, the agent makes commitments to homeowners:

> *"I've gone ahead and created a maintenance request for the broken sprinkler head at your property."*

But creating an action item requires a successful tool call to the backend. Tool calls can fail silently — the agent may generate the *words* about creating a request without the backend actually recording it.

**The result:** A homeowner believes their issue is being handled. No one follows up. They call back angry a week later.

**What this pipeline does:** Compares what the agent *said* against what the backend *recorded*, classifying every call into one of 7 severity buckets. The primary output is the **broken promise** bucket — calls where the agent claimed to create an action item but none exists.

### Why "Promise-First"?

Earlier versions classified calls based on tool invocations (did the tool get called?). But this misses the most damaging failure mode: the agent *says* "I've created a work order" without ever invoking the tool, or the tool fails and the agent doesn't acknowledge it.

The promise-first approach starts with what the agent told the homeowner, then cross-references against reality.

---

## Part 2: Data Acquisition

**File:** `fetch-action-review.py` (1,137 lines)

The fetcher runs 6 sequential steps. Here's what each does and why:

### Step 1 — Fetch All Calls

```python
from supabase.queries import call_logs
calls = call_logs.get_calls(company, start_date, end_date)
```

Returns every call for the company/date. Key fields:

| Field | Why It Matters |
|-------|----------------|
| `created_action_item_ids` | JSON array of XN IDs. Index 0 is always the call log itself. Index 1+ are follow-up items (the ones that matter). |
| `call_summary` | AI-generated summary — fallback text source if transcript unavailable |
| `topic` | One of 11 unified categories (Billing, Maintenance, etc.) |
| `new_resolution_status` | How the call was resolved |
| `ended_reason` | How the call ended (customer-ended, transferred, etc.) |

### Step 2 — Fetch Tool Call Results

```python
tool_results = call_logs.get_tool_call_results(company, start_date, end_date)
```

Joins the `message` table to get actual tool invocation records. This is how we distinguish:
- **Tool called + succeeded** → system worked correctly
- **Tool called + failed** → trust gap (agent tried, backend failed)
- **Tool never called** → agent generated text without attempting the action

### Step 3 — Bulk Transcript Fetch

```python
transcripts = call_logs.get_transcripts(company, start_date, end_date)
```

Full conversation transcripts for regex analysis. The fetcher caches transcripts to avoid re-fetching on reruns and reports coverage percentage (target: 100%).

> **Why transcripts instead of just summaries?** Summaries are AI-generated and can omit details. The transcript is the ground truth of what was said. A summary might say "caller inquired about payment" while the transcript reveals the agent also promised to create a follow-up request.

### Step 4 — AI Completions

```python
from supabase.queries import proposals
completions = proposals.get_summary(company, start_date, end_date)
```

Fetches `proposal` records (approved AI-generated tasks) — the system of record for what the AI actually accomplished.

### Step 5 — 7-Day Trend

Repeats Steps 1-2 for the prior 7 days to build trend data for dashboard sparklines. This lets reviewers see whether today's numbers are normal or an anomaly.

### Step 6 — Classification

The core logic. See Part 3 below.

---

## Part 3: The Classification Engine

This is the heart of the pipeline. For each call, we evaluate three signals and classify into one of 7 buckets.

### The Three Signals

**Signal A: Did the agent make a promise?**

Scanned using 16 regex patterns from `action-review-config.json`:

```json
"promise_patterns": [
  "(?i)I('ve| have) (created|submitted|logged|set up|opened).{0,25}(action item|request|task|work order|ticket|violation)",
  "(?i)(the team|your manager|management|the office) (has been|have been|will be) notified",
  "(?i)(work order|request|ticket|action item|task) (has been|was) (created|submitted|logged|opened)",
  "(?i)I('m| am) (creating|submitting|logging|setting up).{0,15}(right now|for you|now)",
  "(?i)(someone|management|the team) (will|can|should) (call|reach out|get back|follow up)",
  // ... 11 more
]
```

These patterns are intentionally broad — it's better to flag a potential broken promise for human review than to miss one.

**Signal B: Does a follow-up action item exist?**

```python
# The created_action_item_ids array always has ≥1 entry (the call log itself)
# A "follow-up XN" is any entry beyond index 0
has_followup = len(call['created_action_item_ids']) >= 2
```

> **Why ≥2, not ≥1?** Every call automatically creates a call log entry as `created_action_item_ids[0]`. The actual work orders, maintenance requests, etc. are at index 1+.

**Signal C: Was a tool invoked?**

From Step 2's tool call results — did the agent attempt to call the `createActionItem` (or similar) tool, and did it succeed or fail?

### Decision Tree

```python
# Simplified — actual logic handles edge cases and priorities
if promise_made and has_followup:
    return 'confirmed'           # ✅ Promise kept
elif promise_made and not has_followup:
    return 'broken_promise'      # 🔴 CRITICAL — agent lied
elif not promise_made and has_followup:
    return 'silent_success'      # ✅ Tool worked quietly
elif tool_invoked and tool_failed:
    return 'trust_gap'           # 🔴 Tool broke, homeowner unaware
elif intent_signal and not tool_invoked:
    return 'needs_review'        # 🟡 Something was intended
elif caller_requested and not has_followup:
    return 'missing_xn'          # 🟣 Caller asked, nothing happened
else:
    return 'no_action_needed'    # ⚪ Informational call
```

### Caller Request Detection

Beyond agent promises, the pipeline also detects when the *caller* asked for something actionable using 20+ regex patterns:

```json
"caller_request_patterns": [
  "(?i)(report|submit|file) (a )?(maintenance|work order|violation)",
  "(?i)(broken|leaking|not working|damaged|flooded|cracked|clogged)",
  "(?i)(need|want) (someone|maintenance) (to )?(come out|fix|repair)",
  "(?i)(need|want|get) (a )?(key|fob|access card|gate remote)",
  "(?i)(reservation|reserve|book) (the )?(clubhouse|pool|facility)",
  // ... 15+ more
]
```

When a caller asks for action but no XN is created, the call is classified as `missing_xn` — a potential AOP gap (the agent's operating procedure doesn't cover this scenario).

---

## Part 4: The JSON Contract

The JSON intermediary is the key architectural decision. It decouples data acquisition from presentation — the same JSON feeds three different output formats.

### Example Call Object (from HOALiving 2026-04-07)

```json
{
  "call_id": "019d697e-53b7-7ee7-a967-cece81899110",
  "start_time": "2026-04-07T19:49:39.895000",
  "customer_name": null,
  "customer_phone_number": "+15597222406",
  "call_title": "HOA Payment Inquiry for Bentonville Property",
  "call_summary": "Teresa Tiptoe called inquiring about HOA dues...",
  "topic": "Billing & Financial",
  "ended_reason": "assistant-forwarded-call",
  "new_resolution_status": "needs_attention",
  "duration_seconds": 273,
  "created_action_item_ids": ["10508157"],
  "recording_url": "https://storage.vapi.ai/019d697e-...-mono.wav",

  "classification": "missing_xn",
  "text_source": "transcript+title_fallback",
  "xn_count": 1,
  "has_followup_items": false,
  "is_transfer": true,

  "tool_invocations": [],
  "intent_signals": [],
  "promise_signals": [],
  "promise_quote": null,
  "caller_request_signals": [
    "(?i)(add|link|sync|merge).{0,20}(property|account|portal|unit|address)"
  ]
}
```

**Reading this call:** Teresa called about HOA dues. The agent couldn't find her account and transferred her. `classification: "missing_xn"` because the caller's request pattern matched (adding/linking a property) but no follow-up action item was created — only the call log (`xn_count: 1`). The `is_transfer: true` flag tells us this was escalated.

---

## Part 5: The HTML Dashboard

**Files:** `generate-action-review.js` (151 lines) + `template.html` (854 lines)

### Injection Pattern

The dashboard uses the same pattern as all HOAi dashboards:

```javascript
// generate-action-review.js — the entire injection logic
function injectData(templatePath, data) {
  let html = fs.readFileSync(templatePath, 'utf8');
  const dataJson = JSON.stringify(data, null, 2)
    .replace(/<\/script>/gi, '<\\/script>');  // XSS prevention
  html = html.replace(
    'const ACTION_REVIEW_DATA = {};',
    `const ACTION_REVIEW_DATA = ${dataJson};`
  );
  return html;
}
```

The template contains `const ACTION_REVIEW_DATA = {};` as a placeholder. The generator replaces it with the full JSON payload, producing a self-contained HTML file with all data embedded.

### Tech Stack (No Build Step)

```html
<!-- template.html — loaded from CDN, no npm/webpack/vite -->
<script src="https://unpkg.com/react@18/umd/react.production.min.js"></script>
<script src="https://unpkg.com/react-dom@18/umd/react-dom.production.min.js"></script>
<script src="https://unpkg.com/@babel/standalone/babel.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.4/dist/chart.umd.min.js"></script>
```

> **Why no build step?** These dashboards are opened directly from OneDrive as local HTML files. A build step would require Node.js tooling on every machine that views them. Babel-in-browser transpilation adds ~200ms load time but makes the files completely portable.

### Dashboard Sections

1. **KPI Cards** — Total calls, fulfillment rate, broken promises, trust gaps
2. **Classification Breakdown** — Doughnut chart showing the 7-bucket distribution
3. **7-Day Trend** — Sparkline showing whether today is normal or anomalous
4. **Alert Callouts** — Red/yellow banners when benchmarks are violated
5. **Call Classification Log** — The main work surface: sortable/filterable table where each row expands to show full detail, transcript excerpts, promise quotes, tool results, and recording links
6. **Tool Reliability** — Which tools fail most often
7. **Topic Breakdown** — Which call topics have the most issues

---

## Part 6: Excel Reports

**File:** `generate-action-review-xlsx.py` (1,182 lines)

### Two Modes

**Internal mode** (`Action_Review_{date}.xlsx`):

| Sheet | Purpose |
|-------|---------|
| Summary | KPIs, alerts, classification breakdown, broken promises by topic, tool reliability |
| All Calls | Every call sorted by severity (matches HTML log) |
| Per-Day Tabs | One tab per day with KPI block at top + call table |
| XN Promised, Not Created | `broken_promise` calls only — the action list |
| XN Missed | `missing_xn` calls — potential AOP gaps |
| Needs Attention | `trust_gap` + `needs_review` combined |

**Customer mode** (`Commitment_Review_{date}.xlsx`):

Simplified view showing only calls where the agent made commitments. Designed for management company clients to verify their team is following up. Recording links are clickable.

### Orchestration

The `generate-action-review.js` Node script orchestrates both:

```javascript
// From generate-action-review.js
// Generate HTML first, then trigger both Excel modes
execSync(`python "${xlsxScript}" "${jsonPath}"`, { stdio: 'inherit' });     // internal
execSync(`python "${xlsxScript}" --customer "${jsonPath}"`, { stdio: 'inherit' }); // customer
```

---

## Part 7: Reclassification

### Tier 1: Regex (Always On)

After initial classification, the pipeline re-scans calls classified as `no_action_needed` using full transcripts. Why? The initial pass may have used the `call_summary` (which can omit details). The transcript might reveal:

- A promise buried in a long conversation
- A caller request that the summary didn't highlight
- An intent signal in the agent's hedging language

Config:
```json
"transcript_reclassification": {
  "enabled": true,
  "target_classifications": ["no_action_needed"]
}
```

### Tier 2: LLM (Opt-In)

For ambiguous calls where regex isn't confident, you can enable Claude-based classification:

```json
"llm": {
  "enabled": false,
  "model": "claude-sonnet-4-20250514",
  "max_tokens": 200,
  "temperature": 0
}
```

Set `enabled: true` to activate. The LLM receives the call transcript + summary and returns a classification with confidence score. Temperature 0 ensures deterministic results.

> **Cost consideration:** At ~$0.003 per classification, a 300-call day costs ~$0.90. Currently disabled because Tier 1 regex catches most reclassifications.

---

## Part 8: XN Enrichment

After classification, a second Supabase pass fetches actual tool call results for calls with follow-up items. This adds:

- XN IDs and their types (work order, violation, maintenance request, etc.)
- XN descriptions (what was created)
- Tool success/failure details

This data appears in the dashboard's expandable call detail rows and in the Excel "XN Promised, Not Created" sheet.

---

## Part 9: Configuration & Tuning

**All regex patterns and thresholds live in `action-review-config.json`.** No code changes needed to:

- **Catch a new type of promise:** Add a regex to `promise_patterns`
- **Detect a new caller request type:** Add a regex to `caller_request_patterns`
- **Adjust sensitivity:** Change benchmark thresholds
- **Change colors:** Update `design_tokens`
- **Target different buckets for reclassification:** Change `transcript_reclassification.target_classifications`

### Example: Adding a New Promise Pattern

The agent starts saying "I'll make a note of that" — this is a soft commitment that should be tracked.

```json
// Add to promise_patterns:
"(?i)I'll (make|take) (a )?(note|record) (of |about )?(that|this|it)"
```

Re-run the pipeline. Any calls matching this pattern will now be classified as `confirmed` (if XN exists) or `broken_promise` (if XN doesn't).

---

## Part 10: Real-World Example

### HOALiving — April 6 vs April 7, 2026

| Metric | 4/6 (Monday) | 4/7 (Tuesday) |
|--------|-------------|---------------|
| Total Calls | 260 | 101 |
| Broken Promises | 9 | 1 |
| Fulfillment Rate | 88.0% | 97.2% |
| Tool Failures | — | 9/119 (7.6%) |
| Transcript Coverage | — | 99.0% |

**Observations:**
- Monday had 2.5× the call volume (post-weekend surge) and 9× the broken promises
- The 88% fulfillment rate on Monday crosses the "critical" threshold (≤80% is critical, ≤90% is warn)
- Tuesday's single broken promise is within normal bounds
- 7.6% tool failure rate on Tuesday is above the 5% warn threshold

**Questions for the team:**
- Are the 9 Monday broken promises clustered in one topic? (Check the dashboard's topic breakdown)
- Does the tool failure rate correlate with volume? (Suggests capacity issue)
- Is the one Tuesday broken promise the same failure pattern as Monday's?

---

## Part 11: Extension Points

### Add a New Output Format
Read the JSON intermediary, transform however needed:
```python
import json
with open('data/hoaliving_action-review_2026-04-07.json') as f:
    data = json.load(f)
broken = [c for c in data['calls'] if c['classification'] == 'broken_promise']
# → Slack notification, Jira tickets, email digest, etc.
```

### Add a New Classification Bucket
1. Add color to `design_tokens` in config
2. Add classification logic in `fetch-action-review.py`
3. Add React component in `template.html`
4. Add column formatting in `generate-action-review-xlsx.py`

### Schedule Daily Runs
Follow the pattern from other dashboards:
```powershell
# Windows Task Scheduler (see setup-scheduler.ps1 in other dashboards)
$action = New-ScheduledTaskAction -Execute "python" -Argument "action-review/fetch-action-review.py --company HOALiving && node action-review/generate-action-review.js"
$trigger = New-ScheduledTaskTrigger -Daily -At 7:00AM
Register-ScheduledTask -TaskName "HOAi-ActionReview-Daily" -Action $action -Trigger $trigger
```

### Add a New Company
No config change needed — just use the `--company` flag:
```bash
python action-review/fetch-action-review.py --company "New Company Name"
```
The slug is auto-derived. Add a mapping to `FOLDER_MAP` in `generate-action-review.js` if the OneDrive folder name differs from the slug.
