# GenAI Fund outreach prototype

## Approach

I built a local FastAPI workspace around a human-reviewed outreach workflow:
campaign, bounded X discovery, public evidence, shortlist, AI suggestion, explicit
save, approval, consent, send and verified reply tracking. SQLite and versioned
migrations preserve decisions and revisions. The UI shows sources beside the
message so an operator can judge the claim before approving it. Controlled tests
can directly select an owned recipient without misrepresenting campaign fit.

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

I prioritized observable, deliberate actions over unattended volume. Each X/AI
operation needs UI confirmation and has request bounds. Recipient permission is
separate from operator approval. The Chat integration unlocks only sender A with
A's passcode; recipient B supplies public keys. Private keys stay in memory with
short expiry. Local private message text remains plaintext, making this suitable
for a trusted local operator rather than a production multi-user service.

Sender/recipient reservations span CLI and web. Uncertain network writes block
automatic retry instead of risking duplicate outreach. Controlled tests permit
explicitly approved, distinct repeat messages without resetting initial-send
history. Reply tracking counts verified recipient text after the tracked send,
excluding own messages, old text and non-message events.

The operator confirmed real discovery, A-to-B receipt, B's reply, and a repeated
sync with zero new events. Automated checks cover approval, consent, deduplication,
source validation, key handling and uncertain outcomes. New-conversation setup has
fake-boundary tests and real SDK cryptographic checks with ephemeral keys, but no
new-recipient live test; no third owned account was available. That limit is
explicit rather than inferred from tests.

## Costs, AI assistance and next steps

Topic discovery reads at most ten posts and included authors. AI uses at most five
calls of 1,200 output tokens each; input tokens also cost money with hosted models.
Local vLLM trades provider charges for GPU resources. X's published November 16
prices imply about $0.15 for ten new posts and ten new authors, excluding other
calls; actual endpoint billing and credits must be checked in the console. See
the official pricing link and request bounds in README.

Codex assisted implementation, tests, prompt refinement and documentation. I
reviewed code and checked behavior through owned-account UI runs. Failures informed
changes: role-based prospects no longer require project evidence, exact source
references replace model-generated quotes, and unchanged browser line endings do
not create duplicate revisions. Automated model review supplements human review.
Next priorities are a live new-recipient test, reviewed uncertain-write recovery,
retention/encryption controls, and deployment authentication before wider use.
