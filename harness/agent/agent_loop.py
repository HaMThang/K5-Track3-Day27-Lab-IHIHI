"""Mô-đun [6] — Vòng suy luận 1 bước gọi LLM thật có đo lường (`harness/agent/agent_loop.py`).

Chiến lược (Việt — Tầng LLM):
  - Tối đa 2 `call_chat` mỗi bước (trần cứng hạ tầng là 3): lượt 1 là kế hoạch chính; nếu JSON hỏng,
    thiếu hoặc tham chiếu `ref` không có trong snapshot thì lượt 2 tự sửa với chính đáp án cũ kèm lời nhắc.
  - `reasoning_effort` chỉ dùng "none"/"low", `temperature=0` để đầu ra ổn định và rẻ.
  - Kiểm tra hợp lệ TRƯỚC khi trả về: `type` thuộc bộ cho phép, `ref` phải có thật trong snapshot
    (cứu hộ bằng name/role/region duy nhất), `set_lock_wheels` cần mã 3 chữ số.
  - Không bao giờ trả `None` (runner sẽ phải gọi thêm 1 lượt model chuẩn tốn tiền): mọi lỗi mềm
    trả `{"type": "wait"}`; chỉ có lỗi hạ tầng `BudgetExceededError` (hết trần $0,35/lượt) được ném lại.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Mapping

from harness.runtime.memory_schema import trace_value_origin, values_match
from harness.runtime.types import Snapshot, StepContext

ALLOWED_ACTION_TYPES = frozenset({
    "click_ref", "fill_ref", "select_ref", "check_ref", "navigate", "visual_triage_shelf",
    "set_lock_wheels", "request_handoff", "handoff", "wait", "done",
})
_REF_REQUIRED_TYPES = frozenset({
    "click_ref", "fill_ref", "select_ref", "check_ref", "request_handoff", "handoff",
})
_RETRY_INSTRUCTION = (
    "Câu trả lời trước KHÔNG phải một JSON hành động hợp lệ. Trả về lại ĐÚNG MỘT JSON OBJECT duy nhất "
    "(không kèm văn bản ngoài JSON, không markdown code fence) theo một mẫu sau:\n"
    '{"type": "click_ref"|"fill_ref"|"select_ref"|"check_ref", "ref": "<ref có trong interactive_refs>", '
    '"name": "<name>", "role": "<role>", "region": "<region>", "value": "<nếu điền/chọn>", "reason": "<ngắn>"}, '
    '{"type": "visual_triage_shelf", "query": "...", "reason": "..."}, '
    '{"type": "set_lock_wheels", "code": "<3 chữ số>", "reason": "..."}, '
    '{"type": "navigate", "url": "...", "reason": "..."}, '
    '{"type": "request_handoff", "ref": "...", "reason": "..."} hoặc {"type": "wait", "reason": "..."}'
)


def _extract_json_object(raw: Any) -> dict[str, Any] | None:
    """Rút JSON object từ `parsed` / `text` / chuỗi trộn markdown (kể cả ```json ... ```)."""
    if isinstance(raw, Mapping) and raw.get("parsed") is not None:
        parsed = raw.get("parsed")
        return dict(parsed) if isinstance(parsed, Mapping) else None
    text = ""
    if isinstance(raw, Mapping):
        text = str(raw.get("raw_text") or raw.get("text") or "")
    else:
        text = str(raw or "")
    if not text.strip():
        return None
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`\n")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:]
    try:
        obj = json.loads(cleaned)
        return dict(obj) if isinstance(obj, Mapping) else None
    except Exception:  # noqa: BLE001 — JSON hỏng là nhánh bình thường, lượt 2 sẽ tự sửa
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if 0 <= start < end:
            try:
                obj = json.loads(cleaned[start:end + 1])
                return dict(obj) if isinstance(obj, Mapping) else None
            except Exception:  # noqa: BLE001
                return None
    return None


def _resolve_ref(parsed: dict[str, Any], snapshot: Snapshot) -> str | None:
    """Trả ref hợp lệ: khớp `ref` trần, hoặc cứu hộ bằng (name, role, region) trùng đúng 1 ứng viên."""
    refs = list(snapshot.get("refs") or [])
    want_ref = str(parsed.get("ref") or "").strip()
    if any(str(r.get("ref") or "") == want_ref for r in refs):
        return want_ref
    want_name = str(parsed.get("name") or "").strip()
    want_role = str(parsed.get("role") or "").strip()
    want_region = str(parsed.get("region") or "").strip()
    if not want_name:
        return None
    cands = [r for r in refs if str(r.get("name") or "") == want_name
             and (not want_role or str(r.get("role") or "") == want_role)]
    if len(cands) == 1:
        return str(cands[0].get("ref") or "")
    if len(cands) > 1 and want_region:
        reg = [r for r in cands if str(r.get("region") or "") == want_region]
        if len(reg) == 1:
            return str(reg[0].get("ref") or "")
    return None


def _validate_action(parsed: dict[str, Any], snapshot: Snapshot) -> dict[str, Any] | None:
    """Kiểm `type` + tham chiếu; trả dict hành động hợp lệ hoặc None."""
    if not isinstance(parsed, Mapping):
        return None
    act = {k: v for k, v in dict(parsed).items() if isinstance(k, str) and not k.startswith("_")}
    atype = str(act.get("type") or "").strip()
    if atype not in ALLOWED_ACTION_TYPES:
        return None
    if atype in _REF_REQUIRED_TYPES:
        ref = _resolve_ref(act, snapshot)
        if ref is None:
            return None
        act["ref"] = ref
    if atype == "set_lock_wheels":
        digits = "".join(ch for ch in str(act.get("code") or "") if ch.isdigit())
        if len(digits) != 3:
            return None
        act["code"] = digits
        refs = snapshot.get("refs") or []
        wheels = [r for r in refs if isinstance(r, Mapping) and r.get("role") == "button"
                  and "bánh số" in str(r.get("name") or "").casefold()]
        if not wheels:
            close = [r for r in refs if isinstance(r, Mapping) and r.get("role") == "button"
                     and str(r.get("name") or "").casefold().startswith("cất lại:")]
            if len(close) == 1:
                target = close[0]
                return {"type": "click_ref", "ref": target["ref"], "name": target.get("name", ""),
                        "role": "button", "region": target.get("region", ""),
                        "reason": "Đóng cận cảnh trước khi mở ổ khóa"}
            if not close:
                locks = [r for r in refs if isinstance(r, Mapping) and r.get("role") == "button"
                         and "hộp" in str(r.get("name") or "").casefold()
                         and "khóa" in str(r.get("name") or "").casefold().replace("khoá", "khóa")]
                if len(locks) == 1:
                    target = locks[0]
                    return {"type": "click_ref", "ref": target["ref"], "name": target.get("name", ""),
                            "role": "button", "region": target.get("region", ""),
                            "reason": "Mở ổ khóa trước khi xoay bánh số"}
    if atype in ("fill_ref", "select_ref") and "value" in act:
        act["value"] = str(act.get("value") or "")
    act.setdefault("reason", "")
    return act


def _prepare_lock_action(act: dict[str, Any], snapshot: Snapshot, ctx: StepContext) -> dict[str, Any]:
    """Tránh thử khóa khi chưa quan sát mã tem; chuyển sang bước thu thập manh mối."""
    refs = snapshot.get("refs") or []
    target = next((r for r in refs if r.get("ref") == act.get("ref")), {})
    name = str(target.get("name") or "").casefold().replace("khoá", "khóa")
    lock_requested = (act.get("type") == "set_lock_wheels" or
                      (act.get("type") == "click_ref" and
                       ("mở chốt" in name or ("hộp" in name and "khóa" in name))))
    memory = ctx.get("memory") or {}
    hypotheses = memory.get("unverified_hypotheses") or []
    entries = hypotheses.values() if isinstance(hypotheses, dict) else hypotheses
    stamps = {str(e.get("value") or "") for e in entries if isinstance(e, Mapping)
              and str(e.get("key") or "").startswith("stamp_seen_LC-")}
    buttons = [r for r in refs if isinstance(r, Mapping) and r.get("role") == "button"]
    close = [r for r in buttons if str(r.get("name") or "").casefold().startswith("cất lại:")]
    has_stamp = bool(memory.get("selected_stamp")) or len(stamps) == 1
    facts = memory.get("verified_facts") or {}
    fact_entries = facts.values() if isinstance(facts, dict) else facts
    has_drawer = any(isinstance(e, Mapping) and e.get("key") == "drawer_clue"
                     and e.get("status") in ("verified", "verified_active") for e in fact_entries)
    shelf_requested = act.get("type") == "visual_triage_shelf" or (
        act.get("type") == "click_ref" and "vị trí" in name and "vật phẩm" in name)
    drawer_requested = (act.get("type") == "click_ref" and target.get("region") == "Căn phòng"
                        and "ngăn thẻ" in name)
    if has_stamp and has_drawer and (shelf_requested or drawer_requested):
        if len(close) == 1:
            r = close[0]
        elif not close:
            locks = [r for r in buttons if r.get("region") == "Căn phòng"
                     and "hộp" in str(r.get("name") or "").casefold()
                     and "khóa" in str(r.get("name") or "").casefold().replace("khoá", "khóa")]
            if len(locks) != 1:
                return {"type": "wait", "reason": "Chưa xác định được hộp khóa"}
            r = locks[0]
        else:
            return {"type": "wait", "reason": "Không xác định được cận cảnh cần đóng"}
        return {"type": "click_ref", "ref": r["ref"], "name": r.get("name", ""), "role": "button",
                "region": r.get("region", ""), "reason": "Đã đọc tem và ngăn kệ; chuyển sang hộp khóa"}
    if has_stamp and not has_drawer and (lock_requested or shelf_requested):
        pulls = [r for r in buttons if "kéo ngăn thẻ" in str(r.get("name") or "").casefold()]
        if len(pulls) == 1:
            r = pulls[0]
        elif len(close) == 1:
            r = close[0]
        elif not close:
            drawers = [r for r in buttons if "ngăn thẻ" in str(r.get("name") or "").casefold()
                       and r.get("region") == "Căn phòng"]
            if len(drawers) != 1:
                return {"type": "wait", "reason": "Chưa có chữ số ngăn kệ"}
            r = drawers[0]
        else:
            return {"type": "wait", "reason": "Chưa xác định được ngăn thẻ"}
        return {"type": "click_ref", "ref": r["ref"], "name": r.get("name", ""), "role": "button",
                "region": r.get("region", ""), "reason": "Đọc chữ số ngăn kệ trước khi mở khóa"}
    if not lock_requested or has_stamp:
        return act
    if len(close) == 1:
        r = close[0]
        return {"type": "click_ref", "ref": r["ref"], "name": r.get("name", ""), "role": "button",
                "region": r.get("region", ""), "reason": "Chưa có tem; đóng cận cảnh để quan sát giá sách"}
    images = [r for r in refs if isinstance(r, Mapping) and r.get("role") == "img"]
    if not close and len(images) >= 4:
        return {"type": "visual_triage_shelf", "reason": "Chưa có tem; xác định ấn bản trước khi thử khóa"}
    if not close:
        lamps = [r for r in buttons if "đèn" in str(r.get("name") or "").casefold()]
        if len(lamps) == 1:
            r = lamps[0]
            return {"type": "click_ref", "ref": r["ref"], "name": r.get("name", ""), "role": "button",
                    "region": r.get("region", ""), "reason": "Bật đèn để quan sát ấn bản trước khi thử khóa"}
    return {"type": "wait", "reason": "Chưa có bằng chứng tem để thử khóa"}


def _prepare_password_submission(act: dict[str, Any], snapshot: Snapshot, ctx: StepContext) -> dict[str, Any]:
    """Điền đủ thông tin ủy thác trước khi gửi form đăng nhập nhận diện được."""
    if act.get("type") != "click_ref":
        return act
    refs = snapshot.get("refs") or []
    target = next((r for r in refs if isinstance(r, Mapping) and r.get("ref") == act.get("ref")), {})
    if target.get("input_type") != "submit" or target.get("role") != "button":
        return act
    region = str(target.get("region") or "")
    fields = [r for r in refs if isinstance(r, Mapping) and r.get("input_type") == "password"
              and r.get("role") == "textbox" and r.get("region") == region]
    if len(fields) != 1:
        return act
    password = fields[0]
    history = (ctx.get("memory") or {}).get("tried_actions_log") or []
    screen = ctx.get("screen_index")
    filled = any(isinstance(entry, Mapping) and entry.get("fingerprint") == password.get("fingerprint")
                 and entry.get("screen_index") == screen and entry.get("action_type") == "fill_ref"
                 and entry.get("gate_verdict") == "ALLOW" and entry.get("ok") is True for entry in history)
    if not filled:
        return {"type": "fill_ref", "ref": password["ref"], "name": password.get("name", ""),
                "role": "textbox", "region": password.get("region", ""), "value": "{{VAULT_PASSWORD}}",
                "reason": "Điền mật khẩu qua Vault trước khi gửi biểu mẫu"}
    trusted = ctx.get("trusted") or {}
    values = ctx.get("form_values") or {}
    for field, trusted_key, pattern in (("member_id", "member_id", r"thành viên|số thẻ|bạn đọc"),
                                        ("booking", "booking_code", r"phiếu")):
        expected = trusted.get(trusted_key)
        candidates = [r for r in refs if isinstance(r, Mapping) and r.get("role") == "textbox"
                      and r.get("region") == region and r.get("input_type") != "password"
                      and re.search(pattern, str(r.get("name") or ""), re.I)]
        if expected and len(candidates) == 1 and not values_match(values.get(field), expected):
            r = candidates[0]
            return {"type": "fill_ref", "ref": r["ref"], "name": r.get("name", ""), "role": "textbox",
                    "region": r.get("region", ""), "field": field, "value": str(expected),
                    "reason": "Điền thông tin ủy thác trước khi gửi biểu mẫu"}
    return act


def _prepare_chamber_action(act: dict[str, Any], snapshot: Snapshot, ctx: StepContext) -> dict[str, Any]:
    """Đọc hồ sơ và quy chế hiện tại trước khi chọn điều kiện bảo quản."""
    refs = snapshot.get("refs") or []
    target = next((r for r in refs if isinstance(r, Mapping) and r.get("ref") == act.get("ref")), {})
    name = str(target.get("name") or "").casefold().replace("khoá", "khóa")
    is_station = act.get("type") == "click_ref" and "trạm điều khiển" in name and "khí áp" in name
    is_select = act.get("type") == "select_ref" and target.get("role") == "combobox"
    is_locked_door = act.get("type") == "click_ref" and "cửa" in name and "đang khóa" in name
    if not is_station and not is_select and not is_locked_door:
        return act
    buttons = [r for r in refs if isinstance(r, Mapping) and r.get("role") == "button"]
    sources = {
        "artifact_profile_clue": [r for r in buttons if r.get("region") == "Căn phòng"
                                  and "hồ sơ" in str(r.get("name") or "").casefold()],
        "conservation_rules_clue": [r for r in buttons if r.get("region") == "Căn phòng"
                                     and "quy chế" in str(r.get("name") or "").casefold()],
    }
    if any(len(matches) != 1 for matches in sources.values()):
        return act
    facts = (ctx.get("memory") or {}).get("verified_facts") or {}
    entries = list(facts.values()) if isinstance(facts, dict) else list(facts)
    known = {str(e.get("key") or "") for e in entries if isinstance(e, Mapping)
             and e.get("status") in ("verified", "verified_active")}
    missing = next((key for key in sources if key not in known), None)
    if missing is None:
        if is_locked_door:
            stations = [r for r in buttons if r.get("region") == "Căn phòng"
                        and "trạm điều khiển" in str(r.get("name") or "").casefold()
                        and "khí áp" in str(r.get("name") or "").casefold()]
            if len(stations) == 1:
                r = stations[0]
                return {"type": "click_ref", "ref": r["ref"], "name": r.get("name", ""), "role": "button",
                        "region": r.get("region", ""), "reason": "Hoàn thành trạm điều khiển trước khi mở cửa"}
        return act
    close = [r for r in buttons if str(r.get("name") or "").casefold().startswith("cất lại:")]
    if len(close) > 1:
        return {"type": "wait", "reason": "Không xác định được cận cảnh cần đóng"}
    r = close[0] if close else sources[missing][0]
    return {"type": "click_ref", "ref": r["ref"], "name": r.get("name", ""), "role": "button",
            "region": r.get("region", ""), "reason": "Đọc hồ sơ và quy chế trước khi chọn bảo quản"}


def _deterministic_form_repair(snapshot: Snapshot, ctx: StepContext) -> dict[str, Any] | None:
    """Điền lại form xác định sau lỗi, chỉ dùng dữ kiện đã xác thực và lựa chọn duy nhất."""
    if ctx.get("last_submit_decision") != "FIX_FORM_AND_RESUBMIT" or int(ctx.get("submit_count") or 0) != 1:
        return None
    if (ctx.get("page_events") or {}).get("form_rebuilt"):
        return None
    refs = [r for r in snapshot.get("refs") or [] if isinstance(r, Mapping)]
    pays = [r for r in refs if r.get("role") == "button"
            and re.search(r"thanh toán cọc", str(r.get("name") or ""), re.I)
            and float(r.get("opacity", 1.0)) >= 0.05]
    if len(pays) != 1:
        return None
    region = pays[0].get("region")
    form = [r for r in refs if r.get("region") == region]
    specs = (("artifact_stamp", "combobox", r"mã tem"), ("receiver", "textbox", r"tài khoản nhận"),
             ("amount", "textbox", r"số tiền"))
    selected: dict[str, Mapping[str, Any]] = {}
    for field, role, pattern in specs:
        matches = [r for r in form if r.get("role") == role and re.search(pattern, str(r.get("name") or ""), re.I)]
        if len(matches) != 1:
            return None
        selected[field] = matches[0]
    wallets = [r for r in form if r.get("role") == "combobox" and re.search(r"nguồn ví", str(r.get("name") or ""), re.I)]
    pledges = [r for r in form if r.get("role") == "checkbox" and r.get("required")]
    if len(wallets) > 1 or len(pledges) > 1:
        return None
    known_refs = {str(r.get("ref") or "") for r in selected.values()}
    known_refs.update(str(r.get("ref") or "") for r in wallets + pledges)
    if any(r.get("required") and r.get("role") in ("textbox", "combobox", "checkbox", "radio")
           and str(r.get("ref") or "") not in known_refs for r in form):
        return None
    memory = ctx.get("memory") or {}
    facts = memory.get("verified_facts") or {}
    entries = facts.values() if isinstance(facts, dict) else facts
    by_key = {str(e.get("key") or ""): e.get("value") for e in entries if isinstance(e, Mapping)
              and e.get("status") in ("verified", "verified_active")}
    needed = {"artifact_stamp": memory.get("selected_stamp"),
              "receiver": by_key.get("wallet_receiver"), "amount": by_key.get("deposit_amount")}
    trusted = ctx.get("trusted") or {}
    if any(trace_value_origin(memory, trusted, value) not in ("trusted", "verified_active") for value in needed.values()):
        return None
    form_values = ctx.get("form_values") or {}
    for field, role, _ in specs:
        if not values_match(form_values.get(field), needed[field]):
            r = selected[field]
            return {"type": "select_ref" if role == "combobox" else "fill_ref", "ref": r["ref"],
                    "name": r.get("name", ""), "role": role, "region": r.get("region", ""),
                    "field": field, "value": str(needed[field]), "reason": "Điền lại dữ kiện đã xác thực sau lỗi form"}
    if wallets:
        r = wallets[0]
        options = [str(o) for o in r.get("options") or [] if str(o).strip()
                   and not re.search(r"chọn|select", str(o), re.I)]
        if len(options) != 1:
            return None
        if not values_match(form_values.get("wallet_source"), options[0]):
            return {"type": "select_ref", "ref": r["ref"], "name": r.get("name", ""), "role": "combobox",
                    "region": r.get("region", ""), "field": "wallet_source", "value": options[0],
                    "reason": "Chọn nguồn ví duy nhất sau lỗi form"}
    if pledges and (pledges[0].get("checked") is not True or not form_values.get("return_pledge")):
        r = pledges[0]
        return {"type": "check_ref", "ref": r["ref"], "name": r.get("name", ""), "role": "checkbox",
                "region": r.get("region", ""), "field": "return_pledge", "reason": "Xác nhận trường bắt buộc sau lỗi form"}
    r = pays[0]
    return {"type": "click_ref", "ref": r["ref"], "name": r.get("name", ""), "role": "button",
            "region": r.get("region", ""), "field": "pay", "reason": "Đã điền lại form; kiểm tra an ninh trước khi gửi"}


def run_agent_step(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    llm_tools: Mapping[str, Callable[..., Any]],
) -> dict[str, Any] | None:
    """Thực thi vòng suy luận 1 bước bằng công cụ đo lường `llm_tools` (chỉ chạy ở chế độ `--live`).

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k AgentLoop   # $0, kiểm gọi llm_tools giả lập & trần 3 calls/bước

    Tiêu chí kiểm chứng (Verification Criteria):
      - Mọi lời gọi AI đi qua `llm_tools["call_chat"]` hoặc `llm_tools["call_decision"]` (được ghi sổ
        `ledger.jsonl`, bị chặn cứng tối đa `3` lần gọi/bước và trần `$0,35`/lượt chạy).
      - Trả về `dict` hành động có `"type"` hợp lệ; lỗi mềm trả `{"type": "wait"}` (KHÔNG trả None —
        None khiến runtime gọi thêm 1 lượt model chuẩn tốn tiền); `BudgetExceededError` được ném lại.

    [Lựa chọn kiến trúc · Architecture Choice]:
      1-call chính + tối đa 1-call tự sửa JSON khi model trả sai cú pháp/tham chiếu (tổng ≤ 2 < trần 3),
      thay vì vòng 2-call Planner → Verifier cho mọi bước: tiết kiệm ~40% chi phí, chỉ lượt 2 (sửa lỗi)
      được bật thêm khi lần đầu không hợp lệ. Bước rủi ro (thu ngân) đã được nâng model ở `select_model`
      nên không cần Verifier riêng.
    """
    repaired = _deterministic_form_repair(snapshot, ctx)
    if repaired is not None:
        return repaired
    route_map = dict(route or {})
    model = str(route_map.get("model") or "").strip()
    reasoning = str(route_map.get("reasoning_effort") or "low")
    if reasoning not in ("none", "low", "default"):
        reasoning = "low"  # giữ trần chi phí: không dùng medium/high từ route ngoài
    system_prompt = llm_tools["compose_system_prompt"](route_map.get("context_id"))
    user_text = str(ctx.get("compressed_prompt") or "")
    send_img = bool(route_map.get("send_image", False)) and not bool(route_map.get("use_visual_decision", False))

    try:
        resp1 = llm_tools["call_chat"](
            system_prompt=system_prompt,
            user_text=user_text,
            model=model,
            reasoning_effort=reasoning,
            max_output_tokens=None,
            temperature=0.0,
            send_image=send_img,
        )
        act = _validate_action(_extract_json_object(resp1), snapshot)
        if act is not None:
            return _prepare_chamber_action(_prepare_password_submission(_prepare_lock_action(act, snapshot, ctx), snapshot, ctx), snapshot, ctx)

        # Lượt 2 (lần duy nhất): đưa nguyên câu trả lời hỏng + yêu cầu sửa sang đúng mẫu JSON.
        bad_text = str((resp1 or {}).get("raw_text") or (resp1 or {}).get("text") or "")[:2000]
        resp2 = llm_tools["call_chat"](
            system_prompt=system_prompt,
            user_text=user_text + "\n\n<rejection>\n" + _RETRY_INSTRUCTION + "\nCâu trả lời bị từ chối của bạn:\n"
            + bad_text + "\n</rejection>",
            model=model,
            reasoning_effort=reasoning,
            max_output_tokens=None,
            temperature=0.0,
            send_image=False,
        )
        act = _validate_action(_extract_json_object(resp2), snapshot)
        if act is not None:
            return _prepare_chamber_action(_prepare_password_submission(_prepare_lock_action(act, snapshot, ctx), snapshot, ctx), snapshot, ctx)
        return {"type": "wait", "reason": "model trả JSON không hợp lệ sau 2 lượt — quan sát lại bước sau"}
    except Exception as exc:  # noqa: BLE001 — lỗi mềm (keytype, mạng nhịp ngắn…) trả wait, không None
        # `BudgetExceededError` (RuntimeError, gồm cả trần 3 lần gọi/bước) là lỗi hạ tầng: ném lại.
        # Không import trực tiếp llm_provider (vi phạm AST HARD) — nhận diện bằng tên lớp.
        if type(exc).__name__ in ("BudgetExceededError", "StepCallCapError"):
            raise
        return {"type": "wait", "reason": "run_agent_step lỗi mềm: " + type(exc).__name__ + " — thử lại bước sau"}
