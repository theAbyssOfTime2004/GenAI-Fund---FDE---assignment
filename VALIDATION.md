# Validation

What has been checked live with real X accounts, and what has not. All live sends
went only to the operator's own accounts (A sends; B and C receive).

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

- The deployed server with HTTPS and a hosted AI provider.
- First contact in hosted mode to an own account that does not follow the sender
  (the same DM route worked for C in November).
- The browser confirmation on "They asked to stop" (server behavior is tested).
- Encrypted first contact to a new recipient (denied by X; not used in hosted mode).
- Many users at once, other platforms besides macOS and Windows.

## Automated checks

```bash
.venv/bin/python -m unittest discover -s tests   # 198 tests on MaiDang/hosted-revamp
.venv/bin/python -m unittest test_send_ledger    # 2 tests
```

Tests replace X and the AI with fakes. They cover approval and send gates,
duplicate and unknown-result blocking, opt out and undo, login and lockout, OAuth
state checks, AI output validation (sources, search ideas), paging and merging
searches, reply tracking and history sources. Fake services prove the rules, not
live delivery.

The Docker image builds for `linux/amd64` and starts with the login page and
`/health` working (checked December 4, 2026).
