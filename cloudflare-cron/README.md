# Cloudflare Worker Cron Dispatcher for Market Runner

This lightweight, free serverless Cloudflare Worker replaces GitHub Actions' built-in `schedule:` trigger (which frequently delays or drops events on busy weekdays) while handling **GMT / BST (`Europe/London`) Daylight Saving Time** cleanly.

### How It Works
* **Dual-UTC Triggers with `Europe/London` Filter**: `wrangler.json` schedules two UTC candidate hours per session (`55 6,7 * * MON-FRI` and `25 11,12 * * MON-FRI`). Inside `src/index.js`, `getLondonHHMM()` checks `timeZone: "Europe/London"` and executes **only at `07:55` and `12:25 Europe/London`**:
  * **Winter (GMT)**: fires at `07:55 UTC` and `12:25 UTC`
  * **Summer (BST)**: fires at `06:55 UTC` and `11:25 UTC`
* **Split-Session Alignment**: Dispatches [`.github/workflows/market_runner.yml`](../.github/workflows/market_runner.yml) on `ref: "main"` via GitHub's `workflow_dispatch` API, cleanly splitting LSE hours into morning (`~07:55-12:20 Europe/London`) and afternoon (`12:25-16:35 Europe/London`) runs well inside GitHub's 360-minute job timeout.
* **Automated GitHub Pages Refresh**: Each dispatched GitHub Actions run keeps its internal Workbench server on `127.0.0.1:8080` and periodically publishes sanitized snapshots to `origin/gh-pages` via [`scripts/publish_gh_pages.py`](../scripts/publish_gh_pages.py). *(Note: Cloudflare is used **only** for cron dispatch here — `cloudflared` Quick Tunnels are no longer used.)*
* **Manual HTTP Endpoint**: Visiting `<worker-url>/trigger` triggers `market_runner.yml` immediately; any other path returns a `200 text/plain` schedule & health status.

---

### Setup Option 1: Cloudflare Dashboard (No Terminal)

1. Go to [dash.cloudflare.com](https://dash.cloudflare.com) -> **Workers & Pages** -> **Create Application** -> **Create Worker**.
2. Deploy the worker, then paste [`src/index.js`](./src/index.js) in the code editor and re-deploy.
3. Go to **Settings -> Variables and Secrets** and add secret `GITHUB_PAT` (a GitHub Personal Access Token with `actions:write` / `repo` scope).
4. Go to **Settings -> Triggers -> Cron Triggers** and add **both** UTC expressions:
   * `55 6,7 * * MON-FRI` *(fires workflow at 07:55 Europe/London)*
   * `25 11,12 * * MON-FRI` *(fires workflow at 12:25 Europe/London)*

---

### Setup Option 2: Deploy with Wrangler CLI

Deploy from the repository root (using root [`wrangler.json`](../wrangler.json)) or inside `cloudflare-cron/` (using [`cloudflare-cron/wrangler.json`](./wrangler.json)):

```bash
cd cloudflare-cron
npx wrangler secret put GITHUB_PAT
npx wrangler deploy
```

Notice `src/index.js` keeps logging minimal (`console.error` only on missing secret or failed GitHub API dispatch).
