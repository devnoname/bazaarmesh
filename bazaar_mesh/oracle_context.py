"""Deterministic selection of meaningful production context for the oracle.

No embeddings, vector database, or repository-wide upload. The selection prefers the current
working diff, changed production files, and files whose paths relate to the
current problem, while excluding tests, fixtures, mocks, generated output, dependencies, and
project housekeeping.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .config import Settings
from .models import Decision, Dispute, Message, Participant, Question, Task
from .repository import repository_path

PRODUCTION_EXTENSIONS = {
    ".py",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".jsx",
    ".html",
    ".css",
    ".go",
    ".rs",
    ".java",
    ".kt",
    ".rb",
    ".php",
    ".cs",
    ".c",
    ".h",
    ".cc",
    ".cpp",
    ".hpp",
    ".swift",
    ".scala",
    ".sh",
}

EXCLUDED_PARTS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "dist",
    "build",
    "target",
    "coverage",
    "htmlcov",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "tests",
    "test",
    "testing",
    "fixtures",
    "fixture",
    "mocks",
    "mock",
    "docs",
    "doc",
    "documentation",
    "vendor",
    "vendors",
    "generated",
    "gen",
    "third_party",
    "site-packages",
}

EXCLUDED_NAMES = {
    ".env",
    ".env.example",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "poetry.lock",
    "uv.lock",
    "pyproject.toml",
    "alembic.ini",
    "dockerfile",
    ".gitignore",
    "license",
    "readme.md",
}

SECRET_MARKERS = ("secret", "credential", "password", ".pem", ".key", "id_rsa")

STOPWORDS = {
    "the",
    "and",
    "for",
    "with",
    "that",
    "this",
    "from",
    "what",
    "when",
    "where",
    "how",
    "why",
    "should",
    "could",
    "would",
    "about",
    "into",
    "they",
    "then",
    "than",
    "there",
    "their",
    "have",
    "has",
    "are",
    "was",
    "were",
    "will",
    "can",
    "not",
    "you",
    "our",
    "its",
    "all",
    "any",
    "but",
    "use",
    "using",
    "please",
}


@dataclass
class OracleContext:
    text: str
    files: list[str] = field(default_factory=list)
    estimated_tokens: int = 0
    description: str = ""


def _git(path: Path, *args: str) -> str:
    process = subprocess.run(
        ["git", *args],
        cwd=path,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    return process.stdout if process.returncode == 0 else ""


def _is_candidate(relative: str) -> bool:
    lowered = relative.lower().replace("\\", "/")
    parts = lowered.split("/")
    if any(part in EXCLUDED_PARTS for part in parts[:-1]):
        return False
    name = parts[-1]
    if (name in EXCLUDED_NAMES or name.startswith("test_")
            or re.search(r"(?:_test|\.test|\.spec)\.[^.]+$", name)):
        return False
    if any(marker in lowered for marker in SECRET_MARKERS):
        return False
    if Path(name).suffix.lower() not in PRODUCTION_EXTENSIONS:
        return False
    return True


def _normalize_changed(raw: str) -> list[str]:
    result: list[str] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        if " -> " in line:
            line = line.split(" -> ", 1)[1]
        if line.startswith(("D ", " D", "D\t")):
            continue
        if line[:2].strip().upper() == "D":
            continue
        if line.startswith("?? "):
            line = line[3:]
        elif re.match(r"^[ MADRCU?!]{2} ", line):
            line = line[3:]
        result.append(line.strip().strip('"'))
    return result


def _changed_files(repo: Path) -> list[str]:
    candidates: list[str] = []
    status = _git(repo, "status", "--porcelain")
    candidates.extend(_normalize_changed(status))
    for args in (
        ("diff", "--name-only"),
        ("diff", "--cached", "--name-only"),
        ("diff", "--name-only", "main...HEAD"),
        ("diff", "--name-only", "master...HEAD"),
    ):
        candidates.extend(line.strip() for line in _git(repo, *args).splitlines() if line.strip())
    seen: set[str] = set()
    ordered: list[str] = []
    for item in candidates:
        if item not in seen and _is_candidate(item):
            seen.add(item)
            ordered.append(item)
    return ordered


def _all_candidate_files(repo: Path) -> list[str]:
    raw = _git(repo, "ls-files")
    if not raw:
        files: list[str] = []
        for path in repo.rglob("*"):
            if path.is_file():
                files.append(str(path.relative_to(repo)))
        raw = "\n".join(files)
    return sorted({line.strip() for line in raw.splitlines() if line.strip() and _is_candidate(line)})


def _question_tokens(text: str) -> set[str]:
    tokens = {t for t in re.findall(r"[a-zA-Z_][a-zA-Z0-9_]{2,}", text.lower())}
    return {t for t in tokens if t not in STOPWORDS}


def _score_file(relative: str, tokens: set[str]) -> int:
    lowered = relative.lower()
    parts = {part for part in re.split(r"[^a-z0-9]+", lowered) if part}
    return sum(3 for token in tokens if token in parts) + sum(
        1 for token in tokens if token in lowered and token not in parts
    )


def _read_text(repo: Path, relative: str, *, max_chars: int) -> str:
    path = (repo / relative).resolve()
    try:
        path.relative_to(repo.resolve())
    except ValueError:
        return ""
    if not path.exists() or not path.is_file():
        return ""
    try:
        raw = path.read_bytes()
    except OSError:
        return ""
    if b"\x00" in raw[:4096]:
        return ""
    text = raw.decode("utf-8", errors="replace")
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n... [truncated {len(text) - max_chars} characters]"
    return text


def _context_header(
    task: Task,
    decisions: list[Decision],
    questions: list[Question],
    disputes: list[Dispute],
    messages: list[Message],
    participants: dict[int, Participant],
) -> str:
    lines = [
        f"Project objective: {task.title}",
    ]
    if task.description:
        lines.append(task.description.strip())
    lines.append("")
    if decisions:
        lines.append("Active decisions:")
        for decision in decisions:
            maker = participants.get(decision.made_by)
            lines.append(f"- [{maker.role if maker else 'unknown'}] {decision.body}")
        lines.append("")
    return "\n".join(lines)


def select_context(
    *,
    task: Task,
    question: str,
    decisions: list[Decision],
    questions: list[Question],
    disputes: list[Dispute],
    messages: list[Message],
    participants: dict[int, Participant],
    settings: Settings,
) -> OracleContext:
    repo = repository_path(task, settings)
    tokens = _question_tokens(
        " ".join(
            [
                question,
                task.title,
                task.description or "",
                " ".join(d.body for d in decisions),
            ]
        )
    )

    header = _context_header(task, decisions, questions, disputes, messages, participants)
    parts = [header, ""]
    files: list[str] = []
    if repo is None:
        parts.append(
            "No local project checkout is available. Answer from the coordination context only."
        )
        text = "\n".join(parts)[: max(0, settings.oracle_max_chars)]
        return OracleContext(
            text=text,
            files=[],
            estimated_tokens=max(1, len(text) // 4),
            description="Coordination context only; repository unavailable.",
        )

    changed = _changed_files(repo)
    all_files = _all_candidate_files(repo)
    scored = sorted(
        ((score, path) for path in all_files if (score := _score_file(path, tokens)) > 0),
        reverse=True,
    )
    ordered: list[str] = []
    for path in [*changed, *(p for _, p in scored)]:
        if path not in ordered:
            ordered.append(path)
    ordered = ordered[: max(1, settings.oracle_max_files)]

    diff_text = _git(repo, "diff", "--", *ordered) if ordered else ""
    if len(diff_text) > 18_000:
        diff_text = diff_text[:18_000] + "\n... [diff truncated]"
    if diff_text.strip():
        parts.extend(["Current working diff:", "```diff", diff_text.strip(), "```", ""])

    used = len("\n".join(parts))
    for relative in ordered:
        remaining = settings.oracle_max_chars - used
        if remaining < 800:
            break
        content = _read_text(repo, relative, max_chars=min(12_000, remaining - 200))
        if not content.strip():
            continue
        block = f"--- {relative} ---\n{content.strip()}\n"
        if used + len(block) > settings.oracle_max_chars:
            block = block[: max(0, settings.oracle_max_chars - used)]
        parts.append(block)
        files.append(relative)
        used += len(block)

    text = "\n".join(parts)[: max(0, settings.oracle_max_chars)]
    estimated = max(1, len(text) // 4)
    description = (
        f"{len(files)} production file{'s' if len(files) != 1 else ''}"
        if files
        else "coordination context; no production files selected"
    )
    return OracleContext(text=text, files=files, estimated_tokens=estimated, description=description)
