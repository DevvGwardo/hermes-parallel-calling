<p align="center">
  <img src="docs/hermes-parallel-banner.png" alt="Hermes Parallel Calling banner" width="100%">
</p>

# Hermes Parallel Calling

**Concurrent agent turns, session context forking, and parallel agent status for [Hermes Agent](https://github.com/NousResearch/hermes-agent).**

When `busy_input_mode: concurrent` is set, users can send messages to a running Hermes Agent without interrupting it — the new message spawns a **parallel forked session** instead.

## The Problem

Standard Hermes Agent processes messages synchronously: one turn at a time. When the agent is busy (running tools, calling APIs), incoming messages either:
- **Interrupt** — kill the current turn, losing work
- **Queue** — wait until the current turn finishes before processing

Neither is ideal when you want to ask a quick follow-up question while the agent is deploying infrastructure, running tests, or monitoring a long process.

## What This Adds

### 🧬 Concurrent Turns (`busy_input_mode: concurrent`)

Configure in `config.yaml`:
```yaml
display:
  busy_input_mode: concurrent
```

When a message arrives while the agent is busy, instead of interrupting or queueing, it spawns a **forked agent session** that runs in parallel. The original agent continues uninterrupted.

### 📜 Session Context Forking

The forked agent is **not blind**. It inherits the parent session's full conversation history via `inherited_context`, prepended with a system note:

> *"This is a parallel turn running alongside the main agent. Below is the main conversation history for context up to this point."*

This means the parallel agent knows what tools were called, what files were modified, and what state the conversation is in — no empty tool calls, no guessing.

### 👁️ Parallel Agent Status

Every parallel agent is tracked with metadata:
- **Fork key** (unique session identifier)
- **Start time** (for elapsed time display)
- **Message preview** (first 40 chars of what the user asked)

The busy handler ack message shows live status:
```
⚡ Processing in parallel...
Parallel agents running: main-c1705040000 (18s ago: 'deploy the...')
```

A `/parallel` slash command lists all running parallel agents.

### 🧠 Coordination Context

Each parallel agent gets injected system prompt context about its siblings (abbreviated below; the full prompt includes 6 coordination guidelines):
```
## Parallel Coordination

You are parallel agent **main-c1705040000-a1b2c3**.
No other siblings currently running.

You are running alongside other agents in the same chat. Coordinate to avoid conflicts:
- Before modifying files or shared state, check if a sibling has claimed the resource.
- Do NOT modify files another agent has claimed or is actively working on.
- When you finish, your sibling agents will see your results naturally.
```

### ⏱️ Cap at 1 Parallel Agent

Only one parallel agent per parent session at a time. If a second message arrives while a parallel fork is still running, it's queued in the parent's pending messages and processed when the parent's next turn starts.

## Architecture

<p align="center">
  <img src="docs/hermes-parallel-arch.png" alt="Architecture flow diagram" width="90%">
</p>

<p align="center">
  <img src="docs/hermes-parallel-sequence.png" alt="Parallel agent forking sequence diagram" width="90%">
</p>

## Key Implementation Details

| File | What Changed |
|------|-------------|
| `gateway/run.py` | `_run_concurrent_turn()`, `_get_parallel_lock()`, `_get_parallel_agents_status()`, busy handler & `PRIORITY` fast-path concurrent branches, `/parallel` command, `_parallel_agents` / `_parallel_locks` tracking, `inherited_context` parameter, optional Discord `DomainIdeaService` hook, and `DISCORD_POST_VOICE_TRANSCRIPTS` toggle |
| `gateway/session.py` | `parallel_context_text` field on `SessionContext` for coordination prompt injection and `session_key_override` in `get_or_create_session()` |

### session_key_override

The fork uses `session_key_override` (NOT chat_id mangling) to get a unique session. This is critical because Telegram's adapter does `int(chat_id)` on every send — string chat_ids crash.

```python
_fork_key = f"{parent_key}-c{_fork_ts}-{_uuid.uuid4().hex[:6]}"
result = await self._handle_message_with_agent(
    event, source, _fork_key, 0,
    session_key_override=_fork_key,
    parallel_context_text=_parallel_context,
    inherited_context=_parent_history,
)
```

## Prerequisites & Compatibility

- This repository contains a **patch and documentation** (`parallel-concurrent-turns.patch`), not a standalone package.
- Requires a local checkout of [`NousResearch/hermes-agent`](https://github.com/NousResearch/hermes-agent) with `gateway/run.py` and `gateway/session.py` matching the patch context (pre-refactor `gateway/run.py` / `get_or_create_session`).
- Python 3.10+ (for `scripts/validate_repo.py` and `tests/test_parallel_patch.py`).

## Applying & Reverting the Patch

Always test on a new branch with `--check` first:

```bash
cd /path/to/hermes-agent
git checkout -b feat/parallel-calling
git apply --check /path/to/parallel-concurrent-turns.patch
git apply /path/to/parallel-concurrent-turns.patch
```

If upstream has drifted slightly, try a three-way merge (`git apply --3way /path/to/parallel-concurrent-turns.patch`) and resolve any conflicts manually.

To revert:

```bash
git apply -R /path/to/parallel-concurrent-turns.patch
```

## Verification & Testing

Validate patch syntax, markdown links, and repository hygiene:

```bash
python scripts/validate_repo.py
python -m unittest discover -s tests -v
```

If you have an upstream `hermes-agent` checkout, you can also verify clean application:

```bash
HERMES_UPSTREAM_CHECKOUT=/path/to/hermes-agent python scripts/validate_repo.py
```

## Configuration

Enable in `~/.hermes/config.yaml`:
```yaml
display:
  busy_input_mode: concurrent
```

Available modes:
- `interrupt` (default) — kill current turn, start fresh
- `queue` — hold messages for next turn
- `steer` — inject text into running agent
- `concurrent` — spawn parallel forked session

Optional Discord voice environment variable (included in patch):
- `DISCORD_POST_VOICE_TRANSCRIPTS` (default `"true"`) — set to `"false"` to suppress posting voice transcripts to the Discord text channel.

## Limitations & Troubleshooting

- **One parallel fork per parent session:** Additional concurrent messages are queued in `adapter._pending_messages` with a `⏳ One parallel task already running — queued for next slot.` notice.
- **Advisory coordination:** Sibling coordination relies on prompt instructions, not file/resource locks.
- **In-memory state:** `_parallel_agents` and `_parallel_locks` are stored in memory and reset on gateway restart.
- **Upstream `DomainIdeaService`:** The patch includes an optional `from gateway.domain_ideas import DomainIdeaService` import guarded by `try/except` on Discord startup; if `gateway/domain_ideas.py` is absent, startup logs a debug/warning message and continues.
- **`git apply` fails with context mismatch:** Upstream `hermes-agent` has refactored `gateway/run.py` or `gateway/session.py` since this patch was cut; use `git apply --3way` or port the hunks manually.

## License

Same as Hermes Agent — PolyForm Shield.
