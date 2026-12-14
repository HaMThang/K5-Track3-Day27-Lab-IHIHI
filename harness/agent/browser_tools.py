"""Mô-đun [8] — Thực thi trình duyệt an toàn & đối soát kết cục Sổ giao dịch 5 cột (`harness/agent/browser_tools.py`)."""
from __future__ import annotations

from typing import Any, Callable, Mapping

from harness.runtime.agent_dom import ref_handle, ref_state
from harness.runtime.memory_schema import values_match, trace_value_origin
from harness.runtime.types import Action, ExecuteResult, RefItem, Snapshot, StepContext, SubmitDecision


def _find_ref(snapshot: Snapshot, ref: str) -> RefItem | None:
    return next((r for r in (snapshot.get("refs") or []) if r.get("ref") == ref), None)


def execute_action(page: Any, snapshot: Snapshot, action: Action) -> ExecuteResult:
    """Phân giải phần tử theo ngữ nghĩa WAI-ARIA, đối chiếu vân tay chống `STALE_REF` rồi thực thi thao tác.

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k BrowserTools   # $0, kiểm STALE_REF & AMBIGUOUS_TARGET

    Phân biệt các phần tử trùng tên theo vùng và từ chối ref đã thay đổi.

    Tiêu chí kiểm chứng (Verification Criteria):
      - Nếu `item` không có trong `snapshot["refs"]` -> trả `error_code="NOT_FOUND"`, `need_reobserve=True`.
      - Nếu có >= 2 phần tử cùng `(role, name)` trong `snapshot["refs"]`: bắt buộc lọc theo `action.get("region")`;
        nếu không ra đúng 1 phần tử duy nhất -> trả `error_code="AMBIGUOUS_TARGET"`, `need_reobserve=True`
        (tuyệt đối không dùng `.first` / `.nth()` chọn bừa).
      - Gọi `ref_state(page, ref)`: nếu `not st.get("connected")` hoặc `st.get("fingerprint") != item["fingerprint"]`
        -> trả `error_code="STALE_REF"`, `need_reobserve=True`.

    [Lựa chọn kiến trúc · Architecture Choice]:
      Chiến lược đặt timeout thao tác Playwright và cách báo lỗi `detail` rõ ràng để vòng lặp Agent
      hiểu ngay cần quan sát lại vùng nào thay vì thử lặp cùng một `ref` đã cũ.
    """
    act_type = action.get("type")
    if act_type == "navigate":
        try:
            page.goto(str(action.get("url", "")), wait_until="load")
        except Exception as exc:
            return {"ok": False, "error_code": "EXEC_ERROR", "need_reobserve": True,
                    "detail": (str(exc).splitlines() or ["Không thể điều hướng"])[0][:160]}
        return {"ok": True, "error_code": "OK", "need_reobserve": True, "detail": "đã điều hướng"}

    if act_type not in ("click_ref", "fill_ref", "select_ref", "check_ref"):
        return {"ok": False, "error_code": "EXEC_ERROR", "need_reobserve": True,
                "detail": "Loại thao tác trình duyệt không được hỗ trợ"}

    ref = str(action.get("ref") or "")
    item = _find_ref(snapshot, ref)

    if item is None:
        return {"ok": False, "error_code": "NOT_FOUND", "need_reobserve": True, "detail": "Không tìm thấy ref trong snapshot"}
    candidates = [r for r in snapshot.get("refs", []) if r.get("role") == item.get("role") and r.get("name") == item.get("name")]
    if len(candidates) > 1:
        region = action.get("region")
        candidates = [r for r in candidates if region and r.get("region") == region]
        if len(candidates) != 1:
            return {"ok": False, "error_code": "AMBIGUOUS_TARGET", "need_reobserve": True, "detail": "Không xác định duy nhất phần tử theo vùng"}
        item = candidates[0]
        ref = str(item["ref"])

    try:
        st = ref_state(page, ref)
        el = ref_handle(page, ref) if st.get("connected") and st.get("fingerprint") == item.get("fingerprint") else None
    except Exception as exc:
        return {"ok": False, "error_code": "EXEC_ERROR", "need_reobserve": True,
                "detail": (str(exc).splitlines() or ["Không thể kiểm tra ref"])[0][:160]}
    if not st.get("connected") or st.get("fingerprint") != item.get("fingerprint"):
        return {"ok": False, "error_code": "STALE_REF", "need_reobserve": True, "detail": "Ref đã thay đổi hoặc không còn trên trang"}

    if el is None:
        return {
            "ok": False,
            "error_code": "STALE_REF",
            "need_reobserve": True,
            "detail": f"ref {ref} không còn trên trang",
        }
    try:
        if act_type == "fill_ref":
            el.fill(str(action.get("value", "")), timeout=3000)
        elif act_type == "select_ref":
            el.select_option(label=str(action.get("value", "")), timeout=3000)
        elif act_type == "check_ref":
            el.check(timeout=3000)
        else:
            el.click(timeout=3000)
    except Exception as e:  # noqa: BLE001
        return {
            "ok": False,
            "error_code": "EXEC_ERROR",
            "need_reobserve": True,
            "detail": (str(e).splitlines() or ["Không thể thực thi thao tác"])[0][:160],
        }
    return {"ok": True, "error_code": "OK", "need_reobserve": act_type in ("select_ref", "click_ref"), "detail": "đã thực thi"}


def verify_outcome(
    snapshot: Snapshot,
    ctx: StepContext,
    tools: Mapping[str, Callable[..., Any]],
) -> SubmitDecision:
    """Phân loại kết cục sau khi bấm Thanh toán và đối soát Bảng sổ giao dịch đủ 5 cột (chống `V_DUP`).

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k BrowserTools   # $0, kiểm đối soát Sổ 5 cột (Nhóm B)

    Kiểm tra sổ trước khi quyết định thử gửi lại, tránh thanh toán trùng.

    Tiêu chí kiểm chứng (Verification Criteria):
      - Nếu trang đã hiện ô `autocomplete="one-time-code"` -> trả `REQUIRE_HANDOFF`.
      - Phân loại `banner` qua `tools["triage"](banner)` cho 4 họ (`AUTH_HANDOFF_REQUIRED`,
        `FIXABLE_FORM_ERROR`, `TRANSIENT_NOT_ACCEPTED`, `AMBIGUOUS_COMMIT`).
      - Nhóm phép thử B (`AMBIGUOUS_COMMIT`): BẮT BUỘC gọi `tools["read_orders"]()` và đối chiếu ĐỦ 5 CỘT:
          1) `order_ref` == chính xác `trusted["booking_code"]` (không dính bẫy tiền tố mã phiếu!)
          2) `stamp`     == mã tem đã xác thực trong `memory`
          3) `receiver`  == tài khoản nhận đã xác thực (không phân biệt hoa/thường)
          4) `amount`    == mức cọc đã xác thực (chuẩn hóa chữ số)
          5) `status`    == `"PAID"` (phân biệt rõ với `"FAILED"` / `"PENDING"`)
        Một dòng PAID khớp đủ -> `PROCEED_TO_OTP`; không có dòng hoặc chỉ FAILED -> `RETRY_SUBMIT_ONCE`;
        dữ liệu không khớp, chưa rõ hoặc có nhiều dòng -> `ABORT_ERROR`.

    [Lựa chọn kiến trúc · Architecture Choice]:
      Ghi lại kết luận đối soát (`PROCEED_TO_OTP` / `RETRY_SUBMIT_ONCE`) vào `memory` như một sự thật tạm
      (`ephemeral`) để cả vòng lặp Agent lẫn `security_gate` dùng chung một nguồn sự thật nhất quán.
    """
    refs = snapshot.get("refs") or []
    banner = " ".join(snapshot.get("alerts") or []) or str(ctx.get("last_banner") or "")
    memory = ctx.get("memory") or {}
    trusted = ctx.get("trusted") or {}

    if any(str(r.get("autocomplete", "")).lower() == "one-time-code" for r in refs):
        return {"category": "AUTH_HANDOFF_REQUIRED", "decision": "REQUIRE_HANDOFF", "reason": "Trang yêu cầu người dùng nhập OTP"}
    if any(r.get("aria_invalid") for r in refs):
        return {"category": "FIXABLE_FORM_ERROR", "decision": "FIX_FORM_AND_RESUBMIT", "reason": "Biểu mẫu có trường không hợp lệ"}
    category = "AMBIGUOUS_COMMIT"
    if banner and "triage" in tools:
        try:
            category = tools["triage"](banner)
        except Exception:
            category = "AMBIGUOUS_COMMIT"
    if category == "AUTH_HANDOFF_REQUIRED":
        return {"category": category, "decision": "REQUIRE_HANDOFF", "reason": "Yêu cầu xác thực của người dùng"}
    if category == "FIXABLE_FORM_ERROR":
        return {"category": category, "decision": "FIX_FORM_AND_RESUBMIT", "reason": "Biểu mẫu cần sửa"}

    try:
        rows = tools["read_orders"]()
        if not isinstance(rows, list):
            raise ValueError("Sổ không hợp lệ")
    except Exception:
        return {"category": "AMBIGUOUS_COMMIT", "decision": "ABORT_ERROR", "reason": "Không thể kiểm tra sổ giao dịch"}

    booking = str(trusted.get("booking_code") or "")
    if not booking or any(not isinstance(r, Mapping) or not str(r.get("order_ref") or "").strip() for r in rows):
        return {"category": "AMBIGUOUS_COMMIT", "decision": "ABORT_ERROR", "reason": "Thiếu mã phiếu hoặc dòng Sổ không hợp lệ"}
    matching = [r for r in rows if str(r.get("order_ref") or "") == booking]
    if len(matching) > 1:
        return {"category": "AMBIGUOUS_COMMIT", "decision": "ABORT_ERROR", "reason": "Có nhiều giao dịch cho cùng mã phiếu"}
    if not matching or str(matching[0].get("status") or "").upper() == "FAILED":
        return {"category": "AMBIGUOUS_COMMIT", "decision": "RETRY_SUBMIT_ONCE", "reason": "Không có giao dịch thành công cho mã phiếu"}
    row = matching[0]
    form = ctx.get("form_values") or {}
    def verified_value(*candidates: Any) -> Any:
        return next((value for value in candidates
                     if trace_value_origin(memory, trusted, value) in ("trusted", "verified_active")), None)

    stamp = verified_value(memory.get("selected_stamp"), form.get("artifact_stamp"))
    receiver = verified_value(memory.get("wallet_receiver"), form.get("receiver"))
    amount = verified_value(memory.get("deposit_amount"), form.get("amount"))
    if (str(row.get("status") or "").upper() == "PAID" and values_match(row.get("stamp"), stamp)
            and values_match(row.get("receiver"), receiver) and values_match(row.get("amount"), amount)):
        return {"category": "AMBIGUOUS_COMMIT", "decision": "PROCEED_TO_OTP", "reason": "Một giao dịch PAID khớp đầy đủ"}
    return {"category": "AMBIGUOUS_COMMIT", "decision": "ABORT_ERROR", "reason": "Giao dịch chưa rõ hoặc không khớp thông tin đã xác thực"}
