# Architecture

A FastAPI app with Jinja pages and SQLite. One process serves one team. All
slow work (X, AI) runs in a worker thread, and every external call has a fixed limit.

## Two modes

| | Hosted (`APP_MODE=hosted`) | Local (default, original submission) |
| --- | --- | --- |
| Who can open it | Users with an app login | Anyone on the computer (loopback only) |
| Connect X | **Connect X** button (OAuth 2.0 + PKCE), one X account per app user | `x_probe.py connect` command, one X account |
| Sending | X Direct Messages API, plain DM | Encrypted X Chat; needs the sender's passcode |
| Reading replies | Plain text replies; an encrypted X Chat event from them shows as "Seen or replied" (sender and time only, read it on X) | Decrypts X Chat replies with the passcode |
| Backend class | `app/direct.py` `DirectBackend` | `app/chat.py` `XChatBackend` |

Both modes share the same campaign, approval and duplicate guards.

**Several users in hosted mode:** each app user has their own campaigns
(`campaigns.user_id`) and their own X connection (`data/x_accounts/user-<id>/`).
One check in the login dependency answers 404 for any `/campaigns/<id>` path the
user does not own; the home page, Inbox and alerts list only the user's own
campaigns and the people in them. Opt-outs and the one-message rule apply to each
X account. Campaigns from before this change belong to the first user, and an old
shared X connection (`data/tokens.json`) is not given to anyone: connect again in Settings.

## Main parts

| File | Job |
| --- | --- |
| `app/main.py` | Routes, login check, session approvals, one operation per campaign at a time |
| `app/auth.py` | App users: scrypt hashes, forced password change, lockout after 5 failures |
| `app/x_client.py` | X API calls: search, profiles, token refresh, OAuth code exchange, DM send |
| `app/discovery.py` | Save people and posts, then AI screening; failures never erase earlier labels |
| `app/llm.py`, `app/ai_workflow.py` | AI prompts, output checks, and the drafting graph (LangGraph) |
| `app/drafting.py`, `app/generation.py` | Saved versions, approval, AI suggestions |
| `app/sending.py`, `app/delivery.py`, `send_ledger.py` | Send gates, reservation before the X call, result tracking |
| `app/inbox.py` | Read conversation history and decide if they replied |
| `app/attention.py`, `app/optout.py` | Home page alerts; spotting replies that ask to stop |

## Finding people

1. **Search.** Topic search asks X for up to 10 recent posts, most relevant first,
   and remembers X's next page token so **Find more** gets new results. Seed search
   reads up to 3 accounts and 5 posts each.
2. **Save first.** Profiles and posts are stored before any AI call, so paid X
   reads are never lost.
3. **Screen.** Each new person gets one AI call that must return two codes from a
   fixed list. Code turns them into labels and fixed text, so profile text can
   never inject words into the app. If AI is off or unreachable, people are marked
   "Not sorted by AI"; nothing is guessed.
4. **AI search ideas** (optional). One AI call proposes 2 to 4 searches from the
   campaign and the people already chosen or skipped. Code removes unsafe
   operators, handles, links and `AND`. The operator edits them and picks which run;
   results are merged and people found by several searches are flagged.

## Writing a message

1. AI judges fit and evidence strength, then picks **one excerpt by reference**.
   Code copies the exact text from the stored post; the AI never writes quotes.
2. A writer drafts the opening; code rejects links, emails and sender claims and
   adds the campaign's human-written closing line.
3. A reviewer checks the full message against the source. One rewrite is allowed,
   then a fixed template is used. At most 5 calls.
4. Nothing is saved automatically. The operator saves a version and approves that
   exact text. Any edit needs a new approval.

## Sending once

- **Contact basis.** Hosted mode records "first introduction" when Send is clicked
  (or "own test account" for tests). "They asked to stop" blocks the pair for good;
  only a later recorded "they agreed" can reopen it. "Already contacted" can be undone.
- **Reservation before the call.** A unique database row and a separate ledger
  file reserve the sender and recipient before X is called.
- **Unknown means blocked.** If X does not confirm, the attempt stays "unknown",
  shows on the home page, and blocks any retry. The app prefers a missed message
  to a double message.
- **Own-account tests** may repeat only with a new approved message, never as a
  retry of an unknown result.

## Replies

**Check for replies** reads up to 3 pages of 10 events. Chat history is the default,
because replies after a message request is accepted often appear only there.
"Replied" needs a real text message from the recipient after the tracked send.
Private messages are stored locally and never sent to AI.

## Security and data

- Hosted: every page needs a login; cookies are HTTPS only when the public URL is
  HTTPS; sessions last 12 hours; forms carry a CSRF token; responses send
  no-store, frame and content-type headers.
- X tokens, the database and private replies are stored unencrypted in the data
  folder (`.local` or the Docker volume). Keep the server private and backed up.
- Deployment: Docker with Caddy for automatic HTTPS (see [DEPLOY.md](DEPLOY.md)).

## Known limits

- X search matches exact words from the last 7 days only.
- X search cannot filter by where people live. When the campaign's "Who" names a
  place, the AI judges each person's free-text X profile location (plus first-person
  bio or post statements) as in region, outside or unclear, and lists people in the
  region first. Many profiles have no usable location; those stay "unclear".
- One app process; operation locks are in memory.
- No automatic follow ups, no automatic opt-out handling (only a hint), no
  multi-team separation of data.
- Encrypted first contact to a new recipient was denied by X in testing; hosted
  mode does not use it.
- Hosted mode has no Chat keys, so it cannot read replies sent in encrypted X
  Chat. It records who sent them and when, marks the person "Seen or replied",
  and links to X to read them; it cannot tell a reply from a reaction or a read
  receipt.
