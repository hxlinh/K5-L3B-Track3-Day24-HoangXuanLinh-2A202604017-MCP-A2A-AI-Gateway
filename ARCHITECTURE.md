# Architecture Record · Day 24 · Track 3

Hoàng Xuân Lĩnh · 2A202604017. Code: `src/student_agent/workflow.py` (`solve_case`). Tài liệu mô tả
quyết định kiểm chứng được qua code và trace, không chứa prompt hay chain-of-thought.

## 1. System overview

```text
inputs/<case_id>.json
   │  (CLI ghi case_received)
   ▼
Coordinator ── read_claim(): regex trên customer_message → claim (chỉ để định tuyến)
   │
   ├─ task_assigned → order-agent ── get_order ───────────────┐  found=false → insufficient_evidence
   │                                                         │
   ├─ investigate(): chọn nhánh theo order_status TRƯỚC, claim SAU
   │    ├─ canceled / unavailable / claim refund_status
   │    │     refund-agent ── get_refunds
   │    │       ├─ có refund → refund_issue()      → policy-agent get_policy(refund_sla)
   │    │       └─ chưa có  → payment-agent get_payments (+ order-agent get_order_items nếu unavailable)
   │    │                                          → policy-agent get_policy(refund)
   │    ├─ claim thanh toán
   │    │     payment-agent ── get_payments
   │    │       ├─ trùng (cùng authorization_id + số tiền) → policy-agent get_policy(payments)
   │    │       └─ không trùng → order-agent get_order_items (tiền hàng + ship) → get_policy(payments)
   │    └─ claim giao hàng (trễ / không nhận được)
   │          shipment-agent ── get_shipment  (phát hiện lệch order ↔ shipment)
   │            ├─ lệch → policy-agent get_policy(data_sources) → data_conflicts
   │            ├─ policy-agent get_policy(late_delivery)
   │            └─ trễ thật → order-agent get_order_items (shipping_limit_date, freight_value)
   ▼
build_output(): Finding → JSON đúng l3a-output-v2, chỉ trích ref thuộc miền hỗ trợ kết luận
   ▼
task_assigned → verifier ── 12 bất biến (mục 6) → PASS, hoặc hạ cấp needs_investigation
   │  verification_completed
   ▼
outputs/<case_id>.json · traces/trace.jsonl   (CLI ghi case_finalized)

Mọi lời gọi tool: agent → Investigation.fetch() → ResilientGateway (idempotency, retry, timeout)
                  → MCP Evidence Gateway (Bearer MCP_API_KEY, audit.jsonl)
```

Các agent là các hàm `async` trong cùng tiến trình, chạy tuần tự trong một case. Coordinator là
`solve_case` + `investigate()` + các hàm nhánh (`canceled_or_unavailable`, `refund_issue`,
`payment_issue`, `delivery_issue`). LLM không được dùng: bộ luật đủ cho 18 mẫu câu của bộ case,
và tránh được việc kết luận phụ thuộc vào một dịch vụ ngoài.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator | `case` (input), handoff của các agent | Đọc claim bằng regex; chọn agent theo `order_status` rồi theo claim; ghép `Finding` theo policy; giao bản nháp cho verifier. **Không gọi tool.** | `task_assigned` (target, `decision_code`, attribute `claim`); `Finding` → `build_output` |
| Order/item | `order_id` từ `referenced_order_ids` | `get_order`: đơn có tồn tại không, `order_status`. `get_order_items`: item, seller, `price + freight_value`, `shipping_limit_date`. Không gọi `get_seller` / `get_product` / `get_customer`: không kết luận nào cần chúng | `ORDER_FOUND` / `ORDER_NOT_FOUND` (+ `order_status`); `ITEMS_FOUND` / `NO_ITEMS` (+ `item_count`) |
| Payment | `order_id` | `get_payments`: lọc capture `captured`, tính tổng, tìm capture trùng (cùng `authorization_id` + số tiền; lần thứ 2 trở đi là trùng) | `DUPLICATE_CAPTURE_FOUND` / `MULTIPLE_CAPTURES_NEED_ITEM_TOTAL` / `SINGLE_CAPTURE` / `NO_CAPTURE` (+ `captures`, `captured_total`) |
| Shipment | `order_id`, order header | `get_shipment`: ngày bàn giao, ngày hẹn, ngày giao theo hãng; so `order_delivered_customer_date` với `shipment.delivered_at` | `DELIVERED` / `NOT_DELIVERED` / `DELIVERY_SOURCE_CONFLICT` / `SHIPMENT_NOT_FOUND` |
| Refund | `order_id` | `get_refunds`: lệnh hoàn gần nhất, trạng thái `pending` / `failed`, `expected_by`, `refund_id` | `NO_REFUND` / `REFUND_PENDING` / `REFUND_FAILED` (+ `refunds`) |
| Policy | `topic`, tên luật cần áp | `get_policy(topic)` cho `refund`, `refund_sla`, `payments`, `late_delivery`, `data_sources`; kiểm luật cần áp có trong policy | `policy_decided` (`APPLY_<LUẬT>`, `SELLER_RESPONSIBLE` / `LOGISTICS_RESPONSIBLE`); handoff `APPLY_<LUẬT>` hoặc `POLICY_RULE_MISSING` |
| Verifier | Output nháp, `received_refs`, `refund_ids` của case | Kiểm 12 bất biến (mục 6). **Không gọi tool**, không sửa số | `verification_completed`: `PASS` hoặc `DOWNGRADED_<LÝ_DO>` (+ `checks_failed`, `primary_issue`) |

Quyền gọi tool được giới hạn bằng cấu trúc code: mỗi hàm agent chỉ gọi `inv.fetch()` với tool
của miền mình, trace ghi `actor` tương ứng. Coordinator và verifier không có lời gọi `fetch` nào.

## 3. Giao tiếp giữa các agent

- **Message envelope:** coordinator gọi agent như một hàm `async` với `Investigation` (hồ sơ của
  đúng một case) và tham số nghiệp vụ. Agent trả về dữ liệu có cấu trúc (`dict` order, `list`
  items/refunds, `PaymentFacts`, `DeliveryFacts`), và emit `handoff` với `decision_code` cộng
  attribute số (không chứa dữ liệu cá nhân).
- **Correlation:** mọi event và mọi lời gọi MCP mang `case_id` của `Investigation`. Evidence lưu
  trong `inv.evidence`, bị huỷ khi case xong; `ResilientGateway.forget_case()` xoá cache. Idempotency
  key chứa `case_id`, nên evidence không thể đi sang case khác.
- **Điều kiện handoff:**
  - `ORDER_NOT_FOUND` → dừng, kết luận `insufficient_evidence`.
  - `MULTIPLE_CAPTURES_NEED_ITEM_TOTAL` / `SINGLE_CAPTURE` → coordinator giao order-agent
    `LOOKUP_ITEM_TOTAL`.
  - `DELIVERY_SOURCE_CONFLICT` → coordinator giao policy-agent `LOOKUP_POLICY_DATA_SOURCES`.
  - Đơn trễ thật → coordinator giao order-agent `LOOKUP_SHIPPING_LIMIT`.
  - `REFUND_*` → nhánh refund; `NO_REFUND` → nhánh hoàn tiền.
  - `POLICY_RULE_MISSING` → hạ cấp, không đoán luật.
- **Timeout và tránh vòng lặp:** luồng là một cây quyết định không có vòng: mỗi tool được gọi tối
  đa một lần mỗi case (tối đa 5 lời gọi logic; trung bình 3,52 ở lần chạy `final`: 352 requests cho
  100 case). Timeout nằm ở gateway (`call_timeout` 60 s mỗi lần thử, tối đa 3 lần), agent không tự
  chờ hay tự retry.
- **Trace:** chỉ event quan sát được: `task_assigned`, `tool_result_consumed`, `handoff`,
  `policy_decided`, `verification_completed` với `decision_code` và attribute số. Không ghi lời
  khách, prompt hay suy luận.

## 4. Evidence lifecycle

1. **Gọi:** `Investigation.fetch(agent, tool, **args)` là cửa duy nhất, gọi
   `ResilientGateway.call(tool, case_id=cid, ...)`.
2. **Validate:** `EvidenceGateway.call` (`mcp_gateway.py`) kiểm envelope theo
   `mcp-evidence-response-v1` (`schema_version`, `evidence_ref` dạng `ev_…`, `result_hash`,
   `domain`). Response sai contract thì `ValueError`, được phân loại `invalid_response`, và không
   được dùng.
3. **Lưu:** envelope vào `inv.evidence[tool]` (policy theo `get_policy:<topic>`); ref vào
   `inv.received_refs`. Ngay sau đó emit `tool_result_consumed` (actor = agent, `tool_name`,
   `evidence_refs=[ref]`), nên mọi ref trong output đều có event tương ứng trong trace.
4. **Map vào kết luận:** mỗi `Finding` khai báo `domains` hỗ trợ nó, ví dụ `duplicate_charge` →
   `payment`, `policy`; `late_delivery_*` → `order`, `item`, `shipment`, `policy`;
   `insufficient_evidence` → `order` (ref `found=false`). `build_output` chỉ trích ref có
   `envelope.domain` thuộc tập đó. Evidence đã gọi nhưng không hỗ trợ kết luận (ví dụ `get_refunds`
   rỗng trước khi đề xuất hoàn tiền đơn huỷ) vẫn có trong trace nhưng không được trích dẫn.
5. **Không tái sử dụng:** `inv` tạo mới cho mỗi case; ref không bao giờ được sửa, tự tạo hay chép.
   `day24 package` lấy audit của đúng các ref đã trích.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`). Chuỗi lỗi thật của server: `MCP tool <tool> failed: Error executing tool <tool>: 503 service unavailable, try again`, khớp marker `503` / `unavailable` / `try again` trong `TRANSIENT_MARKERS` nên không cần sửa marker | Hết lần retry thì `GatewayError(transient)`, case ra `insufficient_evidence` (`fallback.py`). Đo được: `fault=0.05` 20 retry, 0 fallback; `fault=0.2` 95 retry, 7 fallback | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found | Không: cache âm theo idempotency key | `try_call` để agent hạ cấp kết luận, hoặc fallback của CLI. Server này trả entity không tồn tại dưới dạng evidence `found=false` (không phải lỗi), nên order-agent kết luận `insufficient_evidence` và trích chính ref đó | `FALLBACK_TOOL_NOT_FOUND`; trong luồng thường: handoff `ORDER_NOT_FOUND` / `SHIPMENT_NOT_FOUND` |
| Response sai evidence contract | Không | Fallback, không dùng dữ liệu đó | `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua provider kế tiếp, circuit breaker (`llm_gateway.py`) | Rule fallback bắt buộc. Bài này không dùng LLM: `read_claim` là luật thuần | Không trace prompt; ghi `provider` vào attributes nếu cần |
| Source conflict | Không (dữ liệu không lỗi tạm thời, mà mâu thuẫn) | Shipment-agent phát hiện `order.order_delivered_customer_date ≠ shipment.delivered_at`; policy-agent hỏi `get_policy(data_sources)`; dùng nguồn được tin (`shipment`), ghi `data_conflicts`, confidence 0,85. Không lấy được luật thì ghi conflict với `selected_source = null` và kết luận `insufficient_evidence` (`DELIVERY_DATE_CONFLICT_UNRESOLVED`) | handoff `DELIVERY_SOURCE_CONFLICT`; `policy_decided` `APPLY_DELIVERY_DATE` |
| Invalid specialist result | Không | Thiếu dữ liệu cần cho luật (không có item để tính tiền hàng, thiếu `shipping_limit_date`, giao chưa xác nhận, policy thiếu luật, trạng thái refund lạ) thì `insufficient_evidence`, không đoán. Output nháp vi phạm bất biến thì verifier hạ cấp: `needs_investigation`, confidence ≤ 0,3, hoàn 0, `ESCALATE_TO_MANUAL_REVIEW` | `POLICY_RULE_MISSING`, cause `ITEM_TOTAL_UNAVAILABLE` / `HANDOVER_DEADLINE_UNKNOWN` / …; `verification_completed` `DOWNGRADED_<LÝ_DO>` |

Kiểm thử offline: `day24 simulate` và `pytest` (xem `docs/resilience.md`).

Retry có giới hạn (3 lần) và idempotent (cache theo `(case_id, tool, args)`). Missing evidence
không bao giờ thành dữ liệu phỏng đoán: mọi nhánh thiếu dữ liệu đều kết thúc ở
`insufficient_evidence` hoặc `needs_investigation`.

## 6. Verification invariants

Verifier (`verifier()` trong `workflow.py`) kiểm trước khi chốt; vi phạm bất kỳ thì hạ cấp
(`needs_investigation`, confidence ≤ 0,3, refund 0, `ESCALATE_TO_MANUAL_REVIEW`, chỉ giữ ref nhận
trong case). Không "sửa cho đẹp".

| Nhóm | Bất biến | Mã khi vi phạm |
| --- | --- | --- |
| Schema | Output dựng từ đúng các field của `l3a-output-v2`; CLI validate lại trước khi ghi | (CLI raise) |
| Money totals | Σ `refund_lines[].amount_brl` = `recommended_refund_brl` (làm tròn 2 số) | `REFUND_LINES_DO_NOT_SUM` |
| Status / refund / action | `no_action` thì refund = 0; `action_required` thì có ít nhất 1 action; action không trùng (`dict.fromkeys`) | `NO_ACTION_WITH_REFUND`, `ACTION_REQUIRED_WITHOUT_ACTION` |
| Evidence ownership | Mọi ref trong output thuộc `received_refs` của chính case này | `EVIDENCE_NOT_FROM_THIS_CASE` |
| Claim linkage | Case có order thì kết luận phải trích ít nhất 1 ref | `CONCLUSION_WITHOUT_EVIDENCE` |
| Entity scope | `order_ids` ⊆ `referenced_order_ids`; `entity_id` của mỗi dòng hoàn là entity đã thấy trong evidence (order, payment, refund) | `ORDER_OUTSIDE_CASE`, `REFUND_LINE_ENTITY_UNKNOWN` |
| Responsibility | Seller chịu trách nhiệm phải có trong `seller_ids`; `late_delivery_seller` phải có seller | `RESPONSIBLE_SELLER_NOT_IN_ENTITIES`, `SELLER_LATE_WITHOUT_SELLER` |
| Data conflicts | Mỗi conflict có `selected_source` ∈ `sources`, trừ khi case đã là `needs_investigation` | `CONFLICT_NOT_RESOLVED` |
| Confidence bounds | Trong [0, 1]; `insufficient_evidence` thì ≤ 0,5 và không hoàn tiền | `CONFIDENCE_OUT_OF_RANGE`, `INSUFFICIENT_BUT_CONFIDENT` |

Thang confidence: 0,9 (kết luận suy trực tiếp từ evidence + policy), 0,85 (có `data_conflicts`
đã giải quyết theo policy), 0,6 (refund pending quá SLA), 0,4 (`insufficient_evidence` do vắng
mặt), 0,3 (hạ cấp / policy thiếu luật), 0,2 (fallback của CLI). Lần chạy `final`: 100/100 case
`PASS`, 0 hạ cấp.

## 7. Reproducibility

- **Môi trường:** Python 3.13.7 (yêu cầu ≥ 3.11), Windows 11, Git Bash; `.venv` riêng;
  `pip install -e ".[dev]"` theo `pyproject.toml` (`mcp>=2,<3`, `httpx2>=2,<3`, `jsonschema>=4.25,<5`,
  `python-dotenv>=1.1,<2`). Không cài nhóm `llm`.
- **Model/config:** không dùng LLM (`LLM_PROVIDER` để trống). `RetryPolicy` mặc định:
  `max_attempts=3`, `base_delay=0.5`, `max_delay=8.0`, `jitter=0.25`, `call_timeout=60`. Không sửa
  `TRANSIENT_MARKERS` / `NOT_FOUND_MARKERS`.
- **Concurrency:** CLI chạy 100 case tuần tự; trong một case các agent gọi tool tuần tự (không có
  lời gọi song song, nên `inflight_joins = 0`).
- **Ngẫu nhiên:** `solve_case` tất định với cùng evidence. Nguồn ngẫu nhiên duy nhất là lỗi tiêm
  của server (`random.Random()` không seed) và jitter của backoff, nên số `retries` / `fallback`
  thay đổi giữa các lần chạy có `--fault-rate`.
- **Dữ liệu:** `day26-cases-v2.zip` (SHA-256 kiểm trong `scripts/download_data.sh`) + Olist từ
  Kaggle, `day24 build-world` kiểm `world_sha256`.
- **Lệnh:**

  ```bash
  day24 mock-server                       # terminal riêng; thêm --fault-rate F cho thí nghiệm
  day24 run --note "final"                # 100 case, khoảng 10 s ở fault 0
  day24 validate
  day24 package && day24 verify --mssv 2A202604017
  python -m student_agent.explore case L3A_MOCK_021   # xem evidence của một case (chỉ để học)
  ```

- **Tài nguyên:** CPU, không cần GPU; 352 lời gọi MCP cho 100 case ở `fault=0`.
