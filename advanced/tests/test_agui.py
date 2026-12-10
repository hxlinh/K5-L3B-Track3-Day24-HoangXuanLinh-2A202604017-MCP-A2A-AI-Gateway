"""Bonus 2 · AG-UI: chạy solve_case THẬT trên một nguồn evidence giả, kiểm thứ tự event và state."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import secrets
from pathlib import Path
from typing import Any

import pytest
from ag_ui.core import RunAgentInput
from ag_ui.encoder import EventEncoder

from advanced.agui import AgentRunner
from student_agent.contracts import Contracts

ROOT = Path(__file__).resolve().parents[2]
CASE_ID = "CASE_DUP_01"
CASE = {"case_id": CASE_ID, "channel": "chat", "received_at": "2018-01-15T20:35:28Z",
        "customer_id": "c1", "referenced_order_ids": ["order1"],
        "customer_message": "I see the same charge twice for order order1."}
WORLD: dict[tuple[str, str], tuple[str, Any]] = {
    ("get_order", "order1"): ("order", {"order_id": "order1", "customer_id": "c1",
                                        "order_status": "delivered"}),
    ("get_payments", "order1"): ("payment", {"order_id": "order1", "found": True, "payments": [
        {"payment_reference": "pay_a", "authorization_id": "auth_1", "payment_sequential": 1,
         "payment_type": "credit_card", "payment_value": 50.0, "status": "captured"},
        {"payment_reference": "pay_b", "authorization_id": "auth_1", "payment_sequential": 2,
         "payment_type": "credit_card", "payment_value": 50.0, "status": "captured"}]}),
    ("get_policy", "payments"): ("policy", {"topic": "payments", "duplicate_capture":
                                            "Two captures ...: refund the duplicate capture."}),
}
REQUIRED_TIMELINE = {"case_received", "task_assigned", "handoff", "verification_completed",
                     "case_finalized"}


class FakeSource:
    """Cùng interface với EvidenceGateway; `faults` = số lần đầu mỗi tool trả 503."""

    def __init__(self, faults: dict[str, int] | None = None) -> None:
        self.faults = dict(faults or {})
        self.calls: list[str] = []

    async def list_tools(self) -> list[str]:
        return sorted({tool for tool, _ in WORLD})

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        self.calls.append(tool_name)
        if self.faults.get(tool_name, 0) > 0:
            self.faults[tool_name] -= 1
            raise RuntimeError(f"MCP tool {tool_name} failed: 503 service unavailable, try again")
        domain, data = WORLD[(tool_name, next(iter(arguments.values())))]
        return {"schema_version": "day24-mcp-evidence-v1",
                "evidence_ref": "ev_TEST_" + secrets.token_urlsafe(18),
                "result_hash": "sha256:" + hashlib.sha256(json.dumps(data).encode()).hexdigest(),
                "domain": domain, "data": copy.deepcopy(data)}


async def no_sleep(_: float) -> None:
    return None


def make_runner(tmp_path: Path, source: FakeSource, solver: Any = None) -> AgentRunner:
    extra = {"solver": solver} if solver else {}
    return AgentRunner(source=source, cases={CASE_ID: CASE},
                       contracts=Contracts(ROOT / "contracts" / "schemas"),
                       trace_path=tmp_path / "agui-trace.jsonl", sleep=no_sleep, **extra)


def run_input(thread: str, *, case_id: str | None = None, text: str = "") -> RunAgentInput:
    messages = [{"id": "u1", "role": "user", "content": text}] if text else []
    return RunAgentInput.model_validate({
        "threadId": thread, "runId": f"run_{secrets.token_hex(4)}", "state": {},
        "messages": messages, "tools": [], "context": [],
        "forwardedProps": {"case_id": case_id} if case_id else {}})


def collect(runner: AgentRunner, payload: RunAgentInput) -> list[dict[str, Any]]:
    async def scenario() -> list[dict[str, Any]]:
        encoder = EventEncoder()
        events = []
        async for event in runner.run(payload):
            wire = encoder.encode(event)  # đúng như gửi qua SSE
            assert wire.startswith("data: ") and wire.endswith("\n\n")
            events.append(json.loads(wire[len("data: "):]))
        return events

    return asyncio.run(scenario())


def assert_ordering(events: list[dict[str, Any]]) -> None:
    types = [e["type"] for e in events]
    assert types[0] == "RUN_STARTED"
    terminal = [i for i, t in enumerate(types) if t in ("RUN_FINISHED", "RUN_ERROR")]
    assert terminal == [len(types) - 1], "đúng một sự kiện kết thúc, và nó là sự kiện cuối"
    open_text: str | None = None
    text_parts: dict[str, list[str]] = {}
    tool_parts: dict[str, list[str]] = {}
    open_steps: list[str] = []
    for event in events:
        kind = event["type"]
        if kind.startswith("TEXT_MESSAGE_"):
            message_id = event["messageId"]
            if kind == "TEXT_MESSAGE_START":
                assert open_text is None
                open_text = message_id
            else:
                assert open_text == message_id
            text_parts.setdefault(message_id, []).append(kind)
            if kind == "TEXT_MESSAGE_END":
                open_text = None
        elif kind.startswith("TOOL_CALL_"):
            tool_parts.setdefault(event["toolCallId"], []).append(kind)
        elif kind == "STEP_STARTED":
            open_steps.append(event["stepName"])
        elif kind == "STEP_FINISHED":
            assert event["stepName"] in open_steps
            open_steps.remove(event["stepName"])
    assert open_text is None
    for parts in text_parts.values():
        assert parts[0] == "TEXT_MESSAGE_START" and parts[-1] == "TEXT_MESSAGE_END"
        assert set(parts[1:-1]) == {"TEXT_MESSAGE_CONTENT"}
    for parts in tool_parts.values():
        assert parts == ["TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT"]
    assert open_steps == []


def replay_state(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Áp tuần tự STATE_SNAPSHOT + STATE_DELTA (JSON Patch add/replace/remove)."""
    state: dict[str, Any] = {}
    for event in events:
        if event["type"] == "STATE_SNAPSHOT":
            state = copy.deepcopy(event["snapshot"])
        elif event["type"] == "STATE_DELTA":
            for op in event["delta"]:
                *parents, last = op["path"].split("/")[1:]
                target: Any = state
                for key in parents:
                    target = target[int(key)] if isinstance(target, list) else target[key]
                if isinstance(target, list):
                    index = len(target) if last == "-" else int(last)
                    if op["op"] == "add":
                        target.insert(index, op["value"])
                    elif op["op"] == "replace":
                        target[index] = op["value"]
                    else:
                        target.pop(index)
                elif op["op"] == "remove":
                    del target[last]
                else:
                    target[last] = op["value"]
    return state


def test_investigation_follows_event_ordering_rules_with_retry(tmp_path: Path) -> None:
    source = FakeSource(faults={"get_payments": 1})  # lần đầu 503, ResilientGateway retry
    events = collect(make_runner(tmp_path, source), run_input("t1", case_id=CASE_ID))
    assert_ordering(events)
    assert events[-1]["type"] == "RUN_FINISHED"
    assert events[-1]["result"]["primary_issue"] == "duplicate_charge"
    assert source.calls == ["get_order", "get_payments", "get_payments", "get_policy"]
    retries = [op["value"] for e in events if e["type"] == "STATE_DELTA"
               for op in e["delta"] if op["path"] == "/retries/-"]
    assert retries == [{"tool": "get_payments", "attempt": 1,
                        "error": "MCP tool get_payments failed: 503 service unavailable, "
                                 "try again"}]
    results = {json.loads(e["content"])["domain"]: json.loads(e["content"])
               for e in events if e["type"] == "TOOL_CALL_RESULT"}
    assert results["payment"]["attempts"] == 2
    assert set(results["payment"]) == {"evidence_ref", "domain", "found", "attempts"}  # không data
    steps = [e["stepName"] for e in events if e["type"] == "STEP_STARTED"]
    assert steps[:2] == ["order-agent:LOOKUP_ORDER", "payment-agent:CHECK_PAYMENTS"]
    assert (tmp_path / "agui-trace.jsonl").is_file()  # trace riêng, không phải trace nộp bài


def test_replayed_state_is_done_with_full_timeline(tmp_path: Path) -> None:
    events = collect(make_runner(tmp_path, FakeSource()), run_input("t1", case_id=CASE_ID))
    state = replay_state(events)
    assert state["status"] == "done"
    assert state["output"]["case_id"] == CASE_ID
    assert state["output"]["financial_resolution"]["recommended_refund_brl"] == 50.0
    assert {item["event_type"] for item in state["timeline"]} >= REQUIRED_TIMELINE
    assert [c["tool"] for c in state["tool_calls"]] == ["get_order", "get_payments", "get_policy"]
    assert state["retries"] == []


def test_follow_up_question_is_answered_from_the_thread_output(tmp_path: Path) -> None:
    runner = make_runner(tmp_path, FakeSource())
    collect(runner, run_input("thread-A", case_id=CASE_ID))
    source_calls_before = len(runner.source.calls)  # type: ignore[attr-defined]

    def reply(thread: str, text: str) -> str:
        events = collect(runner, run_input(thread, text=text))
        assert_ordering(events)
        return "".join(e["delta"] for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")

    refund = reply("thread-A", "Hoàn bao nhiêu?")
    assert "50.0 BRL" in refund and "pay_b" in refund
    assert "payment_provider" in reply("thread-A", "Ai chịu trách nhiệm?")
    assert "ev_TEST_" in reply("thread-A", "Bằng chứng nào?")
    assert "chưa có case" in reply("thread-B", "Hoàn bao nhiêu?")  # thread khác: không đoán
    assert len(runner.source.calls) == source_calls_before  # type: ignore[attr-defined]


@pytest.mark.parametrize("error", [NotImplementedError("Implement solve_case"),
                                   ValueError("boom")])
def test_solver_error_ends_with_run_error(tmp_path: Path, error: Exception) -> None:
    async def broken_solver(case: dict[str, Any], gateway: Any, trace: Any) -> dict[str, Any]:
        trace.emit(case_id=case["case_id"], event_type="task_assigned", actor="coordinator",
                   target="order-agent", decision_code="LOOKUP_ORDER")
        await gateway.call("get_order", case_id=case["case_id"], order_id="order1")
        raise error

    events = collect(make_runner(tmp_path, FakeSource(), broken_solver),
                     run_input("t1", case_id=CASE_ID))
    assert_ordering(events)
    assert events[-1]["type"] == "RUN_ERROR"
    assert type(error).__name__ in events[-1]["message"]
    assert replay_state(events)["status"] == "error"


def test_unknown_case_is_a_run_error(tmp_path: Path) -> None:
    events = collect(make_runner(tmp_path, FakeSource()), run_input("t1", case_id="NOPE_404"))
    assert [e["type"] for e in events] == ["RUN_STARTED", "RUN_ERROR"]
