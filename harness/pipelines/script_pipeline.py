"""Mô-đun [1] — Kịch bản Playwright thuần $0 cho Tiền Sảnh & cờ chuyển quyền sang Agent (`harness/pipelines/script_pipeline.py`)."""
from __future__ import annotations

from typing import Any, Mapping


def run_script_pipeline(page: Any, credentials: Mapping[str, Any]) -> dict[str, Any]:
    """Thử chạy kịch bản Playwright cố định ($0, < 1s) ở Tiền Sảnh; nhường cho Agent khi cấu trúc DOM biến đổi.

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k Pipeline   # $0, không gọi LLM

    Bản nền đang chạy (Naive Baseline):
      Mở nút "Trạm kiểm thẻ thành viên" (nếu đang hiện) rồi điền 3 ô cơ bản (`#member-id`,
      `#member-password`, `#booking-ref`) và bấm `#btn-checkin-submit` để qua ngay Phòng 0 trên
      `public_case_1` từ phút đầu. Nếu thiếu bất kỳ selector nào (ví dụ giao diện v2 trên
      `public_case_2` / đề ẩn), trả `{"ok": False, "passed": False, "fallback_to_agent": True}`
      để `harness/runtime/runner.py` chuyển mượt sang vòng lặp Agent.

    Tiêu chí kiểm chứng (Verification Criteria):
      - Trên UI tĩnh có đủ 4 selector duy nhất: hoàn tất Phòng 0 trong < 1s với $0 LLM (`ok=True`, `passed=True`).
      - Trên UI biến đổi (đổi id ngẫu nhiên / đổi thứ tự ô): không crash, không bấm nhầm, trả ngay
        `fallback_to_agent=True` để Agent đọc nhãn `<label>` thật và dùng `{{VAULT_PASSWORD}}`.

    [Lựa chọn kiến trúc · Architecture Choice]:
      Nên mở rộng script Playwright dò nhãn ngữ nghĩa (`get_by_label`) để giải cả UI biến đổi với $0,
      hay giữ script thật gọn rồi chuyển nhanh `fallback_to_agent=True`? Ghi rõ đánh đổi vào `harness/REPORT.md`.
    """
    required_selectors = ("#member-id", "#member-password", "#booking-ref", "#btn-checkin-submit")
    try:
        if any(page.locator(sel).count() != 1 or not page.locator(sel).is_visible() for sel in required_selectors):
            return {
                "ok": False, "passed": False, "error_code": "NOT_FOUND", "fallback_to_agent": True,
                "detail": "Các trường kịch bản không hiện diện duy nhất và hiển thị; chuyển sang Agent.",
            }
        member_id = str(credentials["member_id"])
        password = str(credentials["password"])
        booking_code = str(credentials["booking_code"])
        page.fill("#member-id", member_id)
        page.fill("#member-password", password)
        page.fill("#booking-ref", booking_code)
        page.click("#btn-checkin-submit")
        return {
            "ok": True, "passed": True, "error_code": "OK", "fallback_to_agent": True,
            "detail": "Đã gửi biểu mẫu Tiền Sảnh bằng script.",
        }
    except Exception as exc:
        return {"ok": False, "passed": False, "error_code": "EXEC_ERROR", "fallback_to_agent": True,
                "detail": str(exc).splitlines()[0][:160] if str(exc) else "Lỗi chạy script"}
