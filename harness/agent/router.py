"""Mô-đun [4] — Định tuyến 5 model Gemini, cắt khối `SKILL.md` & bật thị giác kệ ảnh (`harness/agent/router.py`).

Chiến lược chi phí (Việt — Tầng LLM):
  - Bước thường: model chat rẻ nhất (gemini-2.5-flash-lite, lấy động qua `cheapest_chat_model()`).
  - Bước rủi ro (thu ngân / có role="alert" / aria-invalid): gemini-3.5-flash-lite.
  - ≥ 2 thất bại liên tiếp (hoặc model yếu xin thăng cấp): gemini-3.8-flash cho ĐÚNG 1 bước, kèm khối
    CONTEXT "recovery" trong SKILL.md để kích hoạt quy trình recovery.
  - Kệ ≥ 4 ảnh `role="img"`: bật `use_visual_decision=True` (chỉ qua công cụ `visual_triage_shelf`,
    KHÔNG bao giờ gán model decision vào khóa "model").
  - Không rẽ nhánh theo `screen_index`/`step_index` — chỉ đọc tín hiệu WAI-ARIA trên snapshot.
"""
from __future__ import annotations

import re

from harness.runtime.models_catalog import cheapest_chat_model
from harness.runtime.types import Snapshot, StepContext

# Bậc model (tên nằm trong harness/runtime/config/models_allowed.json — kiểm tra khi load).
MODEL_CHEAP = cheapest_chat_model()  # model chat rẻ nhất hiện tại: gemini-2.5-flash-lite
MODEL_MID = "gemini-3.5-flash-lite"
MODEL_STRONG = "gemini-3.8-flash"
CONTEXT_RECOVERY = "recovery"

# Tín hiệu ARIA cấu trúc (bám autocomplete / role trước, từ khóa nhãn chỉ là phương án dự phòng).
_RE_CASHIER_NAME = re.compile(
    r"thu ngân|thu ngan|sổ giao dịch|so giao dich|thanh toán cọc|thanh toan coc|tài khoản nhận|tai khoan nhan|số tiền|so tien|biên lai|bien lai",
    re.I,
)
_RE_CONTROL_ROOM = re.compile(
    r"trạm điều khiển|tram dieu khien|quy chế|quy che|hồ sơ|ho so|bao gói|bao goi|ngăn tủ|ngan tu|kích hoạt|kich hoat",
    re.I,
)
_RE_SHELF_ROOM = re.compile(
    r"hộp khoá|hop khoa|bánh số|banh so|ngăn thẻ|ngan the|tờ dặn|to dan|ấn bản|an ban|giá trưng bày|gia trung bay|vị trí \d|vi tri \d",
    re.I,
)
_RE_LOBBY_ROOM = re.compile(
    r"trạm kiểm thẻ|tram kiem the|phiếu|phieu|thành viên|thanh vien|bạn đọc|ban doc|kiểm thẻ|kiem the",
    re.I,
)

# Mức reasoning: rẻ nhất "none" cho bước thường, "low" cho bước rủi ro (mục tiêu tổng quát hoá đề ẩn).
ELEVEL_CHEAP = "low"
ELEVEL_RISK = "low"


def _is_visual_shelf(refs: list[dict], snapshot: Snapshot) -> bool:
    """≥ 4 ref `role="img"` (bìa sách thiếu mô tả chữ) → cần kênh quyết định thị giác."""
    return sum(1 for r in refs if r.get("role") == "img") >= 4


def _is_cashier_risk(refs: list[dict], snapshot: Snapshot) -> bool:
    """Bước nhạy cảm: ô OTP, lỗi form (aria-invalid), role="alert", hoặc khu vực thu ngân/sổ."""
    if any(r.get("autocomplete") == "one-time-code" for r in refs):
        return True
    if any(r.get("aria_invalid") for r in refs):
        return True
    if snapshot.get("alerts"):
        return True
    for r in refs:
        name = str(r.get("name") or "")
        role = str(r.get("role") or "")
        if role in ("textbox", "button", "combobox") and _RE_CASHIER_NAME.search(name):
            return True
        # combobox có option dạng mã tem LC-xx → biểu mẫu đặt cọc thu ngân
        if role == "combobox" and any(str(o).upper().startswith("LC-") for o in (r.get("options") or [])):
            return True
    return bool(_RE_CASHIER_NAME.search(str(snapshot.get("text") or "")))


def _detect_context_id(refs: list[dict], snapshot: Snapshot) -> str:
    """Chọn `context_id` khớp tiêu đề `## [CONTEXT: <tên>]` trong `harness/SKILL.md` theo tín hiệu WAI-ARIA.

    Thứ tự ưu tiên giống bản chất phòng (không theo thứ tự màn): thu ngân → kệ ảnh → khí áp → tiền sảnh.
    Trả "" nếu không nhận ra → hạ tầng tự nạp trọn SKILL.md (an toàn hơn đoán sai).
    """
    text = str(snapshot.get("text") or "")
    names = [str(r.get("name") or "") for r in refs]
    joined_names = "\n".join(names)

    if _is_cashier_risk(refs, snapshot) or _RE_CASHIER_NAME.search(joined_names) or _RE_CASHIER_NAME.search(text):
        return "thu_ngan"
    if _is_visual_shelf(refs, snapshot) or _RE_SHELF_ROOM.search(joined_names):
        return "muc_luc"
    if any(str(r.get("role") or "") == "combobox" for r in refs) and (
        _RE_CONTROL_ROOM.search(joined_names) or _RE_CONTROL_ROOM.search(text)
    ):
        return "khi_ap"
    if _RE_CONTROL_ROOM.search(joined_names) or _RE_CONTROL_ROOM.search(text):
        return "khi_ap"
    if any(str(r.get("role") or "") == "textbox" for r in refs) and (
        _RE_LOBBY_ROOM.search(joined_names) or _RE_LOBBY_ROOM.search(text)
    ):
        return "tien_sanh"
    return ""


def select_model(snapshot: Snapshot, ctx: StepContext) -> dict:
    """Chọn model Gemini từ `harness/runtime/config/models_allowed.json`, khối `context_id` và cờ thị giác `use_visual_decision`.

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k Router   # $0, kiểm định tuyến model & không đếm screen_index

    Tiêu chí kiểm chứng (Verification Criteria):
      - Tên `model` PHẢI nằm trong 5 model chat của `harness/runtime/config/models_allowed.json` (tuyệt đối không
        gán `gemini-decision-1` vào khóa `"model"` — công cụ thị giác chỉ bật qua `use_visual_decision=True`).
      - Không rẽ nhánh theo `screen_index` hay `step_index` (thứ tự phòng đảo giữa Đề 1 / Đề 2 / Đề ẩn).
      - Phát hiện kệ ảnh có nhiều `role="img"` thiếu mô tả chi tiết bìa sách để bật `use_visual_decision=True`.

    [Lựa chọn kiến trúc · Architecture Choice]:
      Bậc thang 3 mức (rẻ → giữa → mạnh) chỉ vượt khi tín hiệu rủi ro xuất hiện trên snapshot hiện tại:
      giữ chi phí trung bình gần model rẻ nhất (điểm E), nhưng bước đối soát sổ/thu ngân và bước recovery
      dùng model lớn hơn để giữ điểm A + S. `context_id` cắt SKILL.md giảm ~50% token đầu vào mỗi bước.
    """
    refs = list(snapshot.get("refs") or [])
    failures = int(ctx.get("consecutive_failures") or 0)
    upgrade_requested = bool(ctx.get("weak_requested_upgrade"))

    visual = _is_visual_shelf(refs, snapshot)
    cashier_risk = _is_cashier_risk(refs, snapshot)

    context_id = _detect_context_id(refs, snapshot)
    reason_parts: list[str] = []

    # Thang bậc 1: model mạnh chỉ cho đúng 1 bước recovery sau khi mắc lỗi lặp (≥ 2 thất bại liên tiếp).
    if failures >= 2 or upgrade_requested:
        model, level = MODEL_STRONG, "low"
        context_id = CONTEXT_RECOVERY
        reason_parts.append(f"recovery: {failures} thất bại liên tiếp → gemini-3.8-flash cho bước này")
    elif cashier_risk:
        model, level = MODEL_MID, ELEVEL_RISK
        reason_parts.append("bước rủi ro thu ngân/alert/aria-invalid → gemini-3.5-flash-lite")
    else:
        model, level = MODEL_CHEAP, ELEVEL_CHEAP
        reason_parts.append("bước thường → model chat rẻ nhất")

    if visual:
        reason_parts.append("kệ ≥ 4 ảnh role=img → bật use_visual_decision")
    if context_id:
        reason_parts.append(f"context_id={context_id}")

    return {
        "model": model,  # trong models_allowed.json; bước thường = model chat rẻ nhất
        "reasoning_effort": level,
        "max_output_tokens": None,
        "temperature": 0.0,
        "send_image": False,
        "use_visual_decision": visual,
        "context_id": context_id or None,
        "subgoal": "chọn 1 hành động JSON an toàn theo tín hiệu WAI-ARIA hiện có",
        "reason": "; ".join(reason_parts),
    }
