# Action Item Review — Training Guide

**Audience:** New team members learning the daily action item review workflow

---

## What Is This Workflow?

The Action Item Review is a **daily quality assurance audit** of the AI voice agent's reliability.

When a homeowner calls their HOA management company and reaches the HOAi voice agent, the agent often promises to take action — "I've created a work order for your leaking pipe" or "I've notified management about your concern." The core question this workflow answers is:

> **Did the agent actually do what it told the homeowner it would do?**

This matters because broken promises erode homeowner trust in the management company's phone system — and by extension, in the management company itself. If a homeowner is told "a work order has been created" but nothing exists in the system, they'll call back frustrated, creating duplicate work and damaging the customer relationship.

---

## What Would This Look Like Manually?

If a human were doing this without automation, they would:

1. Pull every call from yesterday
2. Listen to each call (or read the transcript)
3. Note what the agent *said* it would do
4. Check the back-end system to see if that action item actually exists
5. Flag mismatches
6. Report findings to the operations team

The pipeline automates steps 1–5 and produces a dashboard for step 6.

---

## The 7 Classification Buckets

Every call is classified into exactly one bucket.

### 1. Confirmed (green) — "Promise kept"

The agent told the homeowner it created something (work order, violation report, callback request), and **the action item actually exists in the system**. This is the ideal outcome. No action needed.

**Manual equivalent:** You listened to the call, heard the agent say "I've submitted a work order," checked the system, and found the work order. Check the box, move on.

---

### 2. Silent Success (light green) — "Quietly did the right thing"

The agent didn't explicitly *tell* the homeowner it was creating something, but **an action item exists anyway**. The system worked, just without the verbal confirmation. Slightly suboptimal from a customer experience standpoint (homeowners like hearing confirmation), but operationally fine.

**Manual equivalent:** You listened to the call, didn't hear a clear promise, but when you checked the system — there's a work order. The work got done, the agent just didn't narrate it.

---

### 3. Broken Promise (dark red) — "Said it, didn't do it" — PRIMARY ALERT

The agent **explicitly told the homeowner** something was done ("I've created a work order for you"), but **no action item exists in the system**. This is the most critical bucket because the homeowner walks away believing their issue is being handled — but it isn't. They'll call back in a few days, frustrated.

**Manual equivalent:** You heard the agent say "I've submitted that for you," checked the system, and found nothing. This is an urgent escalation — someone needs to manually create that action item before the homeowner calls back.

**Why it's the #1 priority:** A broken promise is worse than no promise. If the agent had said "I'm unable to help with that," the homeowner would have called back immediately or asked for a transfer. Instead, they wait days thinking it's handled.

---

### 4. Trust Gap (red) — "Tried and failed"

The agent attempted to use its tools (the system shows a tool invocation), but **the tool call failed** and no action item was created. The agent didn't make an explicit promise, but it clearly *tried* to do something and couldn't. The homeowner may or may not realize nothing happened.

**Manual equivalent:** You see in the system logs that the agent tried to create a work order but got an error. No work order exists. This is a product/engineering concern — *why* did the tool fail?

---

### 5. Needs Review (yellow) — "Something was asked for, but we're not sure what happened"

There are signals in the conversation that an action was needed — the homeowner described a maintenance issue, or asked for something — and there's **no tool call and no action item**. But it's ambiguous enough that a human needs to listen and decide.

**Manual equivalent:** You read the transcript and the homeowner mentioned a leaking faucet, but the conversation went in a different direction. Did the agent handle it via transfer? Did the homeowner say "never mind"? You need to actually listen to make the call.

---

### 6. Missing XN (purple) — "Caller asked, nothing happened"

The caller **clearly requested an action** (reported a maintenance issue, asked for a key fob, requested a callback) but **no action item was created and the agent didn't promise one**. Unlike broken promise, the agent didn't lie — it just didn't act.

**Manual equivalent:** The homeowner said "I need to report a broken sprinkler head" and the agent acknowledged it but never created anything. This is a training/prompt gap — the agent should have known to create a work order.

---

### 7. No Action Needed (gray) — "Informational call"

The call was a transfer, a general inquiry, spam, or something that genuinely didn't require an action item. Nothing to audit.

**Manual equivalent:** The homeowner asked about pool hours. No work order needed. Skip it.

---

## Priority Order for the Operations Team

| Priority | Bucket | Action |
|----------|--------|--------|
| **P0** | Broken Promise | Create the missing action item TODAY before the homeowner calls back |
| **P1** | Trust Gap | Investigate tool failures — is it a systemic issue or one-off? |
| **P2** | Missing XN | Review and create action items; feed patterns back to agent tuning |
| **P3** | Needs Review | Human listens and reclassifies — often becomes Confirmed or No Action |
| **P4** | Silent Success | Minor — consider prompt tuning so agent confirms verbally |
| **P5** | Confirmed / No Action | No action needed — these are your success metrics |

---

## The Key Metric

**Promise Fulfillment Rate** = `confirmed / (confirmed + broken_promise)`

Of every call where the agent *said* it did something, what percentage actually has a matching action item?

| Threshold | Value |
|-----------|-------|
| Healthy | >= 95% |
| Warning | <= 90% |
| Critical | <= 80% |

This is the number you'd report to the customer in an MBR. Everything else is internal operational detail.

---

## Running the Review

```bash
# Default (HOALiving, today)
npm run action-review

# Specific company + date
/action-review HOA Living 2026-04-07

# Yesterday
/action-review HOA Living yesterday
```

The pipeline produces:
- **HTML dashboard** — interactive KPIs, charts, call-level detail
- **Internal Excel** — full workbook with per-bucket sheets
- **Customer Excel** — simplified view showing only calls where the agent made commitments
