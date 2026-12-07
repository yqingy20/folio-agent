# Deploy the full Python service

For a managed deployment with a platform-provided HTTPS domain, follow the [Railway guide in Chinese](RAILWAY.zh-CN.md). The Docker Compose instructions below apply to a host you manage yourself.

Use an existing Linux host with Docker Compose, stable block storage, a DNS name pointing to that host, and inbound TCP ports 80 and 443. One app process owns a local SQLite database on a Docker named volume. Caddy terminates TLS and forwards Streamlit WebSockets. An ephemeral container filesystem or an object-store filesystem with uncertain locking semantics is unsuitable for the live SQLite file. No purchase is necessary if a provisioned host is available. [Caddy automatic HTTPS](https://caddyserver.com/docs/automatic-https) · [Docker volume persistence](https://docs.docker.com/engine/storage/volumes/)

1. Transfer the clean source ZIP to the authorized host and extract it. Work in the directory containing compose.yaml. Set FOLIO_DOMAIN and OPENROUTER_API_KEY using the host's secret manager or a mode-0600 local .env based on .env.example. Rotate a previously disclosed key before placing a server secret on a public host.
2. Run the commands below. Give each tester a separate customer code privately. Issuing another code for the same customer revokes the previous code. A code grants access to one fictional account and its persisted conversation.
3. Open https://YOUR_DOMAIN from another computer. Sign in. Verify the public smoke and restart steps below before advertising the deployment.

```sh
docker compose up -d --build
docker compose exec -T app python -m retail init
docker compose exec -T app python -m retail issue-login C001
docker compose exec -T app python -m retail issue-login C002
```

Only operators with host/container access can receive warehouse returns or reset demo customers. A reset requires a matching repeated ID. It archives that customer's prior mutable data inside the same database transaction. Other customers retain their data.

```sh
docker compose exec -T app python -m retail receive O1003
docker compose exec -T app python -m retail reset C001 --confirm-customer C001
```

For hosted acceptance, give the smoke process FOLIO_URL (HTTPS), FOLIO_SMOKE_CODE and FOLIO_SMOKE_ORDER via the test environment. Install browser dependencies as with npm install followed by npx playwright install chromium. Run npm run test:browser from a separate machine. To verify durable writes remotely, cancel a fresh unshipped order through the UI, inspect the actions and orders tables with Python's sqlite3 module inside the app container, run docker compose restart app, then repeat the queries and sign in from a new browser context. Retain both database readings, hostname, time and screenshot/trace. The included local browser test automates the same process restart and verifies the ledger. Removing the named volume is destructive. A VM-level disk backup protects against host loss; process restart tests only cover process/container lifetime.

The runtime image copies application code and bundled data only. Operator commands have no web route. In public mode the customer identity comes from a hashed high-entropy invitation. The only planner available to the web app calls OpenRouter and the controller always uses full business gates. Local browser OAuth and profile-switching controls are confined to a loopback rehearsal.

To collect matching, independently reproducible before/after evidence, run the first command before confirming, again after the chat shows completion, and once more after restarting. A cancellation changes the status to cancelled and creates exactly one confirmed ledger entry. A server restart keeps both values.

```sh
docker compose exec -T app python -m demo_operator inspect-order C001 O1001
docker compose restart app
docker compose exec -T app python -m demo_operator inspect-order C001 O1001
```

To demonstrate recovery, an operator may arm one lookup timeout for a specific customer's next request. It expires after two minutes and does not change any business-policy checks.

```sh
docker compose exec -T app python -m demo_operator interrupt-next-request C001
```
