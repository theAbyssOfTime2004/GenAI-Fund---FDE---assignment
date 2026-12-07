# Deploy the hosted app (free server)

This puts the app on the internet with HTTPS, a login page, and data saved on the
server disk. One small server is enough. Time needed: about 45 to 60 minutes
(the first build on a 1 GB machine is slow).

## 1. Get a free server

Use one of these. Both have an "always free" small Linux machine and ask for a
card to check your identity. Check the free tier rules on their site before you
start; they change from time to time.

### Google Cloud e2-micro (used for the live deployment)

In the Google Cloud console, create a project, then **Compute Engine → Create
instance**. Compute Engine is ready to use when its Overview page shows the
resource counts and the **Create instance** button.

| Setting | Choose |
| --- | --- |
| Region | `us-central1`, `us-west1` or `us-east1` (only these are free) |
| Machine type | E2 → `e2-micro` |
| OS and storage → Change | Ubuntu 24.04 LTS, **x86/64** |
| Boot disk type | **Standard persistent disk**, 30 GB (the default, Balanced, is billed) |
| Networking → Firewall | Tick **Allow HTTP traffic** and **Allow HTTPS traffic** |

The price estimate on the right still shows a monthly cost; the free tier is
taken off on the bill.

- **Do not Stop the VM.** Its external IP is released on Stop, and the web address
  and X callback would change. A reboot keeps it.
- Under **Billing → Budgets & caps**, add a small budget with email alerts (for
  example the equivalent of $4 at 50%, 90%, 100%). Do not turn on a spend cap: it
  pauses the VM, and the app goes offline.
- After a day or two, **Billing → Reports** should show Compute Engine offset by
  a free tier credit, for a total of 0.

### Oracle Cloud Always Free

An Ampere "VM.Standard.A1.Flex" (ARM) with 1 to 2 OCPUs and 6 to 12 GB RAM,
Ubuntu. If Ampere shows "out of capacity", try another availability domain later,
or use the AMD "VM.Standard.E2.1.Micro" (1 GB RAM; add a swap file before
building). The optional Chat SDK has wheels for both x86 and ARM.

### When the machine is ready

1. Note its **public IP address**, for example `203.0.113.10`.
2. Open ports **80** and **443** in the cloud firewall (Oracle: the subnet's
   security list; Google: the HTTP and HTTPS boxes above). On Oracle Ubuntu
   images, also open them on the machine:
   `sudo iptables -I INPUT -p tcp -m multiport --dports 80,443 -j ACCEPT && sudo netfilter-persistent save`

## 2. Pick the web address

No domain? Use a free name based on the IP: `203-0-113-10.sslip.io`
(replace dots with dashes). It points to your IP and works with free HTTPS.

Your app URL will be `https://203-0-113-10.sslip.io`.

## 3. Register the callback in the X developer portal

In developer.x.com, open your app, then **User authentication settings**:

- Type: **Web App, Automated App or Bot** (confidential client).
- Permissions: **Read and write and Direct message**.
- Callback URI: `https://203-0-113-10.sslip.io/auth/x/callback`
- Website URL: `https://203-0-113-10.sslip.io`

Keep the OAuth 2.0 **Client ID** and **Client Secret** ready.
X API usage is billed to this developer account.

Add the new callback with **+ Add another URI** (older callbacks, such as an ngrok
one, can stay) and click **Save** at the bottom. Type it exactly: `https://`,
dashes in the IP, no `/` at the end. If it is missing or different, X shows
"You weren't able to give access to the App" instead of returning to the app.

## 4. Install and start

SSH into the server (on Google, the **SSH** button in the VM list opens a terminal
in the browser).

With 1 GB of RAM (`e2-micro`, Oracle E2.1.Micro), add swap first or the build
can run out of memory:

```bash
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile && echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

Install Docker and get the code:

```bash
sudo apt-get update && sudo apt-get install -y docker.io docker-compose-v2 git
sudo usermod -aG docker $USER
```

Close the SSH window and open it again so the docker group applies (`newgrp` is
not installed on Google's Ubuntu image). `docker ps` should then work without
`sudo`.

```bash
git clone https://github.com/theAbyssOfTime2004/GenAI-Fund---FDE---assignment.git outreach
cd outreach && git checkout MaiDang/hosted-revamp
cp .env.example .env && nano .env
```

Fill in `.env`:

```dotenv
X_CLIENT_ID=...
X_CLIENT_SECRET=...
APP_MODE=hosted
APP_PUBLIC_URL=https://203-0-113-10.sslip.io
SITE_ADDRESS=203-0-113-10.sslip.io
LLM_BASE_URL=https://api.openai.com/v1
LLM_API_KEY=...
LLM_MODEL=...
```

Any OpenAI compatible Chat Completions API that supports JSON output works.
Use a model ID your provider lists. The live deployment uses OpenRouter:

```dotenv
LLM_BASE_URL=https://openrouter.ai/api/v1
LLM_MODEL=qwen/qwen3.8-flash
LLM_THINKING=off
LLM_JSON_MODE=plain
LLM_TIMEOUT_SECONDS=60
```

Instead of typing keys on the server, you can build the file on your own
computer and send it with the SSH window's **Upload file** button (it lands in
the home folder), then `mv ~/server.env ~/outreach/.env && chmod 600 ~/outreach/.env`.
Leave out `X_REDIRECT_URI`; the app derives it from `APP_PUBLIC_URL`.

Start it (the first build takes 5 to 10 minutes on an `e2-micro`):

```bash
docker compose up -d --build
```

Caddy gets the HTTPS certificate on the first visit (takes a few seconds). For
about a minute after start, `docker compose ps` shows `health: starting` and the
site answers **502**; wait until `/health` returns `{"status":"ok"}`.

## 5. Create the logins

The server starts with no accounts. Create one for yourself and one for Kai:

```bash
docker compose exec app python -m scripts.create_user <your-name>
docker compose exec app python -m scripts.create_user kai
```

It prints a one-time random password. Send the username and the password in
**two different channels** (for example email and Zalo). Kai must choose a new
password at first sign in. Never reuse a simple password like `admin1111`: this
app can send messages from a real X account.

## 6. Test it yourself before sending the link

1. Open the URL, sign in with a test user, change the password.
2. Settings → **Connect X** with your own test account.
3. Create a small campaign, find people, write and approve a message.
4. Use Settings → **Test with your own accounts** to send to your second account,
   reply from it, then **Check for replies**.
5. Your X connection and campaigns belong to your app login only. Kai signs in
   as `kai`, connects their own X account and starts with no campaigns.

## Everyday commands

```bash
docker compose logs -f app          # see what the app is doing
git pull && docker compose up -d --build   # update to the latest code
docker compose exec app python -m scripts.create_user <name>   # add a user
docker compose exec app python -m scripts.reset_password <name>   # new one-time password
```

Back up the data volume (it holds the database, X tokens and the send ledger):

```bash
docker run --rm -v outreach_outreach-data:/data -v "$PWD":/backup busybox tar czf /backup/outreach-backup.tgz /data
```

## Security notes

- Every page needs a login. Five wrong passwords lock the account for 15 minutes.
- Cookies are HTTPS only. Sign in sessions last 12 hours.
- X tokens and private replies are stored on the server disk (not encrypted at
  rest). Keep the server private and up to date.
- Messages go through the X Direct Messages API and are not end to end encrypted.
