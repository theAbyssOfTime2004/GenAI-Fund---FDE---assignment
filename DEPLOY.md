# Deploy the hosted app (free server)

This puts the app on the internet with HTTPS, a login page, and data saved on the
server disk. One small server is enough. Time needed: about 30 to 45 minutes.

## 1. Get a free server

Use one of these. Both have an "always free" small Linux machine:

- **Oracle Cloud Always Free**: an Ampere "VM.Standard.A1.Flex" (ARM) with
  1 to 2 OCPUs and 6 to 12 GB RAM, Ubuntu. If Ampere shows "out of capacity", try
  another availability domain later, or use the AMD "VM.Standard.E2.1.Micro"
  (1 GB RAM; add a swap file before building). The optional Chat SDK has wheels
  for both x86 and ARM.
- **Google Cloud free tier**: an `e2-micro` in a US region with Ubuntu.

Both ask for a card to check your identity. Check the free tier rules on their
site before you start; they change from time to time.

When the machine is ready:

1. Note its **public IP address**, for example `203.0.113.10`.
2. Open ports **80** and **443** in the cloud firewall (Oracle: the subnet's
   security list; Google: a firewall rule for HTTP and HTTPS). On Oracle Ubuntu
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

## 4. Install and start

SSH into the server, then:

```bash
sudo apt-get update && sudo apt-get install -y docker.io docker-compose-v2 git
sudo usermod -aG docker $USER && newgrp docker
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
Use a model ID your provider lists.

Start it:

```bash
docker compose up -d --build
```

Caddy gets the HTTPS certificate on the first visit (takes a few seconds).

## 5. Create Kai's login

```bash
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
