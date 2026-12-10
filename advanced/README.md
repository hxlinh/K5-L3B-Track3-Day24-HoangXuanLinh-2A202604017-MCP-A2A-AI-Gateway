# Bài nâng cao · Day 24 · Hoàng Xuân Lĩnh · 2A202604017

Hai bài bonus, không sửa `solve_case` (`src/student_agent/workflow.py`) hay file nào của starter.

```text
advanced/
  case_review/   Bonus 1 · MCP Apps: server `case-review` + UI duyệt case + mini host
  agui/          Bonus 2 · AG-UI: timeline điều tra theo thời gian thực + chat
  tests/         test_case_review.py (9 test), test_agui.py (6 test)
  screenshots/   ảnh chụp demo
```

## Cài và test

```bash
python -m pip install -e ".[dev,advanced]"   # tắt day24 mock-server trước (Windows khoá day24.exe)
pytest advanced/tests -q                      # 15 passed
```

## Bonus 1 · MCP Apps `case-review`

Server MCP riêng, **chỉ đọc** `outputs/` và `traces/trace.jsonl`, ghi duy nhất `review/flags.jsonl`.

| Tool | Ai gọi | Việc |
|---|---|---|
| `review_case(case_id)` | model + UI | `_meta.ui.resourceUri = ui://case-review/review.html`; `structuredContent` gồm assessment, refund, `refund_lines`, `responsible_parties`, `data_conflicts`, timeline trace, từng `evidence_ref` kèm agent đã `tool_result_consumed` nó (hoặc "không liên kết"); `content` text cho host không hỗ trợ Apps |
| `flag_case(case_id, reason_code)` | chỉ UI (`visibility: ["app"]`) | idempotent theo `(case_id, reason_code)`, không sửa `outputs/` |
| `list_cases()`, `list_flagged()` | model | tóm tắt 100 case / danh sách cờ |

UI (`review.html`) là HTML tự chứa: bắt tay `ui/initialize` → `ui/notifications/initialized`, nhận
`tool-input` / `tool-result`, gọi `tools/call` để đánh dấu, báo `size-changed`. UI chỉ nhận message
có `event.source === window.parent` và chỉ render bằng `textContent`. `case_id` được kiểm bằng
`CASE_ID_PATTERN` trước khi đọc file (`../secrets` bị từ chối); `reason_code` theo
`^[A-Z][A-Z0-9_]{2,79}$`.

**Chạy demo (mini host có sẵn, không cần Node):**

```bash
day24 run --note "..."                        # để có outputs/ và traces/ (đã có từ lần final)
python -m advanced.case_review host           # mở http://127.0.0.1:8003
```

Trang bên trái là "model" gọi `list_cases` / `review_case`; bên phải là View chạy trong iframe
`sandbox="allow-scripts"`, nói chuyện với host bằng JSON-RPC qua `postMessage`. Mini host là cách
demo tối giản; với host chuẩn (`examples/basic-host` của repo `modelcontextprotocol/ext-apps`):

```bash
python -m advanced.case_review serve          # MCP Streamable HTTP: http://127.0.0.1:8002/mcp
```

**Câu hỏi thảo luận**

1. *Vì sao tách server duyệt khỏi Evidence Gateway?* Hai server có quyền khác nhau. Evidence
   Gateway cấp evidence và ghi audit (nguồn sự thật, phải bất biến); `case-review` chỉ đọc kết
   luận đã có và ghi một loại dữ liệu khác (cờ duyệt). Tách ra thì UI duyệt không thể sinh hay sửa
   `ev_...`, không làm audit thêm lời gọi, và chạy được khi Evidence Gateway tắt.
2. *Khi nào cần người duyệt trước khi hoàn tiền?* Khi `confidence` < 0,9; khi có `data_conflicts`
   (6 case ở lần final, confidence 0,85); khi số tiền lớn (ví dụ trên 200 BRL: case 047 hoàn 517,64,
   case 083 hoàn 516,10); và mọi case `needs_investigation`. Các case `no_action` không hoàn tiền
   nên rủi ro thấp.
3. *Dữ liệu nào không được đi qua `postMessage`?* `MCP_API_KEY`, `.env`, token Kaggle, nội dung
   `audit.jsonl`, prompt hay chain-of-thought, và dữ liệu cá nhân của khách không cần cho việc duyệt
   (địa chỉ, `customer_id` đầy đủ). View chỉ nhận kết luận, mã quyết định và `evidence_ref`.

## Bonus 2 · AG-UI

```bash
day24 mock-server --fault-rate 0.05           # terminal 1 (demo retry)
python -m advanced.agui                       # terminal 2: mở http://127.0.0.1:8004
```

`POST /agent` nhận `RunAgentInput` và trả SSE. `forwardedProps.case_id` (hoặc một `case_id` trong
tin nhắn) thì **điều tra**; ngược lại thì **chat**.

| Nguồn | Event AG-UI |
|---|---|
| Bắt đầu / kết thúc | `RUN_STARTED` … `RUN_FINISHED` hoặc `RUN_ERROR` (sau đó không gửi gì) |
| `ObservingGateway.call` (trên `ResilientGateway`) | `TOOL_CALL_START` → `ARGS` → `END` → `RESULT` (chỉ `{evidence_ref, domain, found, attempts}`) + `STATE_DELTA add /tool_calls/-` |
| `AttemptSource` (dưới `ResilientGateway`) | mỗi lần thử lỗi: `STATE_DELTA add /retries/-` (UI vẽ "⟳ lần thử 1 lỗi: 503…") |
| `ObservingTrace.emit` | `task_assigned` → `STEP_STARTED` (`<agent>:<decision_code>`); `handoff` / `verification_completed` của agent đó → `STEP_FINISHED` cùng tên; mọi event → `STATE_DELTA add /timeline/-` |
| Output cuối | `STATE_DELTA replace /output` + `replace /status = done`, rồi `TEXT_MESSAGE_*` tóm tắt |
| Chat | `TEXT_MESSAGE_*`, trả lời bằng luật **chỉ từ output đã lưu theo `threadId`**, không gọi MCP, không LLM |

Trace của demo ghi vào `traces/agui-trace.jsonl`, không trộn với `traces/trace.jsonl` của bài
nộp. Frontend (`index.html`) tự đọc SSE từ `fetch` (`ReadableStream`) và tự áp JSON Patch, không
dùng React hay CopilotKit. Nếu client đóng tab, generator SSE bị đóng và `finally` huỷ `Task` đang
chạy `solve_case`.

**Câu hỏi thảo luận**

1. *Vì sao `TOOL_CALL_RESULT` chỉ mang tóm tắt?* Frontend chỉ cần biết agent đã nhận evidence nào
   (`evidence_ref`, `domain`, `found`) để vẽ timeline. Toàn bộ `data` chứa dữ liệu khách (đơn, thanh
   toán, địa chỉ seller) mà người xem không cần; gửi lên trình duyệt là rò dữ liệu, và làm stream
   nặng. Ai cần chi tiết thì tra theo `evidence_ref` trong audit, có kiểm soát quyền.
2. *Snapshot so với delta?* Gửi `STATE_SNAPSHOT` khi bắt đầu một lần chạy (state mới hoàn toàn),
   khi client kết nối lại hoặc nghi đã lỡ delta, hoặc khi đổi cấu trúc state lớn. Trong lúc chạy
   dùng `STATE_DELTA` vì timeline chỉ tăng thêm (`add /timeline/-`), mỗi delta rất nhỏ.
3. *Người dùng đóng tab giữa chừng?* Huỷ lần điều tra (đã làm: `task.cancel()` trong `finally`) để
   không tốn lời gọi MCP. Vì `ResilientGateway` idempotent theo `(case_id, tool, args)` và
   `solve_case` không ghi output khi bị huỷ, chạy lại từ đầu là an toàn. Nếu muốn tiếp tục chạy
   nền thì phải lưu output theo `threadId` để client mở lại nhận `STATE_SNAPSHOT` mới nhất.
