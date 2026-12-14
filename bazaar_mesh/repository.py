"""Git-backed project releases.

Git is the source of truth for code. This module performs a small, explicit set of Git
operations in a dedicated workspace; it does not implement pull-request management.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .config import Settings
from .errors import AppError, Conflict
from .models import Task

VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def parse_version(value: str | None) -> tuple[int, int, int] | None:
    if not value:
        return None
    match = VERSION_RE.match(value.strip())
    if not match:
        return None
    major, minor, patch = (int(group) for group in match.groups())
    if minor > 10 or patch > 100:
        raise ValueError(f"invalid bazaar mesh version: {value}")
    return major, minor, patch


def next_version(current: str | None) -> str:
    parsed = parse_version(current)
    if parsed is None:
        return "0.0.1"
    major, minor, patch = parsed
    if patch < 100:
        return f"{major}.{minor}.{patch + 1}"
    if minor < 10:
        return f"{major}.{minor + 1}.0"
    return f"{major + 1}.0.0"


def version_key(value: str) -> tuple[int, int, int]:
    parsed = parse_version(value)
    return parsed or (0, 0, 0)


def _run(cwd: Path, *args: str, check: bool = True, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    process = subprocess.run(
        ["git", *args],
        cwd=cwd,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if check and process.returncode != 0:
        detail = (process.stderr or process.stdout).strip()
        raise AppError(f"Git command failed: git {' '.join(args)}: {detail[:1000]}", status_code=409)
    return process


@dataclass
class GitRelease:
    version: str
    tag: str
    commit_sha: str
    pushed: bool


def workspace_for(task: Task, settings: Settings) -> Path:
    if task.workspace_path:
        return Path(task.workspace_path).expanduser().resolve()
    return (settings.workspace_root / task.id).resolve()


def ensure_workspace(task: Task, settings: Settings) -> Path:
    """Create or reuse the coder's dedicated local checkout."""
    workspace = workspace_for(task, settings)
    if (workspace / ".git").exists():
        return workspace
    workspace.parent.mkdir(parents=True, exist_ok=True)
    source = Path(task.repo_path).expanduser().resolve() if task.repo_path else None
    if source and (source / ".git").exists():
        if workspace.exists():
            shutil.rmtree(workspace)
        _run(workspace.parent, "clone", str(source), str(workspace), timeout=300)
        return workspace
    if task.repo_url:
        if workspace.exists():
            shutil.rmtree(workspace)
        process = subprocess.run(
            ["git", "clone", task.repo_url, str(workspace)],
            text=True,
            capture_output=True,
            timeout=300,
            check=False,
        )
        if process.returncode != 0:
            raise AppError(
                "Could not clone the project repository",
                code="repository_unavailable",
                status_code=409,
            )
        return workspace
    raise AppError("No local repository path or repository URL is configured", status_code=409)


def repository_path(task: Task, settings: Settings) -> Path | None:
    workspace = workspace_for(task, settings)
    if (workspace / ".git").exists():
        return workspace
    if task.repo_path:
        path = Path(task.repo_path).expanduser().resolve()
        if (path / ".git").exists():
            return path
    return None


def current_branch(path: Path) -> str:
    result = _run(path, "rev-parse", "--abbrev-ref", "HEAD")
    return result.stdout.strip()


def current_commit(path: Path) -> str:
    return _run(path, "rev-parse", "HEAD").stdout.strip()


def tags(path: Path) -> list[str]:
    result = _run(path, "tag", "--list")
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def highest_release_tag(path: Path, fallback: str | None = None) -> str | None:
    candidates = [tag for tag in tags(path) if parse_version(tag)]
    if fallback and parse_version(fallback):
        candidates.append(fallback)
    if not candidates:
        return None
    return max(candidates, key=version_key)


def commit_identity_env() -> dict[str, str]:
    return {
        "GIT_AUTHOR_NAME": "bazaar mesh coder",
        "GIT_AUTHOR_EMAIL": "coder@bazaar.local",
        "GIT_COMMITTER_NAME": "bazaar mesh coder",
        "GIT_COMMITTER_EMAIL": "coder@bazaar.local",
    }


def _commit_all(path: Path, message: str) -> None:
    _run(path, "add", "-A")
    status = _run(path, "status", "--porcelain")
    if not status.stdout.strip():
        return
    env = commit_identity_env()
    process = subprocess.run(
        ["git", "commit", "-m", message],
        cwd=path,
        text=True,
        capture_output=True,
        timeout=120,
        check=False,
        env={**os.environ, **env},
    )
    if process.returncode != 0:
        raise AppError(f"Git commit failed: {(process.stderr or process.stdout).strip()[:1000]}")


def _default_branch(path: Path) -> str:
    for candidate in ("main", "master"):
        probe = _run(path, "rev-parse", "--verify", candidate, check=False)
        if probe.returncode == 0:
            return candidate
    return "main"


def prepare_main(path: Path, branch: str) -> None:
    if not branch:
        return
    base = _default_branch(path)
    if branch == base:
        return
    _run(path, "checkout", base)
    merge = _run(path, "merge", "--no-ff", branch, "-m", f"Merge {branch} into {base}", check=False)
    if merge.returncode != 0:
        raise Conflict(
            f"Could not merge branch {branch} into {base}: {(merge.stderr or merge.stdout).strip()[:1000]}",
            code="merge_conflict",
        )


def has_remote(path: Path, name: str = "origin") -> bool:
    result = _run(path, "remote", check=False)
    return name in {line.strip() for line in result.stdout.splitlines()}


def publish(
    task: Task,
    settings: Settings,
    *,
    summary: str,
    pr_url: str | None,
) -> GitRelease:
    path = ensure_workspace(task, settings)
    branch = current_branch(path)
    if _run(path, "rev-parse", "--verify", "refs/heads/main", check=False).returncode:
        raise Conflict("Release requires a local main branch", code="release_main_required")
    if branch == "HEAD":
        raise Conflict("Release requires a checked-out branch", code="release_main_required")
    _commit_all(path, f"bazaar mesh: {summary[:120]}")
    if branch != "main":
        prepare_main(path, branch)
    if current_branch(path) != "main":
        raise Conflict("Release requires main", code="release_main_required")

    if not has_remote(path):
        raise Conflict("Release requires an origin remote", code="release_remote_unavailable")
    branch_name = current_branch(path)
    sha = current_commit(path)
    # Reuse a tag left by an interrupted publication rather than silently skipping it.
    version = next_version(task.current_tag)
    if version in tags(path):
        tagged = _run(path, "rev-parse", f"refs/tags/{version}^{{commit}}").stdout.strip()
        if tagged != sha:
            raise Conflict(f"Tag {version} points to a different commit; reconcile manually", code="tag_exists")
    else:
        _run(path, "tag", "-a", version, "-m", f"bazaar mesh release {version}: {summary[:200]}")
    push = _run(path, "push", "origin", f"HEAD:refs/heads/{branch_name}", check=False, timeout=180)
    if push.returncode:
        raise Conflict("Branch push failed; release not published. Retry to reconcile.", code="release_push_failed")
    push = _run(path, "push", "origin", f"refs/tags/{version}:refs/tags/{version}", check=False, timeout=180)
    if push.returncode:
        raise Conflict("Tag push failed; release not published. Retry to reconcile.", code="release_push_failed")
    refs = _run(path, "ls-remote", "origin", f"refs/heads/{branch_name}", f"refs/tags/{version}", f"refs/tags/{version}^{{}}", check=False, timeout=180)
    if refs.returncode:
        raise Conflict("Could not verify remote release; retry to reconcile.", code="release_verification_failed")
    remote = {ref: oid for oid, ref in (line.split() for line in refs.stdout.splitlines())}
    tag_sha = remote.get(f"refs/tags/{version}^{{}}", remote.get(f"refs/tags/{version}"))
    if remote.get(f"refs/heads/{branch_name}") != sha or tag_sha != sha:
        raise Conflict("Remote branch and tag do not match release commit; reconcile manually.", code="release_verification_failed")
    return GitRelease(version=version, tag=version, commit_sha=sha, pushed=True)


def release_summary_from_git(path: Path) -> str:
    result = _run(path, "log", "-1", "--pretty=%s")
    return result.stdout.strip()
