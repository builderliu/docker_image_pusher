"""Drive the GitHub Actions workflow that syncs images to Aliyun.

The heavy lifting (docker pull/tag/push) stays in GitHub Actions; this module
only prepares the manifest, triggers the workflow, and reports run status.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Optional

WORKFLOW = "docker.yaml"
RUN_FIELDS = "databaseId,status,conclusion,displayTitle,url,createdAt,updatedAt,headBranch,event,headSha"


class ActionError(Exception):
    pass


def _run(cmd, cwd=None, check=True) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        cmd,
        cwd=cwd,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
    )
    if check and proc.returncode != 0:
        raise ActionError((proc.stderr or proc.stdout).strip() or f"command failed: {' '.join(cmd)}")
    return proc


def repo_root() -> str:
    """Locate the project's git root independent of the caller's cwd."""
    candidate = Path(__file__).resolve().parents[1]
    proc = _run(["git", "rev-parse", "--show-toplevel"], cwd=str(candidate), check=False)
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    return _run(["git", "rev-parse", "--show-toplevel"]).stdout.strip()


def repo_slug(root: str) -> str:
    """Derive owner/repo from origin, ignoring any proxy prefix in the URL."""
    url = _run(["git", "remote", "get-url", "origin"], cwd=root).stdout.strip()
    match = re.search(r"github\.com/([^/]+/[^/]+?)(?:\.git)?$", url)
    if not match:
        raise ActionError(f"cannot determine GitHub repo from origin: {url}")
    return match.group(1)


def gh_bin() -> str:
    found = shutil.which("gh")
    if not found:
        raise ActionError("gh CLI not found in PATH")
    return found


def git_state(root: str, manifest: str) -> dict:
    proc = _run(["git", "status", "--porcelain", "--branch"], cwd=root)
    lines = proc.stdout.splitlines()
    header = lines[0] if lines else ""
    ahead_match = re.search(r"ahead (\d+)", header)
    branch_match = re.search(r"## ([^\s.]+)", header)
    manifest_changed = bool(
        _run(["git", "status", "--porcelain", "--", manifest], cwd=root).stdout.strip()
    )
    return {
        "branch": branch_match.group(1) if branch_match else "",
        "ahead": int(ahead_match.group(1)) if ahead_match else 0,
        "dirty": any(line.strip() for line in lines[1:]),
        "manifest_changed": manifest_changed,
    }


def _normalize_run(item: dict) -> dict:
    if isinstance(item, dict) and "databaseId" in item:
        item["id"] = str(item.pop("databaseId"))
    elif isinstance(item, dict) and "id" in item:
        item["id"] = str(item["id"])
    return item


def latest_run(run_id: Optional[str] = None, limit: int = 1) -> dict:
    root = repo_root()
    if run_id:
        cmd = [gh_bin(), "run", "view", run_id]
    else:
        cmd = [gh_bin(), "run", "list", "--limit", str(limit)]
    cmd += ["-R", repo_slug(root), "--json", RUN_FIELDS]
    proc = _run(cmd, cwd=root)
    data = json.loads(proc.stdout)
    if isinstance(data, list):
        items = [_normalize_run(item) for item in data]
        return items[0] if limit == 1 and items else items
    return _normalize_run(data)


def _find_run(action: str, before_id: Optional[int], head_sha: str) -> dict:
    """Wait briefly for GitHub to register the run just triggered."""
    for _ in range(10):
        runs = latest_run(limit=5)
        if action == "workflow_dispatch":
            for run in runs:
                if run.get("id") != before_id and run.get("event") == "workflow_dispatch":
                    return run
        else:
            for run in runs:
                if run.get("headSha") == head_sha:
                    return run
        time.sleep(1)
    return latest_run()


def trigger(
    manifest: str,
    message: str = "chore: sync images",
    dry_run: bool = False,
) -> dict:
    """Commit manifest changes if needed, then trigger exactly one Actions run."""
    root = repo_root()
    state = git_state(root, manifest)

    if state["manifest_changed"]:
        action = "commit_and_push"
    elif state["ahead"] > 0:
        action = "push"
    else:
        action = "workflow_dispatch"

    plan = {
        "action": action,
        "branch": state["branch"],
        "manifest": manifest,
        "manifest_changed": state["manifest_changed"],
        "dirty": state["dirty"],
        "dry_run": dry_run,
    }
    if dry_run:
        return plan

    if action == "workflow_dispatch":
        try:
            before_id = latest_run().get("id")
        except ActionError:
            before_id = None
    else:
        before_id = None

    if action == "commit_and_push":
        _run(["git", "add", "--", manifest], cwd=root)
        _run(["git", "commit", "-m", message], cwd=root)
        _run(["git", "push", "origin", state["branch"]], cwd=root)
    elif action == "push":
        _run(["git", "push", "origin", state["branch"]], cwd=root)
    else:
        _run(
            [
                gh_bin(), "workflow", "run", WORKFLOW,
                "-R", repo_slug(root),
                "--ref", state["branch"],
            ],
            cwd=root,
        )

    head_sha = _run(["git", "rev-parse", "HEAD"], cwd=root).stdout.strip()
    return {"triggered": True, **plan, "run": _find_run(action, before_id, head_sha)}


def wait_for_run(run_id: str) -> dict:
    root = repo_root()
    _run(
        [
            gh_bin(), "run", "watch", str(run_id),
            "-R", repo_slug(root),
            "--interval", "15",
            "--exit-status",
        ],
        cwd=root,
        check=False,
    )
    return latest_run(run_id)
