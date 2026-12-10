# Báo cáo Day 24 · Track 3 · Hoàng Xuân Lĩnh · 2A202604017

Fork: https://github.com/hxlinh/K5-L3B-Track3-Day24-HoangXuanLinh-2A202604017-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `b3b00eb` (2026-12-10 16:29:58 +07:00, tức 09:29:58Z; lần chạy thí nghiệm đầu
tiên `fault=0` ghi `at = 09:35:20Z` trong `results/runs.csv`). Mục này giữ nguyên như lúc commit,
chỉ thêm phần đối chiếu bên dưới.

**Căn cứ.** Lần chạy `dev` cuối (`workflow_sha` `9511a9db359d`, server không lỗi) có
`requests = 352`, `server_calls = 352`, `cache_hits = 0`: mỗi case gọi 2–5 tool, không gọi trùng.
`solve_case` dùng `gateway.call`, nên một lời gọi hỏng hẳn sẽ làm cả case rơi vào fallback của CLI.
Với `--fault-rate f`, mỗi lần gọi server lỗi `503` độc lập với xác suất `f`. `RetryPolicy` thử tối
đa 3 lần, nên với mỗi `request`:

- số `retries` kỳ vọng = `f + f²` (retry sau lần 1 lỗi, và sau lần 2 lỗi);
- số `server_calls` kỳ vọng = `1 + f + f²`;
- xác suất hỏng hẳn (3 lần đều lỗi, thành `failures` và fallback) = `f³`.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi tiêm nên không retry; `server_calls = requests ≈ 352`, giống lần chạy dev. |
| `fault=0.05` | ≈ 18 (khoảng 10–28) | 0 | 352 × (0,05 + 0,0025) ≈ 18,5 retry. Hỏng hẳn cần 3 lỗi liên tiếp: 352 × 0,05³ ≈ 0,04, gần như chắc chắn không case nào fallback. `server_calls` ≈ 370. |
| `fault=0.2` | ≈ 84 (khoảng 65–100) | ≈ 3 (khoảng 0–6) | 352 × (0,2 + 0,04) ≈ 84,5 retry. 352 × 0,2³ ≈ 2,8 lời gọi hỏng hẳn, mỗi lời gọi đó làm một case fallback. `server_calls` ≈ 436, lớn hơn `requests` khoảng 24 %. `requests` sẽ hơi dưới 352, vì case fallback dừng sớm và bỏ qua các tool phía sau. Thời gian chạy dài hơn vì backoff 0,5 s, 1 s. |

Giả định có thể sai: lỗi tiêm độc lập giữa các lần gọi (server dùng một `random.Random` cho mọi
lời gọi), và không có lỗi nào khác ngoài `503` tiêm vào.

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

| Điều kiện | Metric | Dự đoán | Đo được | Đúng/sai |
|---|---|---|---|---|
| `fault=0` | `retries` / `fallback_cases` | 0 / 0 | 0 / 0 | đúng |
| `fault=0.05` | `retries` / `fallback_cases` | ≈ 18 (10–28) / 0 | 20 / 0 | đúng; `server_calls` dự đoán ≈ 370, đo 372 |
| `fault=0.2` | `retries` | ≈ 84 (65–100) | 95 | đúng khoảng, cao hơn kỳ vọng 13 % |
| `fault=0.2` | `fallback_cases` | ≈ 3 (0–6) | **7** | **sai**: vượt khoảng dự đoán |
| `fault=0.2` | `requests` | hơi dưới 352 | 343 | đúng cơ chế: 7 case fallback bỏ qua 9 lời gọi phía sau |

**Dự đoán sai ở `fallback_cases` với `fault=0.2`, vì hai cơ chế.**

1. *Tỉ lệ lỗi thực tế cao hơn danh nghĩa.* Ở `fault=0.2`, số lần gọi server bị lỗi = 95 lần lỗi
   đã được retry + 7 lần lỗi cuối không retry nữa = 102 trên 438 `server_calls`, tức 23,3 % chứ
   không phải 20 %. Fallback cần 3 lỗi liên tiếp nên phụ thuộc vào lũy thừa 3 của tỉ lệ lỗi:
   352 × 0,233³ ≈ 4,5 thay vì 352 × 0,2³ ≈ 2,8. Chênh 3,3 điểm phần trăm ở tỉ lệ lỗi làm số
   fallback kỳ vọng tăng 60 %.
2. *Mình dự đoán bằng một con số mà bỏ qua phương sai.* Số fallback là đếm sự kiện hiếm, gần đúng
   phân phối Poisson. Với kỳ vọng 2,8, xác suất gặp ≥ 7 fallback chỉ khoảng 2,5 %. Với tỉ lệ lỗi
   23,3 % đã đo (kỳ vọng 4,5), xác suất đó là khoảng 16 %. Muốn dự đoán tốt hơn phải chạy nhiều
   lần với cùng `fault` rồi lấy trung bình; lab chỉ cho một lần chạy mỗi điều kiện.

Phần `retries` dự đoán tốt hơn (sai 13 %) vì `retries` tỉ lệ bậc nhất với `f` và là tổng của
hơn 300 lời gọi, nên dao động tương đối nhỏ hơn nhiều so với `fallback_cases`.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `9511a9db359d` | 352 | 352 | 0 | 0 | 0 |
| `fault=0.05` | `9511a9db359d` | 352 | 372 | 20 | 0 | 0 |
| `fault=0.2` | `9511a9db359d` | 343 | 438 | 95 | 7 | 7 |

Cả 3 lần chạy dùng cùng một `workflow.py` (`workflow_sha` `9511a9db359d`), cùng 100 case, cùng
`RetryPolicy` mặc định (3 lần thử, backoff 0,5 s × 2ⁿ, jitter ±25 %). Mỗi lần chạy đều khởi động
lại `day24 mock-server` với `--fault-rate` tương ứng. `cache_hits = 0` ở cả 3 điều kiện vì
`solve_case` không gọi lặp cùng `(case_id, tool, args)`.

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Ở `fault=0.05`, retry che toàn bộ lỗi: 20 lỗi tiêm
  đều được retry thành công, `failures = 0`, `fallback_cases = 0`, cả 100 case có kết luận đầy đủ
  như ở `fault=0`. Ở `fault=0.2`, retry che được 95 trên 102 lần lỗi (93 %), nhưng còn 7 lời gọi
  lỗi cả 3 lần, nên `fallback_cases = 7`. Vậy với `max_attempts = 3`, retry che kín ở mức lỗi 5 %
  (xác suất hỏng một lời gọi 0,05³ = 1/8000), và bắt đầu để lọt ở mức 20 % (0,2³ = 1/125, nhân
  với khoảng 350 lời gọi mỗi lần chạy).
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?** `requests` đếm
  lời gọi logic của agent; `server_calls` đếm mọi lần thật sự gửi tới server, tính cả lần retry.
  Mỗi retry là một `server_call` thêm, và server ghi audit cho cả lần gọi lỗi. Ở `fault=0.05`:
  372 − 352 = 20, đúng bằng `retries = 20` (+5,7 %). Ở `fault=0.2`: 438 − 343 = 95, đúng bằng
  `retries = 95` (+27,7 %). Ở `fault=0`: hai số bằng nhau (352 = 352). Đẳng thức
  `server_calls = requests + retries` đúng ở cả 3 điều kiện vì cache không có hit nào.
- **Case nào bị fallback ở `fault=0.2`, và ảnh hưởng gì?** 7 case: `L3A_MOCK_016`
  (`get_order_items`), `051` (`get_refunds`), `063` (`get_order_items`), `091` (`get_refunds`),
  `092` (`get_policy`), `094` (`get_policy`), `095` (`get_shipment`). Cả 7 đều có lỗi
  `503 service unavailable, try again`, được phân loại `transient`. Ở `fault=0`, 7 case này có
  kết luận là `payment_mismatch` (hoàn 26,88), `unavailable_order_paid` (84,23),
  `late_delivery_seller` (7,79, có `data_conflicts`), `refund_failed` (38,75),
  `late_delivery_seller` (15,80, có conflict), `late_delivery_seller` (92,51, có conflict) và
  `unsupported_claim`. Ở `fault=0.2` cả 7 thành `insufficient_evidence`, `needs_investigation`,
  confidence 0,2, hoàn 0 BRL: tổng 265,96 BRL tiền hoàn đúng bị hoãn chờ người xem. Hệ thống
  **không đoán** nên không có kết luận sai tự tin, nhưng 7 case mất điểm nghiệp vụ. Fallback của
  CLI còn bỏ cả các evidence đã nhận trước đó: case 016 đã có `get_order` và `get_payments` nhưng
  output không trích ref nào, và trace thiếu `handoff` cuối. Nếu dùng `gateway.try_call` trong
  agent, case có thể giữ evidence đã có và tự hạ cấp với trace đầy đủ hơn.

## 2. Naive so với resilient (`day24 simulate`)

Chạy offline (`SimulatedEvidenceGateway`, không cần server), mỗi kịch bản chạy 2 lần: naive gọi
gateway trực tiếp, resilient dùng `ResilientGateway` và `LLMGateway`.

| Kịch bản | Naive | Lời gọi (naive) | Resilient | Lời gọi | Retry | Dedup | LLM | Ghi chú |
|---|---|---|---|---|---|---|---|---|
| `happy_path` | OK | 4 | OK | 4 | 0 | 0 | – | |
| `transient_timeout` | CRASH | 2 | OK | 3 | 1 | 0 | – | naive: `TimeoutError` ở `get_payments` |
| `server_503_twice` | CRASH | 1 | OK | 4 | 2 | 0 | – | naive: `503 service unavailable` |
| `hung_call` | OK | 2 | OK | 3 | 1 | 0 | – | resilient cắt bằng `call_timeout` rồi retry |
| `full_outage` | CRASH | 2 | FALLBACK | 4 | 2 | 0 | – | `transient` → `insufficient_evidence` |
| `not_found` | CRASH | 1 | FALLBACK | 1 | 0 | 0 | – | `not_found` → không retry |
| `bad_response` | CRASH | 2 | FALLBACK | 2 | 0 | 0 | – | `invalid_response` → không dùng dữ liệu hỏng |
| `duplicate_calls` | OK | 5 | OK | 2 | 0 | 3 | – | dedup 3 lời gọi trùng |
| `llm_primary_down` | CRASH | 1 | OK | 1 | 0 | 0 | secondary | naive: `LLMError: overloaded` |
| `llm_bad_json` | CRASH | 1 | OK | 1 | 0 | 0 | secondary | naive: JSON hỏng |
| `llm_all_down` | CRASH | 1 | FALLBACK | 1 | 0 | 0 | rule_fallback | LLM sập → luật |

Tổng: naive crash ở 8/11 kịch bản. Resilient không crash kịch bản nào: 7 OK, 4 FALLBACK có kiểm
soát. Riêng 8 kịch bản MCP (không tính LLM): 5 OK, 3 FALLBACK.

**Kịch bản naive crash: `server_503_twice`.** Server trả `503` hai lần liên tiếp cho
`get_order`. Naive gọi 1 lần, nhận exception và crash cả lần chạy. Resilient sửa bằng 2 cơ chế
trong `resilience.py`: (1) `classify()` thấy marker `"503"` / `"unavailable"` trong
`TRANSIENT_MARKERS` nên xếp lỗi vào `ErrorKind.TRANSIENT`, tức an toàn để thử lại;
(2) `_call_with_retry()` thử lại tối đa `RetryPolicy.max_attempts = 3` lần với backoff
`0,5 s × 2^(lần−1)` và jitter, nên lần thứ 3 thành công: 4 lời gọi, 2 retry, kết quả OK. Đây cũng
là cơ chế đã che 20 lỗi ở `fault=0.05` và 95 lỗi ở `fault=0.2` trong mục 1.

**Kịch bản gọi trùng: `duplicate_calls`.** Naive gửi 5 lời gọi tới server cho cùng một yêu cầu
logic; resilient chỉ gửi 2 và dedup 3. Cơ chế là `idempotency_key(case_id, tool, args)` (SHA-256
của request dạng chuẩn): kết quả được cache theo key (`_results`), còn lời gọi song song cùng key
thì chờ chung một future (`_inflight`, đếm vào `inflight_joins`). Vì `case_id` nằm trong key nên
cache không bao giờ trả evidence của case khác.

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

Số liệu lấy từ lần chạy `final` (`at = 09:45:40Z`, `fault=0`, `workflow_sha` `9511a9db359d`).

**`L3A_MOCK_007`**

- *Lời khách:* "I paid for order 17730abf… and never heard back. What happened?". Coordinator đọc ra
  claim `payment_other`.
- *Agent và tool:* coordinator giao `LOOKUP_ORDER` cho order-agent; order-agent gọi `get_order`,
  nhận `ev_MOCK_uOOxrnEH5sjcClq6o8cS5TvdzYUUg_zd` với `data = {"order_id": …, "found": false}` và
  warning `entity not found in source system`, rồi handoff `ORDER_NOT_FOUND`. Coordinator dừng ở
  đây, không giao cho payment-agent: không có đơn thì không thể đối chiếu khoản trừ nào.
- *Kết luận:* `insufficient_evidence`, `needs_investigation`, confidence 0,4, hoàn 0 BRL, action
  `REQUEST_MORE_INFORMATION`, bên chịu trách nhiệm `unknown`. Output trích đúng 1 ref, chính là
  ref `found=false`: đó là bằng chứng của sự vắng mặt, có trong audit. Verifier `PASS` vì
  `insufficient_evidence` có confidence 0,4 ≤ 0,5 và không hoàn tiền.
- *Vì sao không phải `unsupported_claim`:* `unsupported_claim` cần evidence nói ngược lời khách
  (ví dụ shipment ghi đã giao trong khi khách nói chưa nhận). Ở đây không có evidence nào về đơn
  để khẳng định hay bác bỏ việc khách đã trả tiền. Có thể khách gõ sai mã đơn, nên bước đúng là
  hỏi thêm thông tin, không phải kết luận khách nói sai. Cả 9 case "order không tồn tại"
  (007, 019, 027, 028, 031, 036, 042, 061, 079) đều đi đúng luồng này.

### 3.2 Một case có `data_conflicts`

**`L3A_MOCK_021`**

- *Lời khách:* "Order be8e8221… arrived 22 days late. I want compensation.", claim `late_delivery`.
- *Agent và tool, theo thứ tự trong trace:*
  1. order-agent `get_order` (`ev_MOCK_KCP2RlZyitEvBPXjyGSSqNzz0sNfTSje`): `delivered`,
     `order_delivered_customer_date = 2018-01-08 17:35:24`, hẹn `2017-12-18`.
  2. shipment-agent `get_shipment` (`ev_MOCK_Jy__YK9iNCdnsELm3_NleqGyZ_KYgS_7`):
     `delivered_at = 2018-01-09 19:35:24`, `handed_to_carrier_at = 2017-11-29 18:59:01`, hãng
     `carrier_loggi`. Hai nguồn lệch 1 ngày 2 giờ, nên shipment-agent handoff
     `DELIVERY_SOURCE_CONFLICT`.
  3. policy-agent `get_policy(data_sources)` (`ev_MOCK_yl5bfG8T8383A_PC_Y_d8puPzLTm1k10`):
     "Carrier tracking (shipment) is authoritative over the order record", nên chọn `shipment`.
  4. policy-agent `get_policy(late_delivery)` (`ev_MOCK_XwedYI7-Y9bpeHovOAH0_su-tdqT_vPF`): trễ
     tính theo ngày lịch; đền `freight_value`; trách nhiệm theo mốc bàn giao.
  5. order-agent `get_order_items` (`ev_MOCK_8Feo_uGmUMG4L8IN6J6lqvyauJ40_X2Y`):
     `shipping_limit_date = 2017-12-04 03:31:44`, `freight_value = 14,10`.
- *Suy luận:* theo shipment, giao ngày 09/01/2018, hẹn 18/12/2017, tức trễ 22 ngày lịch. Theo order
  thì trễ 21 ngày; cả hai nguồn đều cho kết luận "trễ", nhưng số ngày và mốc thời gian lấy theo
  nguồn được policy chọn. Bàn giao 29/11 18:59, trước hạn 04/12 03:31, nên seller không có lỗi;
  lỗi thuộc hãng vận chuyển.
- *Kết luận:* `late_delivery_logistics`, `action_required`, confidence 0,85 (thấp hơn mức 0,9 của
  case không có conflict, vì dữ liệu có mâu thuẫn dù đã giải quyết theo luật). Hoàn 14,10 BRL
  (`LATE_DELIVERY_FREIGHT_REFUND`, entity là `order_id`), bên chịu trách nhiệm
  `logistics_provider` / `carrier_loggi`. Ghi
  `data_conflicts = [{field: delivered_at, sources: [order, shipment], selected_source: shipment,
  resolution_code: POLICY_DATA_SOURCES_SHIPMENT_AUTHORITATIVE}]`. Output trích 5 ref, mỗi ref đều
  có `tool_result_consumed` trong trace; verifier `PASS`.
- Lời khách "22 days late" trùng với số tính từ shipment, nhưng `solve_case` không đọc con số đó:
  nếu khách viết "30 days" thì kết luận và số tiền vẫn như trên.

### 3.3 Một case bạn làm sai hoặc không chắc

**`L3A_MOCK_005` (và 8 case `unavailable_order_paid` cùng mẫu): không chắc về bên chịu trách
nhiệm.**

- *Lời khách:* "Order 68664ce4…: item out of stock and I was charged anyway."
- *Evidence:* `get_order` (`ev_MOCK_xcIcvtCgWZP7DYY19nDsUMBe7q7MJgMF`): `order_status = unavailable`;
  `get_refunds`: chưa có lệnh hoàn; `get_order_items` (`ev_MOCK_L80B3J2SHyM-LUhCJvIiB0wAMXFZBY85`):
  `items: []`; `get_payments` (`ev_MOCK_kVH-QEPmjs3wHtWFUmx7kh872Eym0KZJ`): 1 capture 245,66 BRL;
  `get_policy(refund)` (`ev_MOCK_S80s6Cj16YwYGivELy_2uPt8kKaF9D1m`): hoàn toàn bộ, dòng hoàn theo
  `order_id`.
- *Kết luận:* `unavailable_order_paid`, hoàn 245,66 BRL, confidence 0,9. Phần chắc chắn là loại
  vấn đề và số tiền, vì cả hai đều suy trực tiếp từ evidence và policy.
- *Phần không chắc là `responsible_parties`.* Hết hàng thường là lỗi seller, nhưng `items: []` nên
  không có `seller_id`. Mình chọn `platform` (sàn đã thu tiền cho đơn không giao được) thay vì
  `seller` với `party_id = null`, vì GUIDE dặn không gọi `get_seller` với id đoán, và verifier của
  mình đòi seller chịu trách nhiệm phải có trong `seller_ids`. Nếu đáp án mong `seller`, thì 9 case
  này mất một phần điểm nghiệp vụ dù đúng `primary_issue` và số tiền. Confidence 0,9 vẫn hợp lý
  vì calibration chấm theo `primary_issue`. Một chỗ không chắc khác: `get_refunds` được gọi để
  tránh hoàn hai lần nhưng không được trích dẫn (GUIDE chỉ liệt kê order, item, payment).
- *Sẽ sửa thế nào:* xem phản hồi của scorer trên phần public. Nếu cần `seller`, đổi `parties`
  thành `[("seller", None)]` cho trường hợp không có item và nới bất biến của verifier cho
  `party_id = null`. Chỉ sửa ở một chỗ trong `canceled_or_unavailable()`, rồi chạy lại toàn bộ.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Mỗi case chỉ có 1 order, mỗi loại vấn đề có khoảng 9 case, và xung đột nguồn chỉ có một kiểu (`delivered_at` giữa order và shipment, 6 case). Luật của mình được viết sau khi xem phân bố này, nên kết quả 100/100 case có kết luận, 0 case bị verifier hạ cấp, **không** chứng minh hệ thống xử lý được dữ liệu thật: đơn nhiều order, refund một phần, xung đột ở field khác (số tiền, trạng thái) đều chưa được kiểm, và sẽ rơi vào nhánh `insufficient_evidence` hoặc cho kết luận sai. |
| Lời khiếu nại sinh từ mẫu câu | Bộ đọc claim chỉ có 8 regex khớp đúng 18 mẫu câu tiếng Anh của bộ case. Tin nhắn thật (tiếng Bồ Đào Nha, viết tắt, nhiều ý trong một câu) sẽ thường thành `unknown`, rồi `insufficient_evidence` với `UNRECOGNISED_CLAIM`. Thiết kế giảm rủi ro này một phần vì coordinator ưu tiên `order_status` hơn lời khách (đơn `canceled`/`unavailable` luôn đi nhánh hoàn tiền), nhưng nhóm thanh toán và giao hàng vẫn phụ thuộc regex. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi tiêm là `503` độc lập giữa các lần gọi, nên retry 3 lần rất hiệu quả: ở `fault=0.05`, 20/20 lỗi được che, 0 fallback. Lỗi thật thường đến theo đợt (cả dịch vụ sập vài phút): khi đó 3 lần retry trong khoảng 1,5 s sẽ cùng thất bại, nên số fallback thật sẽ cao hơn nhiều so với 7 case ở `fault=0.2`. Server local không có độ trễ mạng (`latency_ms = 0`), nên `call_timeout = 60 s` chưa bao giờ bị kích hoạt trong thí nghiệm. |
| Chấm bằng scorer so với đáp án có sẵn | Đáp án có những lựa chọn đề bài không nói rõ (bên chịu trách nhiệm khi `items: []`, `entity_id` của dòng hoàn cho `refund_failed`, mã `resolution_actions`). Mình chọn theo lập luận ở mục 3.3, nên điểm nghiệp vụ có thể thấp dù luồng điều tra đúng. Ngược lại, điểm cao trên scorer chỉ nghĩa là khớp đáp án của bộ case mô phỏng này, không nghĩa là nhân viên chăm sóc khách hàng thật sẽ đồng ý với từng quyết định hoàn tiền. |

## 5. Ghi nhận hỗ trợ

- **AI:** Claude Code dùng xuyên suốt theo kiểu làm cùng:
  đọc repo và tóm tắt đề; hỗ trợ coding khám phá dữ liệu `src/student_agent/explore.py`,
  `src/student_agent/workflow.py` (coordinator, các agent, verifier); hỗ trợ tính dự đoán cho thí nghiệm;
  hỗ trợ viết báo cáo `ARCHITECTURE.md` và các mục của báo cáo này; hỗ trợ coding hai bài bonus
  trong `advanced/` (server `case-review` + UI MCP Apps, web app AG-UI, 15 test). Mình làm cùng và đọc lại toàn bộ code và báo cáo, tự chạy mọi lệnh (`day24 run`, `simulate`, `package`, `verify`) và tự commit, push. Mọi con số
  trong báo cáo lấy từ `results/runs.csv`, stderr của `day24 run` và output `day24 simulate` trên
  máy mình.
- **Tài liệu đã đọc:** `README.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`,
  `RUBRIC.md`, `RULES.md`, `CHECKPOINTS.md`, `contracts/schemas/l3a-output-v2.schema.json`,
  `contracts/scoring/scoring-policy-v2.json`, mã nguồn `resilience.py`, `trace.py`, `cli.py`,
  `fallback.py`.
- **Người đã trao đổi:** không có.

## 6. Bonus (nếu làm)

Làm cả hai bài, code trong `advanced/`, hướng dẫn chạy và trả lời câu hỏi thảo luận ở
[`advanced/README.md`](../../advanced/README.md). Không sửa `workflow.py` hay file nào của starter.
Test: `pytest advanced/tests -q` cho 15 passed (bài chính vẫn 65 passed).

**Bài 1 · MCP Apps `case-review`** (`advanced/case_review/`). Server MCP riêng, chỉ đọc
`outputs/` và `traces/`, có 4 tool: `review_case` gắn UI `ui://case-review/review.html`;
`flag_case` chỉ cho UI gọi (`visibility: ["app"]`) và ghi vào `review/flags.jsonl`; `list_cases`;
`list_flagged`. 9 test dùng client in-process (`async with Client(server)`) cho đủ 6 tiêu chí:
`_meta.ui` của hai tool; MIME `text/html;profile=mcp-app`; phát hiện ref không có
`tool_result_consumed` (test có một ref chỉ được tiêu thụ ở case khác); từ chối `../secrets`,
`..\secrets` và 3 dạng sai khác trước khi chạm file; `flag_case` gọi 2 lần chỉ tạo 1 dòng và
`outputs/` không đổi byte nào. Demo: `python -m advanced.case_review host`, mini host tự viết đóng
vai host MCP Apps (iframe `sandbox="allow-scripts"`, JSON-RPC qua `postMessage`); chạy thật trên
100 output của lần `final`: case 021 có 22 event trace, 5 ref, 0 ref không liên kết.

Demo trong trình duyệt (Edge): duyệt 3 case `L3A_MOCK_007` (`insufficient_evidence`), `L3A_MOCK_005` và `L3A_MOCK_021`; đánh dấu `L3A_MOCK_005` với `WRONG_RESPONSIBLE_PARTY` (đúng case không chắc ở mục 3.3). Bấm đánh dấu lần hai, `review/flags.jsonl` vẫn chỉ có 1 dòng.

![case-review: duyệt L3A_MOCK_021 (data_conflicts, 5 ref đều liên kết, 22 event)](../../advanced/screenshots/case-review.png)

![case-review: L3A_MOCK_005 đã đánh dấu WRONG_RESPONSIBLE_PARTY](../../advanced/screenshots/case-review-flag.png)

**Bài 2 · AG-UI** (`advanced/agui/`). `POST /agent` nhận `RunAgentInput` và stream SSE. Bọc
`solve_case` thật bằng 3 lớp quan sát: `AttemptSource` (dưới `ResilientGateway`: mỗi lần thử lỗi
thành `STATE_DELTA /retries`), `ObservingGateway` (mỗi lời gọi logic thành
`TOOL_CALL_START/ARGS/END/RESULT`, `RESULT` chỉ mang `evidence_ref`, `domain`, `found`, `attempts`)
và `ObservingTrace` (`task_assigned` / `handoff` thành `STEP_STARTED` / `STEP_FINISHED`, mọi event
thành `STATE_DELTA /timeline`). Chat trả lời bằng luật chỉ từ output đã lưu theo `threadId`.
6 test dùng `solve_case` thật trên nguồn evidence giả có tiêm một lỗi 503: thứ tự event (bắt đầu
`RUN_STARTED`, kết thúc đúng một `RUN_FINISHED` hoặc `RUN_ERROR`, `TEXT_MESSAGE` và `TOOL_CALL` đủ
pha, `STEP` khớp tên); áp snapshot và các delta thì được `status = done`, `output.case_id` đúng,
timeline đủ 5 loại event bắt buộc; câu hỏi tiếp theo cùng `threadId` được trả lời từ output (thread
khác trả lời "chưa có", không gọi MCP thêm); solver ném `NotImplementedError` hoặc `ValueError`
thì kết thúc bằng `RUN_ERROR`. Chạy thật với `day24 mock-server`: case 021 sinh 66 event (5 tool
call, 6 cặp `STEP`), câu hỏi "Ai chịu trách nhiệm?" được trả lời "logistics_provider
(carrier_loggi)".

Demo với `day24 mock-server --fault-rate 0.05`: ở `L3A_MOCK_020`, `get_order` lỗi `503` lần thử 1, `ResilientGateway` retry thành công (UI ghi "⟳ lần thử 1 lỗi … 503" và "2 lần thử"), 4 tool call, 5 bước `STEP` khớp, 18 event timeline, kết thúc `done` với `late_delivery_seller`, hoàn 13,70 BRL.

![AG-UI: timeline điều tra L3A_MOCK_020 có retry ở fault 0.05](../../advanced/screenshots/agui-timeline.png)

![AG-UI: chat hỏi tiếp về kết quả](../../advanced/screenshots/agui-chat.png)
