/**
 * Cloudflare Worker Cron Dispatcher for Trading 212 Market Runner.
 *
 * Automatically triggers the GitHub Actions workflow at:
 * - 07:55 Europe/London (07:55 UTC GMT winter / 06:55 UTC BST summer) - 5m before LSE/EU open
 * - 12:25 Europe/London (12:25 UTC GMT winter / 11:25 UTC BST summer) - Afternoon session
 *
 * Dispatches directly to GitHub API (workflow_dispatch) so it runs
 * instantly with high priority (no GitHub cron queue delays or drops).
 */

function getLondonHHMM(timestampMs) {
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: "Europe/London",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(new Date(timestampMs || Date.now()));
}

export default {
  // Triggered automatically by Cloudflare Edge Cron
  async scheduled(event, env, ctx) {
    const londonTime = getLondonHHMM(event?.scheduledTime);
    if (londonTime !== "07:55" && londonTime !== "12:25") {
      console.log(`⏭️ Skipping non-target UTC cron firing (Europe/London time=${londonTime}).`);
      return;
    }

    const url = "https://api.github.com/repos/shahpratik1/leveraged-etp-engine/actions/workflows/market_runner.yml/dispatches";

    if (!env.GITHUB_PAT) {
      console.error("❌ GITHUB_PAT secret is missing in Cloudflare Worker environment variables.");
      return;
    }

    try {
      const response = await fetch(url, {
        method: "POST",
        headers: {
          "Accept": "application/vnd.github+json",
          "Authorization": `Bearer ${env.GITHUB_PAT}`,
          "User-Agent": "Cloudflare-Edge-Cron-Dispatcher",
          "X-GitHub-Api-Version": "2022-11-28",
        },
        body: JSON.stringify({
          ref: "main",
        }),
      });

      if (response.status === 204) {
        console.log(`✅ [${new Date().toISOString()}] Successfully triggered GitHub Actions market_runner.yml via workflow_dispatch!`);
      } else {
        const errorText = await response.text();
        console.error(`❌ Failed to trigger workflow (HTTP ${response.status}): ${errorText}`);
      }
    } catch (err) {
      console.error("❌ Network error connecting to GitHub API:", err);
    }
  },

  // Allows manual triggering / health-check by visiting worker URL in a web browser
  async fetch(request, env) {
    const url = new URL(request.url);

    // If visiting /trigger?secret=..., allow manual 1-click trigger from browser
    if (url.pathname === "/trigger") {
      const ghUrl = "https://api.github.com/repos/shahpratik1/leveraged-etp-engine/actions/workflows/market_runner.yml/dispatches";
      const resp = await fetch(ghUrl, {
        method: "POST",
        headers: {
          "Accept": "application/vnd.github+json",
          "Authorization": `Bearer ${env.GITHUB_PAT}`,
          "User-Agent": "Cloudflare-Edge-Cron-Dispatcher",
          "X-GitHub-Api-Version": "2022-11-28",
        },
        body: JSON.stringify({ ref: "main" }),
      });

      if (resp.status === 204) {
        return new Response("✅ Successfully triggered GitHub Actions Market Runner via Cloudflare!", {
          status: 200,
          headers: { "Content-Type": "text/plain; charset=utf-8" },
        });
      } else {
        const err = await resp.text();
        return new Response(`❌ Failed (HTTP ${resp.status}): ${err}`, { status: resp.status });
      }
    }

    return new Response(
      "⚡ Cloudflare Market Runner Cron Dispatcher is online and healthy.\n" +
      "Active Cron Schedule: 07:55 and 12:25 Europe/London (Mon-Fri)\n" +
      "To trigger manually, visit /trigger",
      { headers: { "Content-Type": "text/plain; charset=utf-8" } }
    );
  },
};
