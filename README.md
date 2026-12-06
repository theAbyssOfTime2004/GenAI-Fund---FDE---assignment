# GenAI Fund Outreach

Find the right AI and robotics people on X and send each one a short, personal
first message. AI sorts the people found, suggests searches and drafts messages
from their public posts. A person approves every message before it is sent.

## How it works

1. **Create a campaign:** who you want to reach, what you want from them, and
   the closing line of every message.
2. **Find people:** the app searches recent X posts (or reads accounts you
   name) and saves each author with their posts as evidence. AI labels each
   person: *Work signals*, *Check account type* or *Needs evidence*.
3. **Choose:** read each profile and click **Contact** or **Skip**.
4. **Write:** AI drafts an opening from one of their public posts. Code copies
   the quoted text from the real post, so the AI cannot invent facts.
5. **Approve and send:** approve the exact text, then send it once as an X
   Direct Message.
6. **Track replies:** **Check for replies** reads the conversation and marks it
   *replied*.

The home page shows each campaign's progress and anything that needs attention.

## Safety rules built in

- **Never twice:** one message per sender and recipient, across all campaigns.
  If X does not confirm a send, the app blocks any retry until you check X.
- **Human approval:** nothing is sent without an approved message and a send click.
- **Stop means stop:** "They asked to stop" blocks a person for good. Replies
  that look like a stop request are flagged.
- **Private messages never go to AI.** Only public bios and posts do, after you agree.
- **Bounded cost:** every search and AI step has a fixed limit.

## Run it

You need Python 3.12, an X developer app (OAuth 2.0 Client ID and Secret,
scopes `tweet.read users.read dm.read dm.write offline.access`) and, for AI,
any OpenAI compatible Chat Completions API.

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-lock.txt -r requirements-chat.txt
cp .env.example .env        # then fill in X_CLIENT_ID, X_CLIENT_SECRET and the LLM_ settings
```

**Hosted mode** (login page, Connect X in the browser, no Chat passcode).
Register `http://127.0.0.1:3000/auth/x/callback` as a callback in the X portal.

```bash
APP_MODE=hosted APP_PUBLIC_URL=http://127.0.0.1:3000 .venv/bin/python -m scripts.create_user yourname
APP_MODE=hosted APP_PUBLIC_URL=http://127.0.0.1:3000 .venv/bin/python run.py
```

Open `http://127.0.0.1:3000` (use `127.0.0.1`, not `localhost`), sign in with
the printed one-time password, then **Settings → Connect X**. Forgot a password?
`.venv/bin/python -m scripts.reset_password yourname` prints a new one-time password
(use the same `APP_MODE`/`APP_DATA_DIR` as the app).

To put it on a server with HTTPS for a team: [DEPLOY.md](DEPLOY.md).
For everyday use: [QUICKSTART.md](QUICKSTART.md).

**Local mode** (the original submission, without `APP_MODE`) sends encrypted
X Chat messages and needs the sender's Chat passcode. Connect X with
`python x_probe.py connect` while the app is stopped. On Windows, use
`.venv\Scripts\python.exe` in the commands above.

## AI settings

| Setting | Example |
| --- | --- |
| Hosted API | `LLM_BASE_URL=https://api.openai.com/v1`, `LLM_API_KEY=...`, `LLM_MODEL=<model id>` |
| OpenRouter | `LLM_BASE_URL=https://openrouter.ai/api/v1`, `LLM_API_KEY=<OpenRouter key>`, `LLM_MODEL=qwen/qwen3.8-flash`, `LLM_THINKING=off` |
| Local Mac (mlx-vlm) | `LLM_BASE_URL=http://127.0.0.1:8080/v1`, `LLM_API_KEY=local`, `LLM_MODEL=mlx-community/Qwen3.8-27B-4bit` |
| Local Mac (oMLX) | `LLM_BASE_URL=http://127.0.0.1:8000/v1`, `LLM_API_KEY=<oMLX key>`, `LLM_MODEL=<model name>`, **`LLM_JSON_MODE=plain`**, **`LLM_THINKING=off`** |

`LLM_JSON_MODE=plain` sends only the message-writing step without forced JSON:
oMLX's forced JSON turned drafts into `"..."`. Coded answers (screening, search ideas,
evidence pick, review) always use forced JSON, which keeps them short and fast. The app still checks every reply. Time any setup with
`.venv/bin/python -m scripts.llm_speed`.

Without AI the app still works: people are saved as *Needs evidence* and you
write messages yourself. A small, non-reasoning model is enough and fastest.

## Costs per click

| Action | Limit | X cost (Nov 2026 prices) |
| --- | --- | --- |
| Find people (topic) | 10 posts and their authors | about $0.15 |
| Run AI suggested searches | up to 4 searches | about $0.15 each |
| AI screening | 1 short call per new person | AI provider rate |
| AI draft | up to 5 calls | AI provider rate |
| Send | 1 message | 1 DM write |

Check actual charges in the X developer console:
[X API pricing](https://docs.x.com/x-api/getting-started/pricing).

## Common problems

| Problem | Fix |
| --- | --- |
| Connect X says `unauthorized_client` | `X_CLIENT_SECRET` in `.env` is old or wrong; copy the OAuth 2.0 secret again |
| Everyone is "Not sorted by AI" | The AI server is not reachable; start it, then **Re-check these people with AI** (no X cost) |
| A search finds 0 to 2 people | Remove places or the "own work" option; X matches exact words from the last 7 days |
| Page error after an update | Restart the app; Python changes load only at start |
| Message not visible to the recipient | It is under **Requests** in their X Chat until they accept it |

## Checks

```bash
.venv/bin/python -m unittest discover -s tests
.venv/bin/python -m unittest test_send_ledger
```

More detail: [ARCHITECTURE.md](ARCHITECTURE.md) (design and guards),
[VALIDATION.md](VALIDATION.md) (live test results), [WRITEUP.pdf](WRITEUP.pdf)
(original submission write-up).
