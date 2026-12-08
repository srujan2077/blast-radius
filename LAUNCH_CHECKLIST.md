# STIS GitHub App Launch Checklist

Follow these steps to wire STIS to a real GitHub repository using a GitHub App, **smee.io** webhook forwarding, and `stis serve-webhook`.

---

## 1. Prerequisites

Ensure your local graph database is running and your demo/target repository has been ingested manually:

1. Start **Neo4j Desktop** on `bolt://localhost:7687` (Status: `RUNNING`).
2. Verify `C:\SRUJAN\dumps\STIS\.env` has:
   - `NEO4J_URI=bolt://localhost:7687`
   - `NEO4J_USER=neo4j`
   - `NEO4J_PASSWORD=<your-neo4j-password>`
   - `GEMINI_API_KEY=<your-gemini-api-key>`
   - `GEMINI_MODEL=gemini-3.5-flash-lite`
   - `GEMINI_FALLBACK_MODELS=gemini-2.0-flash,gemini-1.5-flash` (or active models such as `gemini-3.5-flash,gemini-3.1-flash-lite`)
3. Ingest the target repository into Neo4j before starting the webhook server (push auto-ingest is disabled in the MVP):
   ```bash
   stis ingest --repo-path <path-to-your-local-repo>
   ```

---

## 2. Create a smee.io Webhook Proxy Channel

Because your local machine is behind NAT/localhost, use **smee.io** to forward GitHub webhook deliveries to `http://127.0.0.1:8000/webhook`.

1. Open [https://smee.io/](https://smee.io/) in your browser and click **Start a new channel**.
2. Copy the generated webhook proxy URL (for example, `https://smee.io/AbCdEf123456`).
3. Install the `smee-client` CLI (requires Node.js):
   ```bash
   npm install --global smee-client
   ```
4. Start forwarding webhooks from your smee channel to the local STIS `/webhook` route:
   ```bash
   smee --url https://smee.io/<your-channel-id> --target http://127.0.0.1:8000/webhook
   ```
   *(If `npx` is preferred without global install: `npx smee-client --url https://smee.io/<your-channel-id> --target http://127.0.0.1:8000/webhook`)*

---

## 3. Create & Install the GitHub App

1. Navigate to GitHub App creation:
   - Personal account: [https://github.com/settings/apps/new](https://github.com/settings/apps/new)
   - Organization: `https://github.com/organizations/<YOUR_ORG>/settings/apps/new`
2. Fill in the **Basic Information**:
   - **GitHub App name:** `STIS Impact Bot` (must be globally unique on GitHub, e.g., `stis-impact-bot-<your-handle>`)
   - **Homepage URL:** `https://github.com/<your-handle>/stis` (or `https://smee.io/<your-channel-id>`)
3. Configure **Webhook**:
   - Check **Active**.
   - **Webhook URL:** Paste your smee.io channel URL (`https://smee.io/<your-channel-id>`).
   - **Webhook secret:** Generate a strong secret (for example `openssl rand -hex 32`) and save it for `.env` (`GITHUB_WEBHOOK_SECRET`).
4. Set **Repository permissions**:
   - **Contents:** `Read-only` (`contents:read`)
   - **Pull requests:** `Read and write` (`pull_requests:write`)
   - **Checks (recommended):** `Read and write` (`checks:write`) — required if you want STIS's `create_check_run` step to post Check Runs on PR commits in addition to PR comments.
5. Under **Subscribe to events**, check:
   - **Pull request** (`pull_request` — triggers on `opened` and `synchronize`)
   - *(Optional)* **Push** — note that STIS intentionally ignores `push` events in the MVP (`status: "ignored"`); run `stis ingest` manually to refresh graph data.
6. Set **Where can this GitHub App be installed?** to **Only on this account**, then click **Create GitHub App**.
7. On the App's settings page:
   - Copy the **App ID** into `.env` as `GITHUB_APP_ID`.
   - Scroll to **Private keys** and click **Generate a private key** (downloads a `.pem` file; keep it outside git).
   - Create a GitHub Personal Access Token (or installation token) with repo access (`repo` / PR comment + checks write) and set `GITHUB_TOKEN=<token>` in `.env` (used by `stis/github_app/webhook.py` and `check_run.py` REST calls).
8. Click **Install App** in the left sidebar and install it onto your test repository.

---

## 4. Configure `.env` and Start the STIS Webhook Server

1. Verify the GitHub fields in `C:\SRUJAN\dumps\STIS\.env`:
   ```env
   GITHUB_APP_ID=<your-app-id>
   GITHUB_PRIVATE_KEY=<path-or-pem-contents>
   GITHUB_WEBHOOK_SECRET=<your-webhook-secret>
   GITHUB_TOKEN=<your-github-token-with-pr-and-checks-write>
   ```
2. Start the STIS FastAPI webhook server on port `8000`:
   ```bash
   stis serve-webhook --port 8000
   ```
3. Verify the health endpoint in another terminal:
   ```bash
   curl http://127.0.0.1:8000/health
   # Expected: {"status":"ok","service":"stis"}
   ```

---

## 5. Open a Test PR & Verify the Bot Comment Live

1. Create a branch in your installed test repository and modify a tracked source file (for example, `payments/processor.py`):
   ```bash
   git checkout -b test/stis-pr-demo
   # make a small edit to payments/processor.py
   git add payments/processor.py
   git commit -m "test: trigger STIS impact simulation"
   git push origin test/stis-pr-demo
   ```
2. Open a Pull Request on GitHub against `main`.
3. Watch the three terminals / dashboards:
   - **smee.io terminal & browser channel:** Confirms the `pull_request` (`action: opened`) payload was forwarded to `http://127.0.0.1:8000/webhook`.
   - **`stis serve-webhook` logs:** Confirms `200 OK` on `POST /webhook` with `{"status": "processed", "event": "pull_request", ...}`.
   - **GitHub PR page:** Check the **Conversation** tab for the STIS Impact Simulation comment (with risk badge, 3-ring breakdown, stakeholder checklist, and collapsible expert/file list) and the **Checks** tab for the `STIS Impact Simulation` Check Run.
