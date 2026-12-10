"""Publish static read-only dashboard snapshots to the ``gh-pages`` branch.

Usage:
    # One-shot final publish from disk/HTML snapshot:
    python3 scripts/publish_gh_pages.py --once

    # Background watcher during an active orchestrator session:
    python3 scripts/publish_gh_pages.py --watch --port 8080 --interval-seconds 360 --notify
"""

from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from typing import Any, Dict, Mapping, Optional
import urllib.request

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from trading_system.dashboard.server import (  # noqa: E402
    build_dashboard_data,
    export_static_github_pages_site,
)

logger = logging.getLogger("publish_gh_pages")
_INITIAL_DATA_RE = re.compile(r"let\s+INITIAL_DATA\s*=\s*(\{.*?\})\s*;", re.DOTALL)


def extract_initial_data_from_html(html_path: Path) -> Optional[Dict[str, Any]]:
    """Extract embedded ``INITIAL_DATA`` JSON from a generated ``signals_dashboard.html``."""
    if not html_path.is_file():
        return None
    try:
        text = html_path.read_text(encoding="utf-8")
        match = _INITIAL_DATA_RE.search(text)
        if not match:
            return None
        parsed = json.loads(match.group(1))
        return parsed if isinstance(parsed, dict) else None
    except Exception as exc:
        logger.debug("Could not extract INITIAL_DATA from %s: %s", html_path, exc)
        return None


def collect_snapshot(port: int = 8080, html_fallback: Optional[Path] = None) -> Dict[str, Any]:
    """Read freshest snapshot from local dashboard gateway, HTML snapshot, or disk state."""
    if port > 0:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/data", timeout=5) as resp:
                if resp.status == 200:
                    payload = json.loads(resp.read().decode("utf-8"))
                    if isinstance(payload, dict):
                        return payload
        except Exception:
            pass

    if html_fallback is not None:
        html_data = extract_initial_data_from_html(html_fallback)
        if html_data is not None:
            return html_data

    return build_dashboard_data(force=True, orchestrator=None)


def _ensure_git_identity(repo_dir: Path) -> None:
    """Ensure local git user.name and user.email exist so CI commits never fail."""
    for key, fallback in (
        ("user.email", "action@github.com"),
        ("user.name", "GitHub Market Runner"),
    ):
        probe = subprocess.run(
            ["git", "-C", str(repo_dir), "config", "--get", key],
            capture_output=True,
            text=True,
            check=False,
        )
        if probe.returncode != 0 or not probe.stdout.strip():
            subprocess.run(
                ["git", "-C", str(repo_dir), "config", key, fallback],
                check=True,
                capture_output=True,
                text=True,
            )


def _clear_worktree_contents(wt_dir: Path) -> None:
    """Remove all tracked/untracked files inside *wt_dir* except ``.git``."""
    for child in wt_dir.iterdir():
        if child.name == ".git":
            continue
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()


def publish_snapshot_to_branch(
    repo_dir: Path,
    raw_data: Mapping[str, Any],
    *,
    branch: str = "gh-pages",
    remote: str = "origin",
) -> bool:
    """Render static GitHub Pages files and push to *branch* using an isolated worktree.

    Returns True when a commit was pushed (or content already matched), False on push error.
    """
    repo_dir = Path(repo_dir).resolve()
    with tempfile.TemporaryDirectory(prefix="gh_pages_pub_") as tmp:
        tmp_path = Path(tmp)
        build_dir = tmp_path / "site"
        wt_dir = tmp_path / "wt"

        export_static_github_pages_site(str(build_dir), raw_data=raw_data)

        for attempt in range(1, 3):
            fetch_res = subprocess.run(
                ["git", "-C", str(repo_dir), "fetch", "--depth=1", remote, branch],
                capture_output=True,
                text=True,
                check=False,
            )
            has_remote_branch = fetch_res.returncode == 0
            try:
                if has_remote_branch:
                    subprocess.run(
                        ["git", "-C", str(repo_dir), "worktree", "add", "--detach", str(wt_dir), "FETCH_HEAD"],
                        check=True,
                        capture_output=True,
                        text=True,
                    )
                else:
                    subprocess.run(
                        ["git", "-C", str(repo_dir), "worktree", "add", "--detach", str(wt_dir), "HEAD"],
                        check=True,
                        capture_output=True,
                        text=True,
                    )
                    subprocess.run(
                        ["git", "-C", str(wt_dir), "checkout", "--orphan", branch],
                        check=True,
                        capture_output=True,
                        text=True,
                    )
                    subprocess.run(
                        ["git", "-C", str(wt_dir), "rm", "-rf", "--ignore-unmatch", "."],
                        check=False,
                        capture_output=True,
                        text=True,
                    )

                _clear_worktree_contents(wt_dir)
                for fname in ("index.html", "data.json", ".nojekyll"):
                    shutil.copy2(build_dir / fname, wt_dir / fname)

                _ensure_git_identity(wt_dir)
                subprocess.run(["git", "-C", str(wt_dir), "add", "-A"], check=True, capture_output=True)
                diff_probe = subprocess.run(
                    ["git", "-C", str(wt_dir), "diff", "--staged", "--quiet"],
                    check=False,
                )
                if diff_probe.returncode == 0:
                    return True

                subprocess.run(
                    [
                        "git",
                        "-C",
                        str(wt_dir),
                        "commit",
                        "-m",
                        "chore(pages): publish live dashboard snapshot [skip ci]",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                push_res = subprocess.run(
                    ["git", "-C", str(wt_dir), "push", remote, f"HEAD:{branch}"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if push_res.returncode == 0:
                    logger.info("Published dashboard snapshot to %s/%s.", remote, branch)
                    return True
                logger.warning(
                    "GitHub Pages push attempt %d failed: %s",
                    attempt,
                    (push_res.stderr or push_res.stdout).strip(),
                )
            finally:
                subprocess.run(
                    ["git", "-C", str(repo_dir), "worktree", "remove", "--force", str(wt_dir)],
                    check=False,
                    capture_output=True,
                )
                if wt_dir.exists():
                    shutil.rmtree(wt_dir, ignore_errors=True)
        return False


def send_startup_notification(pages_url: str) -> None:
    """Send Telegram / Discord link to the read-only GitHub Pages dashboard if configured."""
    pages_url = pages_url.strip()
    if not pages_url:
        return
    strat = os.environ.get("STRATEGY_CHOICE", "ml_alpha").strip() or "ml_alpha"
    mode = "LIVE" if os.environ.get("USE_LIVE", "false").lower() == "true" else "DEMO"
    msg = f"📊 Live Dashboard Online ({strat} | {mode} | Read-Only GitHub Pages)\n👉 {pages_url}"

    tg_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    tg_chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if tg_token and tg_chat:
        try:
            req = urllib.request.Request(
                f"https://api.telegram.org/bot{tg_token}/sendMessage",
                data=json.dumps({"chat_id": tg_chat, "text": msg}).encode(),
                headers={"Content-Type": "application/json"},
            )
            urllib.request.urlopen(req, timeout=5).read()
        except Exception as exc:
            logger.debug("Telegram notification notice: %s", exc)

    dc_hook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if dc_hook:
        try:
            req = urllib.request.Request(
                dc_hook,
                data=json.dumps({"content": msg}).encode(),
                headers={"Content-Type": "application/json"},
            )
            urllib.request.urlopen(req, timeout=5).read()
        except Exception as exc:
            logger.debug("Discord notification notice: %s", exc)


def watch_and_publish(
    *,
    repo_dir: Path,
    branch: str,
    remote: str,
    port: int,
    html_fallback: Path,
    interval_seconds: int,
    startup_timeout: int,
    pages_url: str,
    notify: bool,
) -> None:
    """Wait for local gateway startup, publish immediately, and refresh at *interval_seconds*."""
    stop_event = threading.Event()

    def _handle_stop(signum: int, _frame: Any) -> None:
        logger.debug("Received signal %s; stopping GitHub Pages publisher.", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    # Wait for :port/api/data to start serving before initial publish
    deadline_steps = max(1, startup_timeout // 2)
    ready = False
    for _ in range(deadline_steps):
        if stop_event.is_set():
            return
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/data", timeout=2) as resp:
                if resp.status == 200:
                    ready = True
                    break
        except Exception:
            stop_event.wait(timeout=2)

    if not ready:
        return

    snap = collect_snapshot(port=port, html_fallback=html_fallback)
    publish_snapshot_to_branch(repo_dir, snap, branch=branch, remote=remote)
    if notify:
        send_startup_notification(pages_url)

    wait_secs = max(60, int(interval_seconds))
    while not stop_event.wait(timeout=wait_secs):
        snap = collect_snapshot(port=port, html_fallback=html_fallback)
        publish_snapshot_to_branch(repo_dir, snap, branch=branch, remote=remote)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    parser = argparse.ArgumentParser(description="Publish static GitHub Pages dashboard snapshots")
    parser.add_argument("--repo-dir", type=Path, default=REPO_ROOT)
    parser.add_argument("--branch", type=str, default="gh-pages")
    parser.add_argument("--remote", type=str, default="origin")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--html-fallback", type=Path, default=REPO_ROOT / "signals_dashboard.html")
    parser.add_argument("--interval-seconds", type=int, default=360)
    parser.add_argument("--startup-timeout", type=int, default=180)
    parser.add_argument("--pages-url", type=str, default="")
    parser.add_argument("--notify", action="store_true")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--once", action="store_true")
    group.add_argument("--watch", action="store_true")
    args = parser.parse_args()

    if args.once:
        snap = collect_snapshot(port=args.port, html_fallback=args.html_fallback)
        ok = publish_snapshot_to_branch(args.repo_dir, snap, branch=args.branch, remote=args.remote)
        if not ok:
            sys.exit(1)
    else:
        watch_and_publish(
            repo_dir=args.repo_dir,
            branch=args.branch,
            remote=args.remote,
            port=args.port,
            html_fallback=args.html_fallback,
            interval_seconds=args.interval_seconds,
            startup_timeout=args.startup_timeout,
            pages_url=args.pages_url,
            notify=args.notify,
        )


if __name__ == "__main__":
    main()
