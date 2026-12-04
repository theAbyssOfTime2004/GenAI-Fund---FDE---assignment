# Validation record

Updated December 5, 2026 (hosted mode section added; earlier entries from November 17, 2026). Claims below distinguish observed account behavior
from tests with substituted services. Live sends were limited to the operator's
explicitly authorized owned recipients B and C.

## Live evidence reported by the operator

| Check | Result |
| --- | --- |
| Topic discovery in the web UI | 10 profiles and 10 posts stored for robotics query |
| Local AI provider | vLLM on port 8000, `qwen3-4b` alias exercised during development |
| Controlled owned-account initial send | A sent; operator confirmed B received |
| Reply sync | B replied; UI showed verified history and `Tracking: replied` |
| Repeat sync without another message | Complete, 2 pages, 0 new events; `replied` unchanged |
| First contact to owned C, not following A | Direct Messages API accepted `DM-C-234721`; operator found it in Requests → Other |
| C accepts and replies, still not following A | Operator confirmed reply; Chat sync displayed `REPLY-DM-C-234721` and `replied` |
| Repeat C sync without another message | Complete, 1 page, 0 new events; `replied` unchanged |
| Fresh complete UI recording | Live seed discovery returned 1 profile/5 posts; fresh local AI used its template fallback; saved approval and encrypted controlled A-to-C send completed |
| Fresh recorded C reply | `REPLY-E2E-011749` signature verified; second sync completed one page with 0 new events |

The supplied screenshots are private development evidence and are excluded from
the submission archive. The current 3:35 demo is a fresh, complete UI recording:
live discovery, local AI, human review/approval, a new controlled A-to-C message,
verified reply and repeat sync. Only labelled AI/recipient waits are accelerated.

## Hosted mode live test (December 5, 2026)

Branch `MaiDang/hosted-revamp`, run on the operator's computer in hosted mode
(`APP_MODE=hosted`, `http://127.0.0.1:3000`, separate data folder). Reported by
the operator; live sends went only to the operator's own accounts.

| Check | Result |
| --- | --- |
| App login and forced password change | Worked; temporary password replaced at first sign in |
| Connect X in the browser (OAuth 2.0 + PKCE) | First try failed with `unauthorized_client`: the local `.env` held an old Client Secret. After updating it, Connect X worked |
| Topic discovery and AI screening | Worked with local MLX `mlx-community/Qwen3.8-27B-4bit`; when the MLX server was off, the app showed the new "AI could not sort" warning instead of judging people |
| AI search ideas | Local model returned 3 to 4 usable searches; a literal `AND` it produced is now removed by code |
| AI drafting | Worked; a draft for a discovered stranger was reviewed but deliberately **not sent** |
| Own-account test A to B through the Direct Messages API | Sent with one click after approval. **Both A and B had X Chat passcodes set up.** B saw the message in Chat after entering B's own passcode |
| Reply tracking | B replied; **Check for replies** found it and tracking showed replied |
| Getting started checklist | All six steps ticked after the send |

What this settles: a normal Direct Message reaches a recipient who uses encrypted
X Chat, with no passcode needed on the sending side. The hosted app does not use
encrypted sending at all.

Not yet checked live: the deployed server with HTTPS, a hosted AI provider, the
browser confirmation on "They asked to stop", and first contact to an owned
account that does not follow the sender in hosted mode (this route was verified
on November 17 with account C).

Automated suite on this branch: 198 tests pass.

## Automated and local checks

Commands from the repository root:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
.\.venv\Scripts\python.exe -m unittest test_send_ledger
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m scripts.check_install
.\.venv\Scripts\python.exe -m scripts.package_submission
```

- Application suite: final handoff rerun passed all 102 tests in 146.135 seconds.
- UI/UX update (November 16, 2026: progress bar, review filters, session approvals,
  single controlled-test campaign per recipient, candidate ordering, campaign
  archiving, Needs attention panel): application suite passed all 118 tests and the credential-free
  install check passed with migration `0008`. WRITEUP.md was revised and
  WRITEUP.pdf re-rendered from it with headless Microsoft Edge; the PDF is one A4
  page and its text and layout were inspected. The source archive was not
  regenerated in that run.
- Shared initial-send ledger: 2 tests passed in this handoff run.
- Existing Python environment: `pip check` reported no broken requirements.
- Credential-free install check: temporary SQLite created/upgraded to `0007`;
  startup and restart returned 200 for health, home, new campaign, controlled
  test, settings and inbox. Network access is replaced with a rejecting stub.
- Native SDK cryptographic checks in the preceding implementation stage used
  ephemeral keys, verified bindings, key wrapping and encrypted-message creation.
  They did not register keys, call message POST, or use a real passcode.
- WRITEUP.pdf has one A4 page; text and rendered layout inspected.
- Initial source archive: all 70 file hashes matched its SHA-256 manifest;
  excluded runtime/credential paths were absent.
- Extracted source archive: the credential-free startup/restart check also passed
  using the existing Python environment. This verifies packaging, not a fresh
  dependency installation; the optional SDK is absent from that source copy.

Coverage includes consent/approval gates, stale revisions, newline duplicate
handling, malicious/unverifiable AI sources, profile/project evidence separation,
controlled repeats, controlled-test campaign reuse, session approval scope/expiry/
revocation and local-only redirects, campaign archive/restore and archived-campaign
guards, attention summary privacy and grouping, unknown writes, new-conversation preconditions, key handling,
unverified events and reply timestamps. Fake-provider tests are not live delivery
or provider interoperability evidence.

## Clean installation limit

A fresh virtual environment and allowlisted source copy were created. Installing
the locked dependencies could not complete here: network access failed with
Windows socket permission error 10013; the escalated attempt returned Access is
denied. This is an environment restriction, not evidence that the locked package
versions are unavailable. Therefore no measured clean-install time or verified
under-15-minute claim is made. The existing working environment passed the checks
above. A reviewer should run the documented install on a machine with package
index access and pre-provisioned X/model prerequisites.

The sandbox could not load the existing `.local/sdk` package normally during this
handoff check. The optional-SDK line is informational and is not a native SDK
compatibility pass. A clean install of requirements-chat.txt is still required
for source-only recipients who want to send.

## Explicitly outstanding

- Final submission review. The current recording sends a new controlled message
  in the existing A-to-C conversation; it does not replay first contact as a new send.
- Successful live encrypted key initialization to an eligible new recipient;
  C's successful message request used the unencrypted Direct Messages route.
- Fresh dependency download/install and timing under normal network permissions.
- Non-Windows platforms, other hosted models and production multi-user deployment.
- Live cross-client initialization races and comprehensive uncertain-write recovery.

The source packager uses an explicit allowlist plus a basic credential-format
scan. Its SHA-256 manifest verifies packaged contents, not correctness or a complete
security audit. Runtime data, tokens, passcodes, private screenshots and Git history
are excluded; the recording is delivered separately.

## Review fixes verification

- Application suite: 124 tests passed in 108.073 seconds after the review fixes;
  shared ledger: 2 tests passed. Startup/restart check passed with migration 0008.
- Added regression checks for archive during send preparation, archive-state
  recheck before reservation, guard release on failure, sender-specific attention,
  verified reply progress and old replies not completing a new controlled revision.
- Campaign operation coordination assumes one app process (the run.py default).
  No live X messages or API reads were issued for these checks.
- Source ZIP regenerated after the fixes, including the current README, write-up,
  attention module, templates, tests and migration 0008. Manifest and current-source
  comparison are checked during packaging verification.
- Follow-up: unknown send/setup outcomes are listed for every sender (labelled)
  while Chat is locked; `run.py` access logging is off again; WRITEUP.pdf was
  re-rendered from WRITEUP.md so its text layer reads in order (one A4 page).
  Application suite: 124 tests passed; shared ledger: 2 tests passed. The source
  ZIP was rebuilt afterwards and every packaged file matched the working tree.
- First-outreach contact basis (migration `0009`): normal campaigns may send one
  operator-approved introduction without prior consent; controlled tests still
  require consent. Added regression checks for exactly one send, opt-out after the
  basis, controlled-test refusal, and the migration preserving existing rows. The
  migration was also applied to a copy of the operator database (rows unchanged)
  before the live file, which was backed up first. Application suite: 128 tests
  passed; shared ledger: 2 tests passed. First outreach to a real new recipient
  has not been sent; it relies on the untested new-conversation path.
- Optional Chat SDK remains unavailable to this sandbox check; existing live
  evidence and clean-install/new-recipient limitations above still apply.

## First-outreach opt-out regression fix

Application suite: 134 tests passed in 28.182 seconds; shared ledger: 2 tests
passed. Startup/restart passed with migration 0009. Regression checks cover direct
and unknown-mediated opt-out transitions, forced permission rows, history changes
during preparation, legacy opt-outs without event records, fresh explicit consent,
and sender isolation. UI wording distinguishes contact basis from controlled-test
ownership consent. No live X send or read was performed for these checks.
The source ZIP was regenerated after the fix and checked against current files.

## New-recipient scaffold compatibility

Owned recipient C (@Sachan4005) resolved to account 2122351121679503360. The first
UI attempt stopped before key registration or message send: metadata returned
200 with a direct pair ID and recipient participant, while events explicitly
reported has_more=false and result_count=0 with no key events. The earlier
404-only metadata assumption was too restrictive for this observed response.
No send/setup reservation existed after this blocked preparation.

The compatibility fix validates a matching empty direct scaffold, rejects
history/timestamp indicators, and rechecks empty history with the write token
before registering keys. Suite: 142 tests passed in 53.269 seconds; shared ledger:
2 tests passed. Startup/restart passed with migration 0009. The live retry result
must be recorded separately; passing these tests does not establish delivery.
Official reference: https://docs.x.com/x-api/chat/get-chat-conversation and
https://docs.x.com/x-api/chat/get-chat-conversation-events.

## New-recipient first-contact test (November 17, 2026)

Owned C (@Sachan4005) enabled messages from everyone and completed Chat setup,
without following sender A. Encrypted conversation-key registration was denied
with HTTP 403 before any DM POST. Expanded metadata reported
`receives_your_chat=unencrypted`. A separately approved Chat `content` request
also returned HTTP 403, specifically `message-request-not-supported`; it did not
establish delivery. These denials were manually reviewed against the owned
receiver and empty API history, with audits and original reservations retained.
Unknown timeouts and ordinary campaign sends are not eligible for these reviews.

A distinct saved/approved controlled message, `DM-C-234721`, used the official
Direct Messages endpoint. X returned HTTP 201 with the expected canonical
conversation ID and a server event ID. The operator initially saw an empty Chat
inbox, then found the request under **Requests → Other**, accepted it and replied
`REPLY-DM-C-234721`, keeping C unfollowed. This confirms receipt for this owned
pair; API acceptance alone would not have established it. No further message
was sent after acceptance.

The Direct Messages history endpoint exposed the outbound but not C's Chat reply.
Using the app's Chat history source then completed one page, added four new
events, displayed the reply marker and changed tracking to `replied`. A second
Chat refresh completed one page with zero new events, keeping `replied`.
The stored reply has signature verification, recipient author ID and a known
timestamp; the initial plaintext request remains labelled API-authenticated.
The UI now defaults reply sync to Chat and explains where message requests may
appear. This is one live receiver configuration, not a guarantee that every X
account can receive first contact or that encrypted initialization works.

Migration 0010 was rehearsed on a database copy and backed up before the live
upgrade. It adds separate API-authenticated plaintext provenance and an audit for
the denied-key/no-DM owned-test review. Existing records and reservations remain.
Automated coverage includes explicit plaintext permission, exact approved text,
same-token sender/capability checks, no automatic fallback, uncertain-write blocks,
history source cursor separation and preservation of stronger signature verification.

Final checks: 165 application tests passed in 238.193 seconds, two shared-ledger
tests passed, and the credential-free startup/restart check passed at migration
0010. The final regression exercises a Direct Messages send followed by a Chat
reply and asserts that the UI selects Chat history. The local install check still
cannot load the optional SDK; the separately running server's live Chat sync did
verify C's signed reply. WRITEUP.pdf was re-rendered from the current Markdown,
confirmed as one A4 page, and visually inspected.
An earlier demo ending was re-rendered from UTF-8 caption source to remove the obsolete
no-third-account/no-DM-route claims. Duration remains 199.72 seconds; full video
decoding passed. This updates captions, not the recorded A-to-B actions.

## Fresh end-to-end recording and mixed history fix

The current demo uses one new browser recording, with no earlier footage or
recipient screenshots inserted. It runs live X seed discovery for ShreenabhA
(one profile, five original posts), then fresh local vLLM inference. Model writing
or review did not pass, so the actual template fallback is shown and labelled.
The operator edits, saves, inspects saved evidence and approves the prospect's
revision. The demo then uses the owned-C form, records consent, saves and approves
a distinct test revision, types the exact recipient confirmation and sends once.
The discovered prospect is not contacted.

The recorded message `E2E-011749` was accepted as an encrypted Chat message.
The operator confirmed C received it and replied `REPLY-E2E-011749`. Chat sync
observed the exact signature-verified reply and tracking became `replied`.
The second sync completed one page with zero new events. The recording returns
to Needs attention and ends with explicit limits. A and C already had history;
this validates deliberate controlled repeats, separately from the earlier
successful plaintext first-contact test.

Preparation revealed that an initial plaintext request was being included in
strict encrypted key recovery. The fix uses versioned encrypted events and
conversation-key events for recovery, preserving signature checks and the ban
on replacing missing keys. Three regression cases cover successful mixed-history
recovery, invalid key signatures and plaintext-only history refusing initialization.
Blocked preparations made no message write or new send reservation. The successful
fresh take ran after verifying that FastAPI had restarted with the current code.

Application suite: 168 tests passed in 38.571 seconds. The current WRITEUP.pdf
matches the 168-test Markdown and remains one A4 page. The final MP4 is 214.68
seconds (3:35 rounded), 1440×900; complete decoding passed. UI actions remain at
normal speed. AI waiting was shortened from about 10 to 7 seconds and the
recipient wait from about 85 to 6 seconds, both with visible acceleration labels.
PIN entry occurs in a separate unrecorded context. The video is supplied
separately from the allowlisted source ZIP.
