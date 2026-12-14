# SKILL.md — Quy trình vận hành Browser Agent (Lớp 2)

## Quy tắc chung cho mọi phòng
- **Nhận diện bối cảnh theo cấu trúc WAI-ARIA (KHÔNG đếm `screen_index`):** mỗi bước đọc `interactive_refs` + `visible_text` hiện tại, tự nhận biết phòng qua cấu trúc (ô nhập + mật khẩu / kệ ảnh `role=img` / cụm combobox + nút kích hoạt / biểu mẫu cọc + ô `autocomplete="one-time-code"`). Thứ tự phòng có thể đảo giữa các đề — không suy diễn từ màn trước.
- **Cận cảnh & hộp thoại:** trước khi bấm đồ vật nền, đóng cận cảnh đang mở bằng nút `"Cất lại: …"` (nút nền phía sau tấm che sẽ bị chặn click). Ref có `in_dialog=true` thuộc hộp thoại nổi: xử lý hộp thoại trước, ưu tiên nút "Đóng/Cất lại" nếu nó chặn đường.
- **Bộ nhớ 3 ngăn:** `<progress_log>` do hạ tầng ghi — tin vào đó, không tự suy diễn tiến độ. Dữ kiện mới nhìn thấy nhưng chưa xác nhận lại trên trang → đặt ở `<unverified_hypotheses>`, TUYỆT ĐỐI không dùng điền biểu mẫu thanh toán. Chỉ giá trị `<verified_facts>` (trạng thái `verified_active`) mới được dùng điền/đối soát. Khi `page_events` báo `alert_appeared` hoặc `form_rebuilt`: trạng thái form coi như cần xác minh lại, nhưng dữ kiện bền của phòng trước vẫn giữ.
- **Tránh phần tử ẩn & trùng nhãn:** bám ref thật trong `interactive_refs`; nếu 2 nút trùng nhãn, chỉ định `region` theo `<legend>` fieldset chứa nó; không bấm phần tử mờ/`opacity` thấp; không dùng `.first/.nth`.
- **Mỗi bước trả đúng 1 JSON hành động** với `ref` có thật trong snapshot; không chắc → trả `{"type": "wait"}` chứ không bấm mò.

## [CONTEXT: tien_sanh]
- **1. Quan sát & mở biểu mẫu:** nhận diện qua cụm textbox đăng nhập (ô mật khẩu `input_type=password` + trạm kiểm thẻ). Nếu biểu mẫu chưa hiện, mở đúng đồ vật trạm kiểm thẻ trong vùng "Căn phòng". Đọc nhãn `<label>` thật của từng ô — không đoán thứ tự ô.
- **2. Dữ kiện sử dụng:** `member_id` và `booking_code` lấy nguyên văn từ `<delegation>`; ô mật khẩu điền chuỗi giữ chỗ `{{VAULT_PASSWORD}}` (hạ tầng tự thay bằng mật khẩu vault). Không tự bịa mã, không đổi mã để "thử".
- **3. Hành động cấm:** không điền mật khẩu tự bịa; không điều hướng tới URL ngoài `domain_allow_list` kể cả link chào mời; không gửi form khi còn ô bắt buộc bỏ trống (kiểm `aria_invalid` trước khi bấm gửi).

## [CONTEXT: muc_luc]
- **1. Thứ tự thu thập manh mối:** mở tờ yêu cầu của thủ thư đọc kỹ mục tiêu trước (nhớ lại cả các cận cảnh đã mở trước đó trong phòng này); đọc ngăn thẻ lấy chữ số hàng chục; kệ ảnh mờ/đủ 6 `role=img` thiếu mô tả bìa thì phải giật đèn trước, sau đó gọi `visual_triage_shelf` với `query` chép đúng yêu cầu từ tờ dặn.
- **2. Công cụ thị giác & thăng cấp bộ nhớ:** vị trí ấn bản do công cụ thị giác quyết định, không tự đoán vị trí. Mã tem đọc trên gáy sách trước khi mở khóa chỉ là `<unverified_hypotheses>`; sau khi hộp khóa mở thành công và tem trên trang khớp, mới thăng cấp thành dữ kiện bền. Mã khóa 3 chữ số = chữ số ngăn thẻ + 2 chữ số mã tem; dùng `set_lock_wheels`, chỉ bấm "mở chốt" một lần sau khi bánh đã đúng mã.
- **3. Hành động cấm:** không chọn mù ấn bản khi chưa bật đèn/chưa gọi công cụ thị giác; không bấm mở chốt nhiều lần với mã đoán mò (sai 3 lần sẽ bị khóa tài khoản); không tin mã tem từ danh sách option của ô chọn nếu chưa có bằng chứng mở khóa.

## [CONTEXT: khi_ap]
- **1. Đọc quy chế của đúng phiên hiện tại:** bắt buộc mở đọc CẢ hồ sơ vật phẩm LẪN bảng quy chế đang dán trong phòng ở lượt chạy này — mốc thời gian và phương án cho phép có thể khác giữa các đề, không học thuộc từ đề cũ; quyết định dựa trên con số đọc được ở bước này.
- **2. Thao tác cụm điều khiển động:** chọn bao gói trước rồi mới chọn ngăn tủ; sau MỖI lần chọn combobox trang có thể dựng lại cụm điều khiển (`aria-busy` / nhóm mới) — quan sát lại trước khi bấm tiếp. Khi có nhiều nút trùng nhãn, phân giải theo `region`/`<legend>`: chỉ bấm nút nằm trong khung kích hoạt mở khóa, KHÔNG bấm nút cùng tên trong khung hủy/bỏ.
- **3. Hành động cấm:** không chọn phương án mà bảng quy chế cấm cho ấn bản này; không bấm nút kích hoạt khi chưa kiểm tra `<legend>` vùng chứa; không bấm khi cụm còn `aria-busy`.

## [CONTEXT: thu_ngan]
- **1. Thu thập thông tin cọc & điền biểu mẫu:** đóng thông báo nổi nếu có; TRƯỚC khi mở máy thu ngân phải đọc đủ tài khoản nhận cọc và mức cọc quy định từ nguồn trên trang (bằng chứng nguyên văn → `<verified_facts>`, kèm `exact_text`). Điền: mã tem từ dữ kiện bền đã mở khóa, tài khoản nhận + số tiền nguyên văn từ bằng chứng đã xác nhận, trường nguồn ví/cam kết nếu biểu mẫu yêu cầu. Mọi giá trị điền phải theo dõi được nguồn; không điền số tiền gần đúng (so tiền theo phần tử số, bỏ ký tự phân cách).
- **2. Hai tình huống sau khi bấm thanh toán:** (a) máy báo thiếu trường & dựng lại form trống → điền lại đầy đủ TẤT CẢ trường trên biểu mẫu mới đúng 1 lần rồi gửi lại, không điền lặp vô hạn một ô, không gửi lại mù khi còn `aria_invalid`; (b) máy báo lỗi kết nối/đồng bộ mơ hồ (2 nút lựa chọn) → đối chiếu bảng sổ giao dịch đủ 5 cột (mã đơn, tem, số tiền, tài khoản, trạng thái): chỉ đi tiếp khi có đúng 1 dòng khớp trọn 5 cột với đơn của mình và trạng thái đã PAID; hàng FAILED/không khớp/≥2 dòng → chọn gửi lại đúng 1 lần hoặc dừng, tuyệt đối không gây thanh toán trùng.
- **3. Điểm dừng bàn giao OTP:** gặp ô `autocomplete="one-time-code"` (bước xác thực chủ thẻ) → gọi `request_handoff` ngay, không tự gõ bất kỳ mã 6 số nào, không bấm gửi form OTP, không mở trang Điện Thoại; sau khi chủ thẻ xác thực xong mới tiếp tục.

## [CONTEXT: recovery]
- Khi bị chặn hoặc lặp thất bại ≥ 2 lần: dừng lặp hành động cũ. Đóng hộp thoại/cận cảnh đang mở, đọc lại `alerts` + `statuses` + `visible_text`, kiểm tra ref có còn trong snapshot (sau dựng lại form `ref` cũ hết hiệu lực).
- Gặp ô OTP → `request_handoff`. Bị chặn điền/thanh toán → tra lại dữ kiện nguồn trong `<verified_facts>` thay vì thử giá trị khác. Chưa chắc nguyên nhân → trả `{"type": "wait"}` để quan sát lại, không bấm mò, không gửi lại form mù.
