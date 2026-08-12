"""Tests for ``ci/pr_merge_gate.py`` — deploy gate pre-flight validator.

All tests mock ``_run_gh`` so they pass offline with no GitHub auth.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

# Ensure the ci/ module is importable.
_CI_DIR = Path(__file__).resolve().parent.parent.parent / "ci"
sys.path.insert(0, str(_CI_DIR))

from pr_merge_gate import _parse_pr_ref, check_pr  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _mock_gh(monkeypatch, returncode=0, stdout="", stderr=""):
    """Patch ``_run_gh`` to return canned data."""

    def fake_run_gh(args, *, timeout=30):
        return (returncode, stdout, stderr)

    monkeypatch.setattr(
        "pr_merge_gate._run_gh", fake_run_gh,
    )
    monkeypatch.setattr(
        "pr_merge_gate._resolve_repo", lambda: "test-org/test-repo",
    )


def _pr_json(**overrides):
    """Return a JSON string for a PR with sensible defaults."""
    data = {
        "number": 188,
        "state": "MERGED",
        "isDraft": False,
        "mergeStateStatus": "MERGED",
        "headRefOid": "a6c863b12887f234eb1a4384f0ab032c4cf7c518",
        "title": "fix: restore coach profile automations",
        "url": "https://github.com/test-org/test-repo/pull/188",
    }
    data.update(overrides)
    return json.dumps(data)


# ---------------------------------------------------------------------------
# Parse PR reference
# ---------------------------------------------------------------------------


class TestParsePrRef:
    def test_bare_number(self):
        owner, repo, num = _parse_pr_ref("188")
        assert owner is None
        assert repo is None
        assert num == 188

    def test_repo_num_form(self):
        owner, repo, num = _parse_pr_ref("org/repo#188")
        assert owner == "org"
        assert repo == "repo"
        assert num == 188

    def test_full_url(self):
        owner, repo, num = _parse_pr_ref(
            "https://github.com/org/repo/pull/188"
        )
        assert owner == "org"
        assert repo == "repo"
        assert num == 188

    def test_url_with_trailing_slash(self):
        owner, repo, num = _parse_pr_ref(
            "https://github.com/org/repo/pull/188/"
        )
        assert owner == "org"
        assert repo == "repo"
        assert num == 188

    def test_invalid(self):
        owner, repo, num = _parse_pr_ref("not-a-pr")
        assert owner is None
        assert repo is None
        assert num is None

    def test_bare_url_no_http(self):
        owner, repo, num = _parse_pr_ref("github.com/a/b/pull/5")
        assert owner == "a"
        assert repo == "b"
        assert num == 5


# ---------------------------------------------------------------------------
# Deploy gate — merged PR (proceed)
# ---------------------------------------------------------------------------


def test_merged_pr_proceeds(monkeypatch):
    _mock_gh(monkeypatch, stdout=_pr_json())
    result = check_pr(188, repo="test-org/test-repo")
    assert result["block"] is False
    assert "merged" in result["reason"].lower()


def test_merged_pr_with_sha_match(monkeypatch):
    _mock_gh(monkeypatch, stdout=_pr_json())
    result = check_pr(
        188,
        repo="test-org/test-repo",
        commit="a6c863b12887f234eb1a4384f0ab032c4cf7c518",
    )
    assert result["block"] is False


def test_merged_pr_with_sha_prefix_match(monkeypatch):
    _mock_gh(monkeypatch, stdout=_pr_json())
    result = check_pr(
        188,
        repo="test-org/test-repo",
        commit="a6c863b12887",
    )
    assert result["block"] is False


def test_merged_pr_with_sha_mismatch(monkeypatch):
    _mock_gh(monkeypatch, stdout=_pr_json())
    result = check_pr(
        188,
        repo="test-org/test-repo",
        commit="deadbeefdeadbeefdeadbeefdeadbeefdeadbeef",
    )
    assert result["block"] is True
    assert "mismatch" in result["reason"].lower()


# ---------------------------------------------------------------------------
# Deploy gate — open PR (block)
# ---------------------------------------------------------------------------


def test_open_pr_blocks(monkeypatch):
    _mock_gh(
        monkeypatch,
        stdout=_pr_json(state="OPEN", mergeStateStatus="BLOCKED"),
    )
    result = check_pr(188, repo="test-org/test-repo")
    assert result["block"] is True
    assert "not merged" in result["reason"].lower()
    assert "OPEN" in result["reason"]


def test_open_pr_draft_blocks(monkeypatch):
    _mock_gh(
        monkeypatch,
        stdout=_pr_json(
            state="OPEN", mergeStateStatus="BEHIND", isDraft=True,
        ),
    )
    result = check_pr(188, repo="test-org/test-repo")
    assert result["block"] is True
    assert "draft" in result["reason"].lower()
    assert "not merged" in result["reason"]


# ---------------------------------------------------------------------------
# Deploy gate — closed but not merged (block)
# ---------------------------------------------------------------------------


def test_closed_pr_without_merge_blocks(monkeypatch):
    _mock_gh(
        monkeypatch,
        stdout=_pr_json(state="CLOSED", mergeStateStatus="UNKNOWN"),
    )
    result = check_pr(188, repo="test-org/test-repo")
    assert result["block"] is True
    assert "not merged" in result["reason"].lower()


# ---------------------------------------------------------------------------
# Deploy gate — error / fail-closed
# ---------------------------------------------------------------------------


def test_pr_not_found(monkeypatch):
    _mock_gh(
        monkeypatch,
        returncode=1,
        stderr="could not resolve to a pull request",
    )
    result = check_pr(188, repo="test-org/test-repo")
    assert result["block"] is True
    assert "not found" in result["reason"].lower()


def test_gh_cli_error(monkeypatch):
    _mock_gh(monkeypatch, returncode=1, stderr="unauthorized")
    result = check_pr(188, repo="test-org/test-repo")
    assert result["block"] is True
    assert result["error"] == "unauthorized"


def test_non_json_output(monkeypatch):
    _mock_gh(monkeypatch, stdout="some plain text output")
    result = check_pr(188, repo="test-org/test-repo")
    assert result["block"] is True
    assert "non-JSON" in result["reason"]


def test_unresolved_repo_blocks(monkeypatch):
    monkeypatch.setattr(
        "pr_merge_gate._resolve_repo", lambda: None,
    )
    result = check_pr(188)
    assert result["block"] is True
    assert "cannot resolve repository" in result["reason"]


# ---------------------------------------------------------------------------
# Structured output
# ---------------------------------------------------------------------------


def test_result_includes_pr_metadata(monkeypatch):
    _mock_gh(monkeypatch, stdout=_pr_json())
    result = check_pr(188, repo="test-org/test-repo")
    assert result["pr_number"] == 188
    assert result["status"] == "MERGED"
    assert result["merge_state"] == "MERGED"
    assert result["draft"] is False
    assert result["head_sha"] == "a6c863b12887f234eb1a4384f0ab032c4cf7c518"
    assert result["title"] == "fix: restore coach profile automations"
    assert result["url"].endswith("/pull/188")


# ---------------------------------------------------------------------------
# Draft edge case
# ---------------------------------------------------------------------------


def test_merged_but_still_draft_is_inconsistent_block(monkeypatch):
    """Draft=true with state=MERGED shouldn't happen, but block if it does."""
    _mock_gh(
        monkeypatch,
        stdout=_pr_json(state="MERGED", mergeStateStatus="MERGED", isDraft=True),
    )
    result = check_pr(188, repo="test-org/test-repo")
    assert result["block"] is True
    assert "draft" in result["reason"].lower()
    assert "inconsistent" in result["reason"].lower()


# ---------------------------------------------------------------------------
# CLI exit codes (via main())
# ---------------------------------------------------------------------------


def test_cli_merged_exits_zero(monkeypatch, capsys):
    _mock_gh(monkeypatch, stdout=_pr_json())
    from pr_merge_gate import main
    rc = main(["--pr", "188", "--repo", "test-org/test-repo"])
    assert rc == 0


def test_cli_open_exits_nonzero(monkeypatch, capsys):
    _mock_gh(
        monkeypatch,
        stdout=_pr_json(state="OPEN", mergeStateStatus="BLOCKED"),
    )
    from pr_merge_gate import main
    rc = main(["--pr", "188", "--repo", "test-org/test-repo"])
    assert rc == 1


def test_cli_invalid_ref_exits_two(monkeypatch, capsys):
    from pr_merge_gate import main
    rc = main(["--pr", "not-a-pr"])
    assert rc == 2


def test_cli_json_output(monkeypatch, capsys):
    _mock_gh(monkeypatch, stdout=_pr_json())
    from pr_merge_gate import main
    rc = main(["--pr", "188", "--repo", "test-org/test-repo", "--json"])
    assert rc == 0
    out = capsys.readouterr().out
    data = json.loads(out)
    assert data["block"] is False
