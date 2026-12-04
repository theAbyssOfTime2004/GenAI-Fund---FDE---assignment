# Status

Updated December 5, 2026, branch `MaiDang/hosted-revamp`.

| Area | Status |
| --- | --- |
| Hosted mode: login, Connect X, plain DM sending | Done; tested live on a local machine |
| Search: relevance, paging, query builder, AI search ideas | Done; tested live |
| AI screening and drafting | Done; tested with local MLX |
| One-click send, stop and undo, stop-reply hints | Done; automated tests |
| Per-campaign progress, loading states | Done |
| Deployment (Docker + Caddy) | Files ready; not yet deployed |

## Next

1. Deploy to a free server ([DEPLOY.md](DEPLOY.md)) with a hosted AI API, and run
   the own-account test there.
2. Faster AI screening: run calls in parallel and allow a smaller model for screening.
3. Create Kai's login and send the link with [QUICKSTART.md](QUICKSTART.md).

## Later

- A guided review for unknown sends (find the message, then allow one resend with an audit note).
- Safe demo mode that only sends to listed own accounts.
- Find people through good seed accounts (replies, mentions, following), with cost limits.
- Encrypted storage and separate data per team before wider use.
