# Demo recording plan (target 4 minutes 30 seconds)

This is a script, not a recorded video. Supply the actual 3-5 minute recording
separately. Use only owned accounts A/B or an explicitly consenting recipient.

## Prepare before recording

- Start the configured vLLM container if using local AI; start `run.py`.
- Have a robotics campaign and existing source evidence ready. Avoid spending the
  recording on model startup or OAuth. Discovery is a real billed operation;
  reuse stored results unless deliberately demonstrating a fresh approved run.
- Prepare a controlled test bound to B. If A already contacted B, use a distinct
  new test message and revision, for example a timestamped demo marker.
- Unlock A off-camera if desired. Never show `.env`, OAuth codes/authorization
  URLs, token files, passcodes, developer console secrets or unrelated private chats.
- Capture application screens, not a terminal with secret-bearing history.
  Blur identifying account details if the recording will be public.

## 0:00-0:35 - Purpose and campaign

Show the campaign audience and explain: find people working in AI/robotics, inspect
public evidence, and keep outreach under human control. Show the bounded query and
stored discovery results. If using prior results, say so; do not imply a new run.

## 0:35-1:20 - Evidence and qualification

Open a candidate's bio/posts and fit reason. Explain the distinction between
relevant candidate and strong project evidence: a founder bio can support an
exploratory opening, but cannot prove ownership of a specific project. Show the
human shortlist decision and source link.

## 1:20-2:10 - AI suggestion and approval

Approve the public-data AI operation and generate a suggestion, or explicitly show
a previously generated suggestion if inference is slow. Read the opening against
its source. Show that generation alone does not save a revision. Save, inspect
the evidence snapshot, then approve the saved revision. Explain that an edit needs
fresh approval. Mention bounded model calls and no private chat input.

## 2:10-3:15 - Controlled A-to-B send

Switch to the controlled test and explain why B is selected directly: it is your
test account, not a discovered robotics prospect. Show the fixed recipient ID,
distinct test message, saved approval and separately recorded recipient permission.
Complete the explicit test-recipient confirmation and send once. Keep unlock/PIN
entry off-camera. Show B receiving this exact marker.

If the UI reports an unknown outcome, stop this part and explain it; never clear
the ledger or retry to make the demo look successful. If showing a prior successful
send instead, label it as prior evidence, not a fresh delivery.

## 3:15-4:00 - Reply and idempotent sync

Reply from B with an identifiable test response. On A, approve the bounded reads
and use Refresh latest. Show verified history and `replied`. Refresh again without
new messages: show zero new events and unchanged tracking. API acceptance alone
is not proof of receipt; here the recipient screen and reply provide extra evidence.

## 4:00-4:30 - Tradeoffs and next step

Show the README/validation limits. State: local single operator, no unattended
follow-ups, private text stored locally, and uncertain writes block retries.
Existing A-to-B flow has been live-tested. New-recipient initialization has tests
and native cryptographic checks but has not been live-tested with another owned
account. Close with next improvements: that live check, recovery tooling and
storage/deployment hardening.

## Submission checklist

- Video duration is 3-5 minutes; file/link opens without requesting access.
- No secrets or unrelated private data are visible or audible.
- Recording clearly distinguishes fresh actions, stored results and limitations.
- Attach video separately from the source ZIP; include WRITEUP.pdf with the source.
