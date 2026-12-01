# Architecture

## Runtime and ownership

`run.py` starts `app.main.create_app()` on loopback port 3000. FastAPI serves
Jinja2 forms, with blocking service work run outside the event loop. SQLAlchemy
sessions persist SQLite state; Alembic upgrades through `0010` at startup.
Startup recovers interrupted workflow attempts conservatively; it does not send
messages or contact external providers. This is one operator's local workspace.

Configuration comes from `.env` and environment variables. `.local` holds tokens,
application DB, shared send ledger and browser-session secret. The OAuth CLI and
web share this default location. Custom `APP_DATA_DIR` only affects web storage.

## Evidence to approval

Campaigns contain a declared audience and bounded topic/seed discovery settings.
Discovery stores profiles/posts and merges repeated user IDs in SQLite before any
screening call so paid X reads are never lost. When an LLM is configured (default
local setup: `mlx-community/Qwen3.8-27B-4bit` on `mlx_vlm.server`), `app/llm.py`
screens each discovered account outside the DB write lock using a bounded
enum-only JSON call (`max_tokens=160`) and maps validated enum codes into
code-owned labels (`Work signals`, `Check account type`, `Needs evidence`) so
untrusted profile/post text never generates free-form text into SQLite. If AI is
unconfigured or unreachable, there is no regex fallback — candidates remain
`Needs evidence` for manual review, connection errors circuit-break the rest of
the run, and **Re-screen with AI** can screen saved evidence later with zero X
API calls. The human still makes the shortlist decision. Controlled-test campaigns
instead bind an owned recipient through direct lookup and never claim audience
qualification.

The AI graph assesses candidate fit and evidence strength independently. Input
includes campaign audience, public bio and up to three recent posts. Code assigns
opaque references to available excerpts; the model selects references rather than
inventing quote text. Selected sources are resolved back to exact evidence.
Self-reported roles are identified as such. A relevant role can justify exploratory
language; project-specific language needs supporting project work. Insufficient
evidence returns a research outcome without rejecting the candidate.

A writer proposes an opening; the app adds its fixed GenAI Fund invitation. A
reviewer checks the complete message against selected evidence. One rewrite is
allowed, then a fixed grounded template is used if writing/review fails. At most
five calls run, each with 1,200 output tokens. There are no model tools, external
retrieval or remote graph tracing. Untrusted source instructions remain data.
Structural validation and references reduce risk; model review is not a truth
guarantee. Private messages never enter this pipeline.

`GenerationRun` stores the attempt/suggestion. It does not create `Draft` revisions.
Only explicit Save creates an immutable revision with its evidence snapshot;
optimistic base-revision checks reject stale forms. Line endings are normalized
for duplicate detection. Approval binds to that saved revision. Editing requires
new approval; sending resolves the approved saved text, not browser-submitted text.

## Consent and send state

Contact permission is sender/recipient scoped across campaigns and recorded
separately from draft approval. Statuses are unknown, consented, first_outreach,
opted_out and already_contacted (migration `0009` added first_outreach). The
operator records the basis and evidence; open DMs or a follow are not inferred
consent. Normal send requires shortlist, saved approval, a consented or
first_outreach basis, sender identity, fresh Chat unlock and an unreserved initial
recipient slot, so first outreach yields at most one message per sender/recipient.
Controlled tests accept only consented (owned receiver) and refuse first_outreach.

The database's `SendAttempt` uniqueness and shared `send_ledger.py` ledger reserve
sender/recipient before external writes. The shared ledger also covers CLI sends.
Pending/unknown outcomes block retries. Because SQLite transactions and X writes
cannot be atomic, a crash can conservatively block a send that never reached X.
This is duplicate prevention, not a claim of exactly-once network delivery.

Controlled repeats use `ControlledTestSend` and separate ledger reservations.
They require an accepted prior contact, a distinct saved/approved test message,
explicit ownership/recipient confirmation and current consent. They do not delete
initial reservations or allow ordinary campaigns to resend. Unknown attempts,
duplicate body/revision and reused remote message IDs remain blocked. Each owned
recipient keeps one controlled-test campaign; creating another for the same handle
or account ID reuses it, so repeat tests stay in one revision history.

The home page's attention summary (`app/attention.py`) is derived from stored send,
setup, run, draft, permission and verified-message records. It makes no network
calls and never renders private message text. Sender-specific items (replies,
opt-outs, sync failures, approved messages) use only the unlocked sender; unknown
send/setup outcomes are listed for every sender, labelled, while Chat is locked.

Archiving sets `Campaign.archived_at` (migration `0008`). Archived campaigns stay
readable and keep every record; discovery, review, draft, generation and send routes
refuse them with 409 until restored. Contact permission is sender/recipient scoped,
so recording an opt-out is never blocked by archiving.

Session approvals let the operator pre-approve two scopes, X API reads and AI
evidence sharing, for 60 minutes in the signed session cookie. Each record carries
a per-process boot ID, so a restart invalidates it. Routes accept either the
per-action checkbox or an active approval for that scope. Sends are outside both
scopes and keep their typed confirmation.

## Chat cryptography boundary

The optional native `chatxdk==0.7.2` adapter recovers A's keys using A's passcode.
Unlock state is in memory, bound to the browser session and expires after ten
minutes. B contributes public keys only; B's passcode is never requested. No
passcode or unlocked private/conversation key is persisted. Mutable buffers are
cleared on lock/expiry; immutable Python copies limit erasure guarantees.

Existing-conversation sends verify peer key bindings and recover existing key
history. They never deliberately replace missing/unrecoverable existing keys.
New-conversation initialization is explicit opt-in and only allowed when history
is empty/not-found and metadata returns not-found, or a matching direct scaffold
with no reported timestamps/newest event and explicitly empty history (zero
events, has_more=false, no cursor or key events). A metadata 200 alone is not
evidence of an initialized conversation. Verified key bindings are used
to prepare an in-memory conversation key, wrapped recipient/sender keys and signed
payloads. Identity and absence are checked again with the same access token before
writing. The acknowledged canonical conversation ID is checked before sending.
Wrapped keys/signatures may be persisted; raw keys are not. A concurrent external
client can still race this check: the API supplies no cross-client atomic absence
reservation. In the owned new-recipient test X denied encrypted key registration;
the successful first-contact request used the separately approved Direct Messages
route described below. Encrypted initialization itself remains unverified live.

## Inbox and reply tracking

Inbox contains stored candidates/conversations, not an account-wide inbox crawler.
Each approved sync reads up to three pages of ten events plus key metadata.
Pages commit independently with cursors. Continue resumes; latest restarts a scan
and replaces the continuation cursor after a successful page. Existing messages
are retained and deduplicated; end-of-scan is not a complete-history guarantee.

SDK verification results must match original ciphertext (`original_b64`) or an
unambiguous sequence ID before text is persisted. Unknown/invalid/unverified
events never become trusted encrypted message bodies. Plaintext is separately
labelled API-authenticated, without a signature-verification claim. `replied`
requires authenticated recipient text with a known timestamp after the tracked
outbound message. Own messages,
earlier text, reactions, edits and system events do not qualify. A matching
outbound event can verify an uncertain send was observed, but never clears its
reservation or enables an automatic retry. Controlled tests track their latest send.

## Storage and operational limits

Public evidence and revision snapshots are local SQLite records. Verified private
text is also plaintext locally; the UI hides it while locked. OAuth tokens and the
session secret are local files. No database encryption, multi-user auth, webhook
consumer, automatic follow-up, automatic opt-out classification or message
edit/delete/TTL propagation is implemented. The operator reviews opt-outs and
updates contact permission. Backups must protect the entire `.local` directory.

Tests substitute X/LLM/Chat boundaries to check approval, consent, concurrency,
unknown outcomes, source validation and reply verification. Native SDK smoke tests
cover real cryptographic operations with ephemeral keys. Only the separately
listed UI checks in [VALIDATION.md](VALIDATION.md) are claims of live operation.

## Review fixes

Campaign operations reserve an in-process slot across discovery, AI generation
and sending. Archive refuses while that slot is occupied; completion or failure
releases it. This assumes the single application process started by run.py, not
multiple workers. The shared send gate also rechecks archived state before
reserving any initial or controlled send. Existing durable send reservations
remain unchanged.

Attention queries scope sender-specific records to the unlocked sender. Locked
views show campaign decisions and an unlock prompt, without aggregating private
reply counts across accounts. Message progress uses verified tracking and matches
the tracked message to the displayed controlled revision before completing Track
reply. It never grants sending permission.

First-outreach eligibility checks sender/recipient opt-out history when recording
the basis and again at each send gate, including after preparation. Changing the
current status to unknown cannot erase the restriction. Older opt-out rows without
event history are preserved in the log before a status transition. New explicit
consent may authorize contact, subject to the unchanged send ledger restrictions.

## Explicit message request support

`app/delivery.py` selects a mode from expanded participant `receives_your_chat`.
It prepares either the existing encrypted payload or an exact-text plaintext
request with a fresh local message UUID and no key registration. Explicit plaintext
approval is independent from normal send confirmation. The transport rechecks
identity/capability with its write token; it never catches a rejection and retries
with a different mode. Ledger reservation precedes every message POST variant.
The Direct Messages route posts the exact approved `text` to
`dm_conversations/with/{recipient_id}/messages`; a matching conversation ID and
numeric server `dm_event_id` establish API acceptance. The local UUID stays in
the reserved payload while the server ID is used for history matching. The Chat
content alternative returned `message-request-not-supported` for the new pair.

Chat is the default history source even after a Direct Messages send: live testing
showed Chat replies absent from the legacy DM endpoint. Both sources have bounded
read adapters and share deduplicated local storage; a source marker binds the
active continuation cursor, so changing source requires a fresh latest scan.
Signature-verified text cannot be overwritten by weaker API-authenticated text.
Encrypted send preparation recovers keys only from versioned encrypted events
and conversation-key events. An earlier plaintext request is excluded from that
strict key-recovery input; it is not evidence for rotating or initializing keys.
Invalid key signatures and plaintext-only existing history still block encryption.

Migration 0010 adds SendResolution audits and ChatEvent.api_authenticated. A
manual owned-test resolution accepts only the known denied-key/no-DM branch,
an explicitly inspected receiver, and an empty API history/scaffold. DB and shared
ledger keep the initial rows; a two-DB interruption conservatively blocks the
next test until the review finishes. This does not implement general timeout
recovery or retry regular outreach. A separate keyless decoder handles plaintext;
cryptographic verification remains strict for encrypted events. Reply tracking
accepts either labelled provenance and still requires recipient text after send.
