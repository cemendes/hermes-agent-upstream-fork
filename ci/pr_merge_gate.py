#!/usr/bin/env python3
"""Pre-flight deploy gate: refuse deployment when the linked PR is open or draft.

Fails closed — any error resolving the PR state blocks deployment.

Usage:
  ci/pr-merge-gate.py --pr 188 [--repo org/repo] [--json] [--sha <commit>]

Exit codes:
  0 — PR is merged (proceed)
  1 — PR is open or draft (block)
  2 — PR could not be resolved or does not exist (block, fail-closed)

JSON output (--json) includes ``status``, ``merge_state``, ``draft``, ``block``,
and ``reason`` for CI/automation consumers.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import typing as t


def _run_gh(args: list[str], *, timeout: int = 30) -> tuple[int, str, str]:
    """Run ``gh`` with SANE $HOME or fall back to process env."""
    env = dict(os.environ)
    env["HOME"] = os.environ.get("HOME", os.path.expanduser("~"))
    try:
        proc = subprocess.run(
            ["gh", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
    except FileNotFoundError:
        return (-1, "", "gh CLI not found on PATH")
    except subprocess.TimeoutExpired:
        return (-1, "", f"gh {args[0]} timed out after {timeout}s")
    return (proc.returncode, proc.stdout.strip(), proc.stderr.strip())


def _parse_pr_ref(raw: str) -> tuple[str | None, str | None, int | None]:
    """Parse ``188``, ``org/repo#188``, or a full GitHub PR URL.

    Returns ``(owner, repo, pr_number)``.  ``(None, None, num)`` when only
    a number is given (uses ``gh repo view --json nameWithOwner`` to resolve).
    """
    import re

    s = raw.strip()
    # URL form: https://github.com/owner/repo/pull/188
    url_match = re.match(
        r"^(?:https?://)?github\.com/([^/]+)/([^/]+)/pull/(\d+)/?.*$",
        s,
    )
    if url_match:
        return (url_match.group(1), url_match.group(2), int(url_match.group(3)))
    # orig/repo#num form
    name_num = re.match(r"^([^/]+/[^#]+)#(\d+)$", s)
    if name_num:
        owner, repo = name_num.group(1).split("/", 1)
        return (owner, repo, int(name_num.group(2)))
    # Bare number
    try:
        return (None, None, int(s))
    except ValueError:
        return (None, None, None)


def _resolve_repo() -> str | None:
    """Return 'owner/repo' from the current directory's origin remote."""
    rc, out, _ = _run_gh(["repo", "view", "--json", "nameWithOwner"])
    if rc != 0 or not out:
        return None
    try:
        return json.loads(out)["nameWithOwner"]
    except (json.JSONDecodeError, KeyError):
        return None


def check_pr(
    pr_number: int,
    *,
    repo: str | None = None,
    commit: str | None = None,
) -> dict[str, t.Any]:
    """Check a PR's merge state and return a structured result.

    ``commit``, when provided, is compared against the PR's head SHA.
    """
    resolved_repo = repo or _resolve_repo()
    if not resolved_repo:
        return {
            "pr_number": pr_number,
            "status": "unknown",
            "draft": None,
            "merge_state": None,
            "block": True,
            "reason": "cannot resolve repository (no --repo, not in a git repo)",
            "error": "repo_unresolved",
        }

    fields = "number,state,isDraft,mergeStateStatus,headRefOid,title,url"
    rc, stdout, stderr = _run_gh(
        [
            "pr", "view", str(pr_number),
            "--repo", resolved_repo,
            "--json", fields,
        ],
    )

    if rc != 0:
        reason = "gh pr view failed"
        if "not found" in stderr.lower() or "could not resolve" in stderr.lower():
            reason = f"PR #{pr_number} not found in {resolved_repo}"
        return {
            "pr_number": pr_number,
            "repo": resolved_repo,
            "status": "unknown",
            "draft": None,
            "merge_state": None,
            "block": True,
            "reason": reason,
            "error": stderr.strip() if stderr else f"gh exit code {rc}",
        }

    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        return {
            "pr_number": pr_number,
            "repo": resolved_repo,
            "status": "unknown",
            "draft": None,
            "merge_state": None,
            "block": True,
            "reason": f"gh pr view returned non-JSON output",
            "error": stdout[:500],
        }

    state = data.get("state", "UNKNOWN")
    draft = data.get("isDraft", False)
    merge_state = data.get("mergeStateStatus", "UNKNOWN")
    head_sha = data.get("headRefOid", "")
    title = data.get("title", "")
    url = data.get("url", "")

    result: dict[str, t.Any] = {
        "pr_number": pr_number,
        "repo": resolved_repo,
        "status": state,
        "draft": draft,
        "merge_state": merge_state,
        "head_sha": head_sha,
        "title": title,
        "url": url,
    }

    # Fail-closed: anything other than MERGED blocks deployment.
    if merge_state != "MERGED":
        reason_parts = [f"PR #{pr_number} is not merged (state={state}, merge={merge_state})"]
        if draft:
            reason_parts.append("PR is still a draft")
        result["block"] = True
        result["reason"] = "; ".join(reason_parts)
        return result

    if draft:
        result["block"] = True
        result["reason"] = (
            f"PR #{pr_number} is merged but still marked as draft "
            f"(inconsistent GitHub state — this should not happen)"
        )
        return result

    # SHA check when requested.
    if commit:
        if head_sha and not head_sha.startswith(commit):
            result["block"] = True
            result["reason"] = (
                f"Commit mismatch: expected {commit[:12]}, "
                f"PR head is {head_sha[:12]}"
            )
            return result

    result["block"] = False
    result["reason"] = f"PR #{pr_number} is merged — deployment allowed"
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Pre-flight deploy gate: block deployment for open/draft PRs.",
    )
    parser.add_argument(
        "--pr", required=True,
        help="PR number, owner/repo#N, or full GitHub PR URL",
    )
    parser.add_argument(
        "--repo",
        help="GitHub owner/repo (auto-detected from git remote if omitted)",
    )
    parser.add_argument(
        "--sha",
        help="Expected commit SHA on the PR head (optional, for defence-in-depth)",
    )
    parser.add_argument(
        "--json", action="store_true",
        help="Output result as JSON",
    )
    args = parser.parse_args(argv)

    owner, repo_from_ref, pr_number = _parse_pr_ref(args.pr)
    if pr_number is None:
        msg = f"Could not parse PR reference: {args.pr!r}"
        if args.json:
            json.dump({"block": True, "reason": msg}, sys.stdout)
            print(file=sys.stdout)
        else:
            print(msg, file=sys.stderr)
        return 2

    repo = args.repo or (f"{owner}/{repo_from_ref}" if owner and repo_from_ref else None)
    result = check_pr(pr_number, repo=repo, commit=args.sha)

    if args.json:
        json.dump(result, sys.stdout, indent=2)
        print(file=sys.stdout)
    else:
        if result["block"]:
            print(f"BLOCK: {result['reason']}", file=sys.stderr)
        else:
            print(f"PROCEED: {result['reason']}", file=sys.stderr)

    return 1 if result.get("block", True) else 0


if __name__ == "__main__":
    sys.exit(main())
