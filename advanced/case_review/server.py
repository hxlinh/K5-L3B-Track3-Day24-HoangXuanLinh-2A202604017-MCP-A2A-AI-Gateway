"""MCP server `case-review`: người vận hành duyệt kết luận của agent trước khi nộp.

- Chỉ ĐỌC `outputs/` và `traces/trace.jsonl`; không gọi Evidence Gateway, không tạo/sửa `ev_...`.
- Ghi duy nhất vào `review/flags.jsonl` (đánh dấu case cần xem lại), không đụng `outputs/`.
- `review_case` gắn UI `ui://case-review/review.html` (MCP Apps); vẫn trả text cho host không
  hỗ trợ Apps.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent

from student_agent.cases import CASE_ID_PATTERN

UI_URI = "ui://case-review/review.html"
REASON_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")
REVIEW_HTML = (Path(__file__).with_name("review.html")).read_text(encoding="utf-8")
# Field của trace được đưa lên UI: chỉ event quan sát được, không có attributes tự do.
TIMELINE_FIELDS = ("occurred_at", "actor", "event_type", "target", "decision_code", "tool_name")


class ReviewStore:
    """Đọc output/trace của một lần `day24 run`; ghi cờ duyệt vào review/flags.jsonl."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.outputs = self.root / "outputs"
        self.trace_path = self.root / "traces" / "trace.jsonl"
        self.flags_path = self.root / "review" / "flags.jsonl"
        self._lock = threading.Lock()  # flag_case đọc-rồi-ghi: tránh hai lời gọi chen nhau

    # --- kiểm tra đầu vào: chặn path traversal TRƯỚC khi chạm vào file ---------------------
    @staticmethod
    def check_case_id(case_id: Any) -> str:
        if not isinstance(case_id, str) or not CASE_ID_PATTERN.fullmatch(case_id):
            raise ToolError(f"invalid case_id {case_id!r}: must match {CASE_ID_PATTERN.pattern}")
        return case_id

    @staticmethod
    def check_reason_code(reason_code: Any) -> str:
        if not isinstance(reason_code, str) or not REASON_CODE_PATTERN.fullmatch(reason_code):
            raise ToolError(f"invalid reason_code {reason_code!r}: must match "
                            f"{REASON_CODE_PATTERN.pattern}")
        return reason_code

    # --- đọc -------------------------------------------------------------------------------
    def output(self, case_id: str) -> dict[str, Any]:
        path = self.outputs / f"{self.check_case_id(case_id)}.json"
        if not path.is_file():
            raise ToolError(f"no output for {case_id}: run `day24 run` first")
        return json.loads(path.read_text(encoding="utf-8"))

    def trace_events(self, case_id: str) -> list[dict[str, Any]]:
        if not self.trace_path.is_file():
            return []
        events = []
        with self.trace_path.open(encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    event = json.loads(line)
                    if event.get("case_id") == case_id:
                        events.append(event)
        return events

    def flags(self) -> list[dict[str, Any]]:
        if not self.flags_path.is_file():
            return []
        lines = self.flags_path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    def review(self, case_id: str) -> dict[str, Any]:
        output = self.output(case_id)
        events = self.trace_events(case_id)
        consumed_by: dict[str, set[str]] = {}
        for event in events:
            if event.get("event_type") == "tool_result_consumed":
                for ref in event.get("evidence_refs") or []:
                    consumed_by.setdefault(ref, set()).add(event["actor"])
        evidence = [{"evidence_ref": ref, "consumed_by": sorted(consumed_by.get(ref, ())),
                     "linked": ref in consumed_by}
                    for ref in output.get("evidence_refs", [])]
        money = output.get("financial_resolution", {})
        cause = output.get("root_cause_analysis", {})
        return {
            "case_id": case_id,
            "assessment": output.get("assessment", {}),
            "recommended_refund_brl": money.get("recommended_refund_brl", 0),
            "currency": money.get("currency", "BRL"),
            "refund_lines": money.get("refund_lines", []),
            "responsible_parties": cause.get("responsible_parties", []),
            "ranked_causes": cause.get("ranked_causes", []),
            "data_conflicts": output.get("data_conflicts", []),
            "resolution_actions": output.get("resolution_actions", []),
            "timeline": [{key: event.get(key) for key in TIMELINE_FIELDS} for event in events],
            "evidence": evidence,
            "unlinked_refs": [item["evidence_ref"] for item in evidence if not item["linked"]],
            "flags": [flag for flag in self.flags() if flag["case_id"] == case_id],
        }

    def list_cases(self) -> list[dict[str, Any]]:
        flagged = {flag["case_id"] for flag in self.flags()}
        cases = []
        for path in sorted(self.outputs.glob("*.json")):
            if not CASE_ID_PATTERN.fullmatch(path.stem):
                continue
            output = json.loads(path.read_text(encoding="utf-8"))
            assessment = output.get("assessment", {})
            cases.append({
                "case_id": path.stem,
                "primary_issue": assessment.get("primary_issue"),
                "case_status": assessment.get("case_status"),
                "confidence": assessment.get("confidence"),
                "recommended_refund_brl":
                    output.get("financial_resolution", {}).get("recommended_refund_brl", 0),
                "data_conflicts": len(output.get("data_conflicts", [])),
                "flagged": path.stem in flagged,
            })
        return cases

    # --- ghi: idempotent theo (case_id, reason_code) ---------------------------------------
    def flag(self, case_id: str, reason_code: str) -> dict[str, Any]:
        self.check_case_id(case_id)
        self.check_reason_code(reason_code)
        self.output(case_id)  # chỉ đánh dấu case có thật
        with self._lock:
            for existing in self.flags():
                if (existing["case_id"], existing["reason_code"]) == (case_id, reason_code):
                    return {"created": False, "flag": existing}
            flag = {"case_id": case_id, "reason_code": reason_code,
                    "flagged_at": datetime.now(UTC).isoformat(timespec="seconds")
                    .replace("+00:00", "Z")}
            self.flags_path.parent.mkdir(parents=True, exist_ok=True)
            with self.flags_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(flag, ensure_ascii=False) + "\n")
            return {"created": True, "flag": flag}


def _result(text: str, structured: dict[str, Any]) -> CallToolResult:
    """Text cho model / host không hỗ trợ Apps, structuredContent cho UI."""
    return CallToolResult(content=[TextContent(type="text", text=text)],
                          structured_content=structured)


def review_text(review: dict[str, Any]) -> str:
    a = review["assessment"]
    lines = [
        f"{review['case_id']}: {a.get('primary_issue')} ({a.get('case_status')}, "
        f"confidence {a.get('confidence')})",
        f"Refund: {review['recommended_refund_brl']} {review['currency']} "
        f"in {len(review['refund_lines'])} line(s)",
        "Responsible: " + (", ".join(f"{p['party_type']}:{p['party_id']}"
                                     for p in review["responsible_parties"]) or "none"),
        f"Data conflicts: {len(review['data_conflicts'])}",
        f"Trace events: {len(review['timeline'])}",
        f"Evidence refs: {len(review['evidence'])}, not linked to tool_result_consumed: "
        f"{len(review['unlinked_refs'])}",
        f"Flags: {', '.join(f['reason_code'] for f in review['flags']) or 'none'}",
    ]
    return "\n".join(lines)


def build_server(root: Path) -> MCPServer:
    store = ReviewStore(root)
    apps = Apps()

    @apps.tool(resource_uri=UI_URI, title="Review case",
               description="Show the agent's conclusion, refund, trace timeline and which agent "
                           "consumed each evidence ref for one case (read-only).")
    def review_case(case_id: str) -> CallToolResult:
        review = store.review(case_id)
        return _result(review_text(review), review)

    @apps.tool(resource_uri=UI_URI, visibility=["app"], title="Flag case",
               description="Mark a case for manual review. Idempotent per (case_id, reason_code). "
                           "Writes review/flags.jsonl only; never changes outputs/.")
    def flag_case(case_id: str, reason_code: str) -> CallToolResult:
        result = store.flag(case_id, reason_code)
        verb = "flagged" if result["created"] else "already flagged"
        return _result(f"{case_id} {verb} with {reason_code}", result)

    apps.add_html_resource(UI_URI, REVIEW_HTML, name="case-review",
                           title="Case review", prefers_border=True)

    server = MCPServer(
        "case-review",
        instructions="Read-only review of Day 24 agent outputs. Use list_cases, then review_case "
                     "to open the review UI. Flagging is done by the operator inside the UI.",
        extensions=[apps],
    )

    @server.tool(title="List cases", description="Summary of every case output: issue, status, "
                 "confidence, refund, conflicts, flagged.")
    def list_cases() -> CallToolResult:
        cases = store.list_cases()
        text = "\n".join(f"{c['case_id']} {c['primary_issue']} {c['case_status']} "
                         f"conf={c['confidence']} refund={c['recommended_refund_brl']}"
                         f"{' FLAGGED' if c['flagged'] else ''}" for c in cases)
        return _result(text or "no outputs yet", {"cases": cases})

    @server.tool(title="List flagged", description="Cases the operator flagged for review.")
    def list_flagged() -> CallToolResult:
        flags = store.flags()
        text = "\n".join(f"{f['case_id']} {f['reason_code']} {f['flagged_at']}" for f in flags)
        return _result(text or "no flagged cases", {"flags": flags})

    return server
