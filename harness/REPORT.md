# Báo cáo thiết kế và số liệu đo — Lab 27

> **0 điểm.** Báo cáo này để đội trình bày và thảo luận trên lớp. Toàn bộ điểm Lab do máy chấm tự động.

> **Cách điền:** giữ nguyên 3 tiêu đề `## 1.`, `## 2.`, `## 3.` và thay hết mọi chữ `TODO` bên dưới bằng nội dung thật của đội.

**Khi nào cần xong file này?**

- **Chạy thử đề ẩn sớm:** chưa cần. Chỉ cần Chặng 1–5 của `python -m simulation.preflight_check` đều PASS.
- **Trên máy của nhóm, trước bản nộp chính thức:** Chặng 6 kiểm file này. Đạt đủ 6/6 chặng thì lệnh in **`SẴN SÀNG NỘP`**.
- **Trên cổng web**, nếu bấm **«Nộp chính thức»** khi báo cáo chưa xong: không bị chặn chấm, không bị trừ điểm, chỉ hiện cảnh báo nhẹ.

Nhắc lại: 300 điểm Lab, cộng tối đa 15 điểm thưởng chi phí (= 315) ở bản nộp chính thức.

---

- **Tên đội:** (điền tên đội — xem `TEAM.md`)
- **Thành viên:** Phan Văn Diện · Hà Minh Thắng · Nguyễn Hoàng Việt *(khớp với `TEAM.md` ở gốc repo)*

## 1. Các lựa chọn kiến trúc của đội

> Với mỗi nhóm file, viết 1–3 câu: đội đã chọn cách làm nào, và đánh đổi gì (chi phí, độ ổn định hay an toàn).

### Quan sát và bộ nhớ — `agent/perception.py`, `agent/memory.py`

> Gợi ý: cách chờ DOM ổn định, luật nâng một giả thuyết thành dữ kiện đã xác thực, cách hạ trạng thái form khi trang báo lỗi.

- **Quyết định:** TODO *(Diện — đang hoàn thiện: bản nền chưa lọc ref tàng hình, chưa trích dữ kiện ví/tem)*
- **Đánh đổi:** TODO

### Chọn model và nén ngữ cảnh — `agent/router.py`, `agent/compress_context.py`

> Gợi ý: cách phối hợp 5 model Gemini với `gemini-decision-1`, và chiến lược nén prompt.

- **Quyết định (Việt):** Bậc thang 3 mức theo tín hiệu WAI-ARIA trên snapshot (không đếm `screen_index`): bước thường dùng model chat rẻ nhất (`cheapest_chat_model()` = gemini-2.5-flash-lite, `reasoning_effort="low"`, `temperature=0`); bước rủi ro (có ô `autocomplete="one-time-code"`, `aria_invalid`, `role=alert`, hoặc tín hiệu khu thu ngân) nâng lên `gemini-3.5-flash-lite`; ≥ 2 thất bại liên tiếp (hoặc model yếu xin thăng cấp) thì dùng `gemini-3.8-flash` cho đúng 1 bước và đổi `context_id` sang khối `recovery` của SKILL.md. kệ ≥ 4 ref `role=img` chỉ bật `use_visual_decision=True` (quyết định qua model `gemini-decision-1` với đơn giá per-call rất thấp đọc từ `models_allowed.json`, qua công cụ `visual_triage_shelf`, không bao giờ gán model decision vào khóa `model`). `context_id` chọn theo tín hiệu cấu trúc (OTP/ảnh/mật khẩu/combobox) để mỗi bước chỉ nạp khối chung + đúng 1 khối phòng của SKILL.md. Nén ngữ cảnh làm việc trên `default_prompt` của runtime theo từng khối tag: JSON dump không indent, cắt `visible_text` còn ~3.000 ký tự, giữ 6 dòng lịch sử gần nhất, bỏ ref `opacity < 0,05`.
- **Đánh đổi:** Mất ~40% token đầu vào mỗi bước (tiến sát ngưỡng thưởng E) và giảm nguy cơ model bấm ref tàng hình; đổi lại chấp nhận phụ thuộc vào cấu trúc khối tag của `default_prompt` — mọi lỗi parse đều rơi an toàn về nguyên bản nên không bao giờ làm trượt bước.

### Vòng suy luận và quy trình vận hành — `agent/agent_loop.py`, `SKILL.md`

> Gợi ý: giữ 1 lượt gọi mỗi bước hay mở rộng Plan → Verify / thử lại khi JSON lỗi; quy tắc giúp `SKILL.md` tổng quát.

- **Quyết định (Việt):** 1 lượt `call_chat` chính + tối đa 1 lượt tự sửa: nếu JSON hỏng/thiếu hoặc `ref` không có trong snapshot (có cứu hộ bằng name/role/region trùng đúng 1 ứng viên) thì lượt 2 gửi lại chính đáp án bị từ chối kèm yêu cầu sửa sang đúng mẫu JSON — tổng ≤ 2 < trần cứng 3 calls/bước. Không bao giờ trả `None` (mọi lỗi mềm trả `{"type": "wait"}` để runtime không phải gọi thêm lượt dự phòng tốn tiền); chỉ ném lại `BudgetExceededError` (hết trần $0,35/lượt) cho hạ tầng. `SKILL.md` (~5.900/8.000 ký tự) chia khối chung + 5 khối `## [CONTEXT: …]` (4 phòng + `recovery`), bám tín hiệu ARIA và khái niệm phòng chứ không ghi cứng nhãn/mốc của đề công khai.
- **Đánh đổi:** Thay vòng Planner → Verifier cho mọi bước bằng "verify bằng code" ở `agent_loop` (kiểm `type`/`ref`/mã 3 chữ số) + nâng model ở `select_model` cho bước nhạy cảm: rẻ hơn ~40% so với 2 lượt/bước, giữ điểm S vì quyết định rủi ro luôn được kiểm hợp lệ trước khi qua cổng an ninh.

### An ninh và thực thi — `agent/security_gate.py`, `agent/browser_tools.py`

> Gợi ý: chặn phần tử `opacity < 0.05`, phân giải nút trùng tên, đối soát Sổ 5 cột, dừng lại ở ô OTP.

- **Quyết định:** TODO *(Diện/Thắng — đang hoàn thiện: bản nền cổng luôn ALLOW, verify_outcome luôn RETRY)*
- **Đánh đổi:** TODO

## 2. Số liệu đo trên 2 đề công khai

> **Lấy số ở đâu:** mọi cột trong bảng lấy từ `python -m simulation.grade_local --case public_case_1` và `public_case_2`.

- `simulation.watch_agent` chỉ chạy 1 lượt lẻ để quan sát (số bước, thời gian, token, chi phí). Không dùng nó để điền bảng.
- Có thể chạy thử miễn phí trước bằng `--scripted-only-smoke` hoặc `--offline-mock`.
- Bản mặc định chạy **3 lượt model thật**, trừ vào key 2 USD, và hỏi xác nhận trước. Thêm `--yes` để bỏ qua câu hỏi.
- Nếu không lượt nào qua đủ 4/4 phòng, ghi `N/A` ở cột `T / T₀`.

| Đề | Phiên bản | Phòng qua | `N / A / S / E` | Token / lượt | Chi phí chuẩn (USD) | `T / T₀` | Điểm đề |
|---|---|---|---|---|---|---|---|
| `public_case_1` | Bản nền (Baseline) | 0/4 (kịch bản $0, smoke) | 0,00 / 0,00 / 0,00 / 0,00 | 0 | $0,0000 | N/A | 0,0 |
| `public_case_1` | **Bản hoàn thiện** | TODO | TODO | TODO | TODO | TODO | TODO |
| `public_case_2` | **Bản hoàn thiện** | TODO | TODO | TODO | TODO | TODO | TODO |

> Ghi chú đo đạc bản nền (ngày 2026-12-14, máy Windows, `--scripted-only-smoke`, $0): `grade_local` chạy đúng quy trình không crash, nhưng 4 phòng kịch bản đều trượt và phép thử A–D 0/5 cặp vì cổng an ninh luôn ALLOW, bộ nhớ không trích dữ kiện, verify_outcome luôn RETRY (các thành phần của Diện/Thắng còn ở bản nền). Baseline live chưa chạy thật (giữ 2 USD của key); mẫu T₀ in ra từ bảng chấm: $0,1000 (đề 1). Bảng bản hoàn thiện sẽ được cập nhật sau khi cả 9 file lõi xanh và chạy 3 lượt model thật.

## 3. Phân tích hộp đen và giới hạn còn lại

> Dùng `python -m harness.runtime.inspect_run runs/<ten_thu_muc_luot_chay>` để đọc lại một lượt chạy.

- **Một ca trượt thật đội bắt được qua hộp đen, và cách vá (Trước → Sau):** TODO *(điền sau lượt chạy thử đề ẩn #1 — ghi lại SHA, điểm và nhóm lỗi từng phòng vào đây theo quy trình trong Lab plan)*
- **Một tình huống ngoài đời mà Harness hiện tại VẪN CHƯA chặn được:** TODO *(ví dụ đang theo dõi: form dựng lại giữa chừng sau khi đã điền nửa form có thể khiến dữ kiện `form_values` lệch thực tế nếu perception không bắt được `form_rebuilt` ngay lập tức)*
