# Validation record

Updated November 16, 2026. Claims below distinguish observed account behavior
from tests with substituted services. No external send was performed while
preparing this documentation/package.

## Live evidence reported by the operator

| Check | Result |
| --- | --- |
| Topic discovery in the web UI | 10 profiles and 10 posts stored for robotics query |
| Local AI provider | vLLM on port 8000, `qwen3-4b` alias exercised during development |
| Controlled owned-account initial send | A sent; operator confirmed B received |
| Reply sync | B replied; UI showed verified history and `Tracking: replied` |
| Repeat sync without another message | Complete, 2 pages, 0 new events; `replied` unchanged |

The supplied screenshots are private development evidence and are excluded from
the submission archive. The recorded demo has not yet been created.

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

- Actual 3-5 minute demo recording and final submission review.
- Live new-recipient initialization: no third owned X account was available.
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
