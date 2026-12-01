# GenAI Fund outreach prototype

## Approach

I built a local FastAPI workspace around a human-reviewed outreach workflow:
campaign, bounded X discovery, public evidence, shortlist, AI suggestion, explicit
save, approval, consent, send and verified reply tracking. SQLite and versioned
migrations preserve decisions and revisions. The UI shows sources beside the
message so an operator can judge the claim before approving it. A progress bar on
each message page names the next step, and a home-page **Needs attention** panel
lists unknown send outcomes, failed runs, replies awaiting an answer, drafts to
review and approved messages not yet sent. Controlled tests select an owned
recipient directly, one campaign per recipient, without implying campaign fit.

Candidate fit and evidence strength are separate. A robotics founder's bio can
justify an exploratory introduction even when recent posts do not demonstrate
concrete project work. Project-specific wording needs stronger evidence. A
research-needed outcome preserves the candidate rather than rejecting them.
AI selects opaque excerpt references; code resolves exact source text. A writer
and reviewer run in a bounded LangGraph workflow, with at most one rewrite and a
fixed-template fallback. The app supplies the GenAI Fund invitation. Generation
creates a suggestion; only an explicit save creates a revision, and approval
applies to that exact saved text. Private conversations never enter AI inputs.

## Tradeoffs and validation

I prioritized observable, deliberate actions over unattended volume. Paid X reads
and AI evidence sharing need UI confirmation, per action or through a revocable
60-minute session approval that a restart clears; every send still needs its own
typed recipient confirmation. All operations have request bounds. Each recipient
needs a recorded contact basis separate from draft approval: explicit consent, or
an operator-approved first outreach that allows exactly one introduction. Chat
unlocks only sender A with A's passcode. Encrypted delivery uses recipient public
keys; X's unencrypted capability permits a separately approved Direct Messages
request. Failed encrypted sends never trigger an automatic fallback. Private keys
stay in memory with short expiry. Local private text remains plaintext: this suits
a trusted local operator, not a multi-user service.

Sender/recipient reservations span CLI and web. Uncertain network writes block
automatic retry instead of risking duplicate outreach. Controlled tests permit
explicitly approved, distinct repeat messages without resetting initial-send
history. Reply tracking counts authenticated recipient text after the tracked send,
excluding own messages, old text and non-message events. Archived campaigns keep
their history but refuse changes. Discovery screening uses the configured LLM
(`mlx-community/Qwen3.8-27B-4bit`, enum-only JSON capped at 160 output tokens
per account, mapped to code-owned labels) without regex fallback, and the full
LangGraph drafting workflow runs per shortlisted candidate when drafting.

The operator confirmed real discovery, A-to-B receipt and reply. New owned C,
not following A, received a Direct Messages request in Requests → Other, accepted
and replied. Chat sync verified C's reply; a second refresh added zero events.
Encrypted key setup and Chat content requests to C were denied, prompting an
explicitly approved test of the separate DM route. The application has 168 tests
covering workflow gates, sources, keys, uncertain writes and history provenance.
Successful encrypted initialization to a new recipient remains unverified live.

## Costs, AI assistance and next steps

Topic discovery reads at most ten posts and included authors. AI uses at most five
calls of 1,200 output tokens each; input tokens also cost money with hosted models.
Local vLLM trades provider charges for GPU resources. X's published November 16
prices imply about $0.15 for ten new posts and ten new authors, excluding other
calls; actual endpoint billing and credits must be checked in the console. See
the official pricing link and request bounds in README.

Codex assisted implementation, tests, prompt refinement and documentation. Claude
Code assisted a final UI/UX review: it walked every page in a browser at desktop
and phone width, measured text contrast, and implemented the fixes with tests. I
reviewed each change, checked it in the running app before committing it;
one review caught an inflated test count caused by inherited test classes. Failures
informed changes: role-based prospects no longer require project evidence, exact
source references replace model-generated quotes, and unchanged browser line
endings do not create duplicate revisions. Next priorities are broader recipient
compatibility checks, AI fit screening of discovered people before shortlisting,
reviewed uncertain-write recovery, retention/encryption controls, and deployment
authentication before wider use.
