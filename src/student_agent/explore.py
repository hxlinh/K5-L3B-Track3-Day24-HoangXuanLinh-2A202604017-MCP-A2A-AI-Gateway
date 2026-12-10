"""Bước 1 · Khám phá dữ liệu qua MCP (chỉ để học, không dùng khi chấm).

Cách chạy (mock-server phải đang chạy):
    python -m student_agent.explore messages          # in lời khách của 100 case
    python -m student_agent.explore policy            # in 5 policy
    python -m student_agent.explore case L3A_MOCK_001 # gọi mọi tool cho 1 case

Script này chỉ lấy dữ liệu qua MCP (giống solve_case), không đọc file của server.
Các ref nó tạo ra không bao giờ được trích dẫn trong output, nên vô hại cho provenance.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from .cases import load_case_set
from .config import Settings
from .contracts import Contracts
from .mcp_gateway import connect_gateway
from .resilience import ResilientGateway

POLICY_TOPICS = ("refund", "late_delivery", "refund_sla", "payments", "data_sources")
ORDER_TOOLS = ("get_order", "get_order_items", "get_payments", "get_shipment", "get_refunds")


def show(title: str, evidence: dict) -> None:
    print(f"\n--- {title}  ref={evidence['evidence_ref'][:20]}...")
    if evidence.get("warnings"):
        print("    warnings:", evidence["warnings"])
    print(json.dumps(evidence["data"], indent=2, ensure_ascii=False))


async def main(argv: list[str]) -> None:
    root = Path.cwd()
    case_set = load_case_set(root)
    mode = argv[0] if argv else "messages"

    if mode == "messages":  # không cần MCP: chỉ đọc input của case
        for cid in case_set.case_ids:
            case = case_set.cases[cid]
            orders = len(case["referenced_order_ids"])
            print(f"{cid} | orders={orders} | {case['customer_message']}")
        return

    settings = Settings.load(root)
    contracts = Contracts(root / "contracts" / "schemas")
    async with connect_gateway(settings.mcp_endpoint, settings.team_api_key, contracts) as raw:
        gateway = ResilientGateway(raw)
        if mode == "policy":
            cid = case_set.case_ids[0]  # policy không phụ thuộc case, nhưng tool vẫn cần case_id
            for topic in POLICY_TOPICS:
                show(f"policy:{topic}", await gateway.call("get_policy", case_id=cid, topic=topic))
        elif mode == "case":
            cid = argv[1]
            case = case_set.cases[cid]
            print(json.dumps(case, indent=2, ensure_ascii=False))
            for order_id in case["referenced_order_ids"]:
                for tool in ORDER_TOOLS:
                    outcome = await gateway.try_call(tool, case_id=cid, order_id=order_id)
                    if outcome.ok:
                        show(f"{tool}({order_id[:8]})", outcome.evidence)
                    else:
                        print(f"\n--- {tool}: LỖI {outcome.error_kind}: {outcome.message}")
        print("\nMCP stats:", gateway.stats.as_dict())


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
