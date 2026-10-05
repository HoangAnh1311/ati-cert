import base64
import json
import re
import unicodedata
from typing import Optional

import httpx

from . import config, verify

COUNTRIES = {
    "JAPAN": "Nhật Bản",
    "日本": "Nhật Bản",
    "CHINA": "Trung Quốc",
    "PRC": "Trung Quốc",
    "P.R.C": "Trung Quốc",
    "PR CHINA": "Trung Quốc",
    "P.R. CHINA": "Trung Quốc",
    "中国": "Trung Quốc",
    "中國": "Trung Quốc",
    "KOREA": "Hàn Quốc",
    "SOUTH KOREA": "Hàn Quốc",
    "REPUBLIC OF KOREA": "Hàn Quốc",
    "KOREA, REPUBLIC OF": "Hàn Quốc",
    "대한민국": "Hàn Quốc",
    "한국": "Hàn Quốc",
    "TAIWAN": "Đài Loan",
    "VIETNAM": "Việt Nam",
    "VIET NAM": "Việt Nam",
    "USA": "Mỹ",
    "U.S.A": "Mỹ",
    "US": "Mỹ",
    "UNITED STATES": "Mỹ",
    "UNITED STATES OF AMERICA": "Mỹ",
    "HOA KỲ": "Mỹ",
    "GERMANY": "Đức",
    "DEUTSCHLAND": "Đức",
    "FRANCE": "Pháp",
    "ITALY": "Ý",
    "ITALIA": "Ý",
    "SWITZERLAND": "Thụy Sĩ",
    "SUISSE": "Thụy Sĩ",
    "SCHWEIZ": "Thụy Sĩ",
    "UNITED KINGDOM": "Anh",
    "UK": "Anh",
    "ENGLAND": "Anh",
    "GREAT BRITAIN": "Anh",
    "NETHERLANDS": "Hà Lan",
    "THE NETHERLANDS": "Hà Lan",
    "HOLLAND": "Hà Lan",
    "SWEDEN": "Thụy Điển",
    "FINLAND": "Phần Lan",
    "IRELAND": "Ireland",
    "AUSTRALIA": "Úc",
    "MEXICO": "Mexico",
    "MÉXICO": "Mexico",
    "MÊ-HI-CÔ": "Mexico",
    "THAILAND": "Thái Lan",
    "MALAYSIA": "Malaysia",
    "INDIA": "Ấn Độ",
    "SINGAPORE": "Singapore",
    "INDONESIA": "Indonesia",
    "PHILIPPINES": "Philippines",
    "ISRAEL": "Israel",
    "POLAND": "Ba Lan",
    "CZECH REPUBLIC": "Séc",
    "CZECHIA": "Séc",
    "AUSTRIA": "Áo",
    "BELGIUM": "Bỉ",
    "DENMARK": "Đan Mạch",
    "SPAIN": "Tây Ban Nha",
    "CANADA": "Canada",
    "BRAZIL": "Brazil",
    "NORWAY": "Na Uy",
    "HUNGARY": "Hungary",
    "PORTUGAL": "Bồ Đào Nha",
    "NEW ZEALAND": "New Zealand",
    "HONG KONG": "Hồng Kông",
    "COSTA RICA": "Costa Rica",
    "DOMINICAN REPUBLIC": "Cộng hòa Dominica",
    "PUERTO RICO": "Puerto Rico",
}

PROMPT = """Bạn là giám định viên đọc tem nhãn (nameplate/label) trên thiết bị y tế.
Ảnh này thuộc danh mục: {group_name} (model máy chính: {group_model}).
Bước 1 – photo: ảnh này là gì?
- tem: ảnh chụp cận một tem nhãn / nameplate của nhà sản xuất dán hoặc in trên thiết bị, phụ kiện hay hộp sản phẩm, đọc được chữ trên tem.
  Một tem hợp lệ phải có số series (có ký hiệu số series) VÀ model (hoặc ký mã hiệu / REF nếu tem không in model)
- van_chuyen: tem vận chuyển / logistics: tem kiện hàng, vận đơn (AWB, HAWB, PRO #), tem kho, shipping mark, phiếu đóng gói, tem ghi Consignee / Ship to / Pkg / Cont / "1 of 6"
- giay_to: giấy tờ, văn bản, bảng kê, danh mục, hoá đơn, màn hình máy tính / điện thoại
- bao_bi: thùng carton, kiện hàng chụp từ xa (tem quá nhỏ, không đọc được)
- thiet_bi: toàn cảnh thiết bị hoặc phụ kiện, không thấy rõ tem
- khac: ảnh khác
Nếu photo khác "tem" thì kind = none và mọi trường khác để chuỗi rỗng.
TUYỆT ĐỐI không tự điền chữ không nhìn thấy rõ trong ảnh. Ảnh chụp từ xa, chữ quá nhỏ hoặc mờ thì không phải "tem".

Bước 2 – kind: phân loại tem vào ĐÚNG MỘT loại trong danh sách sau:
{candidates}
- other: tem của thiết bị không có trong danh sách
- none: ảnh không có tem, tem không đọc được, hoặc ảnh chụp giấy tờ / văn bản / bảng kê (không phải tem dán trên thiết bị)

Quy tắc:
- Phân loại theo TÊN THIẾT BỊ in trên tem (ví dụ "Electrode", "Patient Cable", "Battery", "Recording paper" là thiết bị đi kèm, không phải máy chính). Chỉ chọn main khi tem là của chính máy chính.
- product: tên sản phẩm ngắn gọn bằng tiếng Việt kèm tên tiếng Anh in trên tem, ví dụ "Dây cáp điện tim 12 đạo trình (12-Lead Patient Cable)".
- Thuật ngữ thường gặp: Electrode = điện cực; Welsh / Suction / Chest electrode = điện cực ngực (bóp cao su); Limb clamp electrode = điện cực chi (kẹp);
  Patient cable / Lead set / Trunk cable = dây cáp điện tim; Battery / Li-ion / UN3480 / UN3481 = pin; Recording paper / Thermal paper = giấy in nhiệt;
  Power supply / Adapter = bộ nguồn; Power cord = dây nguồn; Probe / Transducer = đầu dò; Cuff = băng đo huyết áp; SpO2 sensor = cảm biến SpO2.
- model: chép đúng model IN TRÊN TEM, thường đứng sau Model, Model No., Type, Typ, Modèle, Modelo, 形名, 型式, 型番, 모델명, 型号. Không chép model từ danh sách ở trên; tem không in model thì để trống.
  Tên sản phẩm (sau 品名, 품명, 产品名称, 名称, Product name, Description, Bezeichnung) đưa vào product, không phải model.
  Với phụ kiện, model là tên/mã của chính phụ kiện đó (ví dụ "12-Lead Patient Cable"), không lấy tên máy mà phụ kiện cắm vào hay dùng kèm (ví dụ chữ "PageWriter Cardiograph" in trên đầu nối cáp).
- Chỉ chọn một loại trong danh sách khi tên thiết bị hoặc model trên tem khớp với loại đó. Nếu tem ghi model khác hẳn mọi model trong danh sách thì chọn other, không đoán là máy chính.
- sn: số series viết liền, bỏ khoảng trắng. CHỈ lấy giá trị đứng ngay sau (cùng hàng, bên phải) hoặc ngay bên dưới (cùng cột) một ký hiệu số series:
  SN, S/N, Serial No., SER, Service Tag, ký hiệu SN trong ô vuông, (21) trong mã GS1, N°, hoặc "No." đứng riêng,
  Serien-Nr., N° de série, Número de serie, 製造番号, シリアル番号, 序列号, 出厂编号, 제조번호, 일련번호. Không ghép ký hiệu ở cột/hàng này với con số ở cột/hàng khác.
  KHÔNG lấy số sau LOT, REF, Cat. No., P/N, Part No., Model No., PO, Order, Board No., AWB, số kiện, số container, mã vạch không có ký hiệu. Không có ký hiệu số series thì để trống, dù trên tem có nhiều con số.
  Mã GS1: (01) là GTIN, (10) là LOT, (17) là hạn dùng – không phải SN; chỉ (21) là SN.
- sn_list: tem in nhiều số series (hộp nhiều cái, bảng S/N) thì liệt kê từng số, sn là số đầu tiên. Tem một số series thì sn_list = [].
- sn_marker: chép đúng ký hiệu in ngay trước số series (ví dụ "SN", "S/N", "Serial No.", "(21)"). Để trống nếu sn trống.
- ref: ký mã hiệu in trên tem (sau REF, Cat. No., P/N, Part No.), viết liền. Để trống nếu không có, không lấy SN hay model vào đây.
- mfg_date: ngày sản xuất đúng như in trên tem, hoặc giá trị sau (11) dạng YYMMDD. Để trống nếu không có.
- year: năm sản xuất 4 chữ số, suy từ mfg_date nếu có.
- maker: tên hãng / thương hiệu sản xuất in trên tem (ví dụ "LG", "Dell", "Philips"), viết bằng chữ Latin như in trên tem (tem in "フクダ電子株式会社 FUKUDA DENSHI" -> "Fukuda Denshi"),
  bỏ đuôi pháp lý (Co., Ltd., Inc., GmbH, S.A., 株式会社, (주)). KHÔNG lấy nhà nhập khẩu, nhà phân phối (Imported by, Distributed by, Nhà nhập khẩu, Nhà phân phối).
- country: nước sản xuất bằng tiếng Việt (MADE IN JAPAN / 日本製 -> Nhật Bản, MADE IN CHINA -> Trung Quốc, USA -> Mỹ, KOREA / 대한민국 -> Hàn Quốc, GERMANY -> Đức,
  FINLAND -> Phần Lan, AUSTRALIA -> Úc, NETHERLANDS -> Hà Lan, SWEDEN -> Thụy Điển; nước khác giữ tên tiếng Anh, ví dụ Mexico, Ireland, Malaysia).
- Không bịa thông tin. Trường nào không thấy trên tem thì để chuỗi rỗng.
- confidence: 0..1, mức chắc chắn về loại và số series.
- text: chép lại các dòng chữ chính trên tem."""


PHOTO_TYPES = ["tem", "van_chuyen", "giay_to", "bao_bi", "thiet_bi", "khac"]


def _schema(kinds: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {
            "photo": {"type": "string", "enum": PHOTO_TYPES},
            "kind": {"type": "string", "enum": kinds},
            "model": {"type": "string"},
            "sn": {"type": "string"},
            "sn_list": {"type": "array", "items": {"type": "string"}},
            "sn_marker": {"type": "string"},
            "ref": {"type": "string"},
            "product": {"type": "string"},
            "mfg_date": {"type": "string"},
            "year": {"type": "string"},
            "maker": {"type": "string"},
            "country": {"type": "string"},
            "confidence": {"type": "number"},
            "text": {"type": "string"},
        },
        "required": ["photo", "kind", "product", "model", "sn", "sn_list", "sn_marker", "ref", "mfg_date", "year", "maker", "country", "confidence", "text"],
    }


def labeled_rows(item: dict) -> list[dict]:
    if not item:
        return [{"key": "main", "ten": "Tem của máy chính (thiết bị lớn nhất, có tên máy và model)", "model": "", "nhan_dien": ""}]
    rows = [{"key": "main", "ten": f"Máy chính {item.get('ten_hang', '')}", "model": item.get("model", ""), "nhan_dien": item.get("nhan_dien", "")}]
    for i, acc in enumerate(item.get("phu_kien", []), start=1):
        name = acc.get("ten", "").lstrip("- ").strip()
        if MAIN_BODY.match(name):
            continue
        rows.append({"key": acc.get("key") or f"a{i}", "ten": name, "model": acc.get("model", "") if acc.get("co_tem") else "", "nhan_dien": acc.get("nhan_dien", "")})
    return rows


MAIN_BODY = re.compile(r"(?i)^(máy chính|thân máy|thiết bị chính|bộ máy chính|thân chính|máy chủ|main unit|main body)\b(?!\s*xác)")


def _normalize_year(result: dict) -> str:
    year = (result.get("year") or "").strip()
    if re.fullmatch(r"(19|20)\d{2}", year):
        return year
    date = (result.get("mfg_date") or "").strip()
    match = re.fullmatch(r"(\d{2})(\d{2})(\d{2})", date)
    if match and 1 <= int(match.group(2)) <= 12:
        return f"20{match.group(1)}"
    match = re.search(r"(?<!\d)(19|20)\d{2}(?!\d)", date)
    if match:
        return match.group(0)
    return ""


def _normalize_country(value: str) -> str:
    value = unicodedata.normalize("NFC", (value or "").strip())
    upper = re.sub(r"^(MADE IN|MANUFACTURED IN|ASSEMBLED IN|PRODUCT OF|BUILT IN)\s+(THE\s+)?", "", value.upper()).strip(" .")
    upper = re.sub(r"製$", "", upper)
    return COUNTRIES.get(upper) or next((v for v in COUNTRIES.values() if v.upper() == upper), value)


def normalize_result(result: dict, kinds: list[str]) -> dict:
    photo = result.get("photo") if result.get("photo") in PHOTO_TYPES else "tem"
    if photo != "tem":
        return {"kind": "none", "photo": photo, "model": "", "sn": "", "sn_list": [], "product": "", "ref": "", "mfg_date": "",
                "year": "", "maker": "", "country": "", "confidence": 0.0, "text": ""}
    kind = result.get("kind") if result.get("kind") in kinds else "other"
    listed = [s for s in result.get("sn_list") or [] if isinstance(s, str) and s.strip()]
    sns = (verify.split_sns(" ".join(listed)) if len(listed) > 1 else []) or verify.split_sns(result.get("sn") or "")
    sns = list(dict.fromkeys(re.sub(r"\s+", "", s).strip(" ;,.") for s in sns))
    sn = sns[0] if sns else re.sub(r"\s+", "", result.get("sn") or "").strip(" ;,.")
    ref = re.sub(r"\s+", "", result.get("ref") or "").strip(" ;,.")
    fixed = verify.gs1_fix({"sn": sn, "sn_list": sns, "sn_marker": result.get("sn_marker") or "", "ref": ref,
                            "mfg_date": result.get("mfg_date") or "", "year": result.get("year") or ""}, result.get("text") or "")
    sn, sns, ref = fixed["sn"], fixed["sn_list"], fixed["ref"]
    if sn and verify._marker_verdict(fixed["sn_marker"]) is False:
        sn, sns = "", []
    if sn and ref and verify._norm(sn) == verify._norm(ref):
        sn, sns = "", []
    try:
        confidence = max(0.0, min(1.0, float(result.get("confidence") or 0)))
    except (TypeError, ValueError):
        confidence = 0.0
    return {
        "kind": kind,
        "photo": photo,
        "model": (result.get("model") or "").strip(),
        "sn": sn,
        "sn_list": sns if len(sns) > 1 else [],
        "sn_marker": fixed["sn_marker"].strip()[:30] if sn else "",
        "product": (result.get("product") or "").strip()[:120],
        "ref": ref,
        "mfg_date": fixed["mfg_date"].strip(),
        "year": _normalize_year(fixed),
        "maker": (result.get("maker") or "").strip(),
        "country": _normalize_country(result.get("country") or ""),
        "confidence": confidence,
        "text": (result.get("text") or "").strip()[:1000],
    }


async def _complete(client: httpx.AsyncClient, payload: dict) -> str:
    resp = await client.post(
        f"{config.VISION_BASE_URL}/chat/completions",
        json=payload,
        headers={"Authorization": f"Bearer {config.VISION_API_KEY}"},
    )
    resp.raise_for_status()
    content = resp.json()["choices"][0]["message"]["content"] or ""
    return re.sub(r"^```(?:json)?|```$", "", content.strip()).strip()


_FIELD_RE = re.compile(r'"(\w+)"\s*:\s*("(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?)')


def _parse(content: str) -> Optional[dict]:
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        pass
    fields = {key: json.loads(value) for key, value in _FIELD_RE.findall(content)}
    return fields if fields.get("photo") and fields.get("photo") != "tem" or fields.get("kind") and "sn" in fields else None


async def analyze(jpeg: bytes, item: dict, client: Optional[httpx.AsyncClient] = None) -> dict:
    rows = labeled_rows(item)
    kinds = [r["key"] for r in rows] + ["other", "none"]
    candidates = "\n".join(
        f"- {r['key']}: {r['ten']}" + (f" (model {r['model']})" if r["model"] else "") + (f". Gợi ý: {r['nhan_dien']}" if r["nhan_dien"] else "")
        for r in rows
    )
    prompt = PROMPT.format(
        group_name=item.get("ten_hang") or "chưa xác định",
        group_model=item.get("model") or "chưa biết, hãy đọc từ tem",
        candidates=candidates,
    )
    payload = {
        "model": config.VISION_MODEL,
        "temperature": 0,
        "max_tokens": 700,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}},
                    {"type": "text", "text": prompt},
                ],
            }
        ],
        "response_format": {"type": "json_schema", "json_schema": {"name": "label", "schema": _schema(kinds)}},
    }
    own_client = client is None
    client = client or httpx.AsyncClient(timeout=config.VISION_TIMEOUT)
    try:
        result = _parse(await _complete(client, payload))
        if result is None:
            payload["frequency_penalty"] = 0.5
            payload["messages"][0]["content"][1]["text"] += "\n- text: tối đa 5 dòng ngắn, không lặp lại."
            result = _parse(await _complete(client, payload))
        if result is None:
            raise ValueError("AI trả kết quả không hợp lệ")
        return normalize_result(result, kinds)
    finally:
        if own_client:
            await client.aclose()


async def health() -> bool:
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            resp = await client.get(f"{config.VISION_BASE_URL}/models", headers={"Authorization": f"Bearer {config.VISION_API_KEY}"})
            return resp.status_code == 200
    except Exception:
        return False
