import importlib.util
import json
import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

from trading_system.agents.risk_manager import DecisionCard, RiskManager
from trading_system.agents.strategy_improvement_agent import (
    ImprovementAudit,
    StrategyImprovementAgent,
)
from trading_system.config import Settings
from trading_system.config_bus import ConfigBus, ConfigSnapshot
from trading_system.config_schema import SCHEMA_BY_KEY
from trading_system.screener.laya_screener import (
    LayaScreener,
    ScreenerResult,
    TechnicalFallbackScreener,
)
from trading_system.strategies.registry import StrategyRegistry


REPO_ROOT = Path(__file__).resolve().parent.parent
MARKET_RUNNER_YML = REPO_ROOT / ".github" / "workflows" / "market_runner.yml"
STRATEGY_DIAG_YML = REPO_ROOT / ".github" / "workflows" / "strategy_diagnostics.yml"


def _extract_step_run_block(workflow_text: str, step_name_substr: str) -> str:
    """Extract the unindented `run: |` shell body for a named workflow step."""
    lines = workflow_text.splitlines()
    for idx, line in enumerate(lines):
        if step_name_substr in line and line.strip().startswith("- name:"):
            # Search forward inside this step for `run: |`
            j = idx + 1
            while j < len(lines):
                cur = lines[j]
                if cur.strip().startswith("- name:"):
                    break
                if cur.strip() == "run: |":
                    run_indent = len(cur) - len(cur.lstrip(" "))
                    body_indent = None
                    body_lines = []
                    k = j + 1
                    while k < len(lines):
                        bline = lines[k]
                        if not bline.strip():
                            body_lines.append("")
                            k += 1
                            continue
                        cur_indent = len(bline) - len(bline.lstrip(" "))
                        if cur_indent <= run_indent:
                            break
                        if body_indent is None:
                            body_indent = cur_indent
                        body_lines.append(bline[body_indent:])
                        k += 1
                    return "\n".join(body_lines)
                j += 1
    raise AssertionError(f"Could not find run block for step matching {step_name_substr!r}")


class TestDefaultPullbackStrategy(unittest.TestCase):
    def test_runtime_config_and_schema_default_to_pullback(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ACTIVE_STRATEGY", None)
            self.assertEqual(Settings().ACTIVE_STRATEGY, "pullback")
        self.assertEqual(ConfigSnapshot().ACTIVE_STRATEGY, "pullback")

        schema = SCHEMA_BY_KEY["ACTIVE_STRATEGY"]
        self.assertEqual(schema.default, "pullback")
        self.assertIn("pullback", schema.allowed_values)
        self.assertIn("ml_alpha", schema.allowed_values)
        self.assertIn("vwap", schema.allowed_values)

        with tempfile.TemporaryDirectory() as tmpdir:
            bus = ConfigBus(
                data_dir=tmpdir,
                env_file=os.path.join(tmpdir, ".env.nonexistent"),
                ignore_process_env=True,
            )
            self.assertEqual(bus.active_snapshot().ACTIVE_STRATEGY, "pullback")

    def test_screener_risk_and_agent_defaults_use_pullback(self):
        self.assertEqual(ScreenerResult(ticker="QQQ").strategy_type, "pullback")
        self.assertEqual(
            ImprovementAudit(
                timestamp="2026-12-07T00:00:00Z",
                consecutive_zero_cycles=0,
                health_status="HEALTHY",
            ).active_strategy,
            "pullback",
        )

        with patch("trading_system.config.settings.ACTIVE_STRATEGY", "pullback"):
            screener = LayaScreener()
            fallback = TechnicalFallbackScreener()
            self.assertEqual(screener.strategy.name, "pullback")
            self.assertEqual(fallback.strategy.name, "pullback")

            rm = RiskManager()
            with patch(
                "trading_system.data.trading212_client.MarketDataProvider.get_quote",
                return_value={"price": 95.0, "currency": "EUR", "is_synthetic": False},
            ):
                card = rm.generate_decision_card(
                    ticker="VUSA.AS",
                    trading212_ticker="VUSAa_EQ",
                    direction="LONG",
                    metrics={"close": 95.0, "atr": 1.2, "adx": 18.0, "realized_vol": 0.16},
                    account_equity=10000.0,
                )
            self.assertEqual(card.strategy_type, "pullback")
            self.assertEqual(card.leverage, 1)

        with tempfile.TemporaryDirectory() as tmpdir:
            agent = StrategyImprovementAgent(audit_history_path=Path(tmpdir) / "audits.jsonl")
            self.assertEqual(StrategyRegistry.get("pullback").name, "pullback")
            candles = []
            price = 100.0
            for i in range(170):
                candles.append({
                    "date": f"2026-01-{(i % 28) + 1:02d}",
                    "open": price,
                    "high": price + 1.0,
                    "low": price - 0.5,
                    "close": price + 0.4,
                    "volume": 1_000_000.0,
                })
                price += 0.4
            sim = agent.verify_parameter_adaptation(
                symbol="AAPL",
                candidate_candles=candles,
                config_snapshot=ConfigSnapshot(),
            )
            self.assertEqual(sim["strategy"], "pullback")


class TestMarketRunnerWorkflowFixes(unittest.TestCase):
    def test_workflows_configure_pullback_and_concurrency(self):
        mr_text = MARKET_RUNNER_YML.read_text(encoding="utf-8")
        sd_text = STRATEGY_DIAG_YML.read_text(encoding="utf-8")

        self.assertIn("default: 'pullback'", mr_text)
        self.assertIn("inputs.strategy || 'pullback'", mr_text)
        pub_text = (REPO_ROOT / "scripts" / "publish_gh_pages.py").read_text(encoding="utf-8")
        self.assertIn('os.environ.get("STRATEGY_CHOICE", "pullback")', pub_text)
        self.assertIn("cancel-in-progress: false", mr_text)

        self.assertIn("default: 'pullback'", sd_text)
        self.assertIn("- 'pullback'", sd_text)

        if importlib.util.find_spec("yaml") is not None:
            import yaml

            mr_doc = yaml.safe_load(mr_text)
            self.assertEqual(mr_doc["concurrency"]["cancel-in-progress"], False)
            self.assertEqual(
                mr_doc[True]["workflow_dispatch"]["inputs"]["strategy"]["default"],
                "pullback",
            )
            sd_doc = yaml.safe_load(sd_text)
            strat_input = sd_doc[True]["workflow_dispatch"]["inputs"]["strategy_filter"]
            self.assertEqual(strat_input["default"], "pullback")
            self.assertIn("pullback", strat_input["options"])
            self.assertIn("ml_alpha", strat_input["options"])

    def test_dynamic_session_duration_caps_morning_before_afternoon_cron(self):
        mr_text = MARKET_RUNNER_YML.read_text(encoding="utf-8")
        step_body = _extract_step_run_block(
            mr_text, "Execute Quantitative Leveraged Trading Engine"
        )
        # Extract the duration calculation block up to STRATEGY_CHOICE assignment
        duration_lines = []
        for line in step_body.splitlines():
            if line.strip().startswith("STRATEGY_CHOICE="):
                break
            duration_lines.append(
                line.replace("${{ inputs.duration_minutes }}", "${TEST_INPUT_DURATION:-270}")
            )
        snippet = "\n".join(duration_lines) + '\necho "DURATION=${DURATION}"\n'

        cases = [
            ("07", "56", "270", "264"),  # Morning start -> stops at 12:20 UTC before 12:25 cron
            ("12", "10", "270", "10"),   # Late morning -> stops at 12:20 UTC
            ("12", "20", "270", "255"),  # At boundary 12:20 UTC -> remaining until 16:35 UTC is 255m
            ("12", "25", "270", "250"),  # Afternoon cron -> stops at 16:35 UTC
            ("14", "00", "60", "60"),    # Explicit custom manual duration honored
        ]

        for hour, minute, inp_dur, expected in cases:
            script = textwrap.dedent(f"""\
                set -euo pipefail
                TEST_INPUT_DURATION={inp_dur!r}
                date() {{
                  if [ "${{1:-}}" = "+%H" ] || ([ "${{1:-}}" = "-u" ] && [ "${{2:-}}" = "+%H" ]); then echo {hour!r};
                  elif [ "${{1:-}}" = "+%M" ] || ([ "${{1:-}}" = "-u" ] && [ "${{2:-}}" = "+%M" ]); then echo {minute!r};
                  else command date "$@"; fi
                }}
                {snippet}
            """)
            proc = subprocess.run(
                ["bash", "-c", script],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertIn(
                f"DURATION={expected}",
                proc.stdout,
                msg=f"Failed case ({hour}:{minute}, input={inp_dur}): {proc.stdout}",
            )

        # Verify Cloudflare Worker London-time cron gating covers winter GMT and summer BST
        cron_js = (REPO_ROOT / "cloudflare-cron" / "src" / "index.js").read_text(encoding="utf-8")
        self.assertIn('timeZone: "Europe/London"', cron_js)
        self.assertIn('londonTime !== "07:55" && londonTime !== "12:25"', cron_js)
        wrangler_text = (REPO_ROOT / "cloudflare-cron" / "wrangler.json").read_text(encoding="utf-8")
        self.assertIn('"55 6,7 * * MON-FRI"', wrangler_text)
        self.assertIn('"25 11,12 * * MON-FRI"', wrangler_text)

        node_script = textwrap.dedent("""\
            import fs from 'node:fs';
            import assert from 'node:assert/strict';
            const src = fs.readFileSync(process.argv[1], 'utf8');
            const modUrl = 'data:text/javascript;base64,' + Buffer.from(src).toString('base64');
            const { default: worker } = await import(modUrl);
            const calls = [];
            globalThis.fetch = async (url, opts) => { calls.push({ url, opts }); return { status: 204 }; };
            const env = { GITHUB_PAT: 'test-token' };
            // Winter GMT: 06:55 UTC skipped, 07:55 UTC dispatched, 11:25 UTC skipped, 12:25 UTC dispatched
            await worker.scheduled({ scheduledTime: Date.parse('2026-12-09T06:55:00Z') }, env);
            await worker.scheduled({ scheduledTime: Date.parse('2026-12-09T07:55:00Z') }, env);
            await worker.scheduled({ scheduledTime: Date.parse('2026-12-09T11:25:00Z') }, env);
            await worker.scheduled({ scheduledTime: Date.parse('2026-12-09T12:25:00Z') }, env);
            // Summer BST: 06:55 UTC dispatched (07:55 BST), 07:55 UTC skipped, 11:25 UTC dispatched (12:25 BST), 12:25 UTC skipped
            await worker.scheduled({ scheduledTime: Date.parse('2026-07-15T06:55:00Z') }, env);
            await worker.scheduled({ scheduledTime: Date.parse('2026-07-15T07:55:00Z') }, env);
            await worker.scheduled({ scheduledTime: Date.parse('2026-07-15T11:25:00Z') }, env);
            await worker.scheduled({ scheduledTime: Date.parse('2026-07-15T12:25:00Z') }, env);
            assert.equal(calls.length, 4);
        """)
        subprocess.run(
            ["node", "--input-type=module", "-e", node_script, str(REPO_ROOT / "cloudflare-cron" / "src" / "index.js")],
            check=True,
            capture_output=True,
            text=True,
        )

    def test_step10_state_sync_succeeds_even_after_morning_concurrent_push(self):
        mr_text = MARKET_RUNNER_YML.read_text(encoding="utf-8")
        sync_body = _extract_step_run_block(
            mr_text, "Synchronize Active Trades State"
        ).replace("${{ github.ref_name }}", "main")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bare = tmp / "origin.git"
            morning = tmp / "morning"
            afternoon = tmp / "afternoon"

            subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)
            subprocess.run(["git", "clone", str(bare), str(morning)], check=True, capture_output=True)
            for repo_path in (morning,):
                subprocess.run(["git", "-C", str(repo_path), "config", "user.email", "test@example.com"], check=True)
                subprocess.run(["git", "-C", str(repo_path), "config", "user.name", "Test User"], check=True)

            (morning / "active_trades.json").write_text('{"state": "initial"}\n', encoding="utf-8")
            (morning / "README.md").write_text("v1\n", encoding="utf-8")
            (morning / "data").mkdir()
            (morning / "data" / ".dashboard_token").write_text("secret", encoding="utf-8")
            subprocess.run(["git", "-C", str(morning), "add", "active_trades.json", "README.md"], check=True)
            subprocess.run(["git", "-C", str(morning), "commit", "-m", "init"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(morning), "push", "-u", "origin", "main"], check=True, capture_output=True)

            # Afternoon shallow-checks out BEFORE morning pushes new state & code commit (mirrors actions/checkout fetch-depth: 1)
            subprocess.run(["git", "clone", "--depth=1", f"file://{bare}", str(afternoon)], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(afternoon), "config", "--unset-all", "remote.origin.fetch"], check=False, capture_output=True)
            (afternoon / "data").mkdir(exist_ok=True)
            (afternoon / "data" / ".dashboard_token").write_text("secret", encoding="utf-8")

            # Morning completes and pushes updated active_trades.json + another commit while afternoon runs
            (morning / "active_trades.json").write_text('{"state": "morning_opened_trade"}\n', encoding="utf-8")
            (morning / "README.md").write_text("v2\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(morning), "add", "active_trades.json", "README.md"], check=True)
            subprocess.run(["git", "-C", str(morning), "commit", "-m", "morning push"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(morning), "push", "origin", "main"], check=True, capture_output=True)

            # Afternoon finishes and modifies active_trades.json locally on top of stale checkout
            (afternoon / "active_trades.json").write_text('{"state": "afternoon_updated_trade"}\n', encoding="utf-8")

            proc = subprocess.run(
                ["bash", "-e", "-c", sync_body],
                cwd=str(afternoon),
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, msg=f"Sync script failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
            self.assertIn("Successfully synced", proc.stdout)
            self.assertFalse((afternoon / "data" / ".dashboard_token").exists())

            # Verify remote received afternoon's authoritative state AND kept morning's README.md change
            verify_clone = tmp / "verify"
            subprocess.run(["git", "clone", str(bare), str(verify_clone)], check=True, capture_output=True)
            self.assertEqual(
                json.loads((verify_clone / "active_trades.json").read_text(encoding="utf-8")),
                {"state": "afternoon_updated_trade"},
            )
            self.assertEqual((verify_clone / "README.md").read_text(encoding="utf-8"), "v2\n")

            # Running sync again with no active_trades.json diff exits cleanly with no new commit
            before_sha = subprocess.check_output(
                ["git", "-C", str(afternoon), "rev-parse", "HEAD"], text=True
            ).strip()
            proc_noop = subprocess.run(
                ["bash", "-e", "-c", sync_body],
                cwd=str(afternoon),
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc_noop.returncode, 0)
            self.assertIn("No changes", proc_noop.stdout)
            after_sha = subprocess.check_output(
                ["git", "-C", str(afternoon), "rev-parse", "HEAD"], text=True
            ).strip()
            self.assertEqual(before_sha, after_sha)


class TestPublishGitHubPages(unittest.TestCase):
    def test_market_runner_replaces_cloudflare_tunnel_with_github_pages(self):
        mr_text = MARKET_RUNNER_YML.read_text(encoding="utf-8")
        for removed in ("cloudflared", "trycloudflare", "localhost.run", "CF_TUNNEL_TOKEN"):
            self.assertNotIn(removed, mr_text)
        self.assertIn("scripts/publish_gh_pages.py", mr_text)
        self.assertIn("DASHBOARD_HOST: '127.0.0.1'", mr_text)
        self.assertIn("--dashboard-host 127.0.0.1", mr_text)
        self.assertIn("--interval-seconds 360", mr_text)
        if importlib.util.find_spec("yaml") is not None:
            import yaml

            doc = yaml.safe_load(mr_text)
            self.assertIn("run-market-engine", doc["jobs"])

    def test_publish_snapshot_to_branch_creates_and_updates_gh_pages(self):
        from scripts.publish_gh_pages import (
            collect_snapshot,
            publish_snapshot_to_branch,
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bare = tmp / "origin.git"
            work = tmp / "work"
            subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)
            subprocess.run(["git", "clone", str(bare), str(work)], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(work), "config", "user.email", "test@example.com"], check=True)
            subprocess.run(["git", "-C", str(work), "config", "user.name", "Test User"], check=True)
            (work / "active_trades.json").write_text('{"keep": "main_state"}\n', encoding="utf-8")
            subprocess.run(["git", "-C", str(work), "add", "active_trades.json"], check=True)
            subprocess.run(["git", "-C", str(work), "commit", "-m", "init main"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(work), "push", "-u", "origin", "main"], check=True, capture_output=True)
            main_sha_before = subprocess.check_output(["git", "-C", str(work), "rev-parse", "HEAD"], text=True).strip()

            snap1 = {
                "generated_at": "2026-12-10 09:00:00 UTC",
                "mode": "DEMO",
                "controller_attached": True,
                "current_equity": 10250.5,
                "equity_history": [{"time": "09:00:00", "equity": 10250.5}],
                "active_signals": [],
                "TRADING212_API_KEY": "must_be_redacted",
            }
            self.assertTrue(publish_snapshot_to_branch(work, snap1, branch="gh-pages", remote="origin"))

            snap2 = dict(snap1, generated_at="2026-12-10 09:06:00 UTC", current_equity=10400.0)
            self.assertTrue(publish_snapshot_to_branch(work, snap2, branch="gh-pages", remote="origin"))

            # Main branch and working tree remain untouched
            self.assertEqual(
                subprocess.check_output(["git", "-C", str(work), "rev-parse", "HEAD"], text=True).strip(),
                main_sha_before,
            )
            self.assertEqual((work / "active_trades.json").read_text(encoding="utf-8"), '{"keep": "main_state"}\n')

            verify_pages = tmp / "verify_pages"
            subprocess.run(["git", "clone", "--branch", "gh-pages", str(bare), str(verify_pages)], check=True, capture_output=True)
            self.assertTrue((verify_pages / ".nojekyll").is_file())
            self.assertTrue((verify_pages / "index.html").is_file())
            data_payload = json.loads((verify_pages / "data.json").read_text(encoding="utf-8"))
            self.assertFalse(data_payload["controller_attached"])
            self.assertTrue(data_payload["static_host"])
            self.assertEqual(data_payload["current_equity"], 10400.0)
            self.assertNotEqual(data_payload.get("TRADING212_API_KEY"), "must_be_redacted")

            html_text = (verify_pages / "index.html").read_text(encoding="utf-8")
            self.assertIn("isStaticSiteMode", html_text)
            self.assertIn("10400.0", html_text)

            # Verify collect_snapshot recovers embedded INITIAL_DATA when port=0
            html_copy = tmp / "signals_dashboard.html"
            html_copy.write_text(html_text, encoding="utf-8")
            recovered = collect_snapshot(port=0, html_fallback=html_copy)
            self.assertEqual(recovered["current_equity"], 10400.0)
            self.assertEqual(len(recovered["equity_history"]), 1)

            # No leftover worktree registrations remain
            wt_list = subprocess.check_output(["git", "-C", str(work), "worktree", "list"], text=True)
            self.assertEqual(len([line for line in wt_list.splitlines() if line.strip()]), 1)

    def test_static_snapshot_uses_pullback_default_without_legacy_labels(self):
        from trading_system.config import settings
        from trading_system.dashboard.server import (
            _normalize_dashboard_snapshot,
            build_static_snapshot_data,
        )

        with patch.object(settings, "ACTIVE_STRATEGY", "pullback"):
            normalized = _normalize_dashboard_snapshot({"active_signals": [], "config": {}})
            snap = build_static_snapshot_data(normalized)
        exec_mode = str((snap.get("broker_status") or {}).get("execution_mode") or "")
        self.assertNotIn("S3 Dual-Core", exec_mode)
        self.assertIn("pullback", exec_mode)
        self.assertTrue(snap.get("static_host"))
        self.assertFalse(snap.get("controller_attached"))

    def test_public_repo_files_contain_no_internal_identifiers(self):
        import re

        forbidden_tokens = (
            "modest-" + "bose",
            "modest-" + "base",
            "shahpratik" + "11",
            "pratik" + "shah",
            "11shah" + "pratik",
            "192.168.178." + "54",
            "192.168.68." + "50",
            "192.168.68." + "61",
        )
        pat = re.compile("|".join(re.escape(t) for t in forbidden_tokens), re.IGNORECASE)
        check_paths = [
            REPO_ROOT / "README.md",
            REPO_ROOT / "PROJECT.md",
            REPO_ROOT / "CONCEPTS.md",
            REPO_ROOT / "ORIGINAL_REQUEST.md",
            REPO_ROOT / "TEST_INFRA.md",
            REPO_ROOT / "TEST_READY.md",
            REPO_ROOT / ".github" / "workflows" / "market_runner.yml",
            REPO_ROOT / "trading_system" / "strategies" / "__init__.py",
            REPO_ROOT / "scratch" / "raw-candidates.md",
        ]
        for folder in ("docs", "scripts"):
            check_paths.extend(
                p
                for p in (REPO_ROOT / folder).rglob("*")
                if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"
            )
        for path in check_paths:
            txt = path.read_text(encoding="utf-8", errors="ignore")
            cleaned = txt.replace("shahpratik1/leveraged-etp-engine", "").replace(
                "shahpratik1.github.io/leveraged-etp-engine", ""
            )
            self.assertIsNone(
                pat.search(cleaned),
                f"Internal identifier matched in {path.relative_to(REPO_ROOT)}",
            )


if __name__ == "__main__":
    unittest.main()
