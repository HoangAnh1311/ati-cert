"""Second pass for accessory labels: map what the label says onto the certificate's accessory rows.

Order: what reviewers taught us (learned map) > public registries (FDA GUDID, EUDAMED) > web search, then text LLM matching.
"""
import asyncio
import html
import json
import logging
import re
import time
import unicodedata
from typing import Optional

import httpx

from . import config, db, vision

log = logging.getLogger("gskt")

LEARNED_KEY = "learned_labels"

PROMPT = """Bạn là giám định viên thiết bị y tế. Một tem nhãn phụ kiện đã được đọc như sau:
- Tên/model in trên tem: {model}
- Mã REF / Cat. No.: {ref}
- Hãng: {maker}
- Chữ trên tem: {text}
{lookup}
Thiết bị chính của chứng thư: {main}
Danh sách thiết bị đi kèm trong chứng thư (tiếng Việt):
{candidates}
- main: tem của chính máy chính
- other: không thuộc thiết bị nào ở trên

Hãy xác định tem này là sản phẩm gì (tên sản phẩm ngắn gọn, ví dụ "Điện cực hút ngực (chest suction electrode)"),
rồi chọn đúng MỘT mục phù hợp nhất. Dịch nghĩa tiếng Anh sang tiếng Việt khi so khớp
(Welsh/Suction/Chest electrode = điện cực ngực, kể cả loại "screw clamp connector" (đó chỉ là kiểu đầu nối);
Limb clamp electrode / Limb electrode = điện cực chi; Patient cable/Lead set = dây cáp điện tim;
Battery/Li-ion/UN3480/UN3481 = pin; Recording/Thermal paper = giấy in nhiệt; Power supply/Adapter = bộ nguồn).
Không đoán dựa trên tên máy chính: chỉ dựa vào chữ thực sự in trên tem.
So khớp theo LOẠI sản phẩm: nếu tem là pin và danh sách có mục "Pin..." thì chọn mục đó, kể cả khi kết quả tra cứu
ghi là phụ kiện của một đời máy khác (hàng tương thích / thay thế vẫn tính).
Chỉ chọn other khi loại sản phẩm không trùng với mục nào. reason: tối đa 1 câu ngắn."""


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFD", text or "").lower()
    text = "".join(c for c in text if unicodedata.category(c) != "Mn").replace("đ", "d")
    return re.sub(r"[^0-9a-z]", "", text)


def label_key(result: dict) -> str:
    return _norm(result.get("ref")) or _norm(result.get("model"))


def _rows(item: dict) -> list[dict]:
    return [r for r in vision.labeled_rows(item) if r["key"] != "main"]


def _name_like(a: str, b: str) -> bool:
    a, b = _norm(a), _norm(b)
    return bool(a and b and (a == b or a in b or b in a))


def learned_kind(result: dict, item: dict) -> Optional[str]:
    key = label_key(result)
    if not key:
        return None
    entry = (db.kv_get(LEARNED_KEY, {}) or {}).get(key)
    if not entry:
        return None
    if entry.get("name") == "__main__":
        return "main"
    for row in _rows(item):
        if _name_like(row["ten"], entry.get("name", "")):
            return row["key"]
    return None


def learn(result: dict, name: str) -> None:
    key = label_key(result)
    if not key or not name:
        return
    entry = {"name": name, "model": result.get("model", ""), "ref": result.get("ref", "")}
    db.kv_update(LEARNED_KEY, lambda learned: {**(learned or {}), key: entry})


FEEDBACK_KEY = "label_feedback"
FEEDBACK_LIMIT = 5000


def learn_from_cert(cert_id: str, data: dict) -> int:
    """On export, remember where every accessory label finally ended up (REF/model -> row name),
    and log AI kind vs final row per label so accuracy can be measured. No images, SNs or customer data are kept."""
    learned = {}
    feedback = []
    chips = data.get("chips") or {}
    count = 0
    for group in data.get("groups") or []:
        item = group.get("item") or {}
        names = {a.get("key"): (a.get("ten") or "").lstrip("- ").strip() for a in item.get("phu_kien") or []}
        names["main"] = "__main__"
        for row_key, cols in (group.get("cells") or {}).items():
            for chip_id in (cid for col in cols for cid in col):
                chip = chips.get(chip_id) or {}
                if not chip.get("images"):
                    continue
                feedback.append({"cert": cert_id, "ref": chip.get("ref", ""), "model": chip.get("model", ""),
                                 "maker": chip.get("maker", ""), "product": chip.get("product", ""),
                                 "ai": names.get(chip.get("kind"), chip.get("kind") or ""), "final": names.get(row_key, row_key),
                                 "match": chip.get("match", "")})
                key = label_key(chip)
                if row_key != "main" and key and len(key) >= 4 and names.get(row_key):
                    learned[key] = {"name": names[row_key], "model": chip.get("model", ""), "ref": chip.get("ref", "")}
                    count += 1
    db.kv_update(LEARNED_KEY, lambda old: {**(old or {}), **learned})
    db.kv_update(FEEDBACK_KEY, lambda old: ([f for f in old or [] if f.get("cert") != cert_id] + feedback)[-FEEDBACK_LIMIT:])
    return count


