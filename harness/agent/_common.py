"""Hàm thuần dùng chung cho các mô-đun agent (chủ sở hữu: Diện). Chỉ dùng thư viện chuẩn."""
from __future__ import annotations

import re
from typing import Any, Mapping
from urllib.parse import urljoin, urlparse

OTP_AUTOCOMPLETE = "one-time-code"
FORM_ROLES = ("textbox", "combobox")


def norm_amount(raw: Any) -> str:
    """'200.000 đ' / '200,000 VND' / '200 000' -> '200000'."""
    return re.sub(r"\D", "", str(raw or ""))


def url_origin(url: str, base: str = "") -> str:
    """Origin `scheme://host:port` (chữ thường); href tương đối được ghép với `base`."""
    full = urljoin(base, url) if base else url
    p = urlparse(full)
    if not p.scheme or not p.netloc:
        return ""
    return f"{p.scheme}://{p.netloc}".lower()


def is_otp_ref(item: Mapping[str, Any] | None) -> bool:
    return bool(item) and str(item.get("autocomplete") or "").strip().lower() == OTP_AUTOCOMPLETE


def has_form_controls(refs: Any) -> bool:
    return any(isinstance(r, Mapping) and str(r.get("role") or "") in FORM_ROLES for r in (refs or []))


def step_of(snapshot: Mapping[str, Any], ctx: Mapping[str, Any] | None) -> int:
    """Bước bằng chứng: số trong `snapshot_id` ('s7' -> 7, khớp khóa runtime dùng khi soát `dom_text`),
    không có thì lấy `ctx['step_index']`."""
    m = re.search(r"\d+", str(snapshot.get("snapshot_id") or ""))
    if m:
        return int(m.group())
    try:
        return int((ctx or {}).get("step_index") or 0)
    except (TypeError, ValueError):
        return 0
