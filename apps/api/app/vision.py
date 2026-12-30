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
Bước 1 – nhìn bố cục trước khi đọc chữ. framing = close chỉ khi một tem rõ nét là chủ thể của ảnh, đọc được ký hiệu ngay cạnh mã.
Nếu thấy nhiều sản phẩm, nhiều túi xếp cạnh nhau, toàn bộ khay hoặc toàn cảnh máy thì framing = overview và photo = thiet_bi.
Không phóng đoán mã từ các tem nhỏ trong ảnh toàn cảnh. Nếu chữ mờ, phản sáng hoặc chỉ thấy logo thì framing = unclear.
Không chép mã từ cấu hình để bù vào ảnh. photo: ảnh này là gì?
- tem: ảnh chụp cận một tem nhãn / nameplate của nhà sản xuất dán hoặc in trên thiết bị, phụ kiện hay hộp sản phẩm, đọc được chữ trên tem.
  Không bắt buộc có SN hoặc model. Chỉ ghi các thông tin đọc được trên tem.
- van_chuyen: tem vận chuyển / logistics: tem kiện hàng, vận đơn (AWB, HAWB, PRO #), tem kho, shipping mark, phiếu đóng gói, tem ghi Consignee / Ship to / Pkg / Cont / "1 of 6"
- giay_to: giấy tờ, văn bản, bảng kê, danh mục, hoá đơn, màn hình máy tính / điện thoại. Tờ giấy in danh mục hàng hoá (dòng có STT, số lượng như
  "01 cái", "0,25 hộp", dấu tick viết tay, thường có bút chỉ vào một dòng) là giay_to, kể cả khi trên giấy in tên / model thiết bị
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
- Mỗi tem là một bản ghi riêng. Chỉ chép từng trường có trên chính tem đó. Có tem không có nghĩa là có SN:
  tem phụ kiện có thể chỉ ghi REF, LOT, Model hoặc năm sản xuất. Vẫn phân loại tem dù không có SN.
  Các tem khác nhau có thể trùng LOT, REF hoặc SN. Không ghép mã của những tem khác nhau thành một bản ghi.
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
  SN, S/N, Serial No., SER, Service Tag (Dell ghi tắt "ST:"; "EX:" / Express Service Code KHÔNG phải SN), ký hiệu SN trong ô vuông, (21) trong mã GS1,
  Serien-Nr., N° de série, Número de serie, 製造番号, シリアル番号, 序列号, 出厂编号, 제조번호, 일련번호. Không ghép ký hiệu ở cột/hàng này với con số ở cột/hàng khác.
  KHÔNG lấy số sau LOT, REF, Cat. No., P/N, Part No., Model No., PO, Order, Board No., AWB, số kiện, số container, mã vạch không có ký hiệu. Không có ký hiệu số series thì để trống, dù trên tem có nhiều con số.
  Mã GS1: (01) là GTIN, (10) là LOT, (17) là hạn dùng – không phải SN; chỉ (21) là SN.
  Dòng hướng dẫn “số seri xem SN trên nhãn” không phải là số seri. Không có giá trị ngay cạnh ký hiệu thì để trống sn, sn_marker và sn_list.
- sn_list: mỗi tem chỉ có một SN hoặc không có SN, để sn_list = []. Chỉ dùng danh sách khi ảnh là bảng S/N chung của nhiều đơn vị cùng sản phẩm và lô, sn là số đầu tiên.
- sn_marker: chép đúng ký hiệu in ngay trước số series (ví dụ "SN", "S/N", "Serial No.", "(21)"). Để trống nếu sn trống.
- ref: ký mã hiệu in trên tem (sau REF, Cat. No., P/N, Part No.), viết liền. Để trống nếu không có, không lấy SN hay model vào đây.
- lot: số lô in trên tem (sau LOT, Lot No., Batch, ký hiệu LOT trong ô vuông, (10) trong mã GS1), viết liền. Để trống nếu không có, không lấy SN hay REF vào đây.
- mfg_date: ngày sản xuất đúng như in trên tem, hoặc giá trị sau (11) dạng YYMMDD. Để trống nếu không có.
- year: năm sản xuất 4 chữ số, suy từ mfg_date nếu có.
- maker: tên hãng / thương hiệu sản xuất in trên tem (ví dụ "LG", "Dell", "Philips"), viết bằng chữ Latin như in trên tem (tem in "フクダ電子株式会社 FUKUDA DENSHI" -> "Fukuda Denshi"),
  bỏ đuôi pháp lý (Co., Ltd., Inc., GmbH, S.A., 株式会社, (주)). KHÔNG lấy nhà nhập khẩu, nhà phân phối (Imported by, Distributed by, Nhà nhập khẩu, Nhà phân phối).
- country: nước sản xuất bằng tiếng Việt (MADE IN JAPAN / 日本製 -> Nhật Bản, MADE IN CHINA -> Trung Quốc, USA -> Mỹ, KOREA / 대한민국 -> Hàn Quốc, GERMANY -> Đức,
  FINLAND -> Phần Lan, AUSTRALIA -> Úc, NETHERLANDS -> Hà Lan, SWEDEN -> Thụy Điển; nước khác giữ tên tiếng Anh, ví dụ Mexico, Ireland, Malaysia).
- Không bịa thông tin. Trường nào không thấy trên tem thì để chuỗi rỗng.
- confidence: 0..1, mức chắc chắn về loại và số series.
- text: chép nguyên văn các dòng in trên tem, ưu tiên các dòng có ký hiệu SN, REF, LOT, Model và mã GS1.
  Giữ cả ký hiệu và giá trị cạnh nhau, mỗi dòng một mã. Không tự thêm ký hiệu hoặc chép từ danh sách thiết bị."""

LABEL_PROMPT = """
- label_box: khung bao sát một tem đang đọc [x1, y1, x2, y2] theo thang 0–1000 của ảnh (góc trên trái là 0, 0).
  Không bao cả sản phẩm hoặc nhiều túi. Không có tem rõ thì để []."""
BOX_PROMPT = """
- sn_box: khung bao dòng chữ in giá trị sn
  (chỉ các ký tự của sn, không gồm ký hiệu SN, KHÔNG phải mã vạch hay mã khác cùng tem). Không có thì để []."""


PHOTO_TYPES = ["tem", "van_chuyen", "giay_to", "bao_bi", "thiet_bi", "khac"]


BOX = {"type": "array", "items": {"type": "integer"}, "maxItems": 4}


def _box(value) -> Optional[list[float]]:
    """A model box on the 0–1000 grid -> [x0, y0, x1, y1] fractions of the photo (any scaled copy can be cropped with it)."""
    if not isinstance(value, list) or len(value) != 4 or not all(isinstance(v, (int, float)) for v in value):
        return None
    x0, y0, x1, y1 = (max(0.0, min(1000.0, float(v))) for v in value)
    if x1 - x0 < 5 or y1 - y0 < 3:
        return None
    return [round(x0 / 1000, 4), round(y0 / 1000, 4), round(x1 / 1000, 4), round(y1 / 1000, 4)]


def _boxes(result: dict, sn: str) -> dict:
    """{label, sn, sn_text}: sn_text is the serial the sn box was given for, so a later change of sn (grounding, the user) is visible."""
    out = {}
    label, sn_box = _box(result.get("label_box")), _box(result.get("sn_box")) if sn else None
    if label:
        out["label"] = label
    if sn_box and (not label or (sn_box[0] >= label[0] - 0.02 and sn_box[1] >= label[1] - 0.02 and sn_box[2] <= label[2] + 0.02 and sn_box[3] <= label[3] + 0.02)):
        out.update(sn=sn_box, sn_text=sn)
    return {"boxes": out} if out else {}


def _schema(kinds: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {
            "framing": {"type": "string", "enum": ["close", "overview", "unclear"]},
            "photo": {"type": "string", "enum": PHOTO_TYPES},
            "text": {"type": "string"},
            "kind": {"type": "string", "enum": kinds},
            "model": {"type": "string"},
            "sn": {"type": "string"},
            "sn_list": {"type": "array", "items": {"type": "string"}},
            "sn_marker": {"type": "string"},
            "ref": {"type": "string"},
            "lot": {"type": "string"},
            "product": {"type": "string"},
            "mfg_date": {"type": "string"},
            "year": {"type": "string"},
            "maker": {"type": "string"},
            "country": {"type": "string"},
            "confidence": {"type": "number"},
            "label_box": BOX,
            **({"sn_box": BOX} if config.VISION_BOXES else {}),
        },
        "required": ["framing", "photo", "kind", "product", "model", "sn", "sn_list", "sn_marker", "ref", "lot", "mfg_date", "year", "maker", "country", "confidence", "text", "label_box"]
                    + (["sn_box"] if config.VISION_BOXES else []),
    }


def labeled_rows(item: dict) -> list[dict]:
    if not item:
        return [{"key": "main", "ten": "Tem của máy chính (thiết bị lớn nhất, có tên máy và model)", "model": "", "ref": "", "nhan_dien": ""}]
    rows = [{"key": "main", "ten": f"Máy chính {item.get('ten_hang', '')}", "model": item.get("model", ""),
             "ref": item.get("ref", ""), "nhan_dien": item.get("nhan_dien", "")}]
    for i, acc in enumerate(item.get("phu_kien", []), start=1):
        name = acc.get("ten", "").lstrip("-+ ").strip()
        if MAIN_BODY.match(name):
            continue
        rows.append({"key": acc.get("key") or f"a{i}", "ten": name, "model": acc.get("model", "") if acc.get("co_tem") else "",
                     "ref": acc.get("ref", ""), "nhan_dien": acc.get("nhan_dien", "")})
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
    if photo == "tem" and "framing" in result:
        box = _box(result.get("label_box"))
        if (result["framing"] != "close" or not box
                or (box[2] - box[0]) * (box[3] - box[1]) < 0.04):
            photo = "thiet_bi"
    if photo != "tem":
        return {"kind": "none", "photo": photo, "model": "", "sn": "", "sn_list": [], "product": "", "ref": "", "lot": "", "mfg_date": "",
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
    tag = re.search(r"(?i)(?:\bST|service\s*tag(?:\s*\(S/N\))?)\s*[:：#]\s*([A-Z0-9]{5,8})\b", result.get("text") or "")
    if tag and verify._norm(sn) != verify._norm(tag.group(1)):
        # Dell: the Service Tag is the serial, the Express Service Code (EX) and the label's other numbers are not
        sn, sns, fixed["sn_marker"] = tag.group(1).upper(), [], "Service Tag"
        if verify._norm(ref) == verify._norm(sn):
            ref = ""
    if sn and verify._marker_verdict(fixed["sn_marker"]) is False:
        sn, sns = "", []
    lot = re.sub(r"\s+", "", result.get("lot") or "").strip(" ;,.") or verify.gs1(result.get("text") or "").get("10", "")
    if sn and ref and verify._norm(sn) == verify._norm(ref):
        sn, sns = "", []
    if sn and lot and verify._norm(sn) == verify._norm(lot):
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
        "lot": lot,
        "mfg_date": fixed["mfg_date"].strip(),
        "year": _normalize_year(fixed),
        "maker": (result.get("maker") or "").strip(),
        "country": _normalize_country(result.get("country") or ""),
        "confidence": confidence,
        "text": (result.get("text") or "").strip()[:1000],
        **_boxes(result, sn),
    }


async def _complete(client: httpx.AsyncClient, payload: dict) -> str:
    # thinking models (Qwen3.5) answer directly with thinking off; templates without the switch ignore it
    payload = {**payload, "chat_template_kwargs": {"enable_thinking": False}}
    resp = await client.post(
        f"{config.VISION_BASE_URL}/chat/completions",
        json=payload,
        headers={"Authorization": f"Bearer {config.VISION_API_KEY}"},
    )
    resp.raise_for_status()
    content = resp.json()["choices"][0]["message"]["content"] or ""
    content = re.sub(r"^\s*<think>.*?</think>", "", content, flags=re.S)
    return re.sub(r"^```(?:json)?|```$", "", content.strip()).strip()


_FIELD_RE = re.compile(r'"(\w+)"\s*:\s*("(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?)')


def _parse(content: str) -> Optional[dict]:
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        pass
    fields = {key: json.loads(value) for key, value in _FIELD_RE.findall(content)}
    return fields if fields.get("photo") and fields.get("photo") != "tem" or fields.get("kind") and "sn" in fields else None


# quantities, notes and form fields as printed on a request sheet, not on a maker's label (an importer sticker's
# "Quantity: 1 unit" / "Pack: 1 box of 4 vials" is a label)
PAPER_QTY = re.compile(r"(?i)(?<!lượng)(?<!lượng )(?<!cách)(?<!cách )[:：]\s*\d{1,3}(?:[.,]\d{1,3})?\s*"
                       r"(?:hộp|cái|bộ|chiếc|lọ|chai|cuộn|túi|thùng|tuýp|kit|bình|can)(?![\wà-ỹđ])(?!\s*[x×*]\s*\d)"
                       r"|[:：]\s*0[.,]\d{1,3}\s*(?:[x×]\s*\d|(?:hộp|lọ|chai|bộ|cái|kit|bình|can)(?![\wà-ỹđ]))"
                       r"|\(\s*mua tại\b|(?P<lot_heading>\bsố lot\s*[:：])|máy chính\s*[:：]|\btên thiết bị\W{0,5}đơn vị\b|\bmới 100\s*%")


def looks_like_sheet(ai: dict) -> bool:
    """A grounded LOT heading alone is not a form. Other sheet markers still count."""
    text = "\n".join([ai.get("product") or "", ai.get("text") or ""])
    matches = list(PAPER_QTY.finditer(text))
    if not ai.get("sn") and ai.get("lot") and any(m.lastgroup == "lot_heading" for m in matches):
        if verify.validate_codes(ai).get("lot"):
            matches = [m for m in matches if m.lastgroup != "lot_heading"]
    return len(matches) >= (2 if ai.get("sn") else 1)

# The sheet pointer is read in two calls: the tip point on the whole photo (the model places it well), then the row at
# the tip on a crop with the tip ringed. Asked in one go on the whole photo, the model names the row next to the tip
# (mostly the one the pen body lies over) on about half of the sheets.
POINTER_TIP_PROMPT = """Ảnh chụp tờ giấy danh mục hàng hoá (bảng kẻ ô, ảnh có thể xoay ngang hay dọc). Giám định viên có thể đặt một vật
bất kỳ (đầu bút, ngón tay, thước, que, nắp bút, mũi tên vẽ tay…) để chỉ vào một mục của bảng. Dấu viết tay (dấu tích,
khoanh tròn, "x2") không phải vật chỉ.
- pointed: true khi điểm tận cùng của vật chỉ (ngòi bút, đầu ngón tay, mũi tên) nằm trên vùng bảng in của tờ giấy, chạm
  hoặc sát một dòng / ô. false khi không có vật chỉ, hoặc ảnh chụp toàn cảnh hàng hoá mà bút / ngón tay chỉ tình cờ nằm
  trên giấy, hoặc vật chỉ nằm ngoài bảng.
- tip: toạ độ [x, y] của điểm tận cùng đó, thang 0–1000 của ảnh (góc trên trái là 0, 0). pointed = false thì []."""

POINTER_PROMPT = """Ảnh cắt từ tờ giấy danh mục hàng hoá: một bảng kẻ ô. Vòng tròn ĐỎ đánh dấu chỗ được cho là điểm tận cùng của
vật chỉ (đầu bút / ngón tay…) mà giám định viên đặt vào mục sắp chụp tem. Dấu viết tay (dấu tích, khoanh tròn xanh, "x2")
không liên quan.
- pointed: true nếu vòng tròn đỏ nằm trên bảng chữ in và có vật chỉ (bút, ngón tay, thước…) với đầu ngay tại vòng tròn.
  false nếu không thấy bảng chữ in quanh vòng tròn hoặc đầu vật chỉ không ở đó.
- line: mỗi mục của bảng là một hàng ngang nằm giữa hai đường kẻ ngang. Tìm hàng có vòng tròn đỏ nằm bên trong (vòng tròn
  nằm trên đường kẻ thì lấy hàng chứa đầu vật chỉ) và chép nguyên văn dòng chữ IN đầu tiên của hàng đó (tên mục, ví dụ
  "Đầu bọc Sleeve: 10 cái"), ưu tiên cột ghi tên hàng / cấu hình; không chép dòng phụ như "(Tích hợp theo chính máy)",
  "Model: …" nếu thấy được dòng tên mục. Không xét hàng bên trên hay bên dưới dù chữ của chúng gần vòng tròn hơn.
- stt: số thứ tự (STT) in trên hàng đó nếu thấy. Không có thì để trống.
- key: hàng đó thuộc mục nào trong danh sách sau (chọn theo tên / model trùng với dòng đã chép):
{candidates}
  - none: không thuộc mục nào trong danh sách."""

POINTER_CROP = 0.36  # crop side, as a share of the photo's long side, centred on the tip


def _tip_schema() -> dict:
    num = {"type": "number"}
    return {"type": "object", "properties": {"pointed": {"type": "boolean"}, "tip": {"type": "array", "items": num}},
            "required": ["pointed", "tip"]}


def _pointer_schema(kinds: list[str]) -> dict:
    return {"type": "object", "properties": {"pointed": {"type": "boolean"}, "line": {"type": "string"}, "stt": {"type": "string"},
                                             "key": {"type": "string", "enum": kinds}},
            "required": ["pointed", "line", "stt", "key"]}


def _pointer_crop(jpeg: bytes, tip: list) -> bytes:
    """Square crop around the tip (0–1000 grid) with the tip ringed in red; the photo as is when it cannot be decoded."""
    import io
    from PIL import Image, ImageDraw
    try:
        im = Image.open(io.BytesIO(jpeg)).convert("RGB")
        x, y = (max(0.0, min(1000.0, float(v))) / 1000 for v in tip)
    except Exception:
        return jpeg
    w, h = im.size
    side = int(max(w, h) * POINTER_CROP)
    cx, cy = x * w, y * h
    x0 = int(min(max(cx - side / 2, 0), max(w - side, 0)))
    y0 = int(min(max(cy - side / 2, 0), max(h - side, 0)))
    crop = im.crop((x0, y0, min(x0 + side, w), min(y0 + side, h)))
    r = max(6, side // 40)
    ImageDraw.Draw(crop).ellipse((cx - x0 - r, cy - y0 - r, cx - x0 + r, cy - y0 + r), outline=(255, 0, 0), width=max(3, r // 3))
    buf = io.BytesIO()
    crop.save(buf, "JPEG", quality=90)
    return buf.getvalue()


GENERIC = {"máy", "bộ", "thiết", "bị", "hệ", "thống", "dùng", "cho", "kèm", "và", "có", "các", "loại", "tích", "hợp", "mua", "tại",
           "việt", "nam", "hãng", "gửi", "cái", "chiếc", "của", "với", "the", "of", "and", "for", "with", "unit"}
QTY_TAIL = re.compile(r"(?i)[:：]?\s*\d{1,3}(?:[.,]\d{1,3})?\s*(?:hộp|cái|bộ|chiếc|lọ|chai|cuộn|túi|thùng|tuýp|kit)(?![\wà-ỹđ]).*$")


def name_words(text: str) -> set:
    """Distinctive words of a row name / label product: no sheet quantity ("…: 0,25 box"), no generic words."""
    text = QTY_TAIL.sub("", unicodedata.normalize("NFC", (text or "").lower()))
    return {w for w in re.findall(r"[0-9a-zà-ỹđ]+", text) if (len(w) > 1 or w.isdigit()) and w not in GENERIC}


def _compact(text: str) -> str:
    text = unicodedata.normalize("NFD", QTY_TAIL.sub("", unicodedata.normalize("NFC", (text or "").lower())).replace("đ", "d"))
    return re.sub(r"[^0-9a-z]", "", "".join(c for c in text if not unicodedata.combining(c)))


def pointer_key(found: dict, rows: list[dict]) -> str:
    """Row the pen points at. The copied line decides when it is (a cut piece of) exactly one row name, or holds a whole
    row name; the model's pick breaks ties between rows the cut line fits, and stands unless the line names another row."""
    if not found.get("pointed"):
        return ""
    keys = {r["key"] for r in rows}
    pick = found.get("key") if found.get("key") in keys else ""
    cut = _compact(found.get("line"))
    if len(cut) >= 5:
        names = {r["key"]: _compact(r["ten"]) for r in rows}
        fits = [k for k, name in names.items() if name and cut in name]
        if len(fits) == 1 or pick in fits:
            return fits[0] if len(fits) == 1 else pick
        held = sorted((k for k, name in names.items() if len(name) >= 5 and name in cut), key=lambda k: -len(names[k]))
        if held:
            return held[0]
        if fits:
            return ""
    line = name_words(found.get("line"))

    def overlap(row):
        name = name_words(row["ten"]) | name_words(row.get("model"))
        return len(line & name) / len(name) if name else 0.0

    best = max(rows, key=overlap) if line else None
    picked = overlap(next(r for r in rows if r["key"] == pick)) if pick and line else None
    if best and overlap(best) >= 0.6 and (not pick or picked < 0.3 or (overlap(best) >= 0.9 and overlap(best) - picked >= 0.3)):
        return best["key"]
    if len(line) >= 2 and (not best or overlap(best) < 0.3) and (picked or 0) < 0.3:
        return ""
    return pick


def _candidates(rows: list[dict]) -> str:
    return "\n".join(
        f"- {r['key']}: {r['ten']}" + (f" (model {r['model']})" if r["model"] else "") + (f". Gợi ý: {r['nhan_dien']}" if r["nhan_dien"] else "")
        for r in rows
    )


async def pointer(jpeg: bytes, item: dict, client: httpx.AsyncClient, rows: Optional[list] = None) -> dict:
    rows = rows if rows is not None else labeled_rows(item)
    kinds = [r["key"] for r in rows] + ["none"]

    def payload(image: bytes, text: str, name: str, schema: dict, tokens: int) -> dict:
        return {"model": config.VISION_MODEL, "temperature": 0, "max_tokens": tokens,
                "messages": [{"role": "user", "content": [
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(image).decode()}},
                    {"type": "text", "text": text}]}],
                "response_format": {"type": "json_schema", "json_schema": {"name": name, "schema": schema}}}

    tip = _parse(await _complete(client, payload(jpeg, POINTER_TIP_PROMPT, "pointer_tip", _tip_schema(), 100))) or {}
    point = tip.get("tip") if isinstance(tip.get("tip"), list) else []
    if not tip.get("pointed") or len(point) != 2:
        return {"pointer": "", "pointer_line": "", "pointer_stt": ""}
    crop = _pointer_crop(jpeg, point)
    found = _parse(await _complete(client, payload(crop, POINTER_PROMPT.format(candidates=_candidates(rows)), "pointer",
                                                   _pointer_schema(kinds), 300))) or {}
    return {"pointer": pointer_key(found, rows), "pointer_line": (found.get("line") or "").strip()[:200], "pointer_stt": (found.get("stt") or "").strip()[:20]}


async def analyze(jpeg: bytes, item: dict, client: Optional[httpx.AsyncClient] = None, rows: Optional[list] = None) -> dict:
    """rows: candidate rows to pick from instead of the item's own (a cert-level pool photo: every group's rows)."""
    pool_rows = rows
    rows = rows if rows is not None else labeled_rows(item)
    kinds = [r["key"] for r in rows] + ["other", "none"]
    candidates = _candidates(rows)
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
                    {"type": "text", "text": prompt + LABEL_PROMPT + (BOX_PROMPT if config.VISION_BOXES else "")},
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
            payload["messages"][0]["content"][1]["text"] += "\n- text: tối đa 5 dòng ngắn, ưu tiên ký hiệu và mã, không lặp lại."
            result = _parse(await _complete(client, payload))
        if result is None:
            raise ValueError("AI trả kết quả không hợp lệ")
        result.setdefault("framing", "unclear")
        out = normalize_result(result, kinds)
        if out["photo"] == "tem" and not out["sn"] and looks_like_sheet(out):
            out = {**normalize_result({"photo": "giay_to"}, kinds), "text": out["text"]}
        if out["photo"] == "giay_to" and item:
            out.update(await pointer(jpeg, item, client, pool_rows))
        return out
    finally:
        if own_client:
            await client.aclose()


REREAD_PROMPT = """Ảnh chụp tem nhãn. Lần đọc trước thấy số series (S/N) là "{sn}"{marker}, nhưng có ký tự dễ nhầm: {doubt}.
Hãy nhìn kỹ lại đúng dòng số series đó trên ảnh và đọc lại từng ký tự, không đoán theo lần đọc trước:
- chữ O tròn / số 0 hẹp hơn hoặc có gạch chéo, chữ I / số 1 có chân, chữ S / số 5 có nét ngang trên, chữ B / số 8, chữ Z / số 2,
  chữ G / số 6. Chữ in hoa hay số phải theo hình dạng nét trên tem, không theo thói quen.
- marker: ký hiệu in ngay trước số (SN, S/N, Serial No., (21), ký hiệu SN trong ô...), để trống nếu không có.
- spelled: số series, các ký tự cách nhau bởi một dấu cách (ví dụ "C O E 2 6 0 0 7 1"). Để trống nếu không thấy rõ dòng này.
- where: device = tem gắn trên chính thiết bị; packaging = tem / nhãn trên hộp, thùng, kiện, bao bì; document = giấy tờ,
  phiếu, hoá đơn, danh mục; unknown = không rõ."""


async def reread(jpeg: bytes, sn: str, marker: str, doubt: str, client: httpx.AsyncClient) -> dict:
    """Second look at one serial a first read left ambiguous: {"sn", "marker", "where"} ("sn" empty when not readable)."""
    payload = {
        "model": config.VISION_MODEL,
        "temperature": 0,
        "max_tokens": 200,
        "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}},
            {"type": "text", "text": REREAD_PROMPT.format(sn=sn, marker=f" (sau ký hiệu {marker})" if marker else "", doubt=doubt)}]}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "reread", "schema": {
            "type": "object", "required": ["marker", "spelled", "where"], "properties": {
                "marker": {"type": "string"}, "spelled": {"type": "string"},
                "where": {"type": "string", "enum": ["device", "packaging", "document", "unknown"]}}}}},
    }
    found = _parse(await _complete(client, payload)) or {}
    spelled = re.sub(r"\s+", "", str(found.get("spelled") or "")).upper()[:40]
    return {"sn": spelled, "marker": str(found.get("marker") or "").strip()[:30], "where": found.get("where") or "unknown"}


async def health() -> bool:
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            resp = await client.get(f"{config.VISION_BASE_URL}/models", headers={"Authorization": f"Bearer {config.VISION_API_KEY}"})
            return resp.status_code == 200
    except Exception:
        return False
