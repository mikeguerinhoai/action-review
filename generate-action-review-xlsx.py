"""Action Item Review — Excel Generator.

Reads the same JSON files from action-review/data/ that the HTML generator uses
and writes a styled .xlsx with clickable recording links.

Sheets:
    1. Summary — Alerts, KPIs, Classification Breakdown, BP by Topic, Tool Reliability, Daily Overview
    2. All Calls — Every call sorted by severity (matches HTML Call Classification Log)
    3–N. Per-day tabs — KPI block at top + call table below (one tab per day with calls)
    N+1. XN Promised, Not Created — filtered to broken_promise only (cross-range)
    N+2. XN Missed — filtered to missing_xn only (cross-range)
    N+3. Needs Attention — trust_gap + needs_review combined (cross-range)

Usage:
    python action-review/generate-action-review-xlsx.py                                         # all JSONs
    python action-review/generate-action-review-xlsx.py action-review/data/hoa-living_*.json    # single
"""

import json
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

try:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
except ImportError:
    print("ERROR: openpyxl not installed. Run: pip install openpyxl")
    sys.exit(1)

# ── Config & Timezone ─────────────────────────────────────────────────────
_CONFIG_PATH = os.path.join(os.path.dirname(__file__), 'action-review-config.json')
_config = {}
if os.path.exists(_CONFIG_PATH):
    with open(_CONFIG_PATH, 'r') as _f:
        _config = json.load(_f)

_DISPLAY_TZ_NAME = _config.get('display_timezone', 'UTC')
_DISPLAY_TZ = ZoneInfo(_DISPLAY_TZ_NAME)
_UTC = ZoneInfo('UTC')

def _to_display_tz(iso_str):
    """Parse a naive-UTC or offset-aware ISO string and return a display-tz-aware datetime."""
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(iso_str.replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_UTC)
        return dt.astimezone(_DISPLAY_TZ)
    except Exception:
        return None

DATA_DIR = os.path.join(os.path.dirname(__file__), 'data')
OUTPUT_ROOT = os.path.join(
    os.environ.get('HOME') or os.environ.get('USERPROFILE', '.'),
    'OneDrive - Vantaca, LLC', 'HOAi - Documents', 'Voice', 'Ad Hoc Analyses'
)

FOLDER_MAP = {
    'hoa-living': 'HOALiving',
    'hoaliving': 'HOALiving',
    'ace-property-management': 'ACE PM',
    'cmgt': 'CMGT',
    'kentuckiana': 'Kentuckiana',
}

# ── Style constants ───────────────────────────────────────────────────────

NAVY = '13294B'
WHITE = 'FFFFFF'
DARK = '111827'
GRAY = '6B7280'
SURFACE = 'F3F4F6'

# Classification colors (match HTML design tokens)
CLS_COLORS = {
    'confirmed':        'DCFCE7',   # green-100
    'silent_success':   'F0FDF4',   # green-50
    'broken_promise':   'FEE2E2',   # red-100
    'trust_gap':        'FECACA',   # red-200
    'needs_review':     'FEF3C7',   # amber-100
    'missing_xn':       'EDE9FE',   # purple-100
    'no_action_needed': 'F1F5F9',   # slate-100
}

HEADER_FILL = PatternFill('solid', fgColor=NAVY)
HEADER_FONT = Font(name='Calibri', bold=True, color=WHITE, size=10)
TITLE_FONT = Font(name='Calibri', bold=True, color=DARK, size=14)
SECTION_FONT = Font(name='Calibri', bold=True, color=NAVY, size=12)
BODY_FONT = Font(name='Calibri', color=DARK, size=10)
MUTED_FONT = Font(name='Calibri', color=GRAY, size=9)
LINK_FONT = Font(name='Calibri', color='2563EB', underline='single', size=10)
TOTAL_FILL = PatternFill('solid', fgColor=SURFACE)
TOTAL_FONT = Font(name='Calibri', bold=True, color=DARK, size=10)
THIN_BORDER = Border(bottom=Side(style='thin', color='E5E7EB'))

FMT_PCT = '0.0"%"'
FMT_NUM = '#,##0'


def _apply_header_row(ws, row, col_count):
    for c in range(1, col_count + 1):
        cell = ws.cell(row=row, column=c)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)


def _auto_width(ws, min_width=10, max_width=40):
    for col in ws.columns:
        max_len = 0
        col_letter = get_column_letter(col[0].column)
        for cell in col:
            if cell.value:
                max_len = max(max_len, len(str(cell.value)))
        ws.column_dimensions[col_letter].width = min(max(max_len + 2, min_width), max_width)


def _fmt_duration(seconds):
    if not seconds:
        return ''
    m, s = divmod(int(seconds), 60)
    return f'{m}:{s:02d}'


def _fmt_time(iso_str):
    if not iso_str:
        return ''
    dt = _to_display_tz(iso_str)
    if dt:
        return dt.strftime('%Y-%m-%d %I:%M %p')
    return str(iso_str)[:16]


def _fmt_xn_ids(ids):
    if not ids:
        return ''
    return ', '.join(str(i) for i in ids)


# ── Helpers ───────────────────────────────────────────────────────────────

def _group_calls_by_date(calls):
    """Group calls by YYYY-MM-DD in display timezone."""
    by_date = defaultdict(list)
    for call in calls:
        st = call.get('start_time', '')
        dt = _to_display_tz(st) if st else None
        day = dt.strftime('%Y-%m-%d') if dt else (str(st)[:10] if st else 'unknown')
        by_date[day].append(call)
    return dict(sorted(by_date.items()))


def _build_trend_lookup(data):
    """Build date→trend dict from trend_7d array."""
    return {t['date']: t for t in data.get('trend_7d', []) if t.get('date')}


def _day_kpis_from_calls(day_calls):
    """Compute day-level KPIs from a list of calls (fallback when trend_7d missing)."""
    total = len(day_calls)
    counts = defaultdict(int)
    for c in day_calls:
        cls = c.get('classification', 'no_action_needed')
        counts[cls] += 1
    promise_made = counts['confirmed'] + counts['broken_promise']
    return {
        'total': total,
        'confirmed': counts['confirmed'],
        'silent_success': counts['silent_success'],
        'broken_promises': counts['broken_promise'],
        'missing_xn': counts['missing_xn'],
        'trust_gaps': counts['trust_gap'],
        'needs_review': counts['needs_review'],
        'no_action_needed': counts['no_action_needed'],
        'promise_fulfillment_pct': round(100 * counts['confirmed'] / promise_made, 1) if promise_made else 100.0,
    }


def _fmt_day_header(day_str):
    """Format YYYY-MM-DD as 'Monday, March 16, 2026'."""
    try:
        dt = datetime.strptime(day_str, '%Y-%m-%d')
        return dt.strftime('%A, %B %d, %Y').replace(' 0', ' ')
    except Exception:
        return day_str


# ── Sheet builders ────────────────────────────────────────────────────────

def _build_summary(wb, data, trend_lookup):
    ws = wb.active
    ws.title = 'Summary'
    ws.sheet_properties.tabColor = NAVY

    summary = data.get('summary', {})
    company = data.get('company_name', 'Unknown')
    date_label = data.get('review_date_label', data.get('review_date', ''))

    # Title
    ws.cell(row=1, column=1, value=f'Action Item Review \u2014 {company}').font = TITLE_FONT
    ws.merge_cells('A1:E1')

    ws.cell(row=2, column=1, value=f'Period: {date_label}').font = MUTED_FONT
    ws.cell(row=3, column=1, value=f'Generated: {data.get("generated_at", "")[:16]}').font = MUTED_FONT

    # ── Alert Banners ──────────────────────────────────────────────
    row = 5
    benchmarks = data.get('benchmarks', {})
    bp_count = summary.get('broken_promises', 0)
    total_calls = summary.get('total_calls', 0)
    bp_pct = (100.0 * bp_count / total_calls) if total_calls else 0
    fulfillment_rate = summary.get('promise_fulfillment_rate', 100)

    bp_critical = bp_pct >= benchmarks.get('broken_promise_critical_pct', 5)
    bp_warn = bp_pct >= benchmarks.get('broken_promise_warn_pct', 3)
    ful_critical = fulfillment_rate < benchmarks.get('promise_fulfillment_critical_pct', 80)
    ful_warn = fulfillment_rate < benchmarks.get('promise_fulfillment_warn_pct', 90)

    ALERT_FILL_CRIT = PatternFill('solid', fgColor='FEE2E2')
    ALERT_FILL_WARN = PatternFill('solid', fgColor='FEF3C7')
    ALERT_FONT_CRIT = Font(name='Calibri', bold=True, color='991B1B', size=10)
    ALERT_FONT_WARN = Font(name='Calibri', bold=True, color='92400E', size=10)

    if bp_critical or bp_warn or ful_critical or ful_warn:
        is_critical = bp_critical or ful_critical
        alert_fill = ALERT_FILL_CRIT if is_critical else ALERT_FILL_WARN
        alert_font = ALERT_FONT_CRIT if is_critical else ALERT_FONT_WARN
        parts = []
        if bp_count > 0:
            parts.append(f'{bp_count} XN promised but not created.')
        if ful_critical or ful_warn:
            parts.append(f'XN fulfillment rate is {fulfillment_rate}%.')
        alert_text = ('CRITICAL: ' if is_critical else 'WARNING: ') + ' '.join(parts)
        cell = ws.cell(row=row, column=1, value=alert_text)
        cell.font = alert_font
        for c in range(1, 8):
            ws.cell(row=row, column=c).fill = alert_fill
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=7)
        row += 1

    missing_xn_count = summary.get('missing_xn', 0)
    if missing_xn_count > 0:
        ALERT_FILL_PURPLE = PatternFill('solid', fgColor='EDE9FE')
        ALERT_FONT_PURPLE = Font(name='Calibri', bold=True, color='6D28D9', size=10)
        alert_text = f'XN MISSED: {missing_xn_count} call{"s" if missing_xn_count > 1 else ""} where the caller stated a need but no XN was created by the agent.'
        cell = ws.cell(row=row, column=1, value=alert_text)
        cell.font = ALERT_FONT_PURPLE
        for c in range(1, 8):
            ws.cell(row=row, column=c).fill = ALERT_FILL_PURPLE
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=7)
        row += 1

    row += 1

    # KPI block
    ws.cell(row=row, column=1, value='Classification Summary').font = SECTION_FONT
    row += 1

    kpis = [
        ('Total Calls', summary.get('total_calls', 0)),
        ('XN Stated', summary.get('promise_made_count', 0)),
        ('XN Promised, Not Created', summary.get('broken_promises', 0)),
        ('XN Missed', summary.get('missing_xn', 0)),
        ('XN Created - Caller Not Informed', summary.get('silent_success', 0)),
        ('XN Failed', summary.get('tool_failures', 0)),
        ('Needs Review', summary.get('needs_review', 0)),
        ('No XN Needed', summary.get('no_action_needed', 0)),
    ]

    for label, value in kpis:
        ws.cell(row=row, column=1, value=label).font = BODY_FONT
        ws.cell(row=row, column=2, value=value).font = Font(name='Calibri', bold=True, color=NAVY, size=11)
        row += 1

    # ── Classification Definitions ───────────────────────────────────
    row += 1
    ws.cell(row=row, column=1, value='Classification Definitions').font = SECTION_FONT
    row += 1

    definitions = [
        ('XN Created', 'Agent told the caller an XN would be created — and it was.'),
        ('XN Created - Caller Not Informed', 'An XN was created, but the agent did not confirm this to the caller.'),
        ('XN Promised, Not Created', 'Agent told the caller an XN would be created — but it was not.'),
        ('XN Failed', 'The agent attempted to create an XN via tool call, but no XN resulted.'),
        ('XN Missed', 'The caller stated a need that warranted an XN, but the agent did not create one.'),
        ('Needs Review', 'Intent language was detected but no tool was invoked — requires human review.'),
        ('No XN Needed', 'Informational call, transfer, or spam — no action item was warranted.'),
    ]
    for label, desc in definitions:
        ws.cell(row=row, column=1, value=label).font = Font(name='Calibri', bold=True, color=DARK, size=10)
        ws.cell(row=row, column=2, value=desc).font = BODY_FONT
        ws.merge_cells(start_row=row, start_column=2, end_row=row, end_column=5)
        row += 1

    # ── Classification Breakdown table ───────────────────────────────
    row += 1
    ws.cell(row=row, column=1, value='Classification Breakdown').font = SECTION_FONT
    row += 1

    cb_headers = ['Classification', 'Count', '% of Total']
    for c, h in enumerate(cb_headers, 1):
        ws.cell(row=row, column=c, value=h)
    _apply_header_row(ws, row, len(cb_headers))
    row += 1

    BUCKET_ORDER = [
        ('confirmed', 'XN Created'),
        ('silent_success', 'XN Created - Caller Not Informed'),
        ('broken_promise', 'XN Promised, Not Created'),
        ('trust_gap', 'XN Failed'),
        ('missing_xn', 'XN Missed'),
        ('needs_review', 'Needs Review'),
        ('no_action_needed', 'No XN Needed'),
    ]
    for key, label in BUCKET_ORDER:
        count = summary.get(key, summary.get(key + 's', 0))
        pct_val = round(100 * count / total_calls, 1) if total_calls else 0
        fill = PatternFill('solid', fgColor=CLS_COLORS.get(key, 'FFFFFF'))
        ws.cell(row=row, column=1, value=label).font = Font(name='Calibri', bold=True, color=DARK, size=10)
        ws.cell(row=row, column=1).fill = fill
        ws.cell(row=row, column=2, value=count).font = BODY_FONT
        ws.cell(row=row, column=2).fill = fill
        ws.cell(row=row, column=3, value=f'{pct_val}%').font = BODY_FONT
        ws.cell(row=row, column=3).fill = fill
        for c in range(1, 4):
            ws.cell(row=row, column=c).border = THIN_BORDER
        row += 1

    # ── XN Promised, Not Created — by Topic ──────────────────────────
    bp_calls = data.get('broken_promise_calls', [])
    if not bp_calls:
        bp_calls = [c for c in data.get('calls', []) if c.get('classification') == 'broken_promise']
    if bp_calls:
        row += 1
        ws.cell(row=row, column=1, value='XN Promised, Not Created \u2014 by Topic').font = SECTION_FONT
        row += 1
        topic_headers = ['Topic', 'Count']
        for c, h in enumerate(topic_headers, 1):
            ws.cell(row=row, column=c, value=h)
        _apply_header_row(ws, row, len(topic_headers))
        row += 1

        topic_counts = defaultdict(int)
        for c in bp_calls:
            topic_counts[c.get('topic', 'Unknown')] += 1
        for topic, count in sorted(topic_counts.items(), key=lambda x: -x[1]):
            ws.cell(row=row, column=1, value=topic).font = BODY_FONT
            ws.cell(row=row, column=2, value=count).font = BODY_FONT
            for c in range(1, 3):
                ws.cell(row=row, column=c).fill = PatternFill('solid', fgColor='FEE2E2')
                ws.cell(row=row, column=c).border = THIN_BORDER
            row += 1

    # ── Tool Reliability ─────────────────────────────────────────────
    tool_data = data.get('tool_reliability', [])
    row += 1
    ws.cell(row=row, column=1, value='Tool Reliability').font = SECTION_FONT
    row += 1

    # Summary KPIs
    tool_attempts = summary.get('tool_attempts', 0)
    tool_failures = summary.get('tool_failures', 0)
    tool_failure_pct = summary.get('tool_failure_pct', 0)
    ws.cell(row=row, column=1, value='Total Attempts').font = BODY_FONT
    ws.cell(row=row, column=2, value=tool_attempts).font = Font(name='Calibri', bold=True, color=NAVY, size=11)
    ws.cell(row=row, column=3, value='Failures').font = BODY_FONT
    ws.cell(row=row, column=4, value=tool_failures).font = Font(
        name='Calibri', bold=True, color='DC2626' if tool_failures > 0 else NAVY, size=11
    )
    ws.cell(row=row, column=5, value='Failure Rate').font = BODY_FONT
    ws.cell(row=row, column=6, value=f'{tool_failure_pct}%').font = Font(name='Calibri', bold=True, color=NAVY, size=11)
    row += 1

    if tool_data:
        row += 1
        tr_headers = ['Tool Name', 'Attempts', 'Successes', 'Failures', 'Failure Rate']
        for c, h in enumerate(tr_headers, 1):
            ws.cell(row=row, column=c, value=h)
        _apply_header_row(ws, row, len(tr_headers))
        row += 1

        for tool in tool_data:
            ws.cell(row=row, column=1, value=tool.get('tool_name', '')).font = BODY_FONT
            ws.cell(row=row, column=2, value=tool.get('attempts', 0)).font = BODY_FONT
            ws.cell(row=row, column=3, value=tool.get('successes', 0)).font = BODY_FONT
            fail_count = tool.get('failures', 0)
            ws.cell(row=row, column=4, value=fail_count).font = Font(
                name='Calibri', color='DC2626' if fail_count > 0 else DARK, size=10
            )
            rate = tool.get('failure_rate_pct', 0)
            rate_cell = ws.cell(row=row, column=5, value=f'{rate}%')
            rate_cell.font = BODY_FONT
            if rate >= 10:
                rate_cell.fill = PatternFill('solid', fgColor='FEE2E2')
            elif rate >= 5:
                rate_cell.fill = PatternFill('solid', fgColor='FEF3C7')
            for c in range(1, 6):
                ws.cell(row=row, column=c).border = THIN_BORDER
            row += 1

    # ── Daily Overview table ──────────────────────────────────────────
    row += 1
    ws.cell(row=row, column=1, value='Daily Overview').font = SECTION_FONT
    row += 1

    day_headers = [
        'Date', 'Total Calls', 'XN Created', 'XN Created - Caller Not Informed',
        'XN Promised, Not Created', 'XN Missed', 'XN Failed', 'Needs Review', 'No XN Needed', 'Fulfillment %',
    ]
    for c, h in enumerate(day_headers, 1):
        ws.cell(row=row, column=c, value=h)
    _apply_header_row(ws, row, len(day_headers))
    row += 1

    # Fulfillment color fills
    GREEN_FILL = PatternFill('solid', fgColor='DCFCE7')
    AMBER_FILL = PatternFill('solid', fgColor='FEF3C7')
    RED_FILL = PatternFill('solid', fgColor='FEE2E2')

    trend_days = sorted(trend_lookup.keys())
    for day in trend_days:
        t = trend_lookup[day]
        vals = [
            day,
            t.get('total', 0),
            t.get('confirmed', 0),
            t.get('silent_success', 0),
            t.get('broken_promises', 0),
            t.get('missing_xn', 0),
            t.get('trust_gaps', 0),
            t.get('needs_review', 0),
            t.get('no_action_needed', 0),
        ]
        for c, v in enumerate(vals, 1):
            ws.cell(row=row, column=c, value=v).font = BODY_FONT
            ws.cell(row=row, column=c).border = THIN_BORDER

        # Fulfillment % with conditional color
        pct = t.get('promise_fulfillment_pct', 100)
        pct_cell = ws.cell(row=row, column=len(day_headers), value=f'{pct}%')
        pct_cell.font = Font(name='Calibri', bold=True, color=DARK, size=10)
        pct_cell.border = THIN_BORDER
        if pct >= 95:
            pct_cell.fill = GREEN_FILL
        elif pct >= 80:
            pct_cell.fill = AMBER_FILL
        else:
            pct_cell.fill = RED_FILL
        row += 1

    # Totals row
    ws.cell(row=row, column=1, value='TOTAL').font = TOTAL_FONT
    ws.cell(row=row, column=1).fill = TOTAL_FILL
    totals = [
        summary.get('total_calls', 0),
        summary.get('confirmed', 0),
        summary.get('silent_success', 0),
        summary.get('broken_promises', 0),
        summary.get('missing_xn', 0),
        summary.get('trust_gaps', 0),
        summary.get('needs_review', 0),
        summary.get('no_action_needed', 0),
    ]
    for c, v in enumerate(totals, 2):
        cell = ws.cell(row=row, column=c, value=v)
        cell.font = TOTAL_FONT
        cell.fill = TOTAL_FILL
    overall_pct = summary.get('promise_fulfillment_rate', 100)
    pct_cell = ws.cell(row=row, column=len(day_headers), value=f'{overall_pct}%')
    pct_cell.font = TOTAL_FONT
    pct_cell.fill = TOTAL_FILL

    _auto_width(ws)


CALL_COLUMNS = [
    'Call Time', 'Caller', 'Phone', 'Topic', 'Classification', 'Transferred',
    'Call Title', 'Summary', 'Caller Need', 'Outcome',
    'XN IDs', 'Duration', 'Recording',
]


CLS_LABELS = {
    'confirmed':        'XN Created',
    'silent_success':   'XN Created - Caller Not Informed',
    'broken_promise':   'XN Promised, Not Created',
    'missing_xn':       'XN Missed',
    'trust_gap':        'XN Failed',
    'needs_review':     'Needs Review',
    'no_action_needed': 'No XN Needed',
}


def _write_call_row(ws, row, call):
    """Write a single call entry to a row. Returns the row number."""
    cls = call.get('classification', '')
    fill = PatternFill('solid', fgColor=CLS_COLORS.get(cls, 'FFFFFF'))

    caller_need = _derive_caller_need(call)
    outcome = _derive_outcome(call)

    values = [
        _fmt_time(call.get('start_time')),
        call.get('customer_name') or '',
        call.get('customer_phone_number') or '',
        call.get('topic') or '',
        CLS_LABELS.get(cls, cls.replace('_', ' ').title()),
        'Yes' if call.get('is_transfer') else 'No',
        call.get('call_title') or '',
        (call.get('call_summary') or '')[:200],
        caller_need,
        outcome,
        _fmt_xn_ids(call.get('created_action_item_ids')),
        _fmt_duration(call.get('duration_seconds')),
    ]

    for c, val in enumerate(values, 1):
        cell = ws.cell(row=row, column=c, value=val)
        cell.font = BODY_FONT
        cell.fill = fill
        cell.border = THIN_BORDER

    # Color-code the Outcome column (col 10)
    outcome_cell = ws.cell(row=row, column=10)
    if 'Resolved' in outcome and 'Unresolved' not in outcome:
        outcome_cell.fill = PatternFill('solid', fgColor='DCFCE7')
    elif 'Transferred' in outcome:
        outcome_cell.fill = PatternFill('solid', fgColor='FEE2E2')
    elif 'Unresolved' in outcome:
        outcome_cell.fill = PatternFill('solid', fgColor='FEF3C7')

    # Recording link column
    rec_col = len(values) + 1
    recording_url = call.get('recording_url')
    cell = ws.cell(row=row, column=rec_col)
    cell.fill = fill
    cell.border = THIN_BORDER
    if recording_url:
        cell.value = 'Listen'
        cell.hyperlink = recording_url
        cell.font = LINK_FONT
    else:
        cell.value = '\u2014'
        cell.font = MUTED_FONT


def _build_calls_sheet(ws, calls, sheet_name='All Calls', tab_color=None):
    """Populate a sheet with call rows."""
    ws.title = sheet_name
    if tab_color:
        ws.sheet_properties.tabColor = tab_color

    # Header row
    for c, header in enumerate(CALL_COLUMNS, 1):
        ws.cell(row=1, column=c, value=header)
    _apply_header_row(ws, 1, len(CALL_COLUMNS))

    # Freeze header + enable auto-filter
    ws.freeze_panes = 'A2'
    ws.auto_filter.ref = f'A1:{get_column_letter(len(CALL_COLUMNS))}1'

    # Data rows
    for r, call in enumerate(calls, 2):
        _write_call_row(ws, r, call)

    _auto_width(ws)

    # Cap widths for text-heavy columns
    ws.column_dimensions[get_column_letter(8)].width = 50   # Summary
    ws.column_dimensions[get_column_letter(9)].width = 32   # Caller Need
    ws.column_dimensions[get_column_letter(10)].width = 28  # Outcome


def _build_day_sheet(wb, day_str, day_calls, day_trend):
    """Build a per-day tab with KPI block at top and call table below."""
    ws = wb.create_sheet(title=day_str)
    ws.sheet_properties.tabColor = NAVY

    # Row 1: Date header
    ws.cell(row=1, column=1, value=_fmt_day_header(day_str)).font = TITLE_FONT
    ws.merge_cells('A1:E1')

    # Use trend data if available, else compute from calls
    kpis = day_trend if day_trend else _day_kpis_from_calls(day_calls)

    # Rows 3–8: Mini KPI grid (label in col A, value in col B)
    kpi_rows = [
        ('Total Calls', kpis.get('total', len(day_calls))),
        ('XN Stated', kpis.get('confirmed', 0) + kpis.get('broken_promises', 0)),
        ('XN Fulfillment Rate', f"{kpis.get('promise_fulfillment_pct', 100)}%"),
        ('XN Promised, Not Created', kpis.get('broken_promises', 0)),
        ('Needs Review', kpis.get('needs_review', 0)),
        ('XN Failed', kpis.get('trust_gaps', 0)),
    ]
    for i, (label, value) in enumerate(kpi_rows):
        r = 3 + i
        ws.cell(row=r, column=1, value=label).font = BODY_FONT
        ws.cell(row=r, column=2, value=value).font = Font(name='Calibri', bold=True, color=NAVY, size=11)

    # Row 10: Call table header
    header_row = 10
    for c, header in enumerate(CALL_COLUMNS, 1):
        ws.cell(row=header_row, column=c, value=header)
    _apply_header_row(ws, header_row, len(CALL_COLUMNS))

    # Freeze below header row + enable auto-filter
    ws.freeze_panes = f'A{header_row + 1}'
    last_col = get_column_letter(len(CALL_COLUMNS))
    ws.auto_filter.ref = f'A{header_row}:{last_col}{header_row}'

    # Sort calls by start_time ascending
    sorted_calls = sorted(day_calls, key=lambda c: c.get('start_time', ''))

    # Data rows
    for r, call in enumerate(sorted_calls, header_row + 1):
        _write_call_row(ws, r, call)

    _auto_width(ws)
    ws.column_dimensions[get_column_letter(8)].width = 50   # Summary
    ws.column_dimensions[get_column_letter(9)].width = 32   # Caller Need
    ws.column_dimensions[get_column_letter(10)].width = 28  # Outcome


def _build_broken_promises(wb, data):
    ws = wb.create_sheet()
    calls = data.get('broken_promise_calls', [])
    if not calls:
        calls = [c for c in data.get('calls', []) if c.get('classification') == 'broken_promise']

    # Add promise_signals as an extra column
    extra_col = len(CALL_COLUMNS) + 1
    headers = CALL_COLUMNS + ['Detection Signals']

    ws.title = 'XN Promised, Not Created'
    ws.sheet_properties.tabColor = '991B1B'

    for c, header in enumerate(headers, 1):
        ws.cell(row=1, column=c, value=header)
    _apply_header_row(ws, 1, len(headers))
    ws.freeze_panes = 'A2'
    ws.auto_filter.ref = f'A1:{get_column_letter(len(headers))}1'

    for r, call in enumerate(calls, 2):
        _write_call_row(ws, r, call)
        signals = call.get('promise_signals') or []
        ws.cell(row=r, column=extra_col, value='; '.join(signals)).font = BODY_FONT

    _auto_width(ws)
    ws.column_dimensions[get_column_letter(8)].width = 50   # Summary
    ws.column_dimensions[get_column_letter(9)].width = 32   # Caller Need
    ws.column_dimensions[get_column_letter(10)].width = 28  # Outcome


# ── Caller Need mapping ──────────────────────────────────────────────
# Maps substrings found in caller_request_signals regex patterns to
# human-readable need categories.  Checked in order; first match wins.
_NEED_MAP = [
    ('key|fob|access card|gate remote|clubhouse card|pool card|pool key', 'Key / Access Card Request'),
    ('broken|leaking|not working|stopped working|damaged|flooded|cracked|clogged', 'Maintenance / Repair'),
    ('work order|repair|maintenance|someone to come out|someone to fix', 'Work Order Request'),
    ('reserv|book|rent', 'Reservation / Booking'),
    ('violation|complaint', 'Violation / Complaint'),
    ('FHA|condo|financing|lender|questionnaire|cert|certificate', 'Document / Questionnaire'),
    ('resale|disclosure|estoppel|lien', 'Resale / Disclosure Request'),
    ('speak|talk', 'Request to Speak with Staff'),
    ('leave.*message|voicemail', 'Message for Management'),
    ('log ?in|sign ?in|access|reset|get into', 'Portal Access Issue'),
    ('add|link|sync|merge.*property|account|portal', 'Account / Portal Linking'),
    ('new owner|transferred.*deed|took over', 'Ownership Transfer'),
    ('remove|change|update.*name|account|address|contact|ownership', 'Account Update'),
    ('schedule|inspection|visit|walk', 'Inspection / Visit'),
    ('following up|called about|checking on|status of|update on', 'Follow-up on Prior Request'),
    ('permission|approval', 'Permission / Approval Follow-up'),
    ('start|create|process|submit', 'General Action Request'),
]


def _derive_caller_need(call):
    """Return a human-readable label for what the caller needed.

    Uses caller_request_signals (pattern-derived) first, then promise_signals,
    then falls back to the AI-generated call_title for specificity.
    """
    cls = call.get('classification', '')

    # 1. Check caller_request_signals (regex patterns stored as strings)
    signals = call.get('caller_request_signals', []) or []
    if signals:
        combined = ' '.join(signals).lower()
        for pattern_fragment, label in _NEED_MAP:
            if any(frag in combined for frag in pattern_fragment.split('|')):
                return label

    # 2. For promise-based classifications, describe what was promised
    promise_signals = call.get('promise_signals', []) or []
    if promise_signals:
        combined = ' '.join(promise_signals).lower()
        if any(w in combined for w in ('work order', 'request', 'task', 'action item', 'ticket', 'violation')):
            return 'XN Creation (Promised by Agent)'
        if any(w in combined for w in ('notif', 'alert', 'inform', 'escalat', 'forward', 'flag')):
            return 'Escalation / Notification (Promised)'
        if any(w in combined for w in ('call', 'callback', 'reach out', 'follow up', 'contact')):
            return 'Callback / Follow-up (Promised)'
        return 'Action Promised by Agent'

    # 3. For tool-failure calls, describe the tool action attempted
    if cls == 'trust_gap':
        tools = call.get('tool_invocations', []) or []
        if tools:
            tool_names = set(t.get('tool_name', '') for t in tools)
            if 'createVantacaActionItemSmart' in tool_names:
                return 'XN Creation (Tool Failed)'
            if 'listVantacaHomeownerActionItems' in tool_names:
                return 'XN Lookup (Tool Failed)'
            return f'Tool Call Failed ({", ".join(tool_names)})'
        return 'Tool Call Failed'

    # 4. For needs_review, check intent signals
    if cls == 'needs_review':
        intent = call.get('intent_signals', []) or []
        if intent:
            combined = ' '.join(intent).lower()
            if 'unable to' in combined or "couldn't" in combined or 'having trouble' in combined:
                return 'System Error During XN Creation'
            return 'XN Intent Detected (No Tool Invoked)'

    # 5. For no_action_needed, describe why
    if cls == 'no_action_needed':
        is_transfer = call.get('is_transfer', False)
        ended = call.get('ended_reason', '')
        title = (call.get('call_title', '') or '').lower()
        if any(w in title for w in ('spam', 'wrong number', 'solicitation', 'robocall')):
            return 'Spam / Wrong Number'
        if is_transfer:
            return 'Informational \u2014 Transferred'
        if 'customer-did-not-respond' in ended or 'incomplete' in title:
            return 'Incomplete / No Response'
        return 'Informational \u2014 Resolved'

    # 6. For confirmed / silent_success
    if cls in ('confirmed', 'silent_success'):
        tools = call.get('tool_invocations', []) or []
        tool_names = set(t.get('tool_name', '') for t in tools)
        if 'createVantacaActionItemSmart' in tool_names:
            return 'XN Created Successfully'
        return 'XN Created'

    # 7. Fallback: use call_title
    title = call.get('call_title', '')
    if title:
        return title[:60]
    return '\u2014'


def _derive_outcome(call):
    """Return a detailed outcome for the call based on classification + resolution."""
    cls = call.get('classification', '')
    resolution = call.get('new_resolution_status', '')
    is_transfer = call.get('is_transfer', False)
    xn_count = call.get('xn_count', 0)
    tools = call.get('tool_invocations', []) or []
    has_followup = any(t.get('call_has_followup_items') for t in tools)

    if cls == 'confirmed':
        if is_transfer:
            return f'XN Created ({xn_count}) + Transferred'
        return f'XN Created ({xn_count})'

    if cls == 'silent_success':
        if is_transfer:
            return f'XN Created ({xn_count}), Caller Not Informed + Transferred'
        return f'XN Created ({xn_count}), Caller Not Informed'

    if cls == 'broken_promise':
        if has_followup:
            return 'Partial \u2014 Tool Ran but XN Incomplete'
        if is_transfer:
            return 'No XN Created \u2014 Transferred'
        return 'No XN Created'

    if cls == 'trust_gap':
        failed_tools = [t.get('tool_name', '') for t in tools if not t.get('call_has_followup_items')]
        if is_transfer:
            return 'Tool Failed \u2014 Transferred'
        return 'Tool Failed \u2014 No XN'

    if cls == 'needs_review':
        if xn_count and xn_count > 0:
            return f'XN Exists ({xn_count}) \u2014 Verify'
        if is_transfer:
            return 'No XN \u2014 Transferred'
        return 'No XN \u2014 Needs Review'

    if cls == 'missing_xn':
        if resolution == 'resolved':
            return 'Resolved on Call (No XN)'
        if is_transfer:
            return 'Unresolved \u2014 Transferred'
        return 'Unresolved \u2014 No XN'

    if cls == 'no_action_needed':
        if is_transfer:
            return 'Transferred'
        if resolution == 'resolved':
            return 'Resolved'
        ended = call.get('ended_reason', '')
        if 'customer-did-not-respond' in ended:
            return 'Caller Abandoned'
        return 'No Action Required'

    return '\u2014'


def _build_missing_xn(wb, data):
    ws = wb.create_sheet()
    calls = data.get('missing_xn_calls', [])
    if not calls:
        calls = [c for c in data.get('calls', []) if c.get('classification') == 'missing_xn']
    _build_calls_sheet(ws, calls, 'XN Missed', '8B5CF6')


def _build_needs_attention(wb, data):
    ws = wb.create_sheet()
    calls = []
    for c in data.get('calls', []):
        if c.get('classification') in ('trust_gap', 'needs_review'):
            calls.append(c)
    _build_calls_sheet(ws, calls, 'Needs Attention', 'F59E0B')


# ── Main ──────────────────────────────────────────────────────────────────

def generate(json_path):
    filename = os.path.basename(json_path)
    print(f'  Processing: {filename}')

    with open(json_path, 'r') as f:
        data = json.load(f)

    slug = data.get('company_slug', 'unknown')
    review_date = data.get('review_date', 'unknown')

    wb = Workbook()

    # Single flat call table sorted by severity (matches HTML sort order)
    SEVERITY_ORDER = {
        'broken_promise': 0, 'trust_gap': 1, 'needs_review': 2, 'missing_xn': 3,
        'no_action_needed': 4, 'silent_success': 5, 'confirmed': 6,
    }
    all_calls_sorted = sorted(
        data.get('calls', []),
        key=lambda c: (SEVERITY_ORDER.get(c.get('classification', ''), 9), c.get('start_time', ''))
    )
    _build_calls_sheet(wb.active, all_calls_sorted, 'All Calls', NAVY)

    # Output path — same directory as HTML output
    folder = FOLDER_MAP.get(slug, slug)
    output_dir = os.path.join(OUTPUT_ROOT, folder, 'Action Item Review', review_date)
    os.makedirs(output_dir, exist_ok=True)
    output_path = os.path.join(output_dir, f'Action_Review_{review_date}.xlsx')

    wb.save(output_path)
    total = data.get('summary', {}).get('total_calls', 0)
    bp = data.get('summary', {}).get('broken_promises', 0)
    size_kb = os.path.getsize(output_path) / 1024
    print(f'    -> {output_path} ({size_kb:.1f} KB, {total} calls, {bp} XN promised not created)')
    return output_path


# ── Customer-facing helpers ──────────────────────────────────────────────

# Maps promise_signals regex patterns to human-readable labels.
# Two lookup strategies: (1) regex match against the stored signal string,
# (2) substring match against the raw regex pattern stored in promise_signals.
_SIGNAL_PATTERNS = [
    (r'has been.*created|was.*created|was.*submitted|was.*logged', '"A work order has been created"'),
    (r"I('ve| have).*created|I('ve| have).*submitted", '"I\'ve created/submitted an action item"'),
    (r'I (will|can).*create|I (will|can).*submit|I (will|can).*put in', '"I will create/submit a request"'),
    (r'go ahead and.*create|go ahead and.*submit', '"Let me go ahead and create that"'),
    (r'follow.?up.*item|follow.?up.*request', '"I\'ll set up a follow-up item"'),
    (r'make sure.*gets? (addressed|handled|taken care)', '"I\'ll make sure this gets handled"'),
    (r'send.*to.*team|forward.*to|escalate', '"I\'ll send this to the team"'),
]

# Direct substring lookup: maps keywords found in the raw regex pattern to labels.
# Handles the case where promise_signals stores the regex itself (e.g. "(?i)I (will|can) (create|submit|...)").
_SIGNAL_SUBSTR_MAP = [
    ('has been|was',        '"A work order has been created"'),
    ("'ve| have",           '"I\'ve created/submitted an action item"'),
    ('will|can',            '"I will create/submit a request"'),
    ('go ahead and',        '"Let me go ahead and create that"'),
    ('follow',              '"I\'ll set up a follow-up item"'),
    ('make sure',           '"I\'ll make sure this gets handled"'),
    ('send.*to|forward|escalate', '"I\'ll send this to the team"'),
]


_CLS_DESCRIPTIONS = {
    'broken_promise': 'Agent verbally promised to create an action item, but none was found in the system',
    'missing_xn': 'Call topic typically requires an action item (e.g. work order, violation report) — none was created',
    'trust_gap': 'Agent actions did not match expected outcome — XN may be missing or misrouted',
    'needs_review': 'Ambiguous call — human review needed to confirm whether an action item was required',
}


def _agent_said(call):
    """Extract the human-readable quote from promise_signals, or a classification-specific explanation."""
    # Prefer exact transcript quote when available
    quote = call.get('promise_quote')
    if quote:
        return f'Agent said: "{quote}"'

    cls = call.get('classification', '')
    signals = call.get('promise_signals') or []

    # Strategy 1: regex match against the signal string
    for s in signals:
        for pattern, readable in _SIGNAL_PATTERNS:
            if re.search(pattern, s, re.IGNORECASE):
                return f'Agent said {readable} — no follow-up action item was created'

    # Strategy 2: substring match against the raw regex stored in promise_signals
    for s in signals:
        for substr, readable in _SIGNAL_SUBSTR_MAP:
            if substr in s:
                return f'Agent said {readable} — no follow-up action item was created'

    # Fall back to classification-specific description
    return _CLS_DESCRIPTIONS.get(cls, 'Flagged for review')


def _what_happened(call):
    """Build a →-joined narrative from tool status, transfer, and ended reason."""
    parts = []

    # Tool status
    tool_invocations = call.get('tool_invocations') or []
    tool_called = any(
        t.get('tool_name') == 'createVantacaActionItemSmart'
        for t in tool_invocations
    )
    has_followup = call.get('has_followup_items', False)

    if tool_called and has_followup:
        parts.append('XN created successfully')
    elif tool_called and not has_followup:
        parts.append('Tool attempted \u2192 failed to create XN')
    else:
        parts.append('No action item tool was called')

    # Transfer
    if call.get('is_transfer'):
        parts.append('Transferred to staff')
    elif call.get('ended_reason') == 'customer-ended-call':
        parts.append('Caller ended call')

    return ' \u2192 '.join(parts)


def _followup_xn_ids(call):
    """Returns created_action_item_ids[1:] if 2+ items, else []."""
    ids = call.get('created_action_item_ids') or []
    return ids[1:] if len(ids) >= 2 else []


def _fmt_short_date(iso_str):
    """Format ISO string as 'Mar 9' in display timezone."""
    if not iso_str:
        return ''
    dt = _to_display_tz(iso_str)
    if dt:
        return dt.strftime('%b %-d') if os.name != 'nt' else dt.strftime('%b %#d')
    return str(iso_str)[:10]


def _fmt_short_time(iso_str):
    """Format ISO string as '2:30 PM' in display timezone."""
    if not iso_str:
        return ''
    dt = _to_display_tz(iso_str)
    if dt:
        return dt.strftime('%-I:%M %p') if os.name != 'nt' else dt.strftime('%#I:%M %p')
    return str(iso_str)[11:16]


def generate_customer_facing(json_path):
    """Generate a single-sheet customer-facing Commitment Review Excel."""
    filename = os.path.basename(json_path)
    print(f'  Processing (customer): {filename}')

    with open(json_path, 'r') as f:
        data = json.load(f)

    slug = data.get('company_slug', 'unknown')
    review_date = data.get('review_date', 'unknown')
    company = data.get('company_name', 'Unknown')

    # Filter to actionable classifications only
    _CUSTOMER_CLASSES = ('broken_promise', 'missing_xn', 'trust_gap', 'needs_review')
    calls = [c for c in data.get('calls', []) if c.get('classification') in _CUSTOMER_CLASSES]

    # Sort: broken_promise first, then missing_xn, trust_gap, needs_review; within each by start_time
    _CLS_ORDER = {c: i for i, c in enumerate(_CUSTOMER_CLASSES)}
    calls.sort(key=lambda c: (_CLS_ORDER.get(c.get('classification', ''), 99), c.get('start_time', '')))

    wb = Workbook()
    ws = wb.active
    ws.title = 'Commitment Review'
    ws.sheet_properties.tabColor = NAVY

    # Title row
    ws.cell(row=1, column=1, value=f'Agent Commitment Review \u2014 {company}').font = TITLE_FONT
    ws.merge_cells('A1:F1')
    ws.cell(row=2, column=1, value=f'Review period: {data.get("review_date_label", review_date)}').font = MUTED_FONT
    ws.cell(row=2, column=5, value=f'Generated: {data.get("generated_at", "")[:16]}').font = MUTED_FONT

    # Column headers (row 4)
    CUSTOMER_COLUMNS = [
        'Date', 'Time', 'Caller', 'Phone', 'Reason for Call',
        'XN Created', 'Why Flagged', 'Bucket',
        'Transferred', 'Call Recording', 'Call Summary',
        'REVIEW: Fulfilled?', 'REVIEW: Correct Account?', 'REVIEW: Notes',
    ]
    header_row = 4
    for c, header in enumerate(CUSTOMER_COLUMNS, 1):
        ws.cell(row=header_row, column=c, value=header)
    _apply_header_row(ws, header_row, len(CUSTOMER_COLUMNS))

    # Amber fill for REVIEW columns (L, M, N = cols 12, 13, 14)
    AMBER_HEADER = PatternFill('solid', fgColor='FEF3C7')
    AMBER_FONT = Font(name='Calibri', bold=True, color='92400E', size=10)
    for col_idx in (12, 13, 14):
        cell = ws.cell(row=header_row, column=col_idx)
        cell.fill = AMBER_HEADER
        cell.font = AMBER_FONT

    # Highlight "Why Flagged" header (col 7) in light blue
    FLAGGED_HEADER = PatternFill('solid', fgColor='DBEAFE')
    FLAGGED_HEADER_FONT = Font(name='Calibri', bold=True, color='1E40AF', size=10)
    ws.cell(row=header_row, column=7).fill = FLAGGED_HEADER
    ws.cell(row=header_row, column=7).font = FLAGGED_HEADER_FONT

    # Freeze panes + auto-filter
    ws.freeze_panes = f'A{header_row + 1}'
    last_col = get_column_letter(len(CUSTOMER_COLUMNS))
    ws.auto_filter.ref = f'A{header_row}:{last_col}{header_row}'

    # Data rows
    BP_FILL = PatternFill('solid', fgColor='FEE2E2')       # red tint — broken promise
    ATTN_FILL = PatternFill('solid', fgColor='FEF9C3')     # yellow tint — needs attention
    REVIEW_FILL = PatternFill('solid', fgColor='FFFBEB')    # light amber for review cells

    _ROW_FILLS = {
        'broken_promise': BP_FILL,
        'missing_xn': ATTN_FILL,
        'trust_gap': ATTN_FILL,
        'needs_review': ATTN_FILL,
    }

    for r, call in enumerate(calls, header_row + 1):
        cls = call.get('classification', '')
        row_fill = _ROW_FILLS.get(cls)

        values = [
            _fmt_short_date(call.get('start_time')),            # A
            _fmt_short_time(call.get('start_time')),            # B
            call.get('customer_name') or '',                    # C
            call.get('customer_phone_number') or '',            # D
            call.get('call_title') or '',                       # E
            'Yes' if call.get('has_followup_items') else 'No',  # F
            _agent_said(call),                                  # G — Why Flagged
            CLS_LABELS.get(cls, cls.replace('_', ' ').title()), # H — Bucket
            'Yes' if call.get('is_transfer') else 'No',         # I
            None,  # placeholder for recording link             # J
            call.get('call_summary') or '',                     # K
            '',  # REVIEW: Fulfilled?                           # L
            '',  # REVIEW: Correct Account?                     # M
            '',  # REVIEW: Notes                                # N
        ]

        for c, val in enumerate(values, 1):
            if c == 10:
                continue  # recording link handled separately
            cell = ws.cell(row=r, column=c, value=val)
            cell.font = BODY_FONT
            cell.border = THIN_BORDER
            if row_fill:
                cell.fill = row_fill

        # Highlight "Why Flagged" cell (col 7) with blue tint
        flagged_cell = ws.cell(row=r, column=7)
        flagged_cell.font = Font(name='Calibri', size=10, color='1E40AF', italic=True)

        # Recording link (col 10)
        rec_url = call.get('recording_url')
        rec_cell = ws.cell(row=r, column=10)
        rec_cell.border = THIN_BORDER
        if row_fill:
            rec_cell.fill = row_fill
        if rec_url:
            rec_cell.value = 'Listen'
            rec_cell.hyperlink = rec_url
            rec_cell.font = LINK_FONT
        else:
            rec_cell.value = '\u2014'
            rec_cell.font = MUTED_FONT

        # Review columns: light amber background for editability (L, M, N = 12, 13, 14)
        for col_idx in (12, 13, 14):
            cell = ws.cell(row=r, column=col_idx)
            cell.fill = REVIEW_FILL
            cell.border = THIN_BORDER

    _auto_width(ws)
    # Cap text-heavy columns
    ws.column_dimensions['E'].width = 40   # Reason for Call
    ws.column_dimensions['G'].width = 55   # Why Flagged
    ws.column_dimensions['H'].width = 25   # Bucket
    ws.column_dimensions['K'].width = 50   # Call Summary

    # Output path
    folder = FOLDER_MAP.get(slug, slug)
    output_dir = os.path.join(OUTPUT_ROOT, folder, 'Action Item Review', review_date)
    os.makedirs(output_dir, exist_ok=True)
    output_path = os.path.join(output_dir, f'Commitment_Review_{review_date}.xlsx')

    wb.save(output_path)
    size_kb = os.path.getsize(output_path) / 1024
    print(f'    -> {output_path} ({size_kb:.1f} KB, {len(calls)} commitment calls) [CUSTOMER]')
    return output_path


def main():
    print('[generate-action-review-xlsx] Starting...')

    args = sys.argv[1:]
    customer_mode = False
    file_args = []

    for arg in args:
        if arg == '--customer':
            customer_mode = True
        elif not arg.startswith('--'):
            file_args.append(arg)

    json_files = []
    if not file_args:
        if not os.path.isdir(DATA_DIR):
            print(f'ERROR: {DATA_DIR} not found. Run fetch-action-review.py first.')
            sys.exit(1)
        json_files = [
            os.path.join(DATA_DIR, f)
            for f in os.listdir(DATA_DIR)
            if f.endswith('.json') and 'action-review' in f
        ]
    else:
        for arg in file_args:
            p = arg if os.path.isabs(arg) else os.path.abspath(arg)
            if os.path.exists(p):
                json_files.append(p)
            else:
                print(f'  WARN: File not found: {arg}')

    if not json_files:
        print('No JSON files found to process.')
        sys.exit(1)

    print(f'  Found {len(json_files)} JSON file(s){" (customer mode)" if customer_mode else ""}')
    gen_fn = generate_customer_facing if customer_mode else generate
    outputs = [gen_fn(f) for f in json_files]
    label = 'customer workbook' if customer_mode else 'workbook'
    print(f'\n[generate-action-review-xlsx] Generated {len(outputs)} {label}(s). Done.')


if __name__ == '__main__':
    main()
