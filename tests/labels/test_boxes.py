"""Label / SN boxes from the vision answer (0–1000 grid) -> fractions in ai.boxes, for client-side training crops (no OCR, no LLM)."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from app import config, verify, vision  # noqa: E402

ok = n = 0


def check(title, got, want):
    global ok, n
    good = got == want
    ok += good
    n += 1
    print(f"{'OK ' if good else 'ERR'} [{title}] {got!r}" + ("" if good else f" ≠ {want!r}"))


K = ["main", "other", "none"]
base = {"photo": "tem", "kind": "main", "model": "X1", "ref": "", "sn": "AB12O345", "sn_marker": "SN", "text": "MODEL X1\nSN AB12O345",
        "label_box": [312, 250, 812, 667], "sn_box": [400, 450, 560, 520]}
r = vision.normalize_result(base, K)
check("boxes as fractions", r.get("boxes"), {"label": [0.312, 0.25, 0.812, 0.667], "sn": [0.4, 0.45, 0.56, 0.52], "sn_text": "AB12O345"})
check("raw model boxes not kept", ("label_box" in r, "sn_box" in r), (False, False))
check("clamped to the grid", vision.normalize_result({**base, "label_box": [-20, 0, 1200, 990], "sn_box": []}, K).get("boxes"),
      {"label": [0.0, 0.0, 1.0, 0.99]})
check("empty boxes -> no key", "boxes" in vision.normalize_result({**base, "label_box": [], "sn_box": []}, K), False)
check("degenerate / malformed box dropped", vision.normalize_result({**base, "label_box": [10, 10, 12, 500], "sn_box": [1, 2, "x", 4]}, K).get("boxes"), None)
check("SN box outside the label dropped", vision.normalize_result({**base, "sn_box": [900, 900, 990, 950]}, K).get("boxes"),
      {"label": [0.312, 0.25, 0.812, 0.667]})
check("no SN -> no SN box", vision.normalize_result({**base, "sn": "", "sn_marker": ""}, K).get("boxes"), {"label": [0.312, 0.25, 0.812, 0.667]})
check("not a label -> no boxes", "boxes" in vision.normalize_result({**base, "photo": "giay_to"}, K), False)
check("boxes survive grounding", asyncio.run(verify.ground(r, b"", ["X1"])).get("boxes"), r["boxes"])
schema = vision._schema(K)
check("schema asks for both boxes after the transcript", list(schema["properties"])[-3:] if config.VISION_BOXES else [], ["text", "label_box", "sn_box"] if config.VISION_BOXES else [])
check("box json stays tiny", len(str(r["boxes"])) < 120, True)

print(f"\n{ok}/{n} passed")
sys.exit(0 if ok == n else 1)
