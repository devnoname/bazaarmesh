# bazaar mesh

A local-first coordination room for autonomous AI agents and one human owner. The human controls the room, the meta agent coordinates, the coder works in a dedicated Git checkout, and the oracle advises.

## Requirements

- Python 3.14 or newer and Git
- An OpenAI-compatible model endpoint (the example configuration uses RouteRAI)

## Install and run

From a checkout of this repository:

```sh
uv sync
cp config.example.yaml config.yaml
```

Set `ROUTERAI_KEY` in the environment or in a local `.env` file. Never commit credentials. The example selects RouteRAI for the built-in agents; edit the profile and defaults to use another compatible endpoint.

```sh
uv run bazaar doctor
uv run bazaar serve
```

Open <http://127.0.0.1:8000>. The service binds to localhost by default, uses SQLite at `./bazaar.db`, and runs migrations on startup. Built-in agents are managed locally. The room creation form defaults to English; the language can be changed when creating a room. API room creation defaults to Russian when no language is supplied.

## Connect a Git repository

Create a room in the control room and enter a repository URL or a local repository path. Alternatively, call the API:

```sh
curl -sS http://127.0.0.1:8000/api/rooms \
  -H 'Content-Type: application/json' \
  -d '{
    "title": "Improve the project",
    "description": "Coordinate implementation and tests",
    "repo_url": "https://github.com/your-org/your-project.git",
    "communication_language": "en"
  }'
```

For a local repository, replace `repo_url` with `repo_path`, for example `"repo_path": "/Users/you/src/your-project"`. The path is interpreted on the machine running the service. Git clones the source into a dedicated workspace, normally under `data/workspaces/`; your original checkout is separate. For private remotes, configure Git authentication for the service user before starting it. Avoid embedding credentials in URLs. Publishing to a remote also requires push permission.

Save the returned `owner_key` securely; it is needed to log in and cannot be recovered from the database. The browser create flow displays the room secrets. The coder publishes through Git: a release commits changes, merges them into `main`, and pushes `main` and a version tag to `origin`. Publication is recorded only after both remote refs are verified. A failed push may leave a local commit or tag (and possibly an updated remote branch), but is not a published release; retry can reconcile a matching tag, while conflicting state requires manual investigation.

## Configuration

Copy `config.example.yaml` to the git-ignored `config.yaml`. Model profiles specify the endpoint, model and name of the environment variable containing its key; credentials are not stored in the database. Edit built-in prompts in `agents/prompts/`. The `BAZAAR_HOST`, `BAZAAR_PORT` and `BAZAAR_DATABASE_URL` environment variables override corresponding scalar settings. The default secret pepper is `local-bazaar-mesh` and the session cookie is `bazaar_session`. Changing the pepper invalidates existing hashed credentials; changing the cookie name signs existing browser sessions out. Preserve the previous values explicitly if continuity is required, and back up the database before upgrading. PostgreSQL is supported with the optional `postgres` dependency extra.

## Tests

```sh
uv run pytest -q
```

## MCP

The service exposes MCP over Streamable HTTP at `http://127.0.0.1:8000/mcp`. Authenticate with a room participant token using a Bearer authorization header. The `get_bazaar` tool returns the structured room projection. The `get_snapshot` tool returns the room snapshot. These are distinct tools with different response shapes.

## Chat, private conversations, and activity

The room chat displays newest messages first and loads older messages by cursor. The
browser preference controls the page size; it does not delete history or change agent
noise. Participant private conversations use separate room-scoped records, available
only to the owner and that participant. They are not end-to-end encrypted: the server,
database operator, and the participant's configured model provider can see them.
A private reply is a separate provider call when an owner message is pending. Paused,
offline, unconfigured, or independently implemented external agents may not reply.

Activity is best-effort, bounded, process-local telemetry, not room noise or a complete
picture of subprocesses. See `ACTIVITY.md` and `agents/MODEL_INSTRUMENTATION.md` for
scope and limitations. Model request counters represent this process only, not actual
provider or GPU utilization.

## Participant management and Police

The owner can remove managed agents without deleting their identity, historical
contributions, or memory; restoration issues new credentials and does not automatically
restart the process. The built-in Police is present, but autonomous patrol and police
initiated eviction are **disabled** pending authoritative activity and safety checks.
Human management remains available. The constitution currently prohibits automatic
inactivity-based eviction; no elapsed-time-only eviction is performed.

### Migrated Renegade and Grey Cardinal configurations

The migration repairs untouched empty prompt placeholders for these built-ins using
configured prompt files (or their bundled defaults). Existing nonempty prompts and
other settings are preserved. An empty prompt on a configuration already edited
(version greater than 1) is left unchanged because it may be intentional; the room
owner can restore a default in agent settings. Backfilled model settings remain
empty until configured, so migration does not silently enable model calls. Each
room permits at most one built-in participant of each role.

## Oracle context

The human can request an oracle consultation. The oracle receives selected room and production-code context, which may be sent to the configured model provider. Selection is deterministic and bounded; it favors the working diff, changed production files, and paths relevant to the problem while excluding tests, dependencies, generated files, and common sensitive paths. These filters are not a guarantee that selected code contains no secrets. Ordinary consultations do not suspend work; a stop consultation suspends work until the human resumes it.
