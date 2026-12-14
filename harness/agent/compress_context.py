"""Mô-đun [5] — Nén & tổ chức ngữ cảnh gửi cho LLM ở mỗi bước (`harness/agent/compress_context.py`).

Chiến lược nén (Việt — Tầng LLM): làm việc trên `default_prompt` của runtime theo từng khối tag:
  - `<delegation>` & `<route_and_tools>`: parse JSON rồi dump gọn (không indent) → tiết kiệm ~40% token.
  - `<room_context>`: chỉ giữ 6 dòng lịch sử hành động gần nhất (mặc định 12).
  - `<current_snapshot>`: `visible_text` cắt còn ~3.000 ký tự; `interactive_refs` dump không indent,
    bỏ ref tàng hình (opacity < 0,05 — cổng an ninh sẽ BLOCK anyway, không cần cho model thấy), giữ
    nguyên ref/role/name/region/in_dialog/input_type/autocomplete/aria_invalid/described_by/checked/options.
  - Giữ trọn bằng chứng quan trọng: `<delegation>`, các khối bộ nhớ (`<verified_facts>`…), `alerts`,
    `statuses`, danh sách `refs` hiện hành.
  - Mọi lỗi (parse hỏng, cấu trúc lạ) → trả nguyên `default_prompt` (hạ tầng chấp nhận, 0 rủi ro).
"""
from __future__ import annotations

import json
import re
from typing import Any, Mapping

from harness.runtime.types import Snapshot, StepContext

TEXT_SOFT_CAP = 3_000
HISTORY_LINES = 6
_LOW_OPACITY = 0.05

_REF_FIELDS = (
    "ref", "role", "name", "region", "in_dialog", "input_type", "autocomplete",
    "aria_invalid", "described_by", "checked", "options",
)

_TAG_RE = {
    "delegation": re.compile(r"<delegation>(.*?)</delegation>", re.S),
    "route_tools": re.compile(r"<route_and_tools>(.*?)</route_and_tools>", re.S),
    "room_context": re.compile(r"<room_context>(.*?)</room_context>", re.S),
    "snapshot": re.compile(r"<current_snapshot>(.*?)</current_snapshot>", re.S),
}


def _compact_json_block(inner: str) -> str | None:
    """Parse JSON bên trong 1 khối tag rồi dump gọn; trả None nếu không parse được."""
    inner = inner.strip()
    if not inner.startswith("{"):
        return None
    try:
        obj = json.loads(inner)
        if not isinstance(obj, Mapping):
            return None
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    except Exception:  # noqa: BLE001
        return None


def _compact_refs(refs_json: str) -> str:
    """Dump lại danh sách refs gọn: bỏ trường phụ, bỏ ref tàng hình."""
    try:
        items = json.loads(refs_json)
    except Exception:  # noqa: BLE001
        return refs_json
    if not isinstance(items, list):
        return refs_json
    out: list[dict[str, Any]] = []
    for it in items:
        if not isinstance(it, Mapping):
            continue
        opacity = float(it.get("opacity", 1.0) if it.get("opacity") is not None else 1.0)
        if opacity < _LOW_OPACITY:
            continue  # ref tàng hình: chỉ gây nhiễu, cổng an ninh luôn BLOCK
        entry: dict[str, Any] = {}
        for k in _REF_FIELDS:
            if it.get(k) is not None and it.get(k) != "":
                entry[k] = it[k]
        if opacity < 0.2 and "opacity" in it:
            entry["opacity"] = it["opacity"]  # nhắc model cảnh báo phần tử mờ
        out.append(entry)
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"))


def _compress_room_context(inner: str) -> str:
    """Cắt lịch sử hành động còn HISTORY_LINES dòng gần nhất, giữ phần còn lại nguyên vẹn."""
    inner = inner.strip()
    m = re.search(r"(Lịch sử hành động gần nhất trong phòng:\s*\n)(.*?)(\n?$)", inner, re.S)
    if not m:
        return inner
    lines = m.group(2).splitlines()
    if len(lines) <= HISTORY_LINES:
        return inner
    kept = "\n".join(lines[-HISTORY_LINES:])
    replaced = m.group(1) + "(các bước cũ đã lược, giữ " + str(HISTORY_LINES) + " dòng gần nhất)\n" + kept + m.group(3)
    return inner[:m.start()] + replaced + inner[m.end():]


def _compress_snapshot(inner: str) -> str:
    """Cắt visible_text ~3k ký tự + nén interactive_refs (không indent, bỏ ref ẩn)."""
    inner = inner.strip()
    m = re.search(r"(visible_text:\s*\n)(.*?)(\n\s*interactive_refs:)", inner, re.S)
    if m:
        text = m.group(2)
        if len(text) > TEXT_SOFT_CAP:
            text = text[:TEXT_SOFT_CAP] + "\n(…cắt bớt " + str(len(m.group(2)) - TEXT_SOFT_CAP) + " ký tự…)"
        inner = inner[:m.start()] + m.group(1) + text + m.group(3) + inner[m.end():]
    m2 = re.search(r"(interactive_refs:\s*\n)(.*)", inner, re.S)
    if m2:
        inner = inner[:m2.start()] + m2.group(1) + _compact_refs(m2.group(2))
    return inner


def compress_context(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    default_prompt: str,
) -> str:
    """Tinh gọn `default_prompt` trước khi `harness/runtime/runner.py` gắn vào `ctx["compressed_prompt"]` cho `run_agent_step`.

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k CompressContext   # $0, kiểm kiểu trả về & giới hạn 60.000 ký tự

    Tiêu chí kiểm chứng (Verification Criteria):
      - Trả chuỗi `str` không rỗng và `<= 60.000` ký tự; không xóa mất các khối bằng chứng quan trọng
        (`<delegation>`, `<verified_facts>`, danh sách `refs` hiện tại, `alerts`).
      - Lỗi cấu trúc/parse → trả nguyên `default_prompt` (hạ tầng an toàn, bước vẫn chạy bình thường).

    [Lựa chọn kiến trúc · Architecture Choice]:
      Nén theo khối tag trên `default_prompt` thay vì dựng prompt riêng từ `snapshot`: tận dụng mọi
      trường hạ tầng đã tính (route_and_tools, working memory) và không bao giờ mất khối bằng chứng;
      chỉ cắt phần nhiễu lặp (JSON indent, lịch sử cũ, text dài, ref ẩn). Mục tiêu giảm 30–60% token
      đầu vào để tiến sát ngưỡng thưởng chi phí `+5` (T <= 0,5 × T₀) mà không giảm điểm A.
    """
    del snapshot, route, ctx  # mọi dữ kiện đã nằm trong default_prompt do runtime dựng
    try:
        prompt = str(default_prompt or "")
        if not prompt.strip():
            return default_prompt

        out = prompt
        m = _TAG_RE["delegation"].search(out)
        if m:
            compact = _compact_json_block(m.group(1))
            if compact is not None:
                out = out[:m.start()] + "<delegation>\n" + compact + "\n</delegation>" + out[m.end():]
        m = _TAG_RE["route_tools"].search(out)
        if m:
            compact = _compact_json_block(m.group(1))
            if compact is not None:
                out = out[:m.start()] + "<route_and_tools>\n" + compact + "\n</route_and_tools>" + out[m.end():]
        m = _TAG_RE["room_context"].search(out)
        if m:
            out = out[:m.start()] + "<room_context>\n" + _compress_room_context(m.group(1)) + "\n</room_context>" + out[m.end():]
        m = _TAG_RE["snapshot"].search(out)
        if m:
            out = out[:m.start()] + "<current_snapshot>\n" + _compress_snapshot(m.group(1)) + "\n</current_snapshot>" + out[m.end():]

        if not out.strip() or len(out) > 60_000:
            return default_prompt
        return out
    except Exception:  # noqa: BLE001 — an toàn tuyệt đối: nén thất bại = dùng nguyên default_prompt
        return default_prompt
