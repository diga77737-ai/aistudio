# AI Studio MVP

Single-file FastAPI app: accounts + credit ledger + image studio + admin API.
Built to run on a free Docker host (Render free web service).

## What works

- Register / login (scrypt password hashing, HMAC cookie session), per-IP rate limits
- Credits: signup grant, per-image cost, reserve + refund on failure, full ledger
- Image generation with a provider chain (first configured provider wins):
  1. `cloudflare-flux-schnell` - Cloudflare Workers AI, FLUX.1 schnell (Apache 2.0), free daily allowance
  2. `pollinations` - keyless community API, test mode only (`ENABLE_POLLINATIONS=1`), 1 image / 45s per IP, watermarked
- Per-user daily image limit, global daily cap, admin can change both
- Admin API: users + balances, credit adjust, settings, overview, audit log
- Video endpoint returns 501 by design: no free official video API exists. The slot is ready for a paid vendor.

## Env vars

| var | meaning |
|---|---|
| `APP_SECRET` | 16+ chars, signs session cookies |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | seeded super admin on first boot (password 10+ chars) |
| `COOKIE_SECURE` | `1` behind HTTPS (Render), `0` locally |
| `DB_PATH`, `ASSET_DIR` | sqlite file and generated-asset folder (default under `data/`) |
| `CF_ACCOUNT_ID`, `CF_API_TOKEN` | Cloudflare Workers AI (optional) |
| `ENABLE_POLLINATIONS` | `1` to turn on the keyless test provider |

## Run locally

```
pip install -r requirements.txt
APP_SECRET=devsecret1234567890 ADMIN_EMAIL=admin@example.com ADMIN_PASSWORD=adminpassword123 \
COOKIE_SECURE=0 ENABLE_POLLINATIONS=1 uvicorn main:app --port 8000
```

## Deploy on Render (free)

1. New > Web Service > connect this repo
2. Runtime: Docker. Plan: Free
3. Add the env vars above, keep `COOKIE_SECURE=1`
4. Deploy, then open the URL: register a user, generate an image, sign in as admin

Free plan caveats: the service sleeps after ~15 min idle (first hit takes ~50s), and the
container filesystem is wiped on restart, so the sqlite database and generated images do
not survive a redeploy or restart.

## Roadmap

- Cloudflare keys for real free generation without a watermark
- Postgres for durable data
- Video via an official pay-per-use API
- Chat with task execution, agents, subscriptions
