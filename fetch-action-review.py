"""Action Item Review Data Fetcher — Promise-First Classification.

Queries Supabase for a single company's call data and classifies each call
into one of seven buckets based on what the agent SAID (promise-first) and
what the caller ASKED for, cross-referenced against whether action items exist:

  confirmed        — Agent promised + follow-up XN exists (2+ action items)
  broken_promise   — Agent promised + NO follow-up XN (only call log) ⚠️ PRIMARY OUTPUT
  silent_success   — No promise but follow-up XN exists (tool worked quietly)
  trust_gap        — Tool invoked but failed + no follow-up XN + no promise
  needs_review     — Intent signal but no tool call + no follow-up XN
  missing_xn       — Caller requested action + NO follow-up XN created
  no_action_needed — No signals, no follow-up XN (informational / transfer / spam)

Usage:
    python action-review/fetch-action-review.py --company "HOA Living"                  # today
    python action-review/fetch-action-review.py --company "HOA Living" --date today     # today
    python action-review/fetch-action-review.py --company "HOA Living" --date yesterday # yesterday
    python action-review/fetch-action-review.py --company "HOA Living" --date 2026-03-16
    python action-review/fetch-action-review.py --company "HOA Living" --start 2025-01-01 --end 2026-03-19
"""

import argparse
import json
import os
import re
import sys
from datetime import datetime, date, timedelta
from decimal import Decimal
from uuid import UUID

# Allow imports from project root
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from supabase.queries import call_logs, proposals
from supabase.queries.management_companies import get_id
from supabase.db import get_cursor


def load_config():
    config_path = os.path.join(os.path.dirname(__file__), 'action-review-config.json')
    with open(config_path, 'r') as f:
        return json.load(f)


def safe_query(fn, *args, **kwargs):
    """Run a query function, returning None on error instead of crashing."""
    try:
        return fn(*args, **kwargs)
    except Exception as e:
        print(f"  WARN: {fn.__module__}.{fn.__name__} failed: {e}")
        return None


def slugify(name):
    """Convert company name to URL-safe slug."""
    return re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')


def day_boundaries(date_str):
    """Parse 'YYYY-MM-DD' into (start_date, end_date, label)."""
    d = date.fromisoformat(date_str)
    start = str(d)
    end = str(d + timedelta(days=1))
    label = d.strftime('%A, %B %d, %Y')
    return start, end, label


def classify_topic(call_title):
    """Classify a call into one of 13 topic categories based on call_title keywords."""
    if not call_title:
        return 'Incomplete / Abandoned'
    t = call_title.lower()
    rules = [
        ('Billing & Financial',     ['billing', 'payment', 'invoice', 'balance', 'dues', 'assessment', 'fee', 'financial']),
        ('Maintenance & Facilities', ['maintenance', 'repair', 'work order', 'landscaping', 'facility', 'facilities']),
        ('Access & Amenities',      ['access', 'gate', 'key', 'fob', 'clubhouse', 'amenity', 'amenities']),
        ('Emergency / After Hours', ['emergency', 'urgent', 'after hour', 'after-hour']),
        ('Documents & Admin',       ['document', 'form', 'certificate', 'statement', 'record', 'admin']),
        ('Violations & Compliance', ['violation', 'compliance', 'fine', 'citation', 'notice']),
        ('Vendor / Third Party',    ['vendor', 'contractor', 'service provider']),
        ('Live Agent Requests',     ['transfer', 'live agent', 'speak to', 'human', 'representative', 'manager']),
        ('Voicemail / Automated',   ['voicemail', 'automated', 'no answer']),
        ('Spam / Wrong Number',     ['spam', 'wrong number', 'solicitation', 'telemarketer']),
        ('Incomplete / Abandoned',  ['incomplete', 'abandoned']),
        ('General Info & Inquiries', ['information', 'inquiry', 'question', 'general']),
    ]
    for topic, keywords in rules:
        if any(kw in t for kw in keywords):
            return topic
    return 'Other Inquiries'


# ── Promise-first helpers ────────────────────────────────────────────────────

def extract_assistant_text(transcript):
    """Extract ASSISTANT-only lines from a transcript string.

    Filters out USER/SYSTEM/FUNCTION lines to avoid false positives
    from homeowner speech or system prompts.
    """
    if not transcript:
        return ''
    return '\n'.join(
        line for line in transcript.split('\n')
        if line.startswith('ASSISTANT:')
    )


def extract_user_text(transcript):
    """Extract USER-only lines from a transcript string."""
    if not transcript:
        return ''
    return '\n'.join(
        line for line in transcript.split('\n')
        if line.startswith('USER:')
    )


def scan_for_caller_requests(user_text, config):
    """Scan USER lines for actionable request patterns.

    Returns list of matched pattern strings.
    """
    patterns = [re.compile(p) for p in config.get('caller_request_patterns', [])]
    return [p.pattern for p in patterns if p.search(user_text)]


def scan_for_promises(text, config):
    """Scan text for promise, intent, and no-action patterns.

    Returns:
        (promise_matches, intent_matches, no_action_matches) — each a list of
        matched pattern strings.
    """
    promise_patterns = [re.compile(p) for p in config.get('promise_patterns', [])]
    intent_patterns = [re.compile(p) for p in config.get('intent_patterns', [])]
    no_action_patterns = [re.compile(p) for p in config.get('no_action_patterns', [])]

    promise_matches = [p.pattern for p in promise_patterns if p.search(text)]
    intent_matches = [p.pattern for p in intent_patterns if p.search(text)]
    no_action_matches = [p.pattern for p in no_action_patterns if p.search(text)]

    return promise_matches, intent_matches, no_action_matches


def _extract_sentence(text, match):
    """Extract the ASSISTANT sentence containing a regex match."""
    for line in text.split('\n'):
        if match.group() in line:
            return line.replace('ASSISTANT:', '').strip()
    return match.group()


def fetch_transcripts_bulk(company_name, start_date, end_date):
    """Bulk-fetch transcripts using call_logs.get_transcripts().

    Paginates through date windows until all transcripts are fetched.
    Returns {call_id_str: transcript_text} dict.
    """
    cache = {}
    page_start = start_date
    page_num = 0
    PAGE_SIZE = 500

    while True:
        page_num += 1
        rows = safe_query(call_logs.get_transcripts, company_name, page_start, end_date, limit=PAGE_SIZE)
        if not rows:
            break

        new_count = 0
        for row in rows:
            cid = str(row['id'])
            if cid not in cache:
                cache[cid] = row.get('transcript') or ''
                new_count += 1

        if page_num > 1:
            print(f"      Page {page_num}: {new_count} new transcripts")

        # Done if this page was less than full
        if len(rows) < PAGE_SIZE:
            break

        # Advance window to latest start_time in this batch
        latest = max(r.get('start_time') for r in rows if r.get('start_time'))
        if not latest:
            break
        page_start = latest.strftime('%Y-%m-%d') if hasattr(latest, 'strftime') else str(latest)[:10]

    print(f"      Transcripts cached: {len(cache)}")
    return cache


# ── XN Enrichment (proposal metadata) ────────────────────────────────────────

def enrich_xn_metadata(classified, company_name):
    """Batch-fetch XN details from tool call results in the message table.

    The createVantacaActionItemSmart tool response (in message.parts JSONB)
    contains actionItemId, typeDescr, stepDescr, assignedName, and descr.
    We fetch all tool results for the date range and build a lookup by
    actionItemId, then attach to each call.
    """
    # Collect call IDs that have follow-up XNs
    calls_with_xns = [e for e in classified
                      if len(e.get('created_action_item_ids') or []) >= 2]

    if not calls_with_xns:
        print("      XN enrichment: no follow-up XN IDs to enrich")
        return

    mc_id = safe_query(get_id, company_name)
    if not mc_id:
        print("      WARN: XN enrichment skipped — could not resolve management_company_id")
        return

    # Find date range from classified calls
    dates = [e['start_time'] for e in classified if e.get('start_time')]
    if not dates:
        return
    date_strs = []
    for d in dates:
        if hasattr(d, 'strftime'):
            date_strs.append(d.strftime('%Y-%m-%d'))
        else:
            date_strs.append(str(d)[:10])
    min_date = min(date_strs)
    max_date = str(date.fromisoformat(max(date_strs)) + timedelta(days=1))

    print(f"      XN enrichment: fetching tool results for {len(calls_with_xns)} calls...")

    # Fetch all createVantacaActionItemSmart results for the date range
    # assistant role = has the result; function role = has the call
    sql = """
        SELECT c.id AS call_id, m.parts::text AS parts_text
        FROM call_logs c
        JOIN message m ON m.chat_id = c.id
        WHERE c.management_company_id = %s
          AND c.created_at >= %s AND c.created_at < %s
          AND m.name = 'createVantacaActionItemSmart'
          AND m.role = 'assistant'
    """
    # Build lookup: actionItemId -> {xn details}
    xn_metadata = {}  # xn_id_str -> dict
    try:
        with get_cursor() as cur:
            cur.execute("SET statement_timeout = '30s'")
            cur.execute(sql, (mc_id, min_date, max_date))
            rows = cur.fetchall()
            for row in rows:
                try:
                    parts = json.loads(row['parts_text'])
                except (json.JSONDecodeError, TypeError):
                    continue
                for p in parts:
                    if not isinstance(p, dict):
                        continue
                    inv = p.get('toolInvocation', {})
                    if not isinstance(inv, dict) or inv.get('state') != 'result':
                        continue
                    result = inv.get('result')
                    if isinstance(result, str):
                        try:
                            result = json.loads(result)
                        except (json.JSONDecodeError, TypeError):
                            continue
                    if not isinstance(result, dict):
                        continue
                    ai = result.get('actionItem', {})
                    if not isinstance(ai, dict):
                        continue
                    xn_id = ai.get('actionItemId')
                    if xn_id:
                        xn_metadata[str(xn_id)] = {
                            'xn_type': ai.get('typeDescr') or None,
                            'xn_step': ai.get('stepDescr') or None,
                            'xn_assigned': ai.get('assignedName') or None,
                            'xn_description': ai.get('descr') or None,
                        }
            print(f"      Fetched {len(rows)} tool results, extracted {len(xn_metadata)} XN records")
    except Exception as e:
        print(f"      WARN: XN enrichment query failed: {e}")
        return

    # Attach metadata to each call entry
    # Match ALL IDs against tool results (array order isn't reliable —
    # the auto-created call log isn't always at index 0)
    enriched_count = 0
    for entry in classified:
        ids = entry.get('created_action_item_ids') or []
        if not ids:
            continue
        xn_details = []
        for xn_id in ids:
            meta = xn_metadata.get(str(xn_id))
            if meta:
                xn_details.append({**meta, 'xn_id': xn_id})
        if xn_details:
            entry['xn_enrichment'] = xn_details
            enriched_count += 1

    print(f"      XN enrichment: {enriched_count} calls enriched")


# ── Core classification (promise-first) ──────────────────────────────────────

def classify_calls(all_calls, tool_results, config, transcript_cache=None):
    """Classify each call into one of seven buckets using a 4-layer decision tree.

    Every call gets exactly 1 auto-created "call log (HOAi)" action item.
    has_followup_items (2+ XNs) means the agent created real work beyond the call log.

    4-Layer Priority:
      Layer 1 (Promise): confirmed | broken_promise — what the agent SAID
      Layer 2 (Tool):    silent_success | trust_gap  — what the agent DID
      Layer 3 (Signal):  needs_review | missing_xn   — what SHOULD have happened
      Layer 4 (Fallback): silent_success | no_action_needed
    """
    if transcript_cache is None:
        transcript_cache = {}

    # Build lookup: call_id -> list of tool invocations
    tool_by_call = {}
    for tr in (tool_results or []):
        cid = str(tr['call_id'])
        if cid not in tool_by_call:
            tool_by_call[cid] = []
        tool_by_call[cid].append(tr)

    classified = []
    counts = {
        'confirmed': 0, 'silent_success': 0, 'broken_promise': 0,
        'trust_gap': 0, 'needs_review': 0, 'missing_xn': 0, 'no_action_needed': 0,
    }

    promise_analysis_enabled = config.get('promise_analysis', {}).get('enabled', True)
    use_transcript = config.get('promise_analysis', {}).get('source', 'transcript') == 'transcript'

    for call in all_calls:
        call_id = str(call['id'])
        action_ids = call.get('created_action_item_ids') or []
        has_followup_items = len(action_ids) >= 2  # 1 XN = call log only; 2+ = real work
        is_transfer = call.get('ended_reason') == 'assistant-forwarded-call'
        tool_invocations = tool_by_call.get(call_id, [])
        has_tool_call = len(tool_invocations) > 0

        # Determine text to scan for promises
        scan_text = ''
        text_source = 'none'
        if promise_analysis_enabled and use_transcript and call_id in transcript_cache:
            raw_transcript = transcript_cache[call_id]
            scan_text = extract_assistant_text(raw_transcript)
            text_source = 'transcript'

        # Fallback to summary if no transcript or empty assistant text
        if not scan_text:
            summary_text = call.get('call_summary') or ''
            title_text = call.get('call_title') or ''
            scan_text = f"{summary_text} {title_text}"
            if text_source == 'none':
                text_source = 'summary'

        # Scan for patterns
        promise_matches, intent_matches, no_action_matches = scan_for_promises(scan_text, config)
        has_promise = len(promise_matches) > 0
        has_intent = len(intent_matches) > 0

        # Also check error patterns
        error_patterns = [re.compile(p) for p in config.get('error_patterns', [])]
        error_matches = [p.pattern for p in error_patterns if p.search(scan_text)]

        # Scan USER lines for caller requests (missing_xn detection)
        user_text = ''
        if call_id in transcript_cache:
            user_text = extract_user_text(transcript_cache[call_id])
        caller_request_matches = scan_for_caller_requests(user_text, config)

        # Filter out speak/talk-only matches on transferred calls — these are
        # transfer requests, not actionable items the agent should have created.
        # caller_request_matches contains pattern strings, so we check for the
        # speak/talk signature in the pattern itself.
        speak_talk_filtered = False
        if is_transfer and caller_request_matches:
            filtered = [m for m in caller_request_matches if '(speak|talk)' not in m]
            if not filtered:
                speak_talk_filtered = True
                caller_request_matches = []

        # Fallback: scan call_title + call_summary for caller requests when
        # USER transcript text produced no matches (catches cases where the
        # caller's intent is only captured in the AI-generated metadata).
        # Skip fallback if matches were intentionally cleared by speak/talk filter.
        if not caller_request_matches and not speak_talk_filtered:
            title_text = call.get('call_title') or ''
            summary_text = call.get('call_summary') or ''
            fallback_text = f"{title_text} {summary_text}"
            fallback_patterns = [re.compile(p) for p in config.get('caller_request_patterns', [])]
            caller_request_matches = [p.pattern for p in fallback_patterns if p.search(fallback_text)]
            if caller_request_matches:
                text_source = text_source + '+title_fallback'

        has_caller_request = len(caller_request_matches) > 0

        # ── 4-Layer Decision Tree ──

        # Layer 1: Promise-based (what the agent SAID — highest priority)
        if has_promise and has_followup_items:
            classification = 'confirmed'
        elif has_promise and not has_followup_items:
            classification = 'broken_promise'

        # Layer 2: Tool-based (what the agent DID)
        elif has_tool_call and has_followup_items:
            classification = 'silent_success'
        elif has_tool_call and not has_followup_items:
            classification = 'trust_gap'

        # Layer 3: Signal-based (what SHOULD have happened)
        elif has_intent and not has_followup_items:
            classification = 'needs_review'
        elif has_caller_request and not has_followup_items:
            classification = 'missing_xn'

        # Layer 4: Fallback
        elif has_followup_items:
            classification = 'silent_success'
        else:
            classification = 'no_action_needed'

        counts[classification] += 1

        # Extract exact agent quote from transcript for the first matching promise
        promise_quote = None
        if promise_matches and scan_text:
            for p_str in promise_matches:
                m = re.search(p_str, scan_text, re.IGNORECASE)
                if m:
                    promise_quote = _extract_sentence(scan_text, m)
                    break

        entry = {
            'call_id': call_id,
            'start_time': call.get('start_time'),
            'customer_name': call.get('customer_name'),
            'customer_phone_number': call.get('customer_phone_number'),
            'call_title': call.get('call_title'),
            'call_summary': call.get('call_summary'),
            'topic': classify_topic(call.get('call_title')),
            'ended_reason': call.get('ended_reason'),
            'new_resolution_status': call.get('new_resolution_status'),
            'csat_value': call.get('csat_value'),
            'duration_seconds': None,
            'created_action_item_ids': action_ids,
            'recording_url': call.get('recording_url'),
            'classification': classification,
            'text_source': text_source,
            'xn_count': len(action_ids),
            'has_followup_items': has_followup_items,
            'is_transfer': is_transfer,
            'tool_invocations': [{
                'tool_name': t.get('tool_name'),
                'call_has_followup_items': t.get('call_has_followup_items'),
                'tool_call_time': t.get('tool_call_time'),
            } for t in tool_invocations],
            'intent_signals': intent_matches,
            'error_signals': error_matches,
            'promise_signals': promise_matches,
            'promise_quote': promise_quote,
            'caller_request_signals': caller_request_matches,
        }

        # Compute duration from start/end if available
        start = call.get('start_time')
        end = call.get('end_time')
        if start and end:
            try:
                delta = end - start
                entry['duration_seconds'] = int(delta.total_seconds())
            except Exception:
                pass

        classified.append(entry)

    return classified, counts


def reclassify_tier1(classified, counts, config, transcript_cache):
    """Tier 1: Re-run regex patterns against full transcripts for ambiguous calls.

    Targets no_action_needed calls (the safety-net bucket) — if we find promise
    or intent language in the transcript, upgrade them.
    """
    target = set(config.get('transcript_reclassification', {}).get('target_classifications', []))
    candidates = [c for c in classified if c['classification'] in target]
    if not candidates:
        print(f"      No candidates for transcript reclassification (0 in {target})")
        return

    promise_patterns = [re.compile(p) for p in config.get('promise_patterns', [])]
    intent_patterns = [re.compile(p) for p in config.get('intent_patterns', [])]
    caller_request_patterns = [re.compile(p) for p in config.get('caller_request_patterns', [])]

    # Batch-fetch transcripts for candidates not already in cache
    uncached_ids = [c['call_id'] for c in candidates if c['call_id'] not in transcript_cache]
    if uncached_ids:
        for i in range(0, len(uncached_ids), 10):
            chunk = uncached_ids[i:i+10]
            rows = safe_query(call_logs.get_transcripts_by_ids, chunk)
            if rows:
                for row in rows:
                    cid = str(row['id'])
                    transcript_cache[cid] = row.get('transcript') or ''

    reclassified = 0
    for entry in candidates:
        transcript = transcript_cache.get(entry['call_id'], '')
        if not transcript:
            continue

        assistant_text = extract_assistant_text(transcript)
        user_text = extract_user_text(transcript)

        t_promise = [p.pattern for p in promise_patterns if p.search(assistant_text)] if assistant_text else []
        t_intent = [p.pattern for p in intent_patterns if p.search(assistant_text)] if assistant_text else []
        t_caller_requests = [p.pattern for p in caller_request_patterns if p.search(user_text)] if user_text else []

        # Apply speak/talk filter on transferred calls (mirrors classify_calls)
        speak_talk_filtered = False
        if entry.get('is_transfer') and t_caller_requests:
            filtered = [m for m in t_caller_requests if '(speak|talk)' not in m]
            if not filtered:
                speak_talk_filtered = True
                t_caller_requests = []

        # Title/summary fallback when no caller request matches (mirrors classify_calls)
        # Skip fallback if matches were intentionally cleared by speak/talk filter
        if not t_caller_requests and not speak_talk_filtered:
            title_text = entry.get('call_title') or ''
            summary_text = entry.get('call_summary') or ''
            fallback_text = f"{title_text} {summary_text}"
            t_caller_requests = [p.pattern for p in caller_request_patterns if p.search(fallback_text)]

        old_cls = entry['classification']
        new_cls = old_cls

        if old_cls == 'no_action_needed' and t_promise:
            new_cls = 'broken_promise'
        elif old_cls == 'no_action_needed' and t_intent:
            new_cls = 'needs_review'
        elif old_cls == 'no_action_needed' and t_caller_requests:
            new_cls = 'missing_xn'
        elif old_cls == 'needs_review' and t_promise:
            new_cls = 'broken_promise'

        if new_cls != old_cls:
            entry['original_classification'] = old_cls
            entry['classification'] = new_cls
            entry['reclassified_by'] = 'transcript_regex'
            counts[old_cls] -= 1
            counts[new_cls] += 1
            reclassified += 1

        if t_promise:
            entry['transcript_promise_signals'] = t_promise
        if t_intent:
            entry['transcript_intent_signals'] = t_intent
        if t_caller_requests:
            entry['transcript_caller_request_signals'] = t_caller_requests

    print(f"      Tier 1: {reclassified} call(s) reclassified out of {len(candidates)} candidates")


def reclassify_tier2(classified, counts, config, transcript_cache):
    """Tier 2: Send remaining ambiguous calls to Claude for semantic classification."""
    candidates = [c for c in classified if c['classification'] == 'no_action_needed']
    if not candidates:
        print("      Tier 2: No remaining no_action_needed calls to analyze")
        return

    try:
        import anthropic
    except ImportError:
        print("      Tier 2: anthropic package not installed — skipping (pip install anthropic)")
        return

    llm_config = config.get('llm', {})
    model = llm_config.get('model', 'claude-sonnet-4-20250514')
    max_tokens = llm_config.get('max_tokens', 200)
    temperature = llm_config.get('temperature', 0)

    client = anthropic.Anthropic()

    # Fetch any missing transcripts
    missing_ids = [c['call_id'] for c in candidates if c['call_id'] not in transcript_cache]
    if missing_ids:
        for i in range(0, len(missing_ids), 10):
            chunk = missing_ids[i:i+10]
            rows = safe_query(call_logs.get_transcripts_by_ids, chunk)
            if rows:
                for row in rows:
                    transcript_cache[str(row['id'])] = row.get('transcript') or ''

    prompt_template = """You are reviewing a phone call transcript between an AI assistant and a homeowner at an HOA management company.

Determine whether the AI agent should have created an action item (work order, task, violation report, etc.) during this call.

Answer with JSON only:
{{
  "action_discussed": true/false,
  "agent_claimed_to_create": true/false,
  "suggested_classification": "broken_promise" | "needs_review" | "no_action_needed",
  "reasoning": "one sentence"
}}

Rules:
- "broken_promise": agent told the caller it created/submitted an item, but none exists
- "needs_review": an action item should have been created based on the conversation, but agent didn't claim to
- "no_action_needed": no action item was warranted (general info, spam, transferred, etc.)

Transcript:
{transcript_text}"""

    reclassified = 0
    for entry in candidates:
        transcript = transcript_cache.get(entry['call_id'], '')
        if not transcript:
            continue

        try:
            response = client.messages.create(
                model=model,
                max_tokens=max_tokens,
                temperature=temperature,
                messages=[{
                    'role': 'user',
                    'content': prompt_template.format(transcript_text=transcript)
                }]
            )
            raw = response.content[0].text.strip()
            if raw.startswith('```'):
                raw = raw.split('\n', 1)[1] if '\n' in raw else raw[3:]
                if raw.endswith('```'):
                    raw = raw[:-3]
                raw = raw.strip()

            result = json.loads(raw)
            suggested = result.get('suggested_classification', 'no_action_needed')
            reasoning = result.get('reasoning', '')

            if suggested in ('broken_promise', 'needs_review') and suggested != entry['classification']:
                old_cls = entry['classification']
                entry['original_classification'] = entry.get('original_classification', old_cls)
                entry['classification'] = suggested
                entry['reclassified_by'] = 'llm'
                counts[old_cls] -= 1
                counts[suggested] += 1
                reclassified += 1

            entry['llm_reasoning'] = reasoning

        except Exception as e:
            print(f"      Tier 2: LLM call failed for {entry['call_id']}: {e}")
            continue

    print(f"      Tier 2: {reclassified} call(s) reclassified out of {len(candidates)} candidates")


def compute_tool_reliability(tool_results):
    """Compute per-tool success/failure counts."""
    if not tool_results:
        return []
    tools = {}
    for tr in tool_results:
        name = tr.get('tool_name') or 'unknown'
        if name not in tools:
            tools[name] = {'tool_name': name, 'attempts': 0, 'successes': 0, 'failures': 0}
        tools[name]['attempts'] += 1
        if tr.get('call_has_followup_items'):
            tools[name]['successes'] += 1
        else:
            tools[name]['failures'] += 1
    result = list(tools.values())
    for t in result:
        t['failure_rate_pct'] = round(100.0 * t['failures'] / t['attempts'], 1) if t['attempts'] else 0
    return result


def fetch_trend_7d(company_name, end_date_str, config):
    """Fetch daily trust gap counts for trailing 7 days."""
    end_d = date.fromisoformat(end_date_str)
    trend = []

    for i in range(6, -1, -1):
        d = end_d - timedelta(days=i)
        start = str(d)
        end = str(d + timedelta(days=1))

        calls = safe_query(call_logs.get_calls, company_name, start, end)
        tool_results = safe_query(call_logs.get_tool_call_results, company_name, start, end)

        if calls is None:
            trend.append({'date': start, 'total': 0, 'trust_gaps': 0, 'broken_promises': 0,
                          'missing_xn': 0, 'trust_gap_pct': 0, 'promise_fulfillment_pct': 100})
            continue

        _, counts = classify_calls(calls, tool_results or [], config)
        total = len(calls)
        tg = counts.get('trust_gap', 0)
        bp = counts.get('broken_promise', 0)
        confirmed = counts.get('confirmed', 0)
        promises_made = confirmed + bp
        fulfillment_pct = round(100.0 * confirmed / promises_made, 1) if promises_made else 100

        trend.append({
            'date': start,
            'total': total,
            'confirmed': counts.get('confirmed', 0),
            'silent_success': counts.get('silent_success', 0),
            'trust_gaps': tg,
            'broken_promises': bp,
            'needs_review': counts.get('needs_review', 0),
            'missing_xn': counts.get('missing_xn', 0),
            'no_action_needed': counts.get('no_action_needed', 0),
            'trust_gap_pct': round(100.0 * tg / total, 1) if total else 0,
            'promise_fulfillment_pct': fulfillment_pct,
        })

    return trend


def build_daily_trend(all_calls, tool_results, config, transcript_cache=None):
    """Build daily trend from pre-fetched calls (used in range mode)."""
    from collections import defaultdict

    calls_by_date = defaultdict(list)
    tools_by_date = defaultdict(list)

    for call in all_calls:
        d = call.get('created_at') or call.get('start_time')
        if d:
            day_str = d.strftime('%Y-%m-%d') if hasattr(d, 'strftime') else str(d)[:10]
            calls_by_date[day_str].append(call)

    call_date_lookup = {}
    for call in all_calls:
        d = call.get('created_at') or call.get('start_time')
        if d:
            day_str = d.strftime('%Y-%m-%d') if hasattr(d, 'strftime') else str(d)[:10]
            call_date_lookup[str(call['id'])] = day_str

    for tr in (tool_results or []):
        cid = str(tr['call_id'])
        day_str = call_date_lookup.get(cid)
        if day_str:
            tools_by_date[day_str].append(tr)

    # Build per-day transcript sub-caches
    transcript_by_date = defaultdict(dict)
    if transcript_cache:
        for cid, text in transcript_cache.items():
            day_str = call_date_lookup.get(cid)
            if day_str:
                transcript_by_date[day_str][cid] = text

    trend = []
    for day_str in sorted(calls_by_date.keys()):
        day_calls = calls_by_date[day_str]
        day_tools = tools_by_date.get(day_str, [])
        day_transcripts = transcript_by_date.get(day_str, {})
        _, counts = classify_calls(day_calls, day_tools, config, day_transcripts)
        total = len(day_calls)
        tg = counts.get('trust_gap', 0)
        bp = counts.get('broken_promise', 0)
        nr = counts.get('needs_review', 0)
        mx = counts.get('missing_xn', 0)
        confirmed = counts.get('confirmed', 0)
        ss = counts.get('silent_success', 0)
        na = counts.get('no_action_needed', 0)
        promises_made = confirmed + bp
        fulfillment_pct = round(100.0 * confirmed / promises_made, 1) if promises_made else 100

        trend.append({
            'date': day_str,
            'total': total,
            'confirmed': confirmed,
            'silent_success': ss,
            'trust_gaps': tg,
            'broken_promises': bp,
            'needs_review': nr,
            'missing_xn': mx,
            'no_action_needed': na,
            'trust_gap_pct': round(100.0 * tg / total, 1) if total else 0,
            'promise_fulfillment_pct': fulfillment_pct,
        })

    return trend


def fetch_review_data_range(company_name, start_date, end_date, config):
    """Fetch action review data for a company across a date range."""
    print(f"\n  Fetching data for: {company_name} ({start_date} to {end_date})")

    # 1. All calls for the range
    print("    [1/4] All calls...")
    all_calls = safe_query(call_logs.get_calls, company_name, start_date, end_date)
    if all_calls is None:
        all_calls = []

    # 2. Tool call results for the range
    print("    [2/4] Tool call results...")
    tool_results = safe_query(call_logs.get_tool_call_results, company_name, start_date, end_date)
    if tool_results is None:
        tool_results = []

    # 3. Bulk transcript fetch (new step)
    print(f"    [3/4] Bulk transcript fetch ({len(all_calls)} calls)...")
    transcript_cache = {}
    if config.get('promise_analysis', {}).get('enabled', True):
        transcript_cache = fetch_transcripts_bulk(company_name, start_date, end_date)
        coverage = len(transcript_cache)
        pct_coverage = round(100.0 * coverage / len(all_calls), 1) if all_calls else 0
        print(f"      Transcripts fetched: {coverage}/{len(all_calls)} ({pct_coverage}%)")

    # 4. AI completions for the range
    print("    [4/4] AI completions...")
    ai_completions = safe_query(proposals.get_summary, company_name, start_date, end_date)

    # Classify all calls (with transcript cache)
    print(f"    Classifying {len(all_calls)} calls (promise-first)...")
    classified, counts = classify_calls(all_calls, tool_results, config, transcript_cache)

    # Tier 1: transcript reclassification for safety-net bucket
    if config.get('transcript_reclassification', {}).get('enabled', False):
        print("    Transcript analysis (Tier 1)...")
        reclassify_tier1(classified, counts, config, transcript_cache)

    # Tier 2: LLM (optional)
    if config.get('llm', {}).get('enabled', False):
        print("    LLM analysis (Tier 2)...")
        reclassify_tier2(classified, counts, config, transcript_cache)

    # XN enrichment: pull proposal metadata for follow-up XN IDs
    print("    XN enrichment...")
    enrich_xn_metadata(classified, company_name)

    # Build daily trend from pre-fetched data
    print("    Building daily trend...")
    daily_trend = build_daily_trend(all_calls, tool_results, config, transcript_cache)

    # Tool reliability
    tool_reliability = compute_tool_reliability(tool_results)

    # Summary stats
    total = len(all_calls)
    trust_gap_pct = round(100.0 * counts['trust_gap'] / total, 1) if total else 0
    tool_attempts = len(tool_results)
    tool_failures = sum(1 for t in tool_results if not t.get('call_has_followup_items'))
    tool_failure_pct = round(100.0 * tool_failures / tool_attempts, 1) if tool_attempts else 0

    # Promise metrics
    promise_made_count = counts['confirmed'] + counts['broken_promise']
    promise_fulfillment_rate = round(100.0 * counts['confirmed'] / promise_made_count, 1) if promise_made_count else 100
    transcript_coverage_pct = round(100.0 * len(transcript_cache) / total, 1) if total else 0

    trust_gap_calls = [c for c in classified if c['classification'] == 'trust_gap']
    needs_review_calls = [c for c in classified if c['classification'] == 'needs_review']
    broken_promise_calls = [c for c in classified if c['classification'] == 'broken_promise']
    silent_success_calls = [c for c in classified if c['classification'] == 'silent_success']
    missing_xn_calls = [c for c in classified if c['classification'] == 'missing_xn']
    no_action_calls = [c for c in classified if c['classification'] == 'no_action_needed']

    # Date range label
    start_d = date.fromisoformat(start_date)
    end_d = date.fromisoformat(end_date) - timedelta(days=1)
    label = f"{start_d.strftime('%B %d, %Y')} – {end_d.strftime('%B %d, %Y')}"
    num_days = len(daily_trend)

    payload = {
        'company_name': company_name,
        'company_slug': slugify(company_name),
        'review_date': f"{start_date}_to_{end_date}",
        'review_date_label': label,
        'date_range': {'start': start_date, 'end': end_date, 'days_with_calls': num_days},
        'generated_at': datetime.now().isoformat(),
        'summary': {
            'total_calls': total,
            'confirmed': counts['confirmed'],
            'silent_success': counts['silent_success'],
            'trust_gaps': counts['trust_gap'],
            'broken_promises': counts['broken_promise'],
            'needs_review': counts['needs_review'],
            'missing_xn': counts['missing_xn'],
            'no_action_needed': counts['no_action_needed'],
            'trust_gap_pct': trust_gap_pct,
            'tool_attempts': tool_attempts,
            'tool_failures': tool_failures,
            'tool_failure_pct': tool_failure_pct,
            'promise_made_count': promise_made_count,
            'promise_fulfillment_rate': promise_fulfillment_rate,
            'transcript_coverage_pct': transcript_coverage_pct,
            'reclassified_count': sum(1 for c in classified if c.get('reclassified_by')),
        },
        'calls': classified,
        'trust_gap_calls': trust_gap_calls,
        'needs_review_calls': needs_review_calls,
        'broken_promise_calls': broken_promise_calls,
        'silent_success_calls': silent_success_calls,
        'missing_xn_calls': missing_xn_calls,
        'no_action_calls': no_action_calls,
        'trend_7d': daily_trend,
        'tool_reliability': tool_reliability,
        'ai_completions': ai_completions,
        'benchmarks': config.get('benchmarks', {}),
    }

    return payload


def fetch_review_data(company_name, date_str, config):
    """Fetch all action review data for a single company and date."""
    print(f"\n  Fetching data for: {company_name} ({date_str})")
    start, end, label = day_boundaries(date_str)

    # 1. All calls for the day
    print("    [1/6] All calls...")
    all_calls = safe_query(call_logs.get_calls, company_name, start, end)
    if all_calls is None:
        all_calls = []

    # 2. Tool call results
    print("    [2/6] Tool call results...")
    tool_results = safe_query(call_logs.get_tool_call_results, company_name, start, end)
    if tool_results is None:
        tool_results = []

    # 3. Bulk transcript fetch
    print(f"    [3/6] Bulk transcript fetch ({len(all_calls)} calls)...")
    transcript_cache = {}
    if config.get('promise_analysis', {}).get('enabled', True):
        transcript_cache = fetch_transcripts_bulk(company_name, start, end)
        coverage = len(transcript_cache)
        pct_coverage = round(100.0 * coverage / len(all_calls), 1) if all_calls else 0
        print(f"      Transcripts fetched: {coverage}/{len(all_calls)} ({pct_coverage}%)")

    # 4. AI completions
    print("    [4/6] AI completions...")
    ai_completions = safe_query(proposals.get_summary, company_name, start, end)

    # 5. 7-day trend
    print("    [5/6] 7-day trend...")
    trend_7d = fetch_trend_7d(company_name, date_str, config)

    # 6. Classify calls (promise-first)
    print("    [6/6] Classifying calls (promise-first)...")
    classified, counts = classify_calls(all_calls, tool_results, config, transcript_cache)

    # Tier 1: transcript reclassification
    if config.get('transcript_reclassification', {}).get('enabled', False):
        print("    Transcript analysis (Tier 1)...")
        reclassify_tier1(classified, counts, config, transcript_cache)

    # Tier 2: LLM (optional)
    if config.get('llm', {}).get('enabled', False):
        print("    LLM analysis (Tier 2)...")
        reclassify_tier2(classified, counts, config, transcript_cache)

    # XN enrichment: pull proposal metadata for follow-up XN IDs
    print("    XN enrichment...")
    enrich_xn_metadata(classified, company_name)

    # Tool reliability
    tool_reliability = compute_tool_reliability(tool_results)

    # Summary stats
    total = len(all_calls)
    trust_gap_pct = round(100.0 * counts['trust_gap'] / total, 1) if total else 0
    tool_attempts = len(tool_results)
    tool_failures = sum(1 for t in tool_results if not t.get('call_has_followup_items'))
    tool_failure_pct = round(100.0 * tool_failures / tool_attempts, 1) if tool_attempts else 0

    # Promise metrics
    promise_made_count = counts['confirmed'] + counts['broken_promise']
    promise_fulfillment_rate = round(100.0 * counts['confirmed'] / promise_made_count, 1) if promise_made_count else 100
    transcript_coverage_pct = round(100.0 * len(transcript_cache) / total, 1) if total else 0

    trust_gap_calls = [c for c in classified if c['classification'] == 'trust_gap']
    needs_review_calls = [c for c in classified if c['classification'] == 'needs_review']
    broken_promise_calls = [c for c in classified if c['classification'] == 'broken_promise']
    silent_success_calls = [c for c in classified if c['classification'] == 'silent_success']
    missing_xn_calls = [c for c in classified if c['classification'] == 'missing_xn']
    no_action_calls = [c for c in classified if c['classification'] == 'no_action_needed']

    payload = {
        'company_name': company_name,
        'company_slug': slugify(company_name),
        'review_date': date_str,
        'review_date_label': label,
        'generated_at': datetime.now().isoformat(),
        'summary': {
            'total_calls': total,
            'confirmed': counts['confirmed'],
            'silent_success': counts['silent_success'],
            'trust_gaps': counts['trust_gap'],
            'broken_promises': counts['broken_promise'],
            'needs_review': counts['needs_review'],
            'missing_xn': counts['missing_xn'],
            'no_action_needed': counts['no_action_needed'],
            'trust_gap_pct': trust_gap_pct,
            'tool_attempts': tool_attempts,
            'tool_failures': tool_failures,
            'tool_failure_pct': tool_failure_pct,
            'promise_made_count': promise_made_count,
            'promise_fulfillment_rate': promise_fulfillment_rate,
            'transcript_coverage_pct': transcript_coverage_pct,
            'reclassified_count': sum(1 for c in classified if c.get('reclassified_by')),
        },
        'calls': classified,
        'trust_gap_calls': trust_gap_calls,
        'needs_review_calls': needs_review_calls,
        'broken_promise_calls': broken_promise_calls,
        'silent_success_calls': silent_success_calls,
        'missing_xn_calls': missing_xn_calls,
        'no_action_calls': no_action_calls,
        'trend_7d': trend_7d,
        'tool_reliability': tool_reliability,
        'ai_completions': ai_completions,
        'benchmarks': config.get('benchmarks', {}),
    }

    return payload


def serialize(obj):
    """Recursively convert dates, Decimals, UUIDs to JSON-safe types."""
    if isinstance(obj, dict):
        return {k: serialize(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [serialize(v) for v in obj]
    if isinstance(obj, (date, datetime)):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, UUID):
        return str(obj)
    return obj


def resolve_date_keyword(val):
    """Convert 'today'/'yesterday' to YYYY-MM-DD string."""
    if not val:
        return None
    low = val.lower()
    if low == 'today':
        return date.today().strftime('%Y-%m-%d')
    elif low == 'yesterday':
        return (date.today() - timedelta(days=1)).strftime('%Y-%m-%d')
    return val


def main():
    parser = argparse.ArgumentParser(description='Fetch action item review data from Supabase')
    parser.add_argument('--company', type=str, help='Company name (e.g. "HOA Living")')
    parser.add_argument('--date', type=str, help='Date: YYYY-MM-DD, "today", or "yesterday" (default: today)')
    parser.add_argument('--start', type=str, help='Range start: YYYY-MM-DD or "today"/"yesterday"')
    parser.add_argument('--end', type=str, help='Range end: YYYY-MM-DD or "today"/"yesterday" (default: today)')
    args = parser.parse_args()

    config = load_config()

    company = args.company or config.get('default_company')
    if not company:
        parser.error('--company is required (or set default_company in config)')

    data_dir = os.path.join(os.path.dirname(__file__), 'data')
    os.makedirs(data_dir, exist_ok=True)
    slug = slugify(company)

    # --- Range mode (--start/--end) ---
    if args.start:
        start_str = resolve_date_keyword(args.start)
        end_str = resolve_date_keyword(args.end) or date.today().strftime('%Y-%m-%d')
        end_d = date.fromisoformat(end_str) + timedelta(days=1)
        end_exclusive = str(end_d)

        print(f"[fetch-action-review] Processing {company} range: {start_str} to {end_str}")

        try:
            payload = fetch_review_data_range(company, start_str, end_exclusive, config)
            payload = serialize(payload)

            out_path = os.path.join(data_dir, f"{slug}_action-review_{start_str}_to_{end_str}.json")
            with open(out_path, 'w') as f:
                json.dump(payload, f, indent=2)

            total = payload.get('summary', {}).get('total_calls', 0)
            bp = payload.get('summary', {}).get('broken_promises', 0)
            pfr = payload.get('summary', {}).get('promise_fulfillment_rate', 100)
            size_kb = os.path.getsize(out_path) / 1024
            print(f"    Output: {out_path} ({size_kb:.1f} KB, {total} calls, {bp} broken promises, {pfr}% fulfillment)")
        except Exception as e:
            print(f"  ERROR processing {company}: {e}")
            import traceback; traceback.print_exc()
            sys.exit(1)

        print("\n[fetch-action-review] Done.")
        return

    # --- Single date mode (default) ---
    args.date = resolve_date_keyword(args.date) or date.today().strftime('%Y-%m-%d')

    print(f"[fetch-action-review] Processing {company} for {args.date}")

    try:
        payload = fetch_review_data(company, args.date, config)
        payload = serialize(payload)

        out_path = os.path.join(data_dir, f"{slug}_action-review_{args.date}.json")
        with open(out_path, 'w') as f:
            json.dump(payload, f, indent=2)

        total = payload.get('summary', {}).get('total_calls', 0)
        bp = payload.get('summary', {}).get('broken_promises', 0)
        pfr = payload.get('summary', {}).get('promise_fulfillment_rate', 100)
        size_kb = os.path.getsize(out_path) / 1024
        print(f"    Output: {out_path} ({size_kb:.1f} KB, {total} calls, {bp} broken promises, {pfr}% fulfillment)")
    except Exception as e:
        print(f"  ERROR processing {company}: {e}")
        import traceback; traceback.print_exc()
        sys.exit(1)

    print("\n[fetch-action-review] Done.")


if __name__ == '__main__':
    main()
