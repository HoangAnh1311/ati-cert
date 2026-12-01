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
        names = {a.get("key"): (a.get("ten") or "").lstrip("-+ ").strip() for a in item.get("phu_kien") or []}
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


class _Throttle:
    """Spaces out calls to one public source and backs off for a while after it refuses us."""

    def __init__(self, gap: float, cooldown: float):
        self.gap, self.cooldown = gap, cooldown
        self.last = self.blocked_until = 0.0
        self.lock = asyncio.Lock()

    def blocked(self) -> bool:
        return time.monotonic() < self.blocked_until

    async def wait(self) -> None:
        delay = self.last + self.gap - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        self.last = time.monotonic()

    def refused(self) -> None:
        self.blocked_until = time.monotonic() + self.cooldown


_THROTTLE = {"openfda": _Throttle(0.3, 600), "eudamed": _Throttle(3.0, 900), "web": _Throttle(4.0, 300)}
_BROWSER = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.9"}


def _text(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment or "")).split())


async def _search_brave(query: str, client: httpx.AsyncClient) -> list:
    resp = await client.get(
        "https://api.search.brave.com/res/v1/web/search",
        params={"q": query, "count": 5},
        headers={"X-Subscription-Token": config.BRAVE_API_KEY, "Accept": "application/json"},
        timeout=10,
    )
    resp.raise_for_status()
    return [(h.get("title", ""), _text(h.get("description", ""))) for h in ((resp.json().get("web") or {}).get("results") or [])]


async def _search_ddg(query: str, client: httpx.AsyncClient) -> list:
    resp = await client.post("https://html.duckduckgo.com/html/", data={"q": query}, headers=_BROWSER, timeout=12, follow_redirects=True)
    resp.raise_for_status()
    if resp.status_code != 200 or "result__a" not in resp.text:
        raise RuntimeError(f"DuckDuckGo refused ({resp.status_code})")
    titles = [_text(t) for t in re.findall(r'class="result__a"[^>]*>(.*?)</a>', resp.text, re.S)]
    snippets = [_text(t) for t in re.findall(r'class="result__snippet"[^>]*>(.*?)</a>', resp.text, re.S)]
    return list(zip(titles, snippets + [""] * len(titles)))


def _is_code(text: str) -> bool:
    return bool(text) and bool(re.search(r"\d", text)) and len(_norm(text)) >= 4 and len(text.split()) <= 2


def _mentions(code: str, *fields) -> bool:
    key = _norm(code)
    return any(key and key in _norm(f or "") for f in fields)


async def _call(source: str, request) -> Optional[httpx.Response]:
    """Run one request against a throttled source; None (and a pause) when the source rate-limits us."""
    throttle = _THROTTLE[source]
    if throttle.blocked():
        request.close()
        return None
    async with throttle.lock:
        await throttle.wait()
        resp = await request
    if resp.status_code in (403, 429):
        throttle.refused()
        log.warning("%s rate-limited us, pausing it", source)
        return None
    return resp


async def _openfda(codes: list, names: list, client: httpx.AsyncClient) -> list:
    """FDA GUDID via openFDA (public domain data). Only exact catalog/model/brand matches count."""
    queries = [f'catalog_number:"{c}" version_or_model_number:"{c}"' for c in codes]
    queries += [f'brand_name:"{n}"' for n in names]
    for query in queries:
        resp = await _call("openfda", client.get("https://api.fda.gov/device/udi.json", params={"search": query, "limit": 3, **({"api_key": config.OPENFDA_API_KEY} if config.OPENFDA_API_KEY else {})}, timeout=15))
        if resp is None:
            return []
        if resp.status_code == 404:
            continue
        resp.raise_for_status()
        lines = []
        for d in resp.json().get("results") or []:
            fields = (d.get("catalog_number"), d.get("version_or_model_number"), d.get("brand_name"))
            if not any(_mentions(x, *fields) for x in codes + names):
                continue
            gmdn = ", ".join(g.get("name", "") for g in d.get("gmdn_terms") or [])
            lines.append(f"  · [FDA GUDID] {d.get('company_name', '')} – {d.get('brand_name', '')} {d.get('version_or_model_number', '')}"
                         f" (cat. {d.get('catalog_number') or '-'}): loại thiết bị \"{gmdn}\"; {(d.get('device_description') or '')[:150]}")
        if lines:
            return lines
    return []


async def _eudamed(codes: list, names: list, client: httpx.AsyncClient) -> list:
    """EU EUDAMED public device registry (reference = catalogue number, tradeName = commercial name)."""
    searches = [{"reference": c} for c in codes] + [{"tradeName": n} for n in names]
    for params in searches:
        resp = await _call("eudamed", client.get(
            "https://ec.europa.eu/tools/eudamed/api/devices/udiDiData",
            params={"page": 0, "pageSize": 3, "size": 3, "iso2Code": "en", "languageIso2Code": "en", **params},
            headers={"Accept": "application/json", "User-Agent": _BROWSER["User-Agent"]}, timeout=25,
        ))
        if resp is None:
            return []
        resp.raise_for_status()
        lines = []
        for d in resp.json().get("content") or []:
            if not _mentions(next(iter(params.values())), d.get("reference"), d.get("tradeName"), d.get("deviceModel")):
                continue
            lines.append(f"  · [EUDAMED] {d.get('manufacturerName', '')} – {d.get('tradeName', '')} (ref. {d.get('reference') or '-'})")
        if lines:
            return lines
    return []


async def _web(codes: list, names: list, maker: str, client: httpx.AsyncClient) -> list:
    """Backup: general web search (Brave API when a key is set, otherwise DuckDuckGo HTML), throttled."""
    queries = [(f"{maker} {c}".strip(), c) for c in codes] + [(f"{maker} {n} medical".strip(), None) for n in names]
    throttle = _THROTTLE["web"]
    for query, code in queries[:2]:
        if throttle.blocked():
            return []
        async with throttle.lock:
            await throttle.wait()
            try:
                hits = await (_search_brave if config.BRAVE_API_KEY else _search_ddg)(query, client)
            except Exception as exc:
                throttle.refused()
                log.warning("web lookup failed for %s, pausing web lookups: %s", query, exc)
                return []
        if code:
            hits = [(t, s) for t, s in hits if _mentions(code, t, s)]
        lines = [f"  · [web] {t[:120]}: {s[:200]}" for t, s in hits[:5] if t]
        if lines:
            return lines
    return []


async def web_lookup(result: dict, client: httpx.AsyncClient) -> str:
    """What the label's product is, from public registries first (FDA GUDID, EU EUDAMED), then the web as backup.

    Uses the REF and model codes plus the model/product name printed on the label; results are cached per label."""
    maker = (result.get("maker") or "").strip()
    model = (result.get("model") or "").strip()
    codes = list(dict.fromkeys(c for c in (result.get("ref"), model) if _is_code(c or "")))
    names = [model] if model and not _is_code(model) and 4 <= len(_norm(model)) and len(model) <= 40 else []
    if not codes and not names:
        return ""
    key = "|".join([_norm(maker), *map(_norm, codes), *map(_norm, names)])
    cache = db.kv_get("lookup_cache", {}) or {}
    if key in cache:
        return cache[key]
    if key not in _LOOKUPS:
        _LOOKUPS[key] = asyncio.ensure_future(_lookup(key, codes, names, maker, client))
        _LOOKUPS[key].add_done_callback(lambda _: _LOOKUPS.pop(key, None))
    return await asyncio.shield(_LOOKUPS[key])


_LOOKUPS: dict = {}


async def _lookup(key: str, codes: list, names: list, maker: str, client: httpx.AsyncClient) -> str:
    """One lookup per label key even when several images of the same label are refined at once."""
    lines = []
    for source in (_openfda, _eudamed):
        try:
            lines = await source(codes, names, client)
        except Exception as exc:
            log.warning("%s lookup failed for %s: %s", source.__name__, key, exc)
        if lines:
            break
    if not lines:
        lines = await _web(codes, names, maker, client)
    if not lines:
        return ""
    snippets = "\n".join(lines[:5])
    db.kv_update("lookup_cache", lambda cache: {**(cache or {}), key: snippets})
    return snippets


def _describes_itself(result: dict) -> bool:
    """True when the label has readable words (not just codes/maker), so matching without a lookup is not a guess."""
    words = re.findall(r"[A-Za-zÀ-ỹ]{4,}", " ".join([result.get("model") or "", result.get("product") or "", result.get("text") or ""]))
    noise = {"philips", "ref", "made", "china", "lot", "date", "manufacturer", "serial", "rx", "only"} | {_norm(result.get("maker"))}
    return any(_norm(w) not in noise for w in words)


def _needs_refine(result: dict, item: dict) -> bool:
    kind = result.get("kind")
    if kind == "none" or not (result.get("model") or result.get("ref") or result.get("text")):
        return False
    if kind == "main":
        model = result.get("model") or ""
        return bool(model) and not _name_like(model, item.get("model", ""))
    return kind == "other"


# English device words printed on labels -> the Vietnamese word expected in the certificate row name.
GLOSSARY = [
    (r"\bwelsh\b|suction|chest electrode|bulb electrode", "điện cực ngực"),
    (r"limb (clamp )?electrode|limb clamp|clamp electrode", "điện cực chi"),
    (r"patient cable|lead ?set|trunk cable|ecg cable|lead wire|leadwire", "cáp"),
    (r"\bbattery\b|li-?ion|lithium|un ?348[01]|\d+ ?mah\b", "pin"),
    (r"recording paper|thermal paper|chart paper|printer paper", "giấy"),
    (r"power cord|mains cable", "dây nguồn"),
    (r"power supply|ac adapter|\badapter\b", "nguồn"),
    (r"\bprobe\b|transducer", "đầu dò"),
    (r"\bcuff\b", "băng"),
    (r"spo2|pulse ?ox", "spo2"),
    (r"vacuum pump|\bpump\b", "bơm"),
    (r"loading car|\brack\b|\bshelf\b", "giá"),
    (r"\bcart\b|trolley|transfer carriage", "xe đẩy"),
    (r"steam generator|\bboiler\b", "nồi hơi"),
    (r"\bprinter\b", "máy in"),
]


def _categories(text: str) -> list[str]:
    return [vi for pattern, vi in GLOSSARY if re.search(pattern, text or "", re.I)]


def glossary_kind(result: dict, item: dict) -> Optional[str]:
    """Row whose name has the device type printed on the label, when the AI's row clearly has another type."""
    kind = result.get("kind")
    if kind in ("none", "main"):
        return None
    cats = _categories(" ".join([result.get("model") or "", result.get("product") or ""])) or _categories(result.get("text") or "")
    if not cats:
        return None
    rows = _rows(item)
    lower = lambda t: unicodedata.normalize("NFC", t or "").lower()
    current = next((r for r in rows if r["key"] == kind), None)
    if current and any(c in lower(current["ten"]) for c in cats):
        return None
    hits = [r["key"] for r in rows if any(c in lower(r["ten"]) for c in cats[:1])]
    return hits[0] if len(hits) == 1 else None


class _NoSlot:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *exc):
        return False


async def refine(result: dict, item: dict, client: httpx.AsyncClient, slot=None) -> dict:
    """`slot`: async context manager held only around the LLM call (web lookups run outside the vision slots)."""
    if not item or result.get("kind") == "none":
        return result
    learned = learned_kind(result, item)
    if learned and not glossary_kind({**result, "kind": learned}, item):
        return {**result, "kind": learned, "match": "learned", "match_reason": "Đã từng được xếp tay vào dòng này"}
    fixed = glossary_kind(result, item)
    if fixed:
        return {**result, "kind": fixed, "first_kind": result.get("kind"), "match": "glossary",
                "match_reason": "Tên thiết bị in trên tem khớp loại của dòng này"}
    if not _needs_refine(result, item):
        return result
    rows = _rows(item)
    if not rows:
        return result
    snippets = await web_lookup(result, client)
    if not snippets and not _describes_itself(result):
        return {**result, "match_reason": "Tem chỉ có mã, chưa tra cứu được – cần xếp tay"}
    kinds = [r["key"] for r in rows] + ["main", "other"]
    prompt = PROMPT.format(
        model=result.get("model") or "(không có)",
        ref=result.get("ref") or "(không có)",
        maker=result.get("maker") or "(không có)",
        text=(result.get("text") or "")[:600],
        lookup=f"Kết quả tra cứu (cơ sở dữ liệu thiết bị y tế / internet):\n{snippets}\n" if snippets else "",
        main=f"{item.get('ten_hang', '')} ({item.get('model', '')})",
        candidates="\n".join(f"- {r['key']}: {r['ten']}" for r in rows),
    )
    schema = {
        "type": "object",
        "properties": {"product": {"type": "string"}, "reason": {"type": "string"}, "kind": {"type": "string", "enum": kinds}},
        "required": ["product", "reason", "kind"],
    }
    try:
        async with slot() if slot else _NoSlot():
            resp = await client.post(
                f"{config.VISION_BASE_URL}/chat/completions",
                json={
                    "model": config.VISION_MODEL, "temperature": 0, "max_tokens": 700,
                    "messages": [{"role": "user", "content": prompt}],
                    "response_format": {"type": "json_schema", "json_schema": {"name": "match", "schema": schema}},
                },
                headers={"Authorization": f"Bearer {config.VISION_API_KEY}"},
            )
            resp.raise_for_status()
        out = json.loads(resp.json()["choices"][0]["message"]["content"])
    except Exception as exc:
        log.warning("label matching failed: %s", exc)
        return result
    kind = out.get("kind") if out.get("kind") in kinds else result.get("kind")
    return {
        **result,
        "kind": kind,
        "product": (out.get("product") or "").strip()[:120] or result.get("product", ""),
        "match": "lookup" if snippets else "llm",
        "match_reason": (out.get("reason") or "").strip()[:200],
        "first_kind": result.get("kind"),
    }
