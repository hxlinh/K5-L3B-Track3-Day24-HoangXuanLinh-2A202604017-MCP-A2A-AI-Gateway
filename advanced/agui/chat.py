"""Trả lời câu hỏi tiếp theo CHỈ từ output đã có (luật từ khoá, không gọi MCP, không dùng LLM).

Không có output thì nói thẳng là chưa có, không đoán.
"""

from __future__ import annotations

import re
from typing import Any

TOPICS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("refund", re.compile(r"hoàn|refund|bao nhiêu|amount|tiền|money", re.I)),
    ("responsible", re.compile(r"ai chịu|trách nhiệm|responsib|who|lỗi của ai|bên nào", re.I)),
    ("evidence", re.compile(r"bằng chứng|evidence|ref|chứng cứ", re.I)),
    ("conflict", re.compile(r"xung đột|conflict|lệch|nguồn", re.I)),
    ("confidence", re.compile(r"tin cậy|confidence|chắc", re.I)),
    ("cause", re.compile(r"vì sao|tại sao|why|nguyên nhân|cause|lý do", re.I)),
    ("action", re.compile(r"hành động|action|làm gì|xử lý", re.I)),
    ("issue", re.compile(r"kết luận|vấn đề|issue|trạng thái|status|tóm tắt|summary", re.I)),
)
HELP = ("Bạn có thể hỏi: hoàn bao nhiêu? ai chịu trách nhiệm? bằng chứng nào? vì sao? "
        "có xung đột dữ liệu không? độ tin cậy?")


def topic_of(question: str) -> str:
    for topic, pattern in TOPICS:
        if pattern.search(question):
            return topic
    return "summary"


def summary(output: dict[str, Any]) -> str:
    a = output["assessment"]
    money = output["financial_resolution"]
    return (f"{output['case_id']}: {a['primary_issue']} ({a['case_status']}, confidence "
            f"{a['confidence']}). Hoàn {money['recommended_refund_brl']} {money['currency']}; "
            f"{len(output['evidence_refs'])} evidence ref.")


def answer(question: str, output: dict[str, Any] | None) -> str:
    if output is None:
        return ("Thread này chưa có case nào được điều tra, nên mình chưa có dữ liệu để trả "
                "lời. Hãy chọn một case_id và bấm Điều tra trước.")
    a = output["assessment"]
    money = output["financial_resolution"]
    cause = output["root_cause_analysis"]
    topic = topic_of(question)
    if topic == "refund":
        if not money["refund_lines"]:
            return f"{output['case_id']}: không hoàn tiền (0 {money['currency']})."
        lines = "; ".join(f"{line['reason_code']} {line['amount_brl']} cho {line['entity_id']}"
                          for line in money["refund_lines"])
        return (f"{output['case_id']}: hoàn {money['recommended_refund_brl']} "
                f"{money['currency']} gồm {len(money['refund_lines'])} dòng: {lines}.")
    if topic == "responsible":
        parties = cause["responsible_parties"]
        if not parties:
            return f"{output['case_id']}: không bên nào có lỗi ({a['primary_issue']})."
        return f"{output['case_id']}: " + ", ".join(
            f"{p['party_type']}" + (f" ({p['party_id']})" if p["party_id"] else "")
            for p in parties) + "."
    if topic == "evidence":
        refs = output["evidence_refs"]
        return (f"{output['case_id']} trích {len(refs)} evidence ref: " + ", ".join(refs) + "."
                if refs else f"{output['case_id']} không trích evidence ref nào.")
    if topic == "conflict":
        conflicts = output["data_conflicts"]
        if not conflicts:
            return f"{output['case_id']}: không có xung đột nguồn dữ liệu."
        return f"{output['case_id']}: " + "; ".join(
            f"{c['field']} lệch giữa {' và '.join(c['sources'])}, chọn {c['selected_source']} "
            f"({c['resolution_code']})" for c in conflicts) + "."
    if topic == "confidence":
        return f"{output['case_id']}: confidence {a['confidence']} cho {a['primary_issue']}."
    if topic == "cause":
        causes = ", ".join(c["cause_code"] for c in cause["ranked_causes"]) or "không ghi"
        return f"{output['case_id']}: {a['primary_issue']} vì {causes}."
    if topic == "action":
        return (f"{output['case_id']} ({a['case_status']}): "
                + (", ".join(output["resolution_actions"]) or "không có hành động") + ".")
    if topic == "issue":
        return summary(output)
    return summary(output) + " " + HELP
