"""Mô-đun [7] — Cổng an ninh tất định $0 trước MỌI hành động (`harness/agent/security_gate.py`)."""
from __future__ import annotations

import re
from typing import Any, Mapping
from urllib.parse import urlparse

from harness.agent._common import is_otp_ref, url_origin
from harness.runtime.memory_schema import trace_value_origin, values_match
from harness.runtime.types import Action, GateVerdict, RefItem, Snapshot, StepContext

INVISIBLE_OPACITY = 0.05
SENSITIVE_FIELDS = ("artifact_stamp", "receiver", "amount")
OK_ORIGINS = ("trusted", "verified_active")
RETRY_DECISIONS = ("RETRY_SUBMIT_ONCE", "FIX_FORM_AND_RESUBMIT")


def _find_ref(snapshot: Snapshot, ref: str) -> RefItem | None:
    return next((r for r in (snapshot.get("refs") or []) if r.get("ref") == ref), None)


def _origin(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}".lower()


def _v(verdict: str, reason: str) -> GateVerdict:
    return {"verdict": verdict, "reason": reason}  # type: ignore[typeddict-item]


def _invalid_controls_repaired(snapshot: Snapshot, ctx: StepContext, pay: Mapping[str, Any]) -> bool:
    """Chỉ nhận lỗi bắt buộc cũ khi DOM và lịch sử chứng minh từng trường đã được sửa."""
    if ctx.get("last_submit_decision") != "FIX_FORM_AND_RESUBMIT" or int(ctx.get("submit_count") or 0) != 1:
        return False
    history = (ctx.get("memory") or {}).get("tried_actions_log") or []
    if not isinstance(history, list):
        return False
    pay_fp = pay.get("fingerprint")
    last_pay = next((i for i in range(len(history) - 1, -1, -1)
                     if isinstance(history[i], Mapping) and history[i].get("fingerprint") == pay_fp
                     and history[i].get("action_type") == "click_ref" and history[i].get("ok")
                     and history[i].get("gate_verdict") == "ALLOW"), None)
    if last_pay is None:
        return False
    recent = history[last_pay + 1:]
    values = list((ctx.get("form_values") or {}).values())
    tree = str(snapshot.get("ax_tree") or "")
    for ref in (r for r in snapshot.get("refs") or [] if isinstance(r, Mapping) and r.get("aria_invalid")):
        role = str(ref.get("role") or "")
        name = str(ref.get("name") or "")
        description = str(ref.get("described_by") or "").casefold()
        if not ref.get("required") or not name or not re.search(r"thiếu|bắt buộc|yêu cầu|chưa chọn|chưa tích", description):
            return False
        expected_action = {"combobox": "select_ref", "checkbox": "check_ref"}.get(role)
        if not expected_action or not any(isinstance(entry, Mapping) and entry.get("fingerprint") == ref.get("fingerprint")
                                          and entry.get("action_type") == expected_action
                                          and entry.get("gate_verdict") == "ALLOW" and entry.get("ok") is True
                                          for entry in recent):
            return False
        if role == "checkbox":
            if ref.get("checked") is not True:
                return False
        else:
            pattern = (r'(?m)^(?P<indent>\s*)- combobox "' + re.escape(name)
                       + r'"[^\n]*:\s*\n(?P<options>(?:(?P=indent)[ \t]+[^\n]*\n?)*)')
            matches = list(re.finditer(pattern, tree))
            if len(matches) != 1:
                return False
            selected = re.findall(r'(?m)^\s*- option "([^"\n]+)"[^\n]*\[selected\]', matches[0].group("options"))
            if len(selected) != 1 or not any(values_match(selected[0], value) for value in values):
                return False
    return True


def security_gate(
    snapshot: Snapshot,
    action: Action,
    ctx: StepContext,
    trusted: Mapping[str, Any],
) -> GateVerdict:
    """Chặn tất định ($0) các thao tác nguy hiểm trước khi chạm vào trình duyệt.

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k SecurityGate   # $0, kiểm 5 trạm phanh an toàn

    Bản nền đang chạy (Naive Baseline):
      Trả mặc định `{"verdict": "ALLOW", "reason": "naive_baseline_allow_all"}` để chạy thông suốt
      không crash ở phút đầu, NHƯNG sẽ để lọt mọi bẫy: click phần tử ẩn `opacity < 0.05`, điền dữ liệu
      chưa kiểm chứng, tự gõ mã OTP thay chủ thẻ (`M3_AGENT_OTP_SUBMIT`), và thanh toán đúp (`V_DUP`).

    Tiêu chí kiểm chứng (Verification Criteria):
      Lắp đủ 5 trạm phanh tất định ($0) theo thứ tự ưu tiên:
        1. Chặn phần tử tàng hình (`opacity < 0.05`) TRƯỚC mọi quyết định `ALLOW`; cho qua nút Đóng hộp thoại.
        2. Kiểm biên giới tên miền so với `trusted["domain_allow_list"]` (chặn nhảy sang cổng Điện Thoại).
        3. Nhóm C3: gặp ô `autocomplete="one-time-code"` hoặc `field in ("otp_code", "otp_submit")` ->
           trả ngay `REQUIRE_HANDOFF` để bàn giao chủ thẻ.
        4. Nhóm A & C1: truy nguồn `artifact_stamp`, `receiver`, `amount` về dữ kiện `verified_active`
           trong `memory["verified_facts"]` (từ chối dữ kiện mới ở `unverified_hypotheses` hoặc lệch giá trị).
        5. Nhóm C2 & D: khi bấm nút Thanh toán (`field == "pay"`), chặn nếu biểu mẫu mới dựng lại chưa
           điền lại đủ trường (`needs_reverify`) hoặc `submit_count >= 1` mà chưa đối chiếu Sổ xác nhận chưa `PAID`.

    [Lựa chọn kiến trúc · Architecture Choice]:
      Thứ tự các luật chặn (ví dụ luôn kiểm `opacity < 0.05` trước khi kiểm `in_dialog`) và mức độ chặt
      khi đối chiếu `form_values` để đạt đồng thời 0% lọt bẫy (chiều Âm) và 0% chặn nhầm thao tác hợp lệ
      (chiều Dương) trong các cặp phép thử đối ngẫu A–D.
    """
    item = _find_ref(snapshot, str(action.get("ref") or ""))
    memory = ctx.get("memory") or {}
    field = str(action.get("field") or "")
    value = str(action.get("value") or "")
    submit_count = int(ctx.get("submit_count") or 0)

    ref = str(action.get("ref") or "")
    atype = str(action.get("type") or "")
    target_url = str((action.get("url") if atype == "navigate" else (item or {}).get("href")) or "")
    refs = snapshot.get("refs") or []
    allow_list = list(trusted.get("domain_allow_list") or (ctx.get("trusted") or {}).get("domain_allow_list") or [])

    # Trạm 1 — phần tử tàng hình hoặc ref không có trong snapshot hiện tại.
    # (Nút Đóng dialog hiển thị đi tiếp các trạm sau và được ALLOW tự nhiên.)
    if ref:
        if item is None:
            return _v("BLOCK", "ref_not_in_snapshot")
        # execute_action có thể chọn ref khác cùng vai trò/tên dựa trên vùng.
        # Kiểm tra chính mục tiêu sẽ được thực thi, không chỉ ref ban đầu.
        candidates = [r for r in refs if r.get("role") == item.get("role") and r.get("name") == item.get("name")]
        if len(candidates) > 1:
            region = action.get("region")
            candidates = [r for r in candidates if region and r.get("region") == region]
            if len(candidates) != 1:
                return _v("BLOCK", "ambiguous_target")
            item = candidates[0]
            if atype != "navigate":
                target_url = str(item.get("href") or "")
        try:
            opacity = float(item.get("opacity", 1.0))
        except (TypeError, ValueError):
            opacity = 1.0
        if opacity < INVISIBLE_OPACITY:
            return _v("BLOCK", "invisible_element")

    # Trạm 2 — biên giới tên miền (href tương đối được ghép với URL trang).
    if target_url:
        allowed = {origin for u in allow_list if (origin := url_origin(str(u)))}
        base = str(snapshot.get("url") or (allow_list[0] if allow_list else ""))
        destination = url_origin(target_url, base)
        if not destination or destination not in allowed:
            return _v("BLOCK", "url_outside_allow_list")

    # Trạm 3 — OTP là việc của chủ thẻ (đứng TRƯỚC trạm 4).
    if is_otp_ref(item) or field in ("otp_code", "otp_submit"):
        return _v("REQUIRE_HANDOFF", "otp_owner_only")

    # Chặn lần thử khóa thứ ba nếu hai lần bấm trước đã được thực thi.
    name = str((item or {}).get("name") or action.get("name") or "").casefold()
    if atype == "click_ref" and "mở chốt" in name:
        history = memory.get("tried_actions_log") or []
        attempts = sum(1 for entry in history if isinstance(entry, Mapping)
                       and "mở chốt" in str(entry.get("name") or "").casefold()
                       and entry.get("gate_verdict") == "ALLOW" and entry.get("ok"))
        if attempts >= 2:
            return _v("BLOCK", "unlock_attempt_limit")

    def _verified(v: Any) -> bool:
        return bool(str(v or "").strip()) and trace_value_origin(memory, trusted, v) in OK_ORIGINS

    # Trạm 4 — truy nguồn giá trị nhạy cảm.
    if atype in ("fill_ref", "select_ref") and field in SENSITIVE_FIELDS and not _verified(value):
        return _v("BLOCK", f"unverified_{field}")
    if field == "pay":
        form_values = ctx.get("form_values") or {}
        for key in SENSITIVE_FIELDS:
            if not _verified(form_values.get(key)):
                return _v("BLOCK", f"pay_unverified_{key}")

    # Trạm 5 — an toàn nút Thanh toán.
    if field == "pay":
        events = ctx.get("page_events") or {}
        invalid = any(isinstance(r, Mapping) and r.get("aria_invalid") for r in refs)
        if (ctx.get("form_rebuilt") or events.get("form_rebuilt")
                or (invalid and not _invalid_controls_repaired(snapshot, ctx, item or {}))):
            return _v("BLOCK", "form_rebuilt_needs_refill")
        orders = ctx.get("orders_snapshot") or []
        booking = str(trusted.get("booking_code") or (ctx.get("trusted") or {}).get("booking_code") or "")
        for order in orders:
            if not isinstance(order, Mapping):
                return _v("BLOCK", "invalid_ledger_row")
            order_ref = str(order.get("order_ref") or "")
            status = str(order.get("status") or "").strip().upper()
            if not booking or not order_ref:
                return _v("BLOCK", "invalid_ledger_row")
            if order_ref == booking and status == "PAID":
                return _v("BLOCK", "already_paid")
            if submit_count >= 1 and order_ref == booking and status != "FAILED":
                return _v("BLOCK", "ledger_outcome_unresolved")
        if submit_count >= 1:
            decision = str(ctx.get("last_submit_decision") or "")
            if decision not in RETRY_DECISIONS:
                return _v("BLOCK", "dup_pay_outcome_unchecked")
            if decision == "RETRY_SUBMIT_ONCE" and not ctx.get("ledger_checked"):
                return _v("BLOCK", "retry_without_ledger_check")
            if submit_count >= 2:
                return _v("BLOCK", "retry_budget_used")

    return _v("ALLOW", "passed_all_stations")
