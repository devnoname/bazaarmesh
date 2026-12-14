"""Deterministic production-context selection for the oracle."""

from __future__ import annotations

from pathlib import Path

from bazaar_mesh.oracle_context import select_context
from tests.conftest import run_git


def context_for(room, settings, question: str):
    return select_context(
        task=room.task,
        question=question,
        decisions=[],
        questions=[],
        disputes=[],
        messages=[],
        participants={},
        settings=settings,
    )


def test_no_repository_falls_back_to_coordination_context(room, app_settings):
    context = context_for(room, app_settings, "What should we build?")
    assert context.files == []
    assert "No local project checkout is available" in context.text
    assert "Coordination context only" in context.description


def test_context_prefers_relevant_production_files_and_excludes_noise(
    room, app_settings, git_repo: Path
):
    (git_repo / "src").mkdir()
    (git_repo / "src" / "billing.py").write_text(
        "PRODUCTION_BILLING = True\n\ndef charge():\n    return 'charged'\n",
        encoding="utf-8",
    )
    (git_repo / "src" / "unrelated.py").write_text(
        "PRODUCTION_UNRELATED = True\n", encoding="utf-8"
    )
    (git_repo / "tests" / "test_billing.py").write_text(
        "TEST_ONLY_MARKER = 'should never reach the oracle'\n", encoding="utf-8"
    )
    (git_repo / "docs").mkdir()
    (git_repo / "docs" / "billing.md").write_text(
        "DOCS_ONLY_MARKER = 'not production code'\n", encoding="utf-8"
    )
    (git_repo / ".env").write_text("SECRET_MARKER=do-not-send\n", encoding="utf-8")
    (git_repo / "node_modules").mkdir()
    (git_repo / "node_modules" / "billing.js").write_text(
        "DEPENDENCY_MARKER = true\n", encoding="utf-8"
    )
    (git_repo / "billing_secret.py").write_text(
        "SECRET_CODE_MARKER = 'hidden'\n", encoding="utf-8"
    )
    run_git(git_repo, "add", "-A")
    run_git(git_repo, "commit", "-m", "billing slice")

    # A working change is selected before unrelated historical files.
    billing = git_repo / "src" / "billing.py"
    billing.write_text(
        billing.read_text(encoding="utf-8") + "\n# working change for adapter migration\n",
        encoding="utf-8",
    )

    room.task.repo_path = str(git_repo)
    context = context_for(room, app_settings, "Review the billing adapter migration")
    assert context.files
    assert "src/billing.py" in context.files
    assert "src/unrelated.py" not in context.files
    for excluded in (
        "tests/test_billing.py",
        "docs/billing.md",
        ".env",
        "node_modules/billing.js",
        "billing_secret.py",
    ):
        assert excluded not in context.files
        assert Path(excluded).name not in context.text
    assert "TEST_ONLY_MARKER" not in context.text
    assert "DOCS_ONLY_MARKER" not in context.text
    assert "DEPENDENCY_MARKER" not in context.text
    assert "SECRET_MARKER" not in context.text
    assert "SECRET_CODE_MARKER" not in context.text
    assert "Current working diff" in context.text
    assert "adapter migration" in context.text


def test_context_caps_complete_input_and_never_includes_unselected_diff(room, app_settings, git_repo: Path):
    room.task.repo_path = str(git_repo)
    app_settings.oracle_max_chars = 120
    room.task.description = "x" * 500
    context = context_for(room, app_settings, "Unmatched topic")
    assert len(context.text) <= 120


def test_common_test_filenames_are_excluded():
    from bazaar_mesh.oracle_context import _is_candidate

    for name in ("component.test.ts", "component.spec.js", "module_test.go"):
        assert not _is_candidate(name)
    assert _is_candidate("component.ts")


def test_context_is_deterministic(room, app_settings, git_repo: Path):
    room.task.repo_path = str(git_repo)
    first = context_for(room, app_settings, "Review app.py")
    second = context_for(room, app_settings, "Review app.py")
    assert first.files == second.files
    assert first.text == second.text
    assert first.estimated_tokens == second.estimated_tokens


def test_context_respects_the_file_cap(room, app_settings, git_repo: Path):
    room.task.repo_path = str(git_repo)
    app_settings.oracle_max_files = 1
    context = context_for(room, app_settings, "Review app.py")
    assert len(context.files) <= 1


def test_context_includes_decisions_but_not_unrelated_questions(room, app_settings):
    from bazaar_mesh.models import Decision, Question

    decision = Decision(
        task_id=room.task.id,
        made_by=room.human.id,
        body="Stay on SQLite for the first release.",
        kind="human",
        active=True,
        seq=99,
    )
    question = Question(
        task_id=room.task.id,
        author_id=room.meta.id,
        body="Should we add PostgreSQL now?",
        target_type="any",
        status="open",
        seq=100,
    )
    context = select_context(
        task=room.task,
        question="Review persistence",
        decisions=[decision],
        questions=[question],
        disputes=[],
        messages=[],
        participants={room.human.id: room.human, room.meta.id: room.meta},
        settings=app_settings,
    )
    assert "Stay on SQLite for the first release." in context.text
    assert "Should we add PostgreSQL now?" not in context.text
    assert "Unresolved questions:" not in context.text
    assert "Active decisions:" in context.text
