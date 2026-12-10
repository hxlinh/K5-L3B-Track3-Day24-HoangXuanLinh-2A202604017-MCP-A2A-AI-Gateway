"""Chạy solve_case của bài chính và dịch mọi thứ quan sát được thành event AG-UI.

    RunAgentInput ──► AgentRunner.run() ──► async iterator các event AG-UI (SSE ở app.py)

Không sửa solve_case: bọc gateway và trace writer bằng lớp quan sát.
- AttemptSource   (dưới ResilientGateway): mỗi lần thử lỗi -> STATE_DELTA /retries (thấy retry)
- ObservingGateway (trên ResilientGateway): mỗi lời gọi logic -> TOOL_CALL_START/ARGS/END/RESULT
- ObservingTrace   (thay TraceWriter): ghi traces/agui-trace.jsonl như cũ, rồi
                   task_assigned -> STEP_STARTED, handoff/verification -> STEP_FINISHED,
                   mọi event -> STATE_DELTA add /timeline/-
TOOL_CALL_RESULT chỉ mang tóm tắt {evidence_ref, domain, found, attempts}, không mang data.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

from ag_ui.core import (
    BaseEvent,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)

from student_agent.cases import CASE_ID_PATTERN
from student_agent.contracts import Contracts
from student_agent.fallback import emit_fallback_trace, insufficient_evidence_output
from student_agent.resilience import (
    EvidenceSource,
    GatewayError,
    ResilientGateway,
    RetryPolicy,
    ToolOutcome,
    idempotency_key,
)
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

from .chat import answer, summary

Solver = Callable[[dict[str, Any], Any, Any], Awaitable[dict[str, Any]]]
Emit = Callable[[BaseEvent], None]
CASE_IN_TEXT = re.compile(r"\b[A-Z0-9][A-Z0-9_-]{2,63}\b")
_DONE = object()  # sentinel kết thúc hàng đợi


def _short_error(exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    return text[-120:]  # chỉ đuôi thông báo (vd "503 service unavailable, try again")


class AttemptSource:
    """Nằm DƯỚI ResilientGateway: đếm mọi lần thử thật tới server và báo lần nào lỗi."""

    def __init__(self, inner: EvidenceSource, emit: Emit) -> None:
        self._inner = inner
        self._emit = emit
        self.attempts: dict[str, int] = {}

    async def list_tools(self) -> list[str]:
        return await self._inner.list_tools()

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        key = idempotency_key(case_id, tool_name, arguments)
        self.attempts[key] = self.attempts.get(key, 0) + 1
        try:
            return await self._inner.call(tool_name, case_id=case_id, **arguments)
        except Exception as exc:
            self._emit(StateDeltaEvent(delta=[{"op": "add", "path": "/retries/-", "value": {
                "tool": tool_name, "attempt": self.attempts[key], "error": _short_error(exc)}}]))
            raise


class ObservingGateway:
    """Cùng interface call()/try_call() với ResilientGateway; mỗi lời gọi logic là 1 tool call."""

    def __init__(self, inner: ResilientGateway, attempts: AttemptSource, emit: Emit) -> None:
        self._inner = inner
        self._attempts = attempts
        self._emit = emit
        self.stats = inner.stats

    async def list_tools(self) -> list[str]:
        return await self._inner.list_tools()

    def forget_case(self, case_id: str) -> None:
        self._inner.forget_case(case_id)

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        call_id = f"tc_{uuid.uuid4().hex[:12]}"
        key = idempotency_key(case_id, tool_name, arguments)
        self._emit(ToolCallStartEvent(tool_call_id=call_id, tool_call_name=tool_name))
        self._emit(ToolCallArgsEvent(tool_call_id=call_id,
                                     delta=json.dumps({"case_id": case_id, **arguments})))
        self._emit(ToolCallEndEvent(tool_call_id=call_id))
        try:
            evidence = await self._inner.call(tool_name, case_id=case_id, **arguments)
        except GatewayError as exc:
            self._result(call_id, tool_name, {"error": str(exc.kind), "attempts": exc.attempts})
            raise
        data = evidence.get("data")
        found = data.get("found", True) if isinstance(data, dict) else True
        self._result(call_id, tool_name, {
            "evidence_ref": evidence["evidence_ref"], "domain": evidence["domain"],
            "found": found, "attempts": self._attempts.attempts.get(key, 0)})
        return evidence

    async def try_call(self, tool_name: str, *, case_id: str, **arguments: str) -> ToolOutcome:
        key = idempotency_key(case_id, tool_name, arguments)
        try:
            evidence = await self.call(tool_name, case_id=case_id, **arguments)
        except GatewayError as exc:
            return ToolOutcome(False, None, exc.kind, str(exc), key)
        return ToolOutcome(True, evidence, None, None, key)

    def _result(self, call_id: str, tool_name: str, summary_: dict[str, Any]) -> None:
        self._emit(ToolCallResultEvent(message_id=f"msg_{call_id}", tool_call_id=call_id,
                                       content=json.dumps(summary_), role="tool"))
        self._emit(StateDeltaEvent(delta=[{"op": "add", "path": "/tool_calls/-",
                                           "value": {"tool": tool_name, **summary_}}]))


class ObservingTrace:
    """Thay TraceWriter: vẫn ghi file trace (đã validate schema), rồi đẩy STEP_* và timeline."""

    def __init__(self, writer: TraceWriter, emit: Emit) -> None:
        self._writer = writer
        self._emit = emit
        self.open_steps: dict[str, str] = {}  # agent -> stepName đang mở

    def emit(self, **kwargs: Any) -> dict[str, Any]:
        event = self._writer.emit(**kwargs)
        kind, actor, target = event["event_type"], event["actor"], event.get("target")
        if kind == "task_assigned" and target:
            self.finish(target)  # agent nhận việc mới thì đóng bước cũ của nó (nếu còn mở)
            name = f"{target}:{event.get('decision_code') or 'TASK'}"
            self.open_steps[target] = name
            self._emit(StepStartedEvent(step_name=name))
        self._emit(StateDeltaEvent(delta=[{"op": "add", "path": "/timeline/-", "value": {
            key: event.get(key) for key in
            ("occurred_at", "event_type", "actor", "target", "decision_code", "tool_name")}}]))
        if kind in ("handoff", "verification_completed"):
            self.finish(actor)
        return event

    def finish(self, agent: str) -> None:
        name = self.open_steps.pop(agent, None)
        if name:
            self._emit(StepFinishedEvent(step_name=name))

    def finish_all(self) -> None:
        for agent in list(self.open_steps):
            self.finish(agent)


class AgentRunner:
    """Một endpoint AG-UI: có case_id thì điều tra, không có thì trả lời chat từ output cũ."""

    def __init__(
        self,
        *,
        source: EvidenceSource,
        cases: dict[str, dict[str, Any]],
        contracts: Contracts,
        trace_path: Path,
        solver: Solver = solve_case,
        policy: RetryPolicy | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.source = source
        self.cases = cases
        self.contracts = contracts
        self.trace_path = trace_path
        self.solver = solver
        self.policy = policy
        self.sleep = sleep
        self.outputs: dict[str, dict[str, Any]] = {}  # threadId -> output gần nhất

    # --- chọn chế độ -----------------------------------------------------------------------
    def requested_case(self, run_input: RunAgentInput) -> str | None:
        props = run_input.forwarded_props if isinstance(run_input.forwarded_props, dict) else {}
        candidate = props.get("case_id")
        if not candidate:  # "điều tra L3A_MOCK_021" trong tin nhắn cũng được
            words = CASE_IN_TEXT.findall(self.last_user_text(run_input))
            candidate = next((word for word in words if word in self.cases), None)
        return candidate if isinstance(candidate, str) else None

    @staticmethod
    def last_user_text(run_input: RunAgentInput) -> str:
        for message in reversed(run_input.messages):
            if message.role == "user" and isinstance(message.content, str):
                return message.content
        return ""

    async def run(self, run_input: RunAgentInput) -> AsyncIterator[BaseEvent]:
        yield RunStartedEvent(thread_id=run_input.thread_id, run_id=run_input.run_id)
        case_id = self.requested_case(run_input)
        if case_id is None:
            async for event in self._chat(run_input):
                yield event
        else:
            async for event in self._investigate(run_input, case_id):
                yield event

    # --- chat: chỉ đọc output đã có của thread -----------------------------------------------
    async def _chat(self, run_input: RunAgentInput) -> AsyncIterator[BaseEvent]:
        output = self.outputs.get(run_input.thread_id)
        for event in self._text(answer(self.last_user_text(run_input), output)):
            yield event
        yield RunFinishedEvent(thread_id=run_input.thread_id, run_id=run_input.run_id)

    @staticmethod
    def _text(text: str) -> list[BaseEvent]:
        message_id = f"msg_{uuid.uuid4().hex[:12]}"
        return [TextMessageStartEvent(message_id=message_id, role="assistant"),
                TextMessageContentEvent(message_id=message_id, delta=text),
                TextMessageEndEvent(message_id=message_id)]

    # --- điều tra: chạy solve_case trong Task, đọc event qua hàng đợi ------------------------
    async def _investigate(self, run_input: RunAgentInput,
                           case_id: str) -> AsyncIterator[BaseEvent]:
        if not CASE_ID_PATTERN.fullmatch(case_id) or case_id not in self.cases:
            yield RunErrorEvent(message=f"unknown case_id {case_id!r}", code="UNKNOWN_CASE")
            return
        yield StateSnapshotEvent(snapshot={"status": "running", "case_id": case_id,
                                           "timeline": [], "tool_calls": [], "retries": [],
                                           "output": None})
        queue: asyncio.Queue[Any] = asyncio.Queue()
        emit: Emit = queue.put_nowait
        attempts = AttemptSource(self.source, emit)
        gateway = ObservingGateway(
            ResilientGateway(attempts, self.policy, sleep=self.sleep), attempts, emit)
        trace = ObservingTrace(TraceWriter(self.trace_path, self.contracts), emit)

        async def work() -> dict[str, Any]:
            try:
                return await self._solve(case_id, gateway, trace)
            finally:
                queue.put_nowait(_DONE)

        task = asyncio.create_task(work())
        try:
            while (item := await queue.get()) is not _DONE:
                yield item
            output = await task  # lỗi của solver nổi lên ở đây
        except Exception as exc:  # NotImplementedError, lỗi schema, lỗi lập trình...
            trace.finish_all()
            while not queue.empty():
                item = queue.get_nowait()
                if item is not _DONE:
                    yield item
            yield StateDeltaEvent(delta=[{"op": "replace", "path": "/status", "value": "error"}])
            yield RunErrorEvent(message=f"solve_case failed: {type(exc).__name__}: "
                                        f"{_short_error(exc)}", code="SOLVER_ERROR")
            return  # sau RUN_ERROR không gửi gì nữa
        finally:
            if not task.done():  # client đóng tab giữa chừng: huỷ lần điều tra đang chạy
                task.cancel()

        self.outputs[run_input.thread_id] = output
        yield StateDeltaEvent(delta=[{"op": "replace", "path": "/output", "value": output},
                                     {"op": "replace", "path": "/status", "value": "done"}])
        for event in self._text(summary(output)):
            yield event
        yield RunFinishedEvent(thread_id=run_input.thread_id, run_id=run_input.run_id,
                               result={"case_id": case_id,
                                       "primary_issue": output["assessment"]["primary_issue"]})

    async def _solve(self, case_id: str, gateway: ObservingGateway,
                     trace: ObservingTrace) -> dict[str, Any]:
        """Giống vòng lặp của `day24 run` cho MỘT case: received -> solve -> validate -> final."""
        trace.emit(case_id=case_id, event_type="case_received", actor="coordinator")
        try:
            output = await self.solver(self.cases[case_id], gateway, trace)
        except GatewayError as exc:  # như CLI: nguồn không tới được -> fallback, không đoán
            output = insufficient_evidence_output(case_id, reason=f"TOOL_{exc.kind}")
            emit_fallback_trace(trace, case_id, f"TOOL_{exc.kind}")  # type: ignore[arg-type]
        finally:
            gateway.forget_case(case_id)
        self.contracts.validate_output(output, f"output {case_id}")
        if output.get("case_id") != case_id:
            raise ValueError(f"solver returned a mismatched case_id for {case_id}")
        trace.finish_all()
        trace.emit(case_id=case_id, event_type="case_finalized", actor="coordinator")
        return output
