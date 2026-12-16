"""Offline replay of saved OCR responses through FastAPI, the shipped JS and the Word exporter.

Uses the existing private GSKT-testdata benchmark and split without writing into them.
Only aggregate scores leave the temporary database. No uploads to the live service.
"""
import argparse
import asyncio
from collections import Counter
import importlib.util
import io
import json
import logging
import os
from pathlib import Path
import subprocess
import tempfile

import docx
import httpx

ROOT = Path(__file__).resolve().parents[1]


def client_data(js, data, **state):
    proc = subprocess.run(["node", str(Path(__file__).with_suffix(".js")), str(js)],
                          input=json.dumps(dict(data=data, **state)), text=True,
                          capture_output=True, timeout=90)
    if proc.returncode:
        raise RuntimeError("JS replay failed: " + next(
            (line for line in proc.stderr.splitlines() if "Error:" in line), "see bench/web_replay.js"))
    return json.loads(proc.stdout)


async def measure(bench, app, http, key, stts, step4):
    configs, photos, final_path = bench.set_info(key)
    final = bench.table_rows(final_path)
    cert = (await http.post("/api/certs")).raise_for_status().json()
    cid = cert["id"]
    url = "/api/certs/" + cid
    files = [("files", (p.name, p.read_bytes())) for p in configs]
    state = (await http.post(url + "/cfg/machines", files=files)).raise_for_status().json()
    js = app.config.STATIC_DIR / "app.js"
    # With no preselected STT, use the web's own initial selection, never the answer key.
    stts = stts or client_data(js, cert["data"], configuration=state)
    if not stts or not set(stts).issubset({m["stt"] for m in state["machines"]}):
        return bench.score(final, [])[0], 0, len(photos), False
    (await http.post(url + "/cfg/build", json={"stts": stts})).raise_for_status()
    data = (await http.get(url)).raise_for_status().json()["data"]
    data = client_data(js, data)
    bench.bl.CACHE, bench.bl.CERT_ID = bench.HERE / "cache" / key, cid
    item, rows, _ = app.pool.vision_context(data, {"pool_info": "{}"})
    ais, index = await bench.replay(app, photos, item, rows)
    bench.bl._server_state(app, data, {n: {} for n in ais}, index, ais)
    images = (await http.get(url + "/images?since=0")).raise_for_status().json()
    data = client_data(js, data, images=images["images"], shot_order=images["shot_order"],
                       seq=images.get("seq", {}), step4=step4)
    (await http.put(url, json=data)).raise_for_status()
    if step4:
        (await http.get(url + "/preview")).raise_for_status()
        out = (await http.post(url + "/export")).raise_for_status().content
        # The standard template always has the goods at table 1. The private
        # scorer otherwise picks the largest table, sometimes the header or appendix.
        document = docx.Document(io.BytesIO(out))
        for index, table in enumerate(document.tables):
            if index != 1:
                table._tbl.getparent().remove(table._tbl)
        buf = io.BytesIO()
        document.save(buf)
        out = buf.getvalue()
    else:
        out = (await http.get(url + "/cfg/export")).raise_for_status().content
    return bench.score(final, bench.table_rows(out))[0], len(ais), len(photos), True


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", type=Path, default=ROOT.parent / "GSKT-testdata")
    parser.add_argument("--split", choices=["train", "test"], required=True)
    parser.add_argument("--step4", action="store_true", help="score the standard step-4 goods table instead of cfg/export")
    args = parser.parse_args()
    spec = importlib.util.spec_from_file_location("private_suite", args.suite / "bench.py")
    bench = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench)
    split = json.loads((args.suite / "split.json").read_text())[args.split]
    logging.disable(logging.CRITICAL)
    with tempfile.TemporaryDirectory(prefix="gskt-web-replay-") as tmp:
        os.environ.update(BENCH670_DATA=tmp, GSKT_PASSWORD="")
        app = bench.bl.load_app(ROOT)
        assert app.config.DATA_DIR == Path(tmp)
        total, exact, rows, extra = Counter(), 0, 0, 0
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.main.app),
                                     base_url="http://testserver") as http:
            for key, stts in split.items():
                result, used, count, exported = await measure(bench, app, http, key, stts, args.step4)
                metrics = sum((Counter(result[g]) for g in bench.GROUPS), Counter())
                print(key, "correct/total:", bench.ratio(metrics), "exact rows:", result["exact_rows"],
                      "/", result["rows"], "replayed photos:", used, "/", count,
                      "exported:", exported, flush=True)
                total.update(metrics)
                exact += result["exact_rows"]
                rows += result["rows"]
                extra += result["extra_rows"]
                # Export learns corrections in this isolated DB. Never transfer them to the next case.
                if args.step4:
                    app.db.execute("DELETE FROM kv")
        a, n = bench.ratio(total)
        print(f"{args.split}: {a}/{n} ({100*a/n:.2f}%) fields; {exact}/{rows} rows; {extra} extra rows")


if __name__ == "__main__":
    asyncio.run(main())
