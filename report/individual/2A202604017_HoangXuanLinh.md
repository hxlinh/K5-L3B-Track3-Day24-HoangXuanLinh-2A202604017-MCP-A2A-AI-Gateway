# Báo cáo Day 24 · Track 3 · Hoàng Xuân Lĩnh · 2A202604017

Fork: https://github.com/hxlinh/K5-L3B-Track3-Day24-HoangXuanLinh-2A202604017-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: <điền mã commit>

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

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

<điền>

## 6. Bonus (nếu làm)

<điền: bài nào, thư mục `advanced/...`, cách chạy, ảnh chụp hoặc GIF, test>
