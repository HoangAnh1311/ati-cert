"""GS1 / HIBC / plain symbol parsing (app.barcode.parse, fields): synthetic strings, no image."""
import datetime
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from app import barcode

GS = barcode.GS
TODAY = datetime.date(2026, 12, 11)
ok = n = 0


def check(title, got, want):
    global ok, n
    good = got == want
    ok += good
    n += 1
    print(f"{'OK ' if good else 'ERR'} [{title}] {got!r}" + ("" if good else f" ≠ {want!r}"))


def p(text, sid="]d2", fmt="DataMatrix", keys=("kind", "gtin", "lot", "sn", "ref", "prod_date", "exp_date")):
    out = barcode.parse({"text": text, "sid": sid, "format": fmt}, TODAY)
    return {k: out[k] for k in keys if k in out}


check("check digit ok", barcode.check_digit_ok("04987669101452"), True)
check("check digit wrong", barcode.check_digit_ok("04987669101453"), False)
check("GTIN-13 check digit", barcode.check_digit_ok("4006381333931"), True)

# GS1 DataMatrix / GS1-128: FNC1 as GS, fixed-length AIs need none
check("dm (01)(21) fixed then variable", p("0104987669101452" + "21Y2051179"),
      {"kind": "gs1", "gtin": "04987669101452", "sn": "Y2051179"})
check("dm (01)(10)GS(11)GS(241)", p("010081160801274210CG07271" + GS + "11260730" + GS + "241VIRID"),
      {"kind": "gs1", "gtin": "00811608012742", "lot": "CG07271", "prod_date": "2026-07-30", "ref": "VIRID"})
check("gs1-128 (17)(10)GS(30)", p("17280727106092986" + GS + "3010", "]C1", "Code128"),
      {"kind": "gs1", "lot": "6092986", "exp_date": "2028-07-27"})
check("variable field ends at GS, next AI parsed", p("10ABC123" + GS + "21SN0001" + GS + "240REF-77"),
      {"kind": "gs1", "lot": "ABC123", "sn": "SN0001", "ref": "REF-77"})
check("leading FNC1 tolerated", p(GS + "0104987669101452" + "21X1"), {"kind": "gs1", "gtin": "04987669101452", "sn": "X1"})
check("(17) day 00 = end of month", p("0104987669101452" + "17310700")["exp_date"], "2031-07-31")
check("(11) day 00 = the month", p("0104987669101452" + "11260500")["prod_date"], "2026-05-01")

# human-readable form inside the data (some printers encode the parentheses)
check("HRI parentheses in a plain Code 128", p("(01)04987669101452(21)Y2051178", "]C0", "Code128"),
      {"kind": "gs1", "gtin": "04987669101452", "sn": "Y2051178"})
check("HRI with a GS1 symbology", p("(01)00811608012735(10)CG05212(11)260527(241)VCAPS"),
      {"kind": "gs1", "gtin": "00811608012735", "lot": "CG05212", "prod_date": "2026-05-27", "ref": "VCAPS"})

# GS1 data in a non-GS1 DataMatrix (no leading FNC1, no separators): accepted only when it parses fully
check("unseparated ]d1, variable AI last", p("01080593080018531126022410CD0446", "]d1"),
      {"kind": "gs1", "gtin": "08059308001853", "prod_date": "2026-02-24", "lot": "CD0446"})
r = barcode.parse({"text": "01380593080000471126071010SE0408", "sid": "]d1", "format": "DataMatrix"}, TODAY)
check("maker's wrong GTIN check digit: GTIN rejected, LOT kept", (r.get("gtin"), r.get("lot"), r.get("rejected")),
      (None, "SE0408", ["(01)38059308000047: sai check digit"]))
check("16 digits of a shipping Code 128 are not GS1", p("7770221160800002", "]C0", "Code128")["kind"], "plain")
check("(01) + junk is no GS1 (plain value only)", p("0104987669101452XYZ", "]d1")["kind"], "plain")

# impossible values are rejected, the rest of the symbol kept
r = barcode.parse({"text": "0104987669101452" + "11270101" + "21A1", "sid": "]d2"}, TODAY)
check("future production date rejected", (r.get("prod_date"), r.get("sn"), r["rejected"]), (None, "A1", ["(11)270101: ngày sản xuất trong tương lai"]))
r = barcode.parse({"text": "0104987669101452" + "11261301" + "21A1", "sid": "]d2"}, TODAY)
check("month 13 rejected", (r.get("prod_date"), r["rejected"]), (None, ["(11)261301: ngày không hợp lệ"]))
r = barcode.parse({"text": "0104987669101452" + "11260101" + "17250101", "sid": "]d2"}, TODAY)
check("expiry before production rejected", (r.get("prod_date"), r.get("exp_date"), r["rejected"]),
      ("2026-01-01", None, ["(17)2025-01-01: hạn dùng trước ngày sản xuất"]))
check("bad GTIN check digit", barcode.parse({"text": "0104987669101453" + "21A1", "sid": "]d2"}, TODAY).get("gtin"), None)
check("letters in a numeric AI", barcode.parse({"text": "1126O224" + "10X", "sid": "]d2"}, TODAY).get("prod_date"), None)
check("century window: 99 -> 2099? no, 1999", barcode.gs1_date("990101"), datetime.date(1999, 1, 1))

# DataBar omni carries a GTIN only (its text is 14 digits that may start like an AI)
check("DataBar text is a GTIN, not (10)", p("10665367848831", "]e0", "DataBar"), {"kind": "gs1", "gtin": "10665367848831"})
check("DataBar valid GTIN", p("04987669101452", "]e0", "DataBar"), {"kind": "gs1", "gtin": "04987669101452"})

# HIBC (mod-43 check character)
def hibc(body):
    return body + barcode.HIBC_CHARS[sum(barcode.HIBC_CHARS.index(c) for c in body) % 43]


check("HIBC primary", p(hibc("+A123BJC5D6E71"), "]d1"), {"kind": "hibc", "ref": "BJC5D6E7"})
check("HIBC concatenated $ lot", p(hibc("+A123BJC5D6E71/$LOT123"), "]d1"), {"kind": "hibc", "ref": "BJC5D6E7", "lot": "LOT123"})
check("HIBC concatenated $$3 expiry + lot", p(hibc("+A123BJC5D6E71/$$3281231LOT9"), "]d1"),
      {"kind": "hibc", "ref": "BJC5D6E7", "lot": "LOT9", "exp_date": "2028-12-31"})
check("HIBC concatenated $+ serial", p(hibc("+A123BJC5D6E71/$+SER42"), "]d1"), {"kind": "hibc", "ref": "BJC5D6E7", "sn": "SER42"})
check("HIBC secondary alone (link char)", p(hibc("+$$0928LOT77L"), "]d1"), {"kind": "hibc", "lot": "LOT77", "exp_date": "2028-09-30"})
check("HIBC MMYY expiry", p(hibc("+$$1227AB12L"), "]d1"), {"kind": "hibc", "lot": "AB12", "exp_date": "2027-12-31"})
check("HIBC wrong check char", p("+A123BJC5D6E71X", "]d1")["kind"], "other")
check("not HIBC: plus inside text", p("HBIC10003580+DSGN+S0008+", "]C0", "Code128")["kind"], "other")

# plain values and URLs: confirm a model read, never fill on their own
check("plain Code 128", barcode.parse({"text": "251202-87830210", "sid": "]C0"}, TODAY), {"kind": "plain", "plain": "251202-87830210", "raw": "251202-87830210"})
check("URL serial parameter", p("http://support.example.vn/#/dangkybh?Serial=251202-87830192", "]Q1", "QRCode", ("kind", "plain")),
      {"kind": "url", "plain": "251202-87830192"})
check("URL without serial", p("https://example.vn/", "]Q1", "QRCode", ("kind", "plain")), {"kind": "url"})

# fields(): several symbols of one photo, browser symbols first, duplicates once
f = barcode.fields([{"text": "0104987669101452" + "21Y2051179", "sid": "]d2"}, {"text": "(01)04987669101452(21)Y2051179", "sid": "]C1"}],
                   [{"text": "0104987669101452" + "21Y2051179", "sid": "]d2"}])
check("fields dedupe across sources", (f["sn"], f["gtin"], len(f["raw"])), (["Y2051179"], ["04987669101452"], 2))
f = barcode.fields([{"text": "01080593080001531126031010M61748", "sid": "]d1"}, {"text": "01080593080001531126011410M61712", "sid": "]d1"}])
check("fields: one year from two dates of one year", (f["lot"], f["year"]), (["M61748", "M61712"], "2026"))
f = barcode.fields([{"text": "0108059308001853" + "1125022410A", "sid": "]d1"}, {"text": "0108059308001853" + "1126022410B", "sid": "]d1"}])
check("fields: two years -> no year", f["year"], "")
check("fields of nothing", barcode.fields([])["raw"], [])

print(f"{ok}/{n}")
sys.exit(0 if ok == n else 1)
