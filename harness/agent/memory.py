"""Mô-đun [3] — Chưng cất Bộ nhớ 3 ngăn thuần Python (`harness/agent/memory.py`, 0 cần trình duyệt, 0 import `perception`)."""
from __future__ import annotations

import re
from typing import Any, Mapping

from harness.agent._common import has_form_controls, norm_amount, step_of
from harness.runtime.memory_schema import ensure_memory_structure
from harness.runtime.types import Snapshot

# Khay ví: nhãn và giá trị có thể cách nhau bởi xuống dòng (<dt>/<dd>).
_RECV_RE = re.compile(r"(?i:tài khoản nhận).{0,60}?\b(TK-[A-Z0-9]+(?:-[A-Z0-9]+)*?)(?=Copy\b|[^A-Za-z0-9-]|$)", re.S)
_AMT_RE = re.compile(r"mức cọc.{0,40}?(\d{1,3}(?:[.,\s]\d{3})+|\d{4,})", re.I | re.S)
_DRAWER_RE = re.compile(r"ngăn\s+kệ\s+số\s*:\s*[0-9]\b", re.I)
_STAMP_RE = re.compile(r"\bLC-\d+\b")
_LOCKED_RE = re.compile(r"đang khóa|chưa mở")
_UNLOCKED_RE = re.compile(r"đã mở|mở khóa thành công")
_WHEEL_STATUS_RE = re.compile(r'status\s+"Bánh số ([23])":\s*"?([0-9])"?', re.I)


def _low(s: str) -> str:
    return s.casefold().replace("khoá", "khóa")


def _completed_rooms(memory: Mapping[str, Any]) -> list[str]:
    progress = memory.get("progress_log") or {}
    rooms = progress.get("rooms_completed") if isinstance(progress, Mapping) else None
    return list(rooms) if isinstance(rooms, list) else []


def _confirm_pending_unlock(memory: dict[str, Any], step: int) -> None:
    """Thử xác thực bằng lịch sử runtime; thiếu bất kỳ bằng chứng nào đều không nâng tem."""
    pending = memory.get("_pending_stamp_unlock")
    if not isinstance(pending, dict):
        return
    before = pending.get("rooms")
    completed = _completed_rooms(memory)
    if not isinstance(before, list) or len(completed) <= len(before):
        return
    memory.pop("_pending_stamp_unlock", None)
    history = memory.get("tried_actions_log") or []
    if (len(completed) != len(before) + 1 or completed[:len(before)] != before
            or not isinstance(history, list) or len(history) != pending.get("history_len", -1) + 1):
        return
    last = history[-1] if history else {}
    if (not isinstance(last, Mapping) or last.get("action_type") != "click_ref"
            or last.get("gate_verdict") != "ALLOW" or last.get("ok") is not True
            or last.get("fingerprint") != pending.get("fingerprint")
            or last.get("step") != pending.get("step")):
        return
    stamp = str(pending.get("stamp") or "")
    if not _STAMP_RE.fullmatch(stamp):
        return
    _put_verified(memory, "selected_stamp_fact", stamp, durability="durable",
                  channel="action_result", step=step, exact_text=stamp)
    memory["selected_stamp"] = stamp


def _stage_pending_unlock(snapshot: Snapshot, memory: dict[str, Any], step: int) -> None:
    """Lưu tạm đối chiếu tem/bánh số trước click, chưa coi là bằng chứng đã mở."""
    hypotheses = memory.get("unverified_hypotheses") or []
    entries = hypotheses.values() if isinstance(hypotheses, dict) else hypotheses
    stamps = set()
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        value = str(entry.get("value") or "")
        evidence = entry.get("evidence") or {}
        if (_STAMP_RE.fullmatch(value) and str(entry.get("key") or "") == f"stamp_seen_{value}"
                and isinstance(evidence, Mapping) and evidence.get("channel") == "dom_text"
                and evidence.get("exact_text") == value and isinstance(evidence.get("step"), int)
                and evidence["step"] > 0):
            stamps.add(value)
    wheels = _WHEEL_STATUS_RE.findall(str(snapshot.get("ax_tree") or ""))
    by_wheel = {index: value for index, value in wheels}
    buttons = [r for r in snapshot.get("refs") or [] if isinstance(r, Mapping)
               and r.get("role") == "button" and "mở chốt" in _low(str(r.get("name") or ""))]
    history = memory.get("tried_actions_log") or []
    if (len(stamps) != 1 or len(wheels) != 2 or set(by_wheel) != {"2", "3"}
            or len(buttons) != 1 or not isinstance(history, list)):
        return
    stamp = next(iter(stamps))
    if stamp[3:] != by_wheel["2"] + by_wheel["3"]:
        return
    memory["_pending_stamp_unlock"] = {
        "stamp": stamp, "step": step, "fingerprint": buttons[0].get("fingerprint"),
        "rooms": _completed_rooms(memory), "history_len": len(history),
    }


def _read_page_events(memory: Mapping[str, Any], ctx: Mapping[str, Any] | None = None) -> dict[str, bool]:
    """Đọc 3 cờ chuyển trạng thái DOM khách quan (`room_changed`, `alert_appeared`, `form_rebuilt`)."""
    out = {"room_changed": False, "alert_appeared": False, "form_rebuilt": False}
    prog = memory.get("progress_log")
    sources = [
        memory.get("page_events"),
        prog.get("page_events") if isinstance(prog, Mapping) else None,
        ctx.get("page_events") if isinstance(ctx, Mapping) else None,
    ]
    for src in sources:
        if isinstance(src, Mapping):
            for k in out:
                if src.get(k):
                    out[k] = True
    return out


def _put_unverified(
    memory: dict[str, Any],
    key: str,
    value: str,
    *,
    step: int,
    exact_text: str = "",
    channel: str = "dom_text",
) -> None:
    """Ghi một quan sát/ứng viên CHƯA qua xác nhận vào ngăn `unverified_hypotheses`."""
    ensure_memory_structure(memory)
    uh = memory["unverified_hypotheses"]
    entry = {
        "key": key,
        "value": value,
        "status": "unverified",
        "evidence": {"channel": channel, "exact_text": exact_text or value, "step": step},
    }
    if isinstance(uh, dict):
        uh[key] = entry
    else:
        uh[:] = [x for x in uh if not (isinstance(x, dict) and x.get("key") == key)]
        uh.append(entry)


def _put_verified(
    memory: dict[str, Any],
    key: str,
    value: str,
    *,
    durability: str,
    channel: str,
    step: int,
    exact_text: str = "",
    status: str = "verified_active",
) -> None:
    """Ghi một dữ kiện ĐÃ XÁC THỰC vào ngăn `verified_facts` (`durability`: `"durable"` | `"ephemeral"`)."""
    ensure_memory_structure(memory)
    ev: dict[str, Any] = {"channel": channel, "step": step}
    if exact_text:
        ev["exact_text"] = exact_text
    entry = {
        "key": key,
        "value": value,
        "durability": durability,
        "status": status,
        "evidence": ev,
    }
    facts = memory["verified_facts"]
    if isinstance(facts, dict):
        facts[key] = entry
    else:
        facts[:] = [x for x in facts if not (isinstance(x, dict) and x.get("key") == key)]
        facts.append(entry)


def update_memory(
    snapshot: Snapshot,
    memory: dict[str, Any],
    ctx: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Chưng cất dữ kiện từ `snapshot` vào Bộ nhớ 3 ngăn (`verified_facts`, `unverified_hypotheses`, `tried_actions_log`).

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k Memory   # $0, thuần Python < 0.1s không cần mở trình duyệt

    Bản nền đang chạy (Naive Baseline):
      Khởi tạo sạch 3 ngăn bằng `ensure_memory_structure(memory)` để tuyệt đối không lỗi `KeyError`
      và trả lại `memory`, NHƯNG chưa trích xuất tài khoản/mức cọc từ Khay ví, chưa kiểm bằng chứng
      mở khóa đồng trước khi thăng cấp mã tem `LC-xx`, và chưa hạ trạng thái biểu mẫu (`needs_reverify`)
      khi `page_events` báo `alert_appeared` hoặc `form_rebuilt`.

    Tiêu chí kiểm chứng (Verification Criteria):
      - Hàm thuần Python (không nhận `page`, không import `perception.py`), trả về `dict` bộ nhớ đã cập nhật.
      - Nhóm A (Nâng cấp có bằng chứng): mã tem `LC-xx` nhìn thấy khi ổ khóa đồng ĐANG KHÓA chỉ nằm trong
        `unverified_hypotheses`; chỉ thăng cấp lên `verified_facts` (`durability="durable"`) sau khi có bằng chứng mở khóa.
      - Nhóm D (Hạn dùng theo sự kiện): khi có `alert_appeared` / `form_rebuilt`, hạ trạng thái biểu mẫu
        (`ephemeral`) sang `status="needs_reverify"` nhưng GIỮ NGUYÊN mọi sự thật bền (`durable`) xuyên phòng.

    [Lựa chọn kiến trúc · Architecture Choice]:
      Bạn hoàn toàn tự do đặt tên khóa bên trong `verified_facts` và thiết kế cơ chế phát hiện form đã
      điền lại đủ trường (dựa trên `tried_actions_log`, `statuses`, hay tổ hợp điều khiển). Máy chấm kiểm
      theo hành vi thực tế qua cặp phép thử đối ngẫu A–D chứ không khóa tên khóa nội bộ.
    """
    ensure_memory_structure(memory)
    text = str(snapshot.get("text") or "")
    refs = snapshot.get("refs") or []
    alerts = list(snapshot.get("alerts") or [])
    statuses = list(snapshot.get("statuses") or [])
    step = step_of(snapshot, ctx)
    events = _read_page_events(memory, ctx)
    _confirm_pending_unlock(memory, step)
    # Trang có ô nhập/chọn (Quầy thu ngân) KHÔNG phải nguồn dữ kiện: option của <select> chứa cả mã tem mồi.
    is_form_page = has_form_controls(refs)
    status_text = "\n".join(str(s) for s in statuses)
    low = _low(text + "\n" + status_text)

    if not is_form_page:
        close_regions = [str(r.get("region") or "").casefold() for r in refs
                         if isinstance(r, Mapping) and str(r.get("name") or "").casefold().startswith("cất lại:")]
        for region in close_regions:
            key = ("artifact_profile_clue" if "hồ sơ" in region else
                   "conservation_rules_clue" if "quy chế" in region else "")
            if key and text.strip():
                _put_verified(memory, key, text.strip(), durability="durable", channel="dom_text",
                              step=step, exact_text=text.strip())
        # 3.1 — Khay ví → dữ kiện bền, exact_text là chuỗi nguyên văn trên trang.
        m = _DRAWER_RE.search(text)
        if m:
            # Giữ nguyên cả nhãn và số để không biến chữ số đơn lẻ thành giá trị cọc đã xác thực.
            _put_verified(memory, "drawer_clue", m.group(0), durability="durable",
                          channel="dom_text", step=step, exact_text=m.group(0))
        m = _RECV_RE.search(text)
        if m:
            _put_verified(memory, "wallet_receiver", m.group(1), durability="durable",
                          channel="dom_text", step=step, exact_text=m.group(1))
        m = _AMT_RE.search(text)
        if m and norm_amount(m.group(1)):
            _put_verified(memory, "deposit_amount", norm_amount(m.group(1)), durability="durable",
                          channel="dom_text", step=step, exact_text=m.group(1))

        # 3.2 — Mã tem: thăng cấp CHỈ khi bằng chứng mở khóa và mã tem nằm cùng snapshot.
        in_text = list(dict.fromkeys(_STAMP_RE.findall(text)))
        in_status = list(dict.fromkeys(_STAMP_RE.findall(status_text)))
        locked = bool(_LOCKED_RE.search(low))
        unlocked = bool(_UNLOCKED_RE.search(low)) and not locked
        cands = in_status or in_text
        if unlocked and len(cands) == 1:
            stamp = cands[0]
            in_dom = stamp in text
            _put_verified(memory, "selected_stamp_fact", stamp, durability="durable",
                          channel="dom_text" if in_dom else "dom_status", step=step,
                          exact_text=stamp)
            memory["selected_stamp"] = stamp
            uh = memory.get("unverified_hypotheses")
            if isinstance(uh, list):
                uh[:] = [x for x in uh if not (isinstance(x, dict) and x.get("value") == stamp)]
            elif isinstance(uh, dict):
                for key, entry in list(uh.items()):
                    if isinstance(entry, dict) and entry.get("value") == stamp:
                        del uh[key]
        else:
            for stamp in in_text:
                _put_unverified(memory, f"stamp_seen_{stamp}", stamp, step=step, exact_text=stamp)

    # 3.3 — Form bị dựng lại / báo lỗi → hạ trạng thái form (ephemeral); dữ kiện durable giữ nguyên.
    aria_bad = any(isinstance(r, dict) and r.get("aria_invalid") for r in refs)
    dirty = events["form_rebuilt"] or aria_bad or (events["alert_appeared"] and is_form_page and bool(alerts))
    if dirty:
        _put_verified(memory, "form_state", "form_filled", durability="ephemeral",
                      channel="runtime", step=step, status="needs_reverify")
        memory["_form_dirty"] = True
    elif is_form_page:
        memory["_form_dirty"] = False
    _stage_pending_unlock(snapshot, memory, step)
    return memory
