# Validation

What has been checked live with real X accounts, and what has not. All live sends
went only to the operator's own accounts (A sends; B and C receive).

## Deployed server (December 7, 2026)

Google Cloud `e2-micro` (free tier, US region, Ubuntu 24.04) with Docker Compose
and Caddy, following [DEPLOY.md](DEPLOY.md), at an `sslip.io` address. AI through
OpenRouter (`qwen/qwen3.8-flash`).

| Check | Result |
| --- | --- |
| HTTPS | Let's Encrypt certificate issued by Caddy; HTTP redirects to HTTPS; HSTS and `X-Frame-Options: DENY` sent |
| `/health` from outside | 200. Answered 502 for about a minute while the app container started |
| Login page, sign in, forced password change | Worked |
| Connect X | Worked after the server's callback URL was added in the X developer portal (before that, X showed "You weren't able to give access to the App") |
| Find people with AI screening | Worked |
| AI draft for a discovered person | Written from their public posts and ending with the campaign's closing line; **not sent**, as it was a stranger |
| Own-account test A to B | Three sends (07:41, 08:05, 08:09 UTC) accepted by X and found in the conversation history |
| Reply tracking, B uses encrypted X Chat | B's replies could not be read (no Chat keys on the server). **Before the fix** they showed as "Unknown, time unknown", B stayed "Accepted" and every check ended in "Needs attention". **After the fix** each encrypted event from B shows with its time, right after each test message; B shows **"Seen or replied"**; the check completes and loads history back to November (18 events). 9 events without a sender or time are summed up in one line |

Setup notes found on the way (now in DEPLOY.md): swap is needed on 1 GB RAM,
`newgrp` is missing on Google's Ubuntu image (reconnect SSH instead), and the
VM must not be stopped, or its IP and the web address change.

The app cannot tell an encrypted reply from a reaction or a read receipt: X
encrypts the kind of event too. B's events came within a minute of each test
message, so they may include read receipts. "Seen or replied" says only what
is certain; the link opens X Chat to read the content.

## Hosted mode (December 5, 2026)

Run on the operator's Mac with `APP_MODE=hosted`.

| Check | Result |
| --- | --- |
| App login, forced password change | Worked |
| Connect X in the browser | Worked after replacing an outdated Client Secret in `.env` (first error: `unauthorized_client`) |
| Discovery with AI screening (local MLX Qwen3.8 27B) | Worked; with the AI server off, the app showed the "AI could not sort" warning |
| AI search ideas | 3 to 4 usable searches; a stray `AND` from the model is now removed by code |
| AI draft for a discovered stranger | Drafted and reviewed, **not sent** on purpose |
| Own-account test A to B, plain DM | Sent in one click. **A and B both use X Chat passcodes**; B saw it in Chat after entering B's passcode |
| Reply tracking | B replied; **Check for replies** showed replied |

Result: a plain DM reaches a recipient who uses encrypted X Chat, and the sender
needs no passcode.

## AI providers (December 6, 2026)

Measured with `scripts/llm_speed.py` (the app's real calls on sample public text) and
in the app through the ngrok link.

| Step | Qwen3.8 27B, mlx-vlm (Mac) | Qwen4 35B-A3B, oMLX (Mac) | **qwen/qwen3.8-flash, OpenRouter** |
| --- | --- | --- | --- |
| Screen one person | about 16 s | about 1 s, 0 failures | **about 1.1 s, 0 failures** |
| Suggest searches | about 37 s | 5 to 9 s | **2.4 s** |
| Write one message (up to 5 calls) | 1 to 2 min | about 8 s | **5 to 6 s, 4/4 ai_written** |
| Memory on the Mac | about 17 GB | about 22 GB, often at the limit | none |

Settings that made each one reliable:

- **oMLX:** `LLM_JSON_MODE=plain` (its forced JSON turned drafts into `"..."`),
  `LLM_THINKING=off` (hidden thinking used up the token cap), KV cache compression on,
  and few other apps open (requests failed with HTTP 507 when browser tabs used 7 GB).
- **OpenRouter:** `LLM_THINKING=off` (sent as `reasoning.enabled=false`). A separate API
  key with a spending limit keeps it apart from other apps. Cost of the test runs was
  under one cent; a message costs about $0.002 at listed prices.

Also seen live: an AI draft for a discovered person was written, reviewed and approved
in the app through the ngrok link, and **not sent**, as it was a real company.

## Original submission (November 2026, local mode)

| Check | Result |
| --- | --- |
| Topic discovery | 10 profiles and 10 posts stored |
| Encrypted send A to B, reply, repeat sync | Received; reply verified; second sync added 0 events |
| First contact to C (not following A) | Encrypted key setup denied (HTTP 403); Chat content request denied (`message-request-not-supported`); **plain DM accepted** (HTTP 201) and found under Requests |
| C accepts and replies | Reply visible only in Chat history (not the DM endpoint); synced as replied; repeat sync added 0 events |
| Recorded demo (3:35) | Live discovery, local AI (template fallback shown), approval, encrypted A to C test, signed reply, repeat sync |

A bug found while preparing the demo (a plaintext request was fed into encrypted
key recovery) was fixed with regression tests.

## Not yet checked live

- A plain text (unencrypted) reply on the deployed server; B's replies were all
  encrypted.
- First contact in hosted mode to an own account that does not follow the sender
  (the same DM route worked for C in November).
- The browser confirmation on "They asked to stop" (server behavior is tested).
- Encrypted first contact to a new recipient (denied by X; not used in hosted mode).
- Many users at once, other platforms besides macOS and Windows.

## Automated checks

```bash
.venv/bin/python -m unittest discover -s tests   # 225 tests on MaiDang/hosted-revamp
.venv/bin/python -m unittest test_send_ledger    # 2 tests
```

Tests replace X and the AI with fakes. They cover approval and send gates,
duplicate and unknown-result blocking, opt out and undo, login and lockout, OAuth
state checks, one X account and private campaigns per app user, AI output validation (sources, search ideas), paging and merging
searches, reply tracking (including encrypted replies in hosted mode) and history sources. Fake services prove the rules, not
live delivery.

The Docker image builds for `linux/amd64` and starts with the login page and
`/health` working (checked December 4, 2026, and on the Google Cloud server on
December 7, 2026).
