# GenAI Fund Outreach Workspace

A local, single-operator FastAPI workspace for finding relevant people on X,
reviewing public evidence, drafting outreach with AI, approving an exact revision,
and tracking a Chat message sent on a recorded contact basis, plus the reply. SQLite persists the workflow.

Live checks completed: discovery, a message from owned account A to owned account
B, B receiving and replying, verified reply sync, and a second refresh returning
zero new events. A new owned recipient C, not following A, received a first
message request through the Direct Messages API in **Requests → Other**, accepted
it and replied; Chat sync showed `replied` and a repeat sync added zero events.
Encrypted key initialization to that recipient was denied; the successful request
used an explicitly approved unencrypted route. See [VALIDATION.md](VALIDATION.md).

## Hosted mode (new)

The app can also run on a server for a team: `APP_MODE=hosted` adds a login page
(scrypt password hashes, forced password change, lockout), lets users **Connect X**
in the browser (OAuth 2.0 with PKCE), and sends through the X Direct Messages API,
so no Chat passcode or encryption SDK is needed. All approval, contact basis and
"never twice" guards are unchanged. Campaigns now also have a **goal** and a
human-written **closing line** used in every draft.

Live check (December 5, 2026, hosted mode on a local machine): login, Connect X,
discovery with AI screening, AI drafting, a one-click A to B test send through
the Direct Messages API (both accounts use X Chat passcodes) and reply tracking
all worked. Details in [VALIDATION.md](VALIDATION.md).

- Using it: [QUICKSTART.md](QUICKSTART.md) (one page).
- Putting it on a free server with HTTPS: [DEPLOY.md](DEPLOY.md) (Docker + Caddy).

## Prerequisites

- Python 3.12; Windows x64 is the tested platform.
- Your own X developer app, OAuth client ID/secret, API access and sufficient credits.
  Register callback `http://127.0.0.1:3000/auth/x/callback`. Requested scopes:
  `tweet.read users.read dm.read dm.write offline.access`.
- For Chat: sender A already has Chat keys and knows A's passcode. Encrypted delivery requires recipient Chat keys and eligibility. If X reports
  `receives_your_chat=unencrypted`, an explicitly approved message request can use
  the Direct Messages API without recipient keys or conversation-key setup.
  `none` blocks sending. B's passcode is not required. Use owned/test
  accounts or recipients who have agreed to contact.
- Optional AI (discovery screening & drafting): a Chat Completions compatible
  endpoint supporting structured JSON responses. Configured for local Apple
  Silicon MLX serving via `mlx-vlm` with `mlx-community/Qwen3.8-27B-4bit`
  (`http://127.0.0.1:8080/v1`, ~17–22 GB unified memory). Model download and
  server setup are separate prerequisites; they are not included in a Python
  setup time estimate.

The UI starts without X or AI credentials. Discovery/sending need X; controlled
delivery tests can use a manually written message without AI.

## Setup (PowerShell)

From the project root:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-lock.txt -r requirements-chat.txt
Copy-Item .env.example .env
notepad .env
```

Keep an existing `.env` instead of overwriting it. Fill in `X_CLIENT_ID` and
`X_CLIENT_SECRET`. Keep the default `.local` data directory: the OAuth CLI uses
that directory, while `APP_DATA_DIR` only changes the web application's storage.
The optional native Chat SDK is pinned to `chatxdk==0.7.2`; a previous `.local/sdk`
installation is also supported, but is not supplied in the source archive.

For local Apple Silicon MLX screening and drafting (`mlx_vlm.server --model mlx-community/Qwen3.8-27B-4bit --port 8080`):

```dotenv
LLM_API_KEY=local
LLM_MODEL=mlx-community/Qwen3.8-27B-4bit
LLM_BASE_URL=http://127.0.0.1:8080/v1
LLM_TIMEOUT_SECONDS=120
```

A single local `mlx_vlm.server` process handles both discovery screening
(enum-only JSON, capped at 160 output tokens per account) and AI drafting. A
hosted Chat Completions provider can instead use its HTTPS base URL, API key
and model ID. Public evidence and proposed message text are shared with the
drafting provider only after explicit UI confirmation, either per generation or
through a session approval (see below). If AI is unconfigured or unreachable
during discovery, profiles and posts are still saved as `Needs evidence` for
manual review with no regex fallback, and can be re-screened later via
**Re-screen with AI (0 X calls)**.

Connect X with the web server stopped (both use port 3000):

```powershell
.\.venv\Scripts\python.exe x_probe.py connect
.\.venv\Scripts\python.exe run.py
```

Open `http://127.0.0.1:3000`. Startup creates/migrates SQLite to revision `0010`
without calling X or AI. Keep this prototype on loopback; it has no multi-user
authentication or production deployment hardening.

## Campaign workflow

1. Create a campaign with an audience description and topic query or seed handles.
2. Approve a bounded discovery run. Discovered profiles and posts are stored in
   SQLite first, then screened via the configured LLM (`mlx-community/Qwen3.8-27B-4bit`,
   enum-only JSON, max 160 output tokens per account) — or left as `Needs evidence`
   for manual review if AI is unconfigured/unavailable (no regex fallback). You
   can also re-screen already-saved accounts later with **Re-screen with AI (0 X calls)**.
   Inspect bio, source posts and screening signals; shortlist a candidate yourself.
   Filter the list by review state (All, Unreviewed, Shortlisted, Dismissed);
   shortlisted people show a **Compose / review message** button. People are listed
   by review state (shortlisted, unreviewed, dismissed), then screening signal
   (`Work signals` first), newest source post, and name.
3. Generate an AI suggestion, if configured. Assessment separates candidate fit
   from evidence strength. Concrete project work can support a project-specific
   opening; a relevant self-reported role can support exploratory outreach.
   `needs_research` means no generated draft, not automatic rejection.
4. Read the suggestion against its exact source. Generation does **not** save a
   draft revision. Edit, explicitly save, then approve the saved revision.
   Editing creates a revision requiring fresh approval. Unchanged text is not
   saved twice, including Windows/browser line-ending differences.
5. Unlock Chat for A using A's passcode in Settings. Unlock is browser-bound and
   lasts at most ten minutes. Record a **contact basis** for the recipient:
   - **Explicit consent**: the person agreed to this outreach (source, date, scope).
   - **First outreach** (normal campaigns only): you reviewed the evidence and
     approve one personalised introduction to someone not contacted before. Record
     why this person and why now. It allows a single message and is never repeated;
     the recipient can opt out. Respect X's rules and the recipient's message settings.
   - **Opted out** / **Already contacted** block sending. A recorded opt-out
     permanently disqualifies this sender/recipient pair from **First outreach**,
     including after changing the status to Unknown. Contact requires newly
     recorded explicit consent; previous send reservations still block repeats.
   Shortlisting, draft approval, an open inbox or a follow are not a contact basis
   by themselves.
6. Confirm the recipient and approved revision in the send form. For an eligible
   new encrypted conversation, explicitly opt into key initialization. An
   unencrypted request needs its separate approval; choose **Direct Messages API**
   for a message request. Unknown send outcomes block retries. Normal outreach
   permits one initial send per sender/recipient.
7. The recipient may need to open **Requests → Other** in X and accept the
   request. Open the app conversation and sync using **Chat API**, including
   replies after request acceptance. No automatic follow-ups run.

The message page shows a progress bar for these steps (Shortlist, Save draft,
Approve, Unlock Chat, Contact basis, Send, Track reply) with the next action and
a link to it. It only reflects stored state; it never enables an action. Track reply completes
after a verified reply to the tracked send; an earlier controlled-test reply does
not complete a new revision. Longer
policy explanations are folded under expandable **How … works** sections.

## Needs attention

The home page starts with a **Needs attention** panel built from local records
only (opening it makes no X or AI request). Each item links to the page where you
act on it:

| Group | Shows |
| --- | --- |
| Blocked or failed | Unknown send, controlled-test or conversation-setup outcomes, including archived campaigns (the unlocked sender's; every sender's, labelled, while Chat is locked); latest failed/interrupted discovery, sync or AI attempt; approved messages for recipients who opted out |
| Replies waiting for you | Conversations whose latest verified message is from the recipient. Only the unlocked sender's conversations are counted and listed. Message text is never shown here |
| Next decisions | Saved revisions awaiting approval and approved messages not yet sent, in active campaigns |

Sync failures, opt-outs, replies and approved-message actions use the currently
unlocked sender. While locked, these are hidden with an unlock prompt; unknown
outcomes stay visible for every sender with the sender ID shown, and campaign
failures and drafts awaiting review remain visible.
Replies are detected from the last sync, so sync a conversation to refresh them.

## Archiving campaigns

Use **Archive campaign** on a campaign page to remove it from the dashboard
without deleting anything. Archived campaigns are listed under **Archived
campaigns** on the home page and can be opened or restored there. While archived,
a campaign is read-only: discovery, review decisions, drafting, AI generation and
sending are refused until you **Restore** it. Drafts, consent records, send and
sync history are kept, and sender/recipient send guards still apply across all
campaigns. Recording a contact status (for example an opt-out) remains possible.
A campaign cannot be archived while discovery, AI generation or sending is in
progress. Retry archiving after the operation finishes. Run one application
process, as `run.py` does: operation coordination is local to that process.

## Session approvals

Repeated non-sending actions can be approved once instead of ticking a box each
time. A **Session approvals** panel appears on the pages that use them and in
Settings:

| Approval | Replaces the per-action confirmation for |
| --- | --- |
| **X API reads** | Discovery runs, Chat unlock reads and key recovery, conversation sync (including local storage of verified private messages), controlled-test handle lookup |
| **AI drafting** | Sharing public profile, posts, audience and proposed message with the configured AI provider |

An approval is stored in the signed browser session, covers only its own scope,
and ends after 60 minutes, when the app restarts, or when you click **Revoke**.
While it is active, each covered action shows "Covered by your session approval"
instead of a checkbox; the server still checks the approval on every request.
Request bounds per action are unchanged. **Sending is never covered:** every send
still needs the typed `SEND TO`/`TEST TO <recipient ID>` phrase plus one checkbox,
and the recipient contact basis and ownership attestations stay per recipient.

AI may make mistakes. Source selection is resolved and checked by code; model
writing and review are additional aids, not proof of truth. The invitation naming
GenAI Fund is fixed by the app; the human remains responsible for the message.

## Controlled test with only A and B

Use **Controlled delivery test (my accounts)** on the home page. Enter B's handle
and attest that you control B. The direct lookup fixes B's account ID and does
not pretend B qualifies for a campaign. Each owned recipient has a single
controlled-test campaign: entering a handle that already has one opens the
existing campaign without an X lookup, and a renamed handle that resolves to the
same account ID also reuses it. Save and approve a short test message,
unlock A, record B's consent, and complete the `TEST TO <recipient ID>` confirmation.
Check B received it, reply from B, then use **Refresh latest** on A's conversation.
Repeat that refresh without new messages: stored events should not duplicate and
tracking should remain `replied`.

After an accepted earlier send, a distinct, newly approved controlled test message
can exercise the same pair again: save and approve a new revision in the same
campaign rather than creating another one. Reusing a revision/body, an unknown outcome or
opt-out blocks sending. This does not reset the initial outreach ledger or grant
ordinary campaign follow-up permission. No third account is required for that
repeat test; a truly new-recipient live initialization still needs another account.

## Sync, storage and limits

Sync reads at most three pages of ten events plus sender/recipient key metadata.
**Continue history** resumes a saved cursor; **Refresh latest** starts a new scan.
Stored text is either signature-verified encrypted Chat or API-authenticated
plaintext, with separate labels. `replied` requires an authenticated text message
from B after the tracked send; earlier messages, A's messages, reactions, edits,
system events and unknown timestamps do not count. API acceptance is not a read
or delivery receipt. End of scan does not prove every historical event is exposed.

Tokens, SQLite databases, ledger, session secret and verified private message text
are local under `.local`; private text is plaintext at rest and hidden in the UI
while Chat is locked. Never share that directory. Private conversations are never
sent to AI. Passcodes and unlocked keys are not persisted. Mutable key buffers are
cleared on lock/expiry, but Python immutable copies cannot guarantee secure erasure.

There are no automatic discovery jobs, webhooks, full-account inbox import,
automatic opt-out interpretation, message edit/delete propagation, or automatic
recovery/resend after an uncertain write. The new-conversation absence recheck is
not an atomic lock against another X client creating the conversation concurrently.

## Bounded requests and costs

| Action | Bound per UI run |
| --- | --- |
| Topic discovery | One search page, up to 10 posts plus included authors; up to 10 AI screening calls (160 output tokens each) |
| Seed discovery | Up to 3 users and 5 posts per user, up to 4 requests; up to 3 AI screening calls (160 output tokens each) |
| Controlled recipient lookup | One user lookup |
| AI suggestion | Up to 5 model calls, each capped at 1,200 output tokens |
| Chat unlock | Sender/recipient-independent sender metadata/key recovery reads |
| Existing encrypted-conversation send | Up to 4 metadata/history reads and one message write |
| New encrypted-conversation send | Up to 8 metadata/history reads and two writes |
| Unencrypted message request | Up to 3 metadata reads and one message write |
| Owned-test denied-key review | Up to 3 metadata/history reads; no message/key writes |
| Conversation sync | Up to 5 resource requests; at most 30 events |

Bounds are not dollar spending caps. As checked on November 16, 2026, X lists
post reads at $0.005/resource, user reads at $0.010/resource, DM event reads at
$0.010/resource, and DM interaction creation at $0.015/request. Ten new posts plus
ten new authors would be about $0.15 before other calls. Verify endpoint classes,
deduplication and actual charges in your console; Chat key endpoints may have
different accounting. [Official X pricing](https://docs.x.com/x-api/getting-started/pricing).
Local inference uses GPU/electricity; hosted inference follows provider pricing
and includes input tokens, not just the maximum 6,000 output tokens per attempt.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Chat locked | Unlock A in Settings again; expiry/restart loses in-memory keys |
| A confirmation checkbox is missing | A session approval covers it; revoke it in the Session approvals panel to see the checkbox again |
| Approval disappeared | Session approvals end after 60 minutes or an app restart; approve again |
| New controlled test opens an older campaign | That recipient already has one; add a new revision there (restore it first if archived) |
| Campaign actions return "archived" | Restore the campaign from its page or the home page's archived list |
| Send form unavailable | Shortlist, saved approval, recorded contact basis (consent or first outreach), current unlock and ledger status |
| AI source selection unverifiable | Inspect sources/model output; retry or write manually; no saved draft is replaced |
| API 401/402/429 | OAuth/scopes, credits/access or rate limits; do not reset ledgers |
| Recipient has no usable Chat keys | Encrypted delivery is unavailable; an explicitly approved unencrypted request still requires X's matching capability |
| API accepted but recipient sees no message | Check Requests → Other in the recipient's X inbox; acceptance is not a delivery receipt |
| Reply is visible in X but absent from Direct Messages history | Select Chat API and Refresh latest; the two API histories can differ |
| Chat reports message-request-not-supported | This Chat API request was refused; there is no automatic fallback or retry |
| Existing conversation has no recoverable keys | Stop and investigate; app does not deliberately rotate keys to bypass it |
| Unknown write outcome | Inspect account history; automatic retry is intentionally blocked |

## Verification and submission

```powershell
.\.venv\Scripts\python.exe -m scripts.check_install
.\.venv\Scripts\python.exe -m unittest discover -s tests
.\.venv\Scripts\python.exe -m unittest test_send_ledger
.\.venv\Scripts\python.exe -m scripts.package_submission
```

The install check uses a temporary database and no credentials/network. The source
packager uses an allowlist and includes a SHA-256 manifest; it excludes `.env`,
`.local`, `.venv`, Git history, screenshots and the assignment PDF. Its basic
credential-format scan is not a substitute for reviewing files before sharing.

See [ARCHITECTURE.md](ARCHITECTURE.md), [PLAN.md](PLAN.md),
[WRITEUP.pdf](WRITEUP.pdf), [DEMO_SCRIPT.md](DEMO_SCRIPT.md) and
[VALIDATION.md](VALIDATION.md). The demo script is preparation; a recorded 3-5 minute
video must be supplied separately.

New-recipient setup accepts either not-found metadata or a validated empty direct
scaffold: matching account pair, no reported history timestamps/newest event, and
a history response explicitly ending with zero events and no key events. The
scaffold history is checked again with the write token before key registration.

## First-contact delivery mode

Before reserving a send, the app reads X's sender-specific `receives_your_chat`.
`encrypted` keeps the encrypted path. `unencrypted` requires the separate UI
checkbox consenting to a non-E2EE message request; X can read its contents.
`none` or an unknown capability blocks preparation. The request's exact approved
text goes to `POST /2/dm_conversations/with/{recipient_id}/messages` as `text`.
The optional Chat content route uses `content.message.text` for eligible existing
unencrypted conversations; it returned HTTP 403 `message-request-not-supported`
in the new-recipient test. Identity and the unencrypted capability
are checked again with the same token immediately before the one message POST.
A rejected/uncertain encrypted attempt never automatically falls back to plaintext.

All routes keep the same approval, contact-basis, opt-out and duplicate guards.
Plaintext history is decoded by a separate keyless SDK instance, bound to the
API event/author/conversation, and labelled API-authenticated rather than signature
verified. The unlocked encrypted decoder continues rejecting unverified messages.
Chat is the default history source because accepting a DM request can move replies
into Chat history while the Direct Messages endpoint returns only the initial
outbound. Switching history sources requires Refresh latest; a continuation cursor
cannot be reused across sources.

A narrow manual no-DM review is available for an owned test explicitly denied
at conversation-key registration before any DM attempt. The operator inspects
C, confirms the exact ID and approves three state reads. A nonempty history,
timeout, ordinary campaign or changed recipient refuses the review. The original
send and shared-ledger rows remain; an audit marks the denial as no DM sent.
Only a distinct newly saved/approved controlled test may follow, not the reserved
revision and not normal outreach. The review action itself sends nothing.

Official API contracts: [Create a Direct Message](https://docs.x.com/x-api/direct-messages/create-dm-message-by-participant-id)
and [Send Chat Message](https://docs.x.com/x-api/chat/send-chat-message).
