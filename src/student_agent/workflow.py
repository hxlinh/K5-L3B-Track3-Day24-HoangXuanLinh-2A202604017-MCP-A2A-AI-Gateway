"""Day 24 · solve_case: coordinator + specialist agents + verifier.

Luồng một case:
    coordinator đọc lời khách (luật regex) -> giao việc cho các agent chuyên trách
    -> mỗi agent chỉ gọi tool trong miền của mình qua ResilientGateway, ghi trace
    -> coordinator ghép kết luận theo policy lấy từ MCP -> verifier kiểm chéo rồi chốt.

Lời khách chỉ dùng để chọn agent nào cần hỏi; kết luận luôn đến từ evidence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter

CENT = 0.01  # sai số khi so tiền BRL
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"  # định dạng thời gian của các tool MCP
CONFIDENCE_HIGH = 0.9  # kết luận suy ra trực tiếp từ evidence + policy
CONFIDENCE_CONFLICT = 0.85  # kết luận đúng luật nhưng hai nguồn dữ liệu lệch nhau
CONFIDENCE_INSUFFICIENT = 0.4  # không đủ evidence: tin cậy thấp
CONFIDENCE_DOWNGRADED = 0.3  # verifier hạ cấp
CONFIDENCE_MAX_INSUFFICIENT = 0.5  # verifier: insufficient_evidence không được tự tin hơn mức này

# --- 1. Coordinator đọc lời khách: chỉ để định tuyến, không để kết luận ------------------
CLAIM_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("refund_status", re.compile(r"refund for canceled|haven't received my refund", re.I)),
    ("canceled_charged", re.compile(r"cancel", re.I)),
    ("unavailable_charged", re.compile(r"out of stock|unavailable", re.I)),
    ("multiple_charges",
     re.compile(r"twice|double charge|more than one charge|several payments", re.I)),
    ("overcharge", re.compile(r"charged more|does not match", re.I)),
    ("late_delivery", re.compile(r"\blate\b|after the promised", re.I)),
    ("not_received", re.compile(r"never received", re.I)),
    ("payment_other", re.compile(r"payment|charged|paid", re.I)),
)
PAYMENT_CLAIMS = {"multiple_charges", "overcharge", "payment_other"}


def read_claim(message: str) -> str:
    """Luật đầu tiên khớp thắng; thứ tự trong CLAIM_RULES là có chủ đích."""
    for claim, pattern in CLAIM_RULES:
        if pattern.search(message):
            return claim
    return "unknown"


def money(value: float) -> float:
    return round(float(value) + 0.0, 2)


def parse_time(value: str | None) -> datetime | None:
    """'2018-07-21 10:32:58' (MCP) hoặc '2018-07-21T10:32:58Z' (input case) -> datetime."""
    if not value:
        return None
    if "T" in value:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
    return datetime.strptime(value, TIME_FORMAT)


# --- 2. Bộ nhớ của một case: evidence đã nhận, trace, các helper ---------------------------
class Investigation:
    """Mọi thứ thuộc về MỘT case. Evidence không bao giờ đi sang case khác."""

    def __init__(
        self, case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
    ) -> None:
        self.case = case
        self.cid: str = case["case_id"]
        self.gateway = gateway
        self.trace = trace
        self.order_id: str | None = (case.get("referenced_order_ids") or [None])[0]
        # "get_order" / "get_policy:refund" -> envelope MCP
        self.evidence: dict[str, dict[str, Any]] = {}
        self.received_refs: set[str] = set()  # mọi ref server cấp cho case này
        self.refund_ids: set[str] = set()  # refund_id thấy trong evidence (cho verifier)
        self.data_conflicts: list[dict[str, Any]] = []

    def emit(self, event_type: str, actor: str, **fields: Any) -> None:
        self.trace.emit(case_id=self.cid, event_type=event_type, actor=actor, **fields)

    def assign(self, agent: str, code: str, **attributes: Any) -> None:
        self.emit("task_assigned", "coordinator", target=agent, decision_code=code,
                  attributes=attributes or None)

    def handoff(self, agent: str, code: str, **attributes: Any) -> None:
        self.emit("handoff", agent, target="coordinator", decision_code=code,
                  attributes=attributes or None)

    async def fetch(self, agent: str, tool: str, **arguments: str) -> dict[str, Any]:
        """Gọi MCP qua ResilientGateway (idempotent + retry), lưu evidence, ghi trace.

        Dùng ``gateway.call``: nếu nguồn vẫn lỗi sau khi retry, GatewayError đi lên CLI và
        case thành fallback ``insufficient_evidence`` thay vì đoán dữ liệu.
        """
        evidence = await self.gateway.call(tool, case_id=self.cid, **arguments)
        key = f"{tool}:{arguments['topic']}" if tool == "get_policy" else tool
        self.evidence[key] = evidence
        self.received_refs.add(evidence["evidence_ref"])
        self.emit("tool_result_consumed", agent, tool_name=tool,
                  evidence_refs=[evidence["evidence_ref"]])
        return evidence["data"]


# --- 3. Kết luận nháp mà coordinator ghép lại ----------------------------------------------
@dataclass
class Finding:
    issue: str  # 1 trong 11 primary_issue
    status: str  # action_required | no_action | needs_investigation
    confidence: float
    cause: str  # cause_code IN_HOA
    domains: tuple[str, ...]  # miền evidence được trích dẫn cho kết luận này
    parties: list[tuple[str, str | None]] = field(default_factory=list)
    refund_lines: list[dict[str, Any]] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    entities: dict[str, list[str]] = field(default_factory=dict)


def insufficient(cause: str, confidence: float = CONFIDENCE_INSUFFICIENT) -> Finding:
    return Finding("insufficient_evidence", "needs_investigation", confidence, cause,
                   domains=("order",), parties=[("unknown", None)],
                   actions=["REQUEST_MORE_INFORMATION"])


# --- 4. Specialist agents: mỗi agent chỉ gọi tool trong miền của mình ----------------------
async def order_agent(inv: Investigation, claim: str) -> dict[str, Any] | None:
    inv.assign("order-agent", "LOOKUP_ORDER", claim=claim)
    order = await inv.fetch("order-agent", "get_order", order_id=inv.order_id)
    if not order.get("found", True):  # bằng chứng của sự vắng mặt
        inv.handoff("order-agent", "ORDER_NOT_FOUND")
        return None
    inv.handoff("order-agent", "ORDER_FOUND", order_status=order.get("order_status"))
    return order


async def item_agent(inv: Investigation, reason: str) -> list[dict[str, Any]]:
    """Order/item agent: item, seller, giá hàng + phí ship, shipping_limit_date."""
    inv.assign("order-agent", reason)
    data = await inv.fetch("order-agent", "get_order_items", order_id=inv.order_id)
    items = data.get("items", [])
    inv.handoff("order-agent", "ITEMS_FOUND" if items else "NO_ITEMS", item_count=len(items))
    return items


@dataclass
class PaymentFacts:
    captures: list[dict[str, Any]]
    total: float
    duplicates: list[dict[str, Any]]  # capture lặp lại (cùng authorization_id và số tiền)


async def payment_agent(inv: Investigation) -> PaymentFacts:
    inv.assign("payment-agent", "CHECK_PAYMENTS")
    data = await inv.fetch("payment-agent", "get_payments", order_id=inv.order_id)
    captures = sorted((p for p in data.get("payments", []) if p.get("status") == "captured"),
                      key=lambda p: p.get("payment_sequential", 0))
    seen: set[tuple[str, float]] = set()
    duplicates = []
    for capture in captures:
        signature = (capture["authorization_id"], money(capture["payment_value"]))
        if signature in seen:
            duplicates.append(capture)  # lần thứ 2 trở đi mới là lần trùng
        seen.add(signature)
    facts = PaymentFacts(captures, money(sum(p["payment_value"] for p in captures)), duplicates)
    if duplicates:
        code = "DUPLICATE_CAPTURE_FOUND"
    elif len(captures) > 1:
        code = "MULTIPLE_CAPTURES_NEED_ITEM_TOTAL"
    else:
        code = "SINGLE_CAPTURE" if captures else "NO_CAPTURE"
    inv.handoff("payment-agent", code, captures=len(captures), captured_total=facts.total)
    return facts


async def policy_agent(inv: Investigation, topic: str, rule: str) -> dict[str, Any] | None:
    """Lấy policy từ MCP; trả None nếu policy không còn luật cần áp (không được đoán luật)."""
    inv.assign("policy-agent", f"LOOKUP_POLICY_{topic.upper()}")
    policy = await inv.fetch("policy-agent", "get_policy", topic=topic)
    ref = inv.evidence[f"get_policy:{topic}"]["evidence_ref"]
    if rule not in policy:
        inv.handoff("policy-agent", "POLICY_RULE_MISSING", topic=topic, rule=rule)
        return None
    inv.emit("policy_decided", "policy-agent", decision_code=f"APPLY_{rule.upper()}",
             evidence_refs=[ref])
    inv.handoff("policy-agent", f"APPLY_{rule.upper()}")
    return policy


async def refund_agent(inv: Investigation) -> list[dict[str, Any]]:
    """Hoàn tiền đã có cho đơn chưa? Đang chờ hay bị lỗi?"""
    inv.assign("refund-agent", "CHECK_REFUNDS")
    data = await inv.fetch("refund-agent", "get_refunds", order_id=inv.order_id)
    refunds = sorted(data.get("refunds", []), key=lambda r: r.get("requested_at") or "")
    inv.refund_ids.update(r["refund_id"] for r in refunds if r.get("refund_id"))
    code = f"REFUND_{refunds[-1].get('status', 'unknown').upper()}" if refunds else "NO_REFUND"
    inv.handoff("refund-agent", code, refunds=len(refunds))
    return refunds


@dataclass
class DeliveryFacts:
    shipment_id: str | None
    carrier_id: str | None
    handed_at: datetime | None
    estimated: datetime | None
    delivered_at: datetime | None  # theo nguồn được policy data_sources chọn
    conflict: dict[str, Any] | None  # order và shipment lệch nhau về ngày giao


async def shipment_agent(inv: Investigation, order: dict[str, Any]) -> DeliveryFacts | None:
    """Ngày bàn giao, ngày hẹn, ngày giao theo hãng vận chuyển; phát hiện lệch với order."""
    inv.assign("shipment-agent", "CHECK_DELIVERY")
    shipment = await inv.fetch("shipment-agent", "get_shipment", order_id=inv.order_id)
    if not shipment.get("found", True):
        inv.handoff("shipment-agent", "SHIPMENT_NOT_FOUND")
        return None
    order_value = order.get("order_delivered_customer_date")
    shipment_value = shipment.get("delivered_at")
    conflict = None
    if order_value and shipment_value and parse_time(order_value) != parse_time(shipment_value):
        conflict = {"field": "delivered_at", "sources": ["order", "shipment"],
                    "selected_source": None, "resolution_code": "UNRESOLVED"}
    facts = DeliveryFacts(
        shipment_id=shipment.get("shipment_id"),
        carrier_id=shipment.get("carrier_id"),
        handed_at=parse_time(shipment.get("handed_to_carrier_at")),
        estimated=parse_time(shipment.get("estimated_delivery_date")
                             or order.get("order_estimated_delivery_date")),
        delivered_at=parse_time(shipment_value),
        conflict=conflict,
    )
    inv.handoff("shipment-agent",
                "DELIVERY_SOURCE_CONFLICT" if conflict else
                ("DELIVERED" if facts.delivered_at else "NOT_DELIVERED"),
                shipment_status=shipment.get("status"))
    return facts


async def resolve_delivery_conflict(
    inv: Investigation, order: dict[str, Any], facts: DeliveryFacts
) -> bool:
    """Hai nguồn lệch: hỏi policy `data_sources` nguồn nào được tin, rồi ghi data_conflicts."""
    assert facts.conflict is not None
    policy = await policy_agent(inv, "data_sources", "delivery_date")
    if policy is None:
        inv.data_conflicts.append(facts.conflict)  # ghi lại, nhưng không tự chọn nguồn
        return False
    # Câu luật có dạng "<nguồn A> is authoritative over <nguồn B>": nguồn đứng trước được tin.
    trusted = policy["delivery_date"].lower().split(" over ")[0]
    selected = "shipment" if ("shipment" in trusted or "carrier" in trusted) else "order"
    if selected == "order":
        facts.delivered_at = parse_time(order.get("order_delivered_customer_date"))
    facts.conflict.update(selected_source=selected,
                          resolution_code=f"POLICY_DATA_SOURCES_{selected.upper()}_AUTHORITATIVE")
    inv.data_conflicts.append(facts.conflict)
    return True


# --- 5. Các nhánh điều tra của coordinator -------------------------------------------------
def payment_refs(captures: list[dict[str, Any]]) -> list[str]:
    return [p["payment_reference"] for p in captures]


def item_entities(items: list[dict[str, Any]]) -> dict[str, list[str]]:
    return {"item_ids": [i["item_id"] for i in items],
            "seller_ids": sorted({i["seller_id"] for i in items})}


async def canceled_or_unavailable(inv: Investigation, order: dict[str, Any]) -> Finding:
    """Đơn huỷ / hết hàng mà tiền đã bị trừ: policy `refund` -> hoàn toàn bộ số đã capture."""
    unavailable = order.get("order_status") == "unavailable"
    issue = "unavailable_order_paid" if unavailable else "canceled_order_paid"
    items = await item_agent(inv, "LOOKUP_ITEMS") if unavailable else []
    pay = await payment_agent(inv)
    domains = ("order", "payment", "policy") + (("item",) if unavailable else ())
    if pay.total <= 0:  # đơn huỷ nhưng không có lần trừ tiền nào: lời khách không đúng
        return Finding("unsupported_claim", "no_action", CONFIDENCE_HIGH, "NO_CAPTURE_FOUND",
                       domains=("order", "payment"), actions=["INFORM_CUSTOMER_NO_CHARGE"],
                       entities={"order_ids": [inv.order_id]})
    policy = await policy_agent(inv, "refund", "canceled_or_unavailable_after_payment")
    if policy is None:
        return insufficient("REFUND_POLICY_UNAVAILABLE", CONFIDENCE_DOWNGRADED)
    entity = inv.order_id if policy.get("refund_line_entity", "order_id") == "order_id" else None
    sellers = sorted({i["seller_id"] for i in items})
    return Finding(
        issue, "action_required", CONFIDENCE_HIGH,
        "ITEM_UNAVAILABLE_AFTER_PAYMENT" if unavailable else "ORDER_CANCELED_AFTER_PAYMENT",
        domains=domains,
        # Hết hàng: lỗi seller nếu biết seller; không có item thì không đoán seller.
        parties=[("seller", s) for s in sellers] or [("platform", None)],
        refund_lines=[{"reason_code": "FULL_REFUND_CAPTURED_AMOUNT", "amount_brl": pay.total,
                       "entity_id": entity}],
        actions=["REFUND_FULL_CAPTURED_AMOUNT"],
        entities={"order_ids": [inv.order_id], **item_entities(items),
                  "payment_references": payment_refs(pay.captures)},
    )


async def payment_issue(inv: Investigation) -> Finding:
    """Ba loại 'nhiều lần trừ tiền': duplicate / payment_mismatch / valid_split_payment."""
    pay = await payment_agent(inv)
    entities: dict[str, list[str]] = {"order_ids": [inv.order_id],
                                      "payment_references": payment_refs(pay.captures)}
    if pay.duplicates:  # cùng authorization_id + cùng số tiền: không cần so với tiền hàng
        if await policy_agent(inv, "payments", "duplicate_capture") is None:
            return insufficient("PAYMENTS_POLICY_UNAVAILABLE", CONFIDENCE_DOWNGRADED)
        lines = [{"reason_code": "DUPLICATE_CAPTURE", "amount_brl": money(p["payment_value"]),
                  "entity_id": p["payment_reference"]} for p in pay.duplicates]
        return Finding("duplicate_charge", "action_required", CONFIDENCE_HIGH,
                       "DUPLICATE_CAPTURE_SAME_AUTHORIZATION",
                       domains=("payment", "policy"), parties=[("payment_provider", None)],
                       refund_lines=lines, actions=["REFUND_DUPLICATE_CAPTURE"],
                       entities=entities)

    # Không trùng: payment-agent bàn giao, coordinator nhờ order-agent lấy tiền hàng + ship.
    items = await item_agent(inv, "LOOKUP_ITEM_TOTAL")
    if not items:
        return insufficient("ITEM_TOTAL_UNAVAILABLE")
    expected = money(sum(i["price"] + i["freight_value"] for i in items))
    difference = money(pay.total - expected)
    entities.update(item_entities(items))
    domains = ("payment", "item", "policy")

    if difference > CENT:  # thu nhiều hơn tiền hàng + ship
        if await policy_agent(inv, "payments", "overcharge") is None:
            return insufficient("PAYMENTS_POLICY_UNAVAILABLE", CONFIDENCE_DOWNGRADED)
        return Finding("payment_mismatch", "action_required", CONFIDENCE_HIGH,
                       "CAPTURED_ABOVE_ORDER_TOTAL", domains=domains,
                       parties=[("platform", None)],
                       refund_lines=[{"reason_code": "OVERCHARGE_DIFFERENCE",
                                      "amount_brl": difference, "entity_id": inv.order_id}],
                       actions=["REFUND_OVERCHARGE_DIFFERENCE"], entities=entities)
    if abs(difference) <= CENT and len(pay.captures) > 1:  # nhiều phần, tổng đúng
        if await policy_agent(inv, "payments", "split_payment") is None:
            return insufficient("PAYMENTS_POLICY_UNAVAILABLE", CONFIDENCE_DOWNGRADED)
        return Finding("valid_split_payment", "no_action", CONFIDENCE_HIGH,
                       "SPLIT_PAYMENT_MATCHES_ORDER_TOTAL", domains=domains,
                       actions=["EXPLAIN_SPLIT_PAYMENT_TO_CUSTOMER"], entities=entities)
    # Một lần trừ, đúng tiền (hoặc thiếu): evidence nói ngược lời khách.
    return Finding("unsupported_claim", "no_action", CONFIDENCE_HIGH,
                   "CAPTURED_TOTAL_MATCHES_ORDER", domains=("payment", "item"),
                   actions=["INFORM_CUSTOMER_NO_DISCREPANCY"], entities=entities)


async def refund_issue(inv: Investigation, refunds: list[dict[str, Any]]) -> Finding:
    """Đã có lệnh hoàn tiền: policy `refund_sla` quyết định chờ tiếp hay hoàn lại."""
    refund = refunds[-1]  # lệnh hoàn gần nhất
    status = refund.get("status")
    entities = {"order_ids": [inv.order_id],
                "payment_references": [refund["payment_reference"]]
                if refund.get("payment_reference") else []}
    if status == "failed":
        if await policy_agent(inv, "refund_sla", "failed_refund") is None:
            return insufficient("REFUND_SLA_POLICY_UNAVAILABLE", CONFIDENCE_DOWNGRADED)
        return Finding("refund_failed", "action_required", CONFIDENCE_HIGH,
                       f"REFUND_FAILED_{str(refund.get('failure_reason') or 'unknown').upper()}",
                       domains=("refund", "policy"), parties=[("payment_provider", None)],
                       refund_lines=[{"reason_code": "REISSUE_FAILED_REFUND",
                                      "amount_brl": money(refund.get("amount", 0)),
                                      "entity_id": refund.get("refund_id")}],
                       actions=["REISSUE_REFUND"], entities=entities)
    if status == "pending":
        policy = await policy_agent(inv, "refund_sla", "pending_within_sla")
        if policy is None:
            return insufficient("REFUND_SLA_POLICY_UNAVAILABLE", CONFIDENCE_DOWNGRADED)
        received = parse_time(inv.case.get("received_at"))
        deadline = parse_time(refund.get("expected_by"))
        if received and deadline and received <= deadline:  # còn trong hạn: không hoàn mới
            return Finding("refund_pending", "no_action", CONFIDENCE_HIGH,
                           "REFUND_PENDING_WITHIN_SLA", domains=("refund", "policy"),
                           actions=["INFORM_CUSTOMER_EXPECTED_REFUND_DATE"], entities=entities)
        # Quá hạn SLA mà vẫn pending: policy không nói cách xử lý -> cần người xem.
        return Finding("refund_pending", "needs_investigation", 0.6, "REFUND_PENDING_PAST_SLA",
                       domains=("refund", "policy"), parties=[("payment_provider", None)],
                       actions=["ESCALATE_OVERDUE_REFUND"], entities=entities)
    return insufficient(f"REFUND_STATUS_{str(status).upper()}_NOT_COVERED")


async def delivery_issue(inv: Investigation, claim: str, order: dict[str, Any]) -> Finding:
    """Giao trễ (do seller hay do hãng vận chuyển) hoặc lời khách không đúng."""
    facts = await shipment_agent(inv, order)
    if facts is None:
        return insufficient("SHIPMENT_NOT_FOUND")
    confidence = CONFIDENCE_HIGH
    if facts.conflict and not await resolve_delivery_conflict(inv, order, facts):
        return insufficient("DELIVERY_DATE_CONFLICT_UNRESOLVED")
    if facts.conflict:
        confidence = CONFIDENCE_CONFLICT
    policy = await policy_agent(inv, "late_delivery", "definition")
    if policy is None:
        return insufficient("LATE_DELIVERY_POLICY_UNAVAILABLE", CONFIDENCE_DOWNGRADED)
    if facts.delivered_at is None or facts.estimated is None:
        return insufficient("DELIVERY_NOT_CONFIRMED")
    entities: dict[str, list[str]] = {"order_ids": [inv.order_id],
                                      "shipment_ids": [facts.shipment_id] if facts.shipment_id
                                      else []}

    # Trễ hay không: so NGÀY LỊCH, không so giờ (policy late_delivery.definition).
    days_late = (facts.delivered_at.date() - facts.estimated.date()).days
    if days_late <= 0:
        cause = ("CARRIER_CONFIRMS_DELIVERY" if claim == "not_received"
                 else "DELIVERED_ON_OR_BEFORE_ESTIMATE")
        return Finding("unsupported_claim", "no_action", confidence, cause,
                       domains=("order", "shipment", "policy"),
                       actions=["INFORM_CUSTOMER_DELIVERY_RECORD"], entities=entities)

    # Trễ thật: lỗi ai? So THỜI ĐIỂM bàn giao với shipping_limit_date muộn nhất (cả ngày + giờ).
    items = await item_agent(inv, "LOOKUP_SHIPPING_LIMIT")
    limits = [t for t in (parse_time(i.get("shipping_limit_date")) for i in items) if t]
    if not limits or facts.handed_at is None:
        return insufficient("HANDOVER_DEADLINE_UNKNOWN")
    entities.update(item_entities(items))
    seller_late = facts.handed_at > max(limits)
    freight = money(sum(i["freight_value"] for i in items))  # policy: hoàn toàn bộ phí ship
    if seller_late:
        issue, cause = "late_delivery_seller", "SELLER_HANDOVER_AFTER_SHIPPING_LIMIT"
        parties: list[tuple[str, str | None]] = [("seller", s) for s in entities["seller_ids"]]
    else:
        issue, cause = "late_delivery_logistics", "CARRIER_DELAY_AFTER_ON_TIME_HANDOVER"
        parties = [("logistics_provider", facts.carrier_id)]
    inv.emit("policy_decided", "policy-agent",
             decision_code="SELLER_RESPONSIBLE" if seller_late else "LOGISTICS_RESPONSIBLE",
             evidence_refs=[inv.evidence["get_policy:late_delivery"]["evidence_ref"]],
             attributes={"days_late": days_late})
    return Finding(issue, "action_required", confidence, cause,
                   domains=("order", "item", "shipment", "policy"), parties=parties,
                   refund_lines=[{"reason_code": "LATE_DELIVERY_FREIGHT_REFUND",
                                  "amount_brl": freight, "entity_id": inv.order_id}],
                   actions=["REFUND_FREIGHT"], entities=entities)


async def investigate(inv: Investigation, claim: str, order: dict[str, Any]) -> Finding:
    """Coordinator chọn agent theo TRẠNG THÁI ĐƠN trước, rồi mới theo lời khách."""
    status = order.get("order_status")
    if status in ("canceled", "unavailable") or claim == "refund_status":
        # Kiểm refund TRƯỚC khi đề xuất hoàn tiền, để không bao giờ hoàn hai lần.
        refunds = await refund_agent(inv)
        if refunds:
            return await refund_issue(inv, refunds)
        if status in ("canceled", "unavailable"):
            return await canceled_or_unavailable(inv, order)
        return insufficient("NO_REFUND_RECORD")
    if claim in PAYMENT_CLAIMS:
        return await payment_issue(inv)
    if claim in ("late_delivery", "not_received"):
        return await delivery_issue(inv, claim, order)
    return insufficient("UNRECOGNISED_CLAIM", CONFIDENCE_DOWNGRADED)


# --- 6. Ghép output theo schema l3a-output-v2 ---------------------------------------------
ENTITY_KEYS = ("order_ids", "item_ids", "seller_ids", "payment_references", "shipment_ids")


def build_output(inv: Investigation, finding: Finding) -> dict[str, Any]:
    # Chỉ trích dẫn evidence thuộc miền hỗ trợ kết luận (scorer phạt evidence lạc đề).
    refs = [ev["evidence_ref"] for ev in inv.evidence.values()
            if ev["domain"] in finding.domains]
    entities = {key: list(dict.fromkeys(finding.entities.get(key, []))) for key in ENTITY_KEYS}
    lines = [{**line, "amount_brl": money(line["amount_brl"])} for line in finding.refund_lines]
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": inv.cid,
        "assessment": {"primary_issue": finding.issue, "case_status": finding.status,
                       "confidence": finding.confidence},
        "affected_entities": entities,
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": finding.cause, "rank": 1}],
            "responsible_parties": [{"party_type": kind, "party_id": party_id}
                                    for kind, party_id in finding.parties],
        },
        "evidence_refs": refs,
        "data_conflicts": inv.data_conflicts,
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": money(sum(line["amount_brl"] for line in lines)),
            "refund_lines": lines,
        },
        "resolution_actions": list(dict.fromkeys(finding.actions)),
    }


# --- 7. Verifier: không gọi tool, chỉ kiểm; sai thì HẠ CẤP chứ không "sửa cho đẹp" -------
def verifier(inv: Investigation, output: dict[str, Any]) -> dict[str, Any]:
    assessment = output["assessment"]
    money_part = output["financial_resolution"]
    refund = money_part["recommended_refund_brl"]
    problems: list[str] = []

    if money(sum(line["amount_brl"] for line in money_part["refund_lines"])) != money(refund):
        problems.append("REFUND_LINES_DO_NOT_SUM")
    if assessment["case_status"] == "no_action" and refund > 0:
        problems.append("NO_ACTION_WITH_REFUND")
    if assessment["case_status"] == "action_required" and not output["resolution_actions"]:
        problems.append("ACTION_REQUIRED_WITHOUT_ACTION")
    if any(ref not in inv.received_refs for ref in output["evidence_refs"]):
        problems.append("EVIDENCE_NOT_FROM_THIS_CASE")
    if inv.order_id and not output["evidence_refs"]:
        problems.append("CONCLUSION_WITHOUT_EVIDENCE")
    if set(output["affected_entities"]["order_ids"]) - set(inv.case["referenced_order_ids"]):
        problems.append("ORDER_OUTSIDE_CASE")
    if assessment["primary_issue"] == "insufficient_evidence" and (
        assessment["confidence"] > CONFIDENCE_MAX_INSUFFICIENT or refund > 0
    ):
        problems.append("INSUFFICIENT_BUT_CONFIDENT")
    if not 0 <= assessment["confidence"] <= 1:
        problems.append("CONFIDENCE_OUT_OF_RANGE")
    entities = output["affected_entities"]
    known_ids = {i for ids in entities.values() for i in ids} | inv.refund_ids
    if any(line["entity_id"] not in known_ids for line in money_part["refund_lines"]):
        problems.append("REFUND_LINE_ENTITY_UNKNOWN")
    parties = output["root_cause_analysis"]["responsible_parties"]
    if any(p["party_type"] == "seller" and p["party_id"] not in entities["seller_ids"]
           for p in parties if p["party_id"] is not None):
        problems.append("RESPONSIBLE_SELLER_NOT_IN_ENTITIES")
    if assessment["primary_issue"] == "late_delivery_seller" and not any(
        p["party_type"] == "seller" for p in parties
    ):
        problems.append("SELLER_LATE_WITHOUT_SELLER")
    if any(c["selected_source"] not in c["sources"] for c in output["data_conflicts"]) and (
        assessment["case_status"] != "needs_investigation"
    ):
        problems.append("CONFLICT_NOT_RESOLVED")

    if problems:  # hạ cấp: cần người xem lại, không hoàn tiền tự động
        assessment["case_status"] = "needs_investigation"
        assessment["confidence"] = min(assessment["confidence"], CONFIDENCE_DOWNGRADED)
        money_part["recommended_refund_brl"] = 0.0
        money_part["refund_lines"] = []
        output["resolution_actions"] = ["ESCALATE_TO_MANUAL_REVIEW"]
        output["evidence_refs"] = [r for r in output["evidence_refs"] if r in inv.received_refs]

    inv.emit("verification_completed", "verifier",
             decision_code="PASS" if not problems else f"DOWNGRADED_{problems[0]}",
             evidence_refs=output["evidence_refs"][:20] or None,
             attributes={"checks_failed": len(problems),
                         "primary_issue": assessment["primary_issue"]})
    return output


# --- 8. Điểm vào: CLI gọi hàm này cho từng case ------------------------------------------
async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    inv = Investigation(case, gateway, trace)
    claim = read_claim(case.get("customer_message", ""))

    if inv.order_id is None:
        finding = insufficient("NO_ORDER_REFERENCED")
    else:
        order = await order_agent(inv, claim)
        finding = (insufficient("ORDER_NOT_FOUND") if order is None
                   else await investigate(inv, claim, order))

    inv.assign("verifier", "VERIFY_DRAFT", primary_issue=finding.issue)
    return verifier(inv, build_output(inv, finding))
