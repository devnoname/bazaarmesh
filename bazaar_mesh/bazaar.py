"""Read-only, participant-facing bazaar projection shared by REST and MCP."""
from __future__ import annotations

from typing import Any

from .services import build_snapshot


def _public(value: Any) -> Any:
    """Remove runtime fields even from nested participant summaries."""
    if isinstance(value, dict):
        return {k: _public(v) for k, v in value.items() if k != "runtime"}
    if isinstance(value, list):
        return [_public(v) for v in value]
    return value


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _render(data: dict[str, Any]) -> str:
    task = data["task"]
    lines = [f"# Bazaar: {_text(task['title'])}",
             f"State: {_text(task['state'])} · Snapshot: {data['snapshot_seq']}"]
    if task['description']:
        lines.append(_text(task['description']))

    project = data['project']
    pr = project['working_pr']
    release = project['previous_release']
    lines.extend(["", "## Project", f"Current tag: {_text(project['current_tag']) or 'none'}",
                  f"Working PR: {_text(pr['url']) or ('#' + str(pr['number']) if pr['number'] else 'none')}"])
    lines.append(f"Latest release: release#{release['id']} · {_text(release['tag'] or release['version'])} · {_text(release['summary'])}" if release else "Latest release: none")
    oracle = data['oracle']
    lines.extend(["", "## Oracle", f"Configured: {'yes' if oracle['configured'] else 'no'} · Quota available: {'yes' if oracle['quota_available'] else 'no'}"])
    if oracle.get('next_available_at'):
        lines.append(f"Quota resets: {oracle['next_available_at']}")
    latest = oracle.get('latest')
    if latest:
        lines.append(f"- oracle#{latest['id']} · {_text(latest['mode'])} · {_text(latest['status'])}: {_text(latest['question'])}")
        if latest.get('answer'):
            lines.append(f"  Answer: {_text(latest['answer'])}")
    else:
        lines.append("Latest consultation: none")

    sections = [
        ('Participants', 'participants', lambda x: f"participant#{x['id']} · {_text(x['name'])} · {_text(x['role'])} · {_text(x['presence'])}"),
        ('Ideas', 'ideas', lambda x: f"idea#{x['id']} · priority {x['priority']} · {_text(x['title'])}: {_text(x['body'])}"),
        ('Human attention', 'human_attention', lambda x: f"question#{x['id']} · {'BLOCKING' if x['blocking'] else 'attention'}: {_text(x['body'])}"),
        ('Open questions', 'open_questions', lambda x: f"question#{x['id']} · {'BLOCKING · ' if x['blocking'] else ''}to {_text(x['target_type'])}: {_text(x['body'])}"),
        ('Open disputes', 'open_disputes', lambda x: f"dispute#{x['id']} · {_text(x['status'])} · {_text(x['subject'])}: {_text(x['body'])}"),
        ('Stop requests', 'stop_requests', lambda x: f"decision#{x['id']}: {_text(x['body'])}"),
        ('Active decisions', 'active_decisions', lambda x: f"decision#{x['id']}: {_text(x['body'])}"),
        ('Todo', 'todo', lambda x: f"work_item#{x['id']} · {_text(x['status'])} · {_text(x['title'])}: {_text(x['body'])}"),
        ('Work', 'work', lambda x: f"work_item#{x['id']} · {_text(x['status'])} · {_text(x['title'])}: {_text(x['body'])}"),
        ('Vacancies', 'vacancies', lambda x: f"work_item#{x['id']} · {_text(x['status'])} · {_text(x['title'])}: {_text(x['body'])}"),
        ('Noise', 'noise', lambda x: f"message#{x['id']} · seq {x['seq']} · {_text(x['kind'])}: {_text(x['body'])}"),
    ]
    for title, key, format_item in sections:
        lines.extend(["", f"## {title}"])
        lines.extend(f"- {format_item(item)}" for item in data[key])
        if not data[key]:
            lines.append("- None")
    return "\n".join(lines)


def build_bazaar(db: Any, task: Any, history: int = 30) -> dict[str, Any]:
    snapshot = build_snapshot(db, task, history=history, include_management=False)
    room = snapshot['task']
    oracle = snapshot['oracle']
    # Oracle diagnostics may contain local paths, provider details, or credentials.
    latest = oracle.get('latest')
    public_oracle = {key: oracle[key] for key in ('configured', 'quota_available', 'quota_reset_at', 'available', 'next_available_at', 'quota_pending')}
    if latest:
        public_oracle['latest'] = {key: latest[key] for key in ('id', 'mode', 'question', 'status', 'answer', 'created_at', 'completed_at')}
    data = _public({
        'task': {key: room[key] for key in ('id', 'title', 'description', 'communication_language', 'state', 'latest_seq')},
        'snapshot_seq': snapshot['snapshot_seq'],
        'project': snapshot['project'],
        'oracle': public_oracle,
        'ideas': [idea for idea in snapshot['ideas'] if idea['status'] == 'open'],
        **{key: snapshot[key] for key in ('participants', 'todo', 'work', 'vacancies', 'active_decisions', 'stop_requests', 'open_questions', 'human_attention', 'open_disputes')},
        'noise': [{key: value for key, value in message.items() if key != 'data'} for message in snapshot['noise']],
    })
    return {'data': data, 'markdown': _render(data)}
