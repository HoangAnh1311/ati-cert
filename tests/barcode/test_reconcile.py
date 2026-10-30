"""app.barcode.reconcile: the vision answer vs the photo's decoded symbols (synthetic answers, no image, no model)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from app import barcode

GS = barcode.GS
ok = n = 0


def check(title, got, want):
    global ok, n
    good = got == want
    ok += good
    n += 1
    print(f"{'OK ' if good else 'ERR'} [{title}] {got!r}" + ("" if good else f" ≠ {want!r}"))


def ai(**kw):
    base = {"photo": "tem", "kind": "a1", "sn": "", "sn_list": [], "sn_marker": "", "ref": "", "lot": "", "mfg_date": "", "year": "", "text": ""}
    return {**base, **kw}


def sym(text, sid="]d2", fmt="DataMatrix"):
    return {"text": text, "sid": sid, "format": fmt}


def run(answer, *symbols):
    return barcode.reconcile(answer, barcode.fields(list(symbols)))


NIDEK = sym("0104987669101452" + "21Y2051178")
VOLK = sym("010081160801274210CG07271" + GS + "11260730" + GS + "241VIRID")
OPTIKON_PEDAL = sym("01380593080001221126050510PS0744", "]d1")
OPTIKON_SLEEVE = sym("0158059308001877112506051730050010251158", "]d1")

a = ai(sn="X1", lot="L1", text="SN X1 LOT L1")
check("nothing decoded: answer unchanged", barcode.reconcile(a, barcode.fields([])), a)
check("no fields at all", barcode.reconcile(a, None), a)

r = run(ai(lot="CQ07271", text="LOT CQ07271"), VOLK)
check("look-alike G/Q: barcode characters", (r["lot"], r["check"]), ("CG07271", "Mã vạch: LOT CG07271 (AI đọc CQ07271)"))
r = run(ai(lot="0G512073"), sym("01080593080005041126070110OG512073", "]d1"))
check("look-alike 0/O", r["lot"], "OG512073")
r = run(ai(sn="Y2O5I178", text="SN Y2O5I178"), NIDEK)
check("look-alike in SN (O/0, I/1)", (r["sn"], r["barcode"]["used"]), ("Y2051178", ["sn"]))
r = run(ai(ref="Vcaps"), sym("(01)00811608012735(10)CG05212(11)260527(241)VCAPS"))
check("same code, other case: the model's print form stays", r["ref"], "Vcaps")

r = run(ai(sn="SE0407", text="SN SE0407"), sym("01080593080000471126071010SE0408", "]d1"))
check("sibling serial (one digit apart) is not a look-alike", (r["sn"], r["lot"]), ("SE0407", ""))

r = run(ai(sn="2026-09-30", text="SN 2026-09-30"), NIDEK)
check("GS1 (21) wins a contradiction", (r["sn"], r["check"]), ("Y2051178", "Mã vạch: SN Y2051178 (AI đọc 2026-09-30)"))
r = run(ai(sn="Y2051179", sn_list=["Y2051179", "Y2051180"], text=""), NIDEK)
check("(21) does not replace a list of serials", r["sn_list"], ["Y2051179", "Y2051180"])

r = run(ai(lot="OC503739", ref="18271-7140", text="REF 18271-7140\nLOT OC503739\n(11)250605(10)251158"), OPTIKON_SLEEVE)
check("LOT box differing from the DataMatrix (10) stays, noted for review",
      (r["lot"], "cần kiểm tra" in r["check"]), ("OC503739", True))
r = run(ai(text="REF 18271-7140\nLOT OC503739\n(11)250605(10)251158"), OPTIKON_SLEEVE)
check("…and the (10) does not fill an empty LOT against the printed LOT box", r["lot"], "")

r = run(ai(lot="PS0744", text="REF 112105\nSN PS0744\n(01)38059308000122\n(11)260505(10)PS0744"), OPTIKON_PEDAL)
check("(10) printed after SN marker is the SN, not the LOT", (r["sn"], r["lot"], r["sn_marker"]), ("PS0744", "", "(10)"))
r = run(ai(sn="PS0744", text="SN PS0744"), OPTIKON_PEDAL)
check("(10) the model read as SN stays SN, no LOT added", (r["sn"], r["lot"]), ("PS0744", ""))
r = run(ai(photo="khong_sn", kind="none", lot="PS0744", text="SN PS0744\n(11)260505(10)PS0744"), OPTIKON_PEDAL)
check("SN-less label: the serial becomes a weak candidate only", (r["sn"], r.get("dropped_sn"), r["lot"]), ("", "PS0744", ""))

two = [sym("01080593080007641125112510OF511280", "]d1"), sym("01080593080007331126010810OG511397", "]d1")]
r = run(ai(text="LOT OF511280\nLOT OG511397"), *two)
check("two products in one photo: no LOT filled", r["lot"], "")
r = run(ai(text="REF 115101\nLOT 0G511397"), two[1])
check("empty LOT filled from (10) shown after the LOT marker", (r["lot"], r["barcode"]["used"]), ("OG511397", ["lot", "year"]))
r = run(ai(text="(11)260108(10)OG511397"), two[1])
check("(10) only in the HRI line (no LOT marker): not filled", r["lot"], "")
r = run(ai(text="nothing about it"), NIDEK)
check("never invent: (21) the transcript does not show is not filled", (r["sn"], r["barcode"]["sn"]), ("", ["Y2051178"]))
r = run(ai(text="(01)04987669101452(21)Y2051178"), NIDEK)
check("(21) the transcript shows fills an empty SN", (r["sn"], r["sn_marker"]), ("Y2051178", "(21)"))
units = [sym("01080593080001531126031010M61747", "]d1"), sym("01080593080001531126031010M61748", "]d1")]
r = run(ai(text="SN M61747\nSN M61748"), *units)
check("several units of one product: SN list", (r["sn"], r["sn_list"]), ("M61747", ["M61747", "M61748"]))

r = run(ai(lot="2026-06-25", ref="280625(10)OG512048", text="LOT 2026-06-25"), sym("01080593080008011126062510OG512048", "]d1"))
check("LOT that is the symbol's date and REF that is a GS1 string are cleared", (r["lot"], r["ref"]), ("", ""))
r = run(ai(ref="OG511789", lot="OG511789"), sym("01080593080004501126041710OG511789", "]d1"))
check("REF equal to the decoded LOT is cleared", (r["ref"], r["lot"]), ("", "OG511789"))
r = run(ai(ref="811608012742"), sym("0811608012742", "]E0", "EAN13"), VOLK)
check("REF that is the GTIN is cleared", r["ref"], "")
r = run(ai(lot="10108059308000047"), sym("01080593080000471126071010SE0408", "]d2"))
check("LOT that contains the GTIN is a GS1 fragment and is cleared", r["lot"], "")

r = run(ai(year="2020", mfg_date="2020-03-14", text=""), units[0])
check("(11) production year wins, with the date", (r["year"], r["mfg_date"], "năm sản xuất 2026" in r["check"]), ("2026", "2026-03-10", True))
r = run(ai(year="", text=""), VOLK)
check("(11) fills an empty year", r["year"], "2026")

r = run(ai(sn="251202-8783O210", text="SN 251202-8783O210"), sym("251202-87830210", "]C0", "Code128"))
check("plain Code 128 confirms a look-alike read", r["sn"], "251202-87830210")
r = run(ai(sn="ABC123", text="SN ABC123"), sym("7770221160800002", "]C0", "Code128"))
check("an unrelated plain code changes nothing", (r["sn"], r.get("check", "")), ("ABC123", ""))

r = run({"photo": "giay_to", "kind": "none", "sn": "", "lot": "", "ref": ""}, NIDEK)
check("not a label: only the decoded values are attached", (r["sn"], r["barcode"]["sn"], "check" in r), ("", ["Y2051178"], False))
r = run(ai(check="Bỏ ref X: AI không chép", lot="0G511397", text="LOT 0G511397"), two[1])
check("notes are appended to the existing check", r["check"].split("; ")[0], "Bỏ ref X: AI không chép")

print(f"{ok}/{n}")
sys.exit(0 if ok == n else 1)
