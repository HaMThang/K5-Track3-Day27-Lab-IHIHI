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
from typing import Any, Callable, Mapping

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
    if atype in ("fill_ref", "select_ref") and "value" in act:
        act["value"] = str(act.get("value") or "")
    act.setdefault("reason", "")
    return act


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
            return act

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
            return act
        return {"type": "wait", "reason": "model trả JSON không hợp lệ sau 2 lượt — quan sát lại bước sau"}
    except Exception as exc:  # noqa: BLE001 — lỗi mềm (keytype, mạng nhịp ngắn…) trả wait, không None
        # `BudgetExceededError` (RuntimeError, gồm cả trần 3 lần gọi/bước) là lỗi hạ tầng: ném lại.
        # Không import trực tiếp llm_provider (vi phạm AST HARD) — nhận diện bằng tên lớp.
        if type(exc).__name__ in ("BudgetExceededError", "StepCallCapError"):
            raise
        return {"type": "wait", "reason": "run_agent_step lỗi mềm: " + type(exc).__name__ + " — thử lại bước sau"}
