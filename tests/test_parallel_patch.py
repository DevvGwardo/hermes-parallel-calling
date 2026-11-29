"""Verification tests for parallel-concurrent-turns.patch.

Extracts the added parallel-turn methods directly from the patch and exercises
them against lightweight async stubs so regressions in locking, registration,
fork-key uniqueness, status reporting, and cleanup are caught without needing
the full upstream hermes-agent checkout.
"""

from __future__ import annotations

import asyncio
import logging
import pathlib
import re
import textwrap
import types
import unittest
from typing import Any, Dict, List

ROOT = pathlib.Path(__file__).resolve().parent.parent
PATCH_PATH = ROOT / "parallel-concurrent-turns.patch"


def _extract_methods_from_patch() -> Dict[str, Any]:
    """Extract added GatewayRunner parallel methods from the patch and compile them."""
    lines = PATCH_PATH.read_text(encoding="utf-8").splitlines()

    # Collect added lines from the _run_concurrent_turn hunk and _handle_parallel_command hunk
    blocks: List[str] = []
    capture = False
    for line in lines:
        if line.startswith("+    async def _run_concurrent_turn(") or line.startswith(
            "+    async def _handle_parallel_command("
        ):
            capture = True
        elif capture and (
            line.startswith("diff --git ")
            or line.startswith("@@ ")
            or (not line.startswith("+") and line.strip() != "" and not line.startswith(" "))
        ):
            capture = False
        elif capture and line.startswith(" ") and "def _format_session_info" in line:
            capture = False
        elif capture and line.startswith(" ") and "def _handle_reasoning_command" in line:
            capture = False

        if capture:
            if line.startswith("+"):
                blocks.append(line[1:])
            elif line.startswith(" "):
                blocks.append(line[1:])

    source = textwrap.dedent("\n".join(blocks))
    namespace: Dict[str, Any] = {
        "asyncio": asyncio,
        "logging": logging,
        "logger": logging.getLogger("test_parallel_patch"),
        "Any": Any,
        "Dict": Dict,
        "List": List,
        "MessageEvent": Any,
        "merge_pending_message_event": lambda pending, key, ev: pending.setdefault(key, []).append(ev),
    }
    exec(compile(source, str(PATCH_PATH), "exec"), namespace)
    return namespace


METHODS = _extract_methods_from_patch()


class _FakeAdapter:
    def __init__(self, fail_send: bool = False) -> None:
        self._pending_messages: Dict[str, List[Any]] = {}
        self.sent: List[tuple] = []
        self.retried: List[dict] = []
        self.fail_send = fail_send

    async def send(self, chat_id: Any, content: str) -> None:
        if self.fail_send:
            raise RuntimeError("adapter send failed")
        self.sent.append((chat_id, content))

    async def _send_with_retry(self, **kwargs: Any) -> None:
        if self.fail_send:
            raise RuntimeError("adapter retry send failed")
        self.retried.append(kwargs)


class _FakeSessionStore:
    def __init__(self, history: List[Dict[str, Any]] | None = None, fail_load: bool = False) -> None:
        self._entries = {"parent-1": types.SimpleNamespace(session_id="sess-parent-1")}
        self._history = history if history is not None else [{"role": "user", "content": "hi"}]
        self._fail_load = fail_load

    def load_transcript(self, session_id: str) -> List[Dict[str, Any]]:
        if self._fail_load:
            raise RuntimeError("transcript read error")
        return list(self._history)


class _FakeRunner:
    def __init__(self, adapter: _FakeAdapter, session_store: _FakeSessionStore) -> None:
        self._parallel_agents: Dict[str, Dict[str, dict]] = {}
        self._parallel_locks: Dict[str, asyncio.Lock] = {}
        self.adapters = {"telegram": adapter}
        self.session_store = session_store
        self.handled_calls: List[dict] = []
        self._gate: asyncio.Event | None = None
        self._started: asyncio.Event | None = None
        self._raise_in_handler: Exception | None = None
        self._result_to_return: str | None = "Done!"

    _run_concurrent_turn = METHODS["_run_concurrent_turn"]
    _get_parallel_lock = METHODS["_get_parallel_lock"]
    _get_parallel_agents_status = METHODS["_get_parallel_agents_status"]
    _handle_parallel_command = METHODS["_handle_parallel_command"]

    def _session_key_for_source(self, source: Any) -> str:
        return "parent-1"

    async def _handle_message_with_agent(
        self,
        event: Any,
        source: Any,
        session_key: str,
        run_generation: int,
        session_key_override: str | None = None,
        parallel_context_text: str = "",
        inherited_context: List[Dict[str, Any]] | None = None,
    ) -> str | None:
        self.handled_calls.append(
            {
                "session_key": session_key,
                "session_key_override": session_key_override,
                "parallel_context_text": parallel_context_text,
                "inherited_context": inherited_context,
            }
        )
        if self._started is not None:
            self._started.set()
        if self._gate is not None:
            await self._gate.wait()
        if self._raise_in_handler is not None:
            raise self._raise_in_handler
        return self._result_to_return


class TestParallelPatch(unittest.IsolatedAsyncioTestCase):
    def _make_event(self, text: str = "check status", msg_id: str = "m1") -> Any:
        source = types.SimpleNamespace(platform="telegram", chat_id=12345, thread_id=None)
        return types.SimpleNamespace(text=text, message_id=msg_id, source=source), source

    async def test_patch_validates_cleanly(self) -> None:
        from scripts.validate_repo import check_hygiene, check_links, check_patch

        errors: List[str] = []
        check_patch(errors)
        check_links(errors)
        check_hygiene(errors)
        self.assertEqual(errors, [])

    async def test_registration_runs_on_normal_path_and_cleans_up(self) -> None:
        adapter = _FakeAdapter()
        runner = _FakeRunner(adapter, _FakeSessionStore())
        runner._gate = asyncio.Event()
        runner._started = asyncio.Event()
        ev, src = self._make_event("deploy staging")

        task = asyncio.create_task(runner._run_concurrent_turn(ev, src, "parent-1"))
        await runner._started.wait()

        # Must be registered on normal path (not only on transcript load failure)
        self.assertIn("parent-1", runner._parallel_agents)
        self.assertEqual(len(runner._parallel_agents["parent-1"]), 1)
        status = await runner._handle_parallel_command(ev)
        self.assertIn("Parallel agents running:", status)
        self.assertIn("deploy staging", status)

        runner._gate.set()
        await task

        # Cleaned up after completion and response delivered with Parallel header
        self.assertNotIn("parent-1", runner._parallel_agents)
        self.assertEqual(await runner._handle_parallel_command(ev), "No parallel agents currently running for this session.")
        self.assertEqual(len(adapter.sent), 1)
        self.assertTrue(adapter.sent[0][1].startswith('⚡ [Parallel — "deploy staging..."]'))

    async def test_cap_enforced_atomically_for_simultaneous_turns(self) -> None:
        adapter = _FakeAdapter()
        runner = _FakeRunner(adapter, _FakeSessionStore())
        runner._gate = asyncio.Event()
        runner._started = asyncio.Event()

        ev1, src1 = self._make_event("first task", "m1")
        ev2, src2 = self._make_event("second task", "m2")

        t1 = asyncio.create_task(runner._run_concurrent_turn(ev1, src1, "parent-1"))
        await runner._started.wait()
        t2 = asyncio.create_task(runner._run_concurrent_turn(ev2, src2, "parent-1"))
        await t2

        # Second turn was queued, not executed
        self.assertEqual(len(runner.handled_calls), 1)
        self.assertEqual(len(adapter._pending_messages["parent-1"]), 1)
        self.assertEqual(len(adapter.retried), 1)
        self.assertIn("queued for next slot", adapter.retried[0]["content"])

        runner._gate.set()
        await t1
        self.assertNotIn("parent-1", runner._parallel_agents)

    async def test_fork_keys_are_unique_within_same_second(self) -> None:
        adapter = _FakeAdapter()
        runner = _FakeRunner(adapter, _FakeSessionStore())
        ev1, src1 = self._make_event("one", "m1")
        ev2, src2 = self._make_event("two", "m2")

        await runner._run_concurrent_turn(ev1, src1, "parent-1")
        await runner._run_concurrent_turn(ev2, src2, "parent-1")

        keys = [c["session_key_override"] for c in runner.handled_calls]
        self.assertEqual(len(keys), 2)
        self.assertNotEqual(keys[0], keys[1])
        self.assertTrue(all(re.match(r"^parent-1-c\d+-[0-9a-f]{6}$", k) for k in keys))

    async def test_cleanup_runs_even_if_handler_and_error_send_fail(self) -> None:
        adapter = _FakeAdapter(fail_send=True)
        runner = _FakeRunner(adapter, _FakeSessionStore(fail_load=True))
        runner._raise_in_handler = RuntimeError("boom")
        ev, src = self._make_event("failing task")

        await runner._run_concurrent_turn(ev, src, "parent-1")
        self.assertNotIn("parent-1", runner._parallel_agents)


if __name__ == "__main__":
    unittest.main()
