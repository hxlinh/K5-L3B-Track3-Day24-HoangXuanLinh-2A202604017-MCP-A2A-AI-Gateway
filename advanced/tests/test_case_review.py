"""Bonus 1 · MCP Apps `case-review`, test bằng client in-process: `async with Client(server)`."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from advanced.case_review import UI_URI, build_server

LINKED = "ev_MOCK_linkedlinkedlinkedlinked01"
UNLINKED = "ev_MOCK_unlinkedunlinkedunlinked02"


def _event(case_id: str, event_type: str, actor: str, **extra: Any) -> dict[str, Any]:
    return {"schema_version": "day24-trace-event-v1", "event_id": "evt_abcdefghijklmn",
            "case_id": case_id, "event_type": event_type,
            "occurred_at": "2026-12-10T09:45:40Z", "actor": actor, **extra}


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """Một repo nhỏ: 1 output trích 2 ref, nhưng trace chỉ có tool_result_consumed cho 1 ref."""
    (tmp_path / "outputs").mkdir()
    (tmp_path / "traces").mkdir()
    output = {
        "schema_version": "day24-l3a-output-v2", "case_id": "L3A_MOCK_021",
        "assessment": {"primary_issue": "late_delivery_logistics",
                       "case_status": "action_required", "confidence": 0.85},
        "affected_entities": {"order_ids": ["o1"], "item_ids": [], "seller_ids": [],
                              "payment_references": [], "shipment_ids": []},
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": "CARRIER_DELAY", "rank": 1}],
            "responsible_parties": [{"party_type": "logistics_provider",
                                     "party_id": "carrier_loggi"}]},
        "evidence_refs": [LINKED, UNLINKED],
        "data_conflicts": [{"field": "delivered_at", "sources": ["order", "shipment"],
                            "selected_source": "shipment", "resolution_code": "POLICY"}],
        "financial_resolution": {"currency": "BRL", "recommended_refund_brl": 14.1,
                                 "refund_lines": [{"reason_code": "FREIGHT", "amount_brl": 14.1,
                                                   "entity_id": "o1"}]},
        "resolution_actions": ["REFUND_FREIGHT"],
    }
    (tmp_path / "outputs" / "L3A_MOCK_021.json").write_text(json.dumps(output), encoding="utf-8")
    events = [
        _event("L3A_MOCK_021", "case_received", "coordinator"),
        _event("L3A_MOCK_021", "task_assigned", "coordinator", target="shipment-agent",
               decision_code="CHECK_DELIVERY"),
        _event("L3A_MOCK_021", "tool_result_consumed", "shipment-agent",
               tool_name="get_shipment", evidence_refs=[LINKED]),
        _event("L3A_MOCK_OTHER", "tool_result_consumed", "order-agent",
               tool_name="get_order", evidence_refs=[UNLINKED]),  # case khác: không được tính
        _event("L3A_MOCK_021", "verification_completed", "verifier", decision_code="PASS"),
        _event("L3A_MOCK_021", "case_finalized", "coordinator"),
    ]
    (tmp_path / "traces" / "trace.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    return tmp_path


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_tools_carry_ui_meta(root: Path) -> None:
    async def scenario() -> dict[str, Any]:
        async with Client(build_server(root)) as client:
            return {tool.name: tool.meta for tool in (await client.list_tools()).tools}

    tools = run(scenario())
    assert tools["review_case"]["ui"]["resourceUri"] == UI_URI
    assert tools["flag_case"]["ui"] == {"resourceUri": UI_URI, "visibility": ["app"]}
    assert {"list_cases", "list_flagged"} <= set(tools)


def test_ui_resource_is_self_contained_html(root: Path) -> None:
    async def scenario() -> Any:
        async with Client(build_server(root)) as client:
            return (await client.read_resource(UI_URI)).contents[0]

    content = run(scenario())
    assert content.mime_type == "text/html;profile=mcp-app"
    assert content.text.lstrip().startswith("<!DOCTYPE html>")
    assert "innerHTML" not in content.text  # chỉ render bằng textContent
    assert "event.source !== window.parent" in content.text
    assert "<script src=" not in content.text  # không tải script từ CDN


def test_review_case_detects_unlinked_evidence(root: Path) -> None:
    async def scenario() -> Any:
        async with Client(build_server(root)) as client:
            return await client.call_tool("review_case", {"case_id": "L3A_MOCK_021"})

    result = run(scenario())
    assert not result.is_error
    data = result.structured_content
    assert data["unlinked_refs"] == [UNLINKED]
    by_ref = {item["evidence_ref"]: item for item in data["evidence"]}
    assert by_ref[LINKED] == {"evidence_ref": LINKED, "consumed_by": ["shipment-agent"],
                              "linked": True}
    assert by_ref[UNLINKED]["linked"] is False
    assert [e["event_type"] for e in data["timeline"]] == [
        "case_received", "task_assigned", "tool_result_consumed", "verification_completed",
        "case_finalized"]
    assert data["recommended_refund_brl"] == 14.1 and data["data_conflicts"]
    assert "not linked to tool_result_consumed: 1" in result.content[0].text  # text cho host cũ


@pytest.mark.parametrize("bad", ["../secrets", "..\\secrets", "L3A_MOCK_021/../../x", "", "a"])
def test_path_traversal_is_rejected(root: Path, bad: str) -> None:
    (root / "secrets.json").write_text('{"key": "sk-team-should-never-leak"}', encoding="utf-8")

    async def scenario() -> Any:
        async with Client(build_server(root)) as client:
            return (await client.call_tool("review_case", {"case_id": bad}),
                    await client.call_tool("flag_case", {"case_id": bad,
                                                         "reason_code": "WRONG_REFUND"}))

    for result in run(scenario()):
        assert result.is_error
        assert "invalid case_id" in result.content[0].text
        assert "sk-team" not in result.content[0].text
    assert not (root / "review" / "flags.jsonl").exists()


def test_flag_case_is_idempotent_and_never_touches_outputs(root: Path) -> None:
    before = (root / "outputs" / "L3A_MOCK_021.json").read_bytes()

    async def scenario() -> list[Any]:
        async with Client(build_server(root)) as client:
            first = await client.call_tool("flag_case", {"case_id": "L3A_MOCK_021",
                                                         "reason_code": "WRONG_REFUND_AMOUNT"})
            second = await client.call_tool("flag_case", {"case_id": "L3A_MOCK_021",
                                                          "reason_code": "WRONG_REFUND_AMOUNT"})
            bad_reason = await client.call_tool("flag_case", {"case_id": "L3A_MOCK_021",
                                                              "reason_code": "lowercase"})
            flagged = await client.call_tool("list_flagged", {})
            cases = await client.call_tool("list_cases", {})
            return [first, second, bad_reason, flagged, cases]

    first, second, bad_reason, flagged, cases = run(scenario())
    assert first.structured_content["created"] is True
    assert second.structured_content["created"] is False
    assert bad_reason.is_error
    lines = (root / "review" / "flags.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert [f["reason_code"] for f in flagged.structured_content["flags"]] == [
        "WRONG_REFUND_AMOUNT"]
    assert cases.structured_content["cases"][0]["flagged"] is True
    assert (root / "outputs" / "L3A_MOCK_021.json").read_bytes() == before
