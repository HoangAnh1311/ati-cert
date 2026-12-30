"""Review queues for paired local devices and the legacy SSH reviewer."""
import argparse
import asyncio
import hashlib
import json
import re
import secrets
import sqlite3
import sys
from contextlib import closing, contextmanager

from fastapi import APIRouter, HTTPException, Request, Response

from . import config, db

router = APIRouter(prefix="/api/astra")
COOKIE = "__Host-gskt-astra"
SESSION = 30 * 86400
HEARTBEAT = 35
WORKER = "astra:worker"
PENDING_SECONDS = 300


def _hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


@contextmanager
def _transaction():
    with closing(sqlite3.connect(config.DATA_DIR / "gskt.db")) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE")
        yield conn


def _prefix(digest):
    return f"astra:local:{digest}:" if digest else "astra:"


def _remove_device(conn, digest):
    conn.execute("DELETE FROM review_devices WHERE digest=?", (digest,))
    conn.execute("DELETE FROM kv WHERE key GLOB ?", (_prefix(digest) + "*",))


def _unlink(conn, cookie):
    if cookie:
        row = conn.execute("SELECT digest FROM review_devices WHERE browser=?", (_hash(cookie),)).fetchone()
        if row:
            _remove_device(conn, row["digest"])


def forget_device(request, response):
    with _transaction() as conn:
        _unlink(conn, request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")


def _same_origin(request):
    if (request.headers.get("origin") != "https://" + request.headers["host"]
            or request.headers.get("content-type", "").split(";")[0] != "application/json"):
        raise HTTPException(403, "Confirm from the ATICert web app")


@router.post("/connect")
def connect(payload: dict, request: Request, response: Response):
    """Only the logged-in browser can approve a pending terminal. Never expose the worker key."""
    _same_origin(request)
    digest = payload.get("digest")
    provider = payload.get("provider")
    if (not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest)
            or provider not in ("codex", "claude")):
        raise HTTPException(400, "Invalid device")
    cookie = secrets.token_urlsafe(32)
    with _transaction() as conn:
        now = db.now()
        changed = conn.execute(
            "UPDATE review_devices SET browser=?, expires=? "
            "WHERE digest=? AND provider=? AND browser IS NULL AND expires>?",
            (_hash(cookie), now + SESSION, digest, provider, now))
        if not changed.rowcount:
            raise HTTPException(403, "Expired or already used")
        _unlink(conn, request.cookies.get(COOKIE))
    response.set_cookie(COOKIE, cookie, max_age=SESSION, path="/", secure=True, httponly=True, samesite="strict")
    return {"ok": True}


@router.post("/disconnect")
def disconnect(request: Request, response: Response):
    _same_origin(request)
    forget_device(request, response)
    return {"ok": True}


def _begin(digest, provider):
    if provider not in ("codex", "claude"):
        raise HTTPException(400, "Invalid provider")
    with _transaction() as conn:
        now = db.now()
        for row in conn.execute("SELECT digest FROM review_devices WHERE expires<=?", (now,)).fetchall():
            _remove_device(conn, row["digest"])
        if conn.execute("SELECT count(*) FROM review_devices WHERE browser IS NULL").fetchone()[0] >= 128:
            raise HTTPException(429, "Too many pending devices")
        if not conn.execute("INSERT OR IGNORE INTO review_devices(digest,provider,expires) VALUES(?,?,?)",
                            (digest, provider, now + PENDING_SECONDS)).rowcount:
            raise HTTPException(409, "Device already exists")
    return {"state": "pending", "expires_in": PENDING_SECONDS}


@router.post("/device")
def device(payload: dict, request: Request):
    """Outbound HTTPS only. The bearer authorizes this device, never general API access."""
    match = re.fullmatch(r"Bearer ([A-Za-z0-9_-]{43})", request.headers.get("authorization", ""))
    if not match:
        raise HTTPException(401, "Device key required")
    digest = _hash(match[1])
    action = payload.get("action")
    if action == "begin":
        return _begin(digest, payload.get("provider"))
    if action == "close":
        with _transaction() as conn:
            _remove_device(conn, digest)
        return {"ok": True}
    record = db.query_one("SELECT browser,expires FROM review_devices WHERE digest=?", (digest,))
    if not record or record["expires"] <= db.now():
        raise HTTPException(401, "Device expired or disconnected")
    if action == "poll":
        return {"state": "connected" if record["browser"] else "pending"}
    if not record["browser"]:
        raise HTTPException(403, "Browser approval required")
    if action != "tick" or payload.get("state") not in ("ready", "busy", "error"):
        raise HTTPException(400, "Invalid heartbeat")
    return {"job": _tick(payload, digest)}


def issue_token():
    token = secrets.token_urlsafe(32)
    db.kv_set("astra:pair", [_hash(token), db.now() + 600])
    return token


@router.post("/pair")
def pair(payload: dict, response: Response, request: Request):
    token = payload.get("token")

    def consume(saved):
        if not (saved and isinstance(token, str) and saved[1] > db.now()
                and secrets.compare_digest(saved[0], _hash(token))):
            raise HTTPException(403, "Invalid or expired token")
        return None

    db.kv_update("astra:pair", consume)
    with _transaction() as conn:
        _unlink(conn, request.cookies.get(COOKIE))
    session = secrets.token_urlsafe(32)
    db.kv_set("astra:session:" + _hash(session), db.now() + SESSION)
    response.set_cookie(COOKIE, session, max_age=SESSION, path="/", secure=True, httponly=True, samesite="strict")
    return {"ok": True}


def _revision(cid, now, conn=None, *, partial=False):
    # One consistent read. The image triggers cover OCR, pool edits, purges and deletes.
    sql = """
        SELECT c.data, c.updated_at, sum(i.purged=0) AS n, max(i.updated_at) AS touched,
               sum(i.purged=0 AND i.status='done') AS done,
               sum(i.purged=0 AND i.status NOT IN ('done','error')) AS pending,
               (SELECT max(deleted_at) FROM deleted_images WHERE cert_id=c.id) AS deleted
        FROM certificates c LEFT JOIN images i ON i.cert_id=c.id
        WHERE c.id=? AND c.status='draft'
        GROUP BY c.id
    """
    row = conn.execute(sql, (cid,)).fetchone() if conn else db.query_one(sql, (cid,))
    if not row:
        return None
    data = json.loads(row["data"])
    if not (data.get("groups") or data.get("cfg_sources") or data.get("cfg_draft")):
        return None
    ready = (data.get("groups") and row["done"] and not row["pending"]
             and max(row["updated_at"], row["touched"] or 0, row["deleted"] or 0) < now - 10)
    if not ready and not partial:
        return None
    # Re-saving the same data resets the quiet period, but doesn't cost another review.
    rev = _hash("independent-review-v1:" + row["data"] + str((row["n"], row["touched"], row["deleted"])))
    return rev if ready else "check:" + rev


def _online(worker, now):
    return worker and now - worker["at"] < HEARTBEAT


@router.post("/status")
def status(payload: dict, request: Request):
    session = request.cookies.get(COOKIE)
    now = db.now()
    record = session and db.query_one(
        "SELECT digest,provider FROM review_devices WHERE browser=? AND expires>?", (_hash(session), now))
    if not record and (not session or db.kv_get("astra:session:" + _hash(session), 0) <= now):
        return {"state": "unpaired", "result": None}
    prefix = _prefix(record["digest"] if record else None)
    worker_key = prefix + "worker"
    worker = db.kv_get(worker_key)
    reply = {"state": "offline", "result": None}
    if record:
        reply["provider"] = record["provider"]
    if not _online(worker, now):
        return reply
    reply["state"] = worker["state"]
    cid = payload.get("cert_id")
    if worker["state"] == "error" or not isinstance(cid, str) or not cid:
        return reply
    step = payload.get("step")
    checks = type(step) is int and 1 <= step <= 4
    rev = _revision(cid, now, partial=True)
    if not rev:
        return reply
    cached = db.kv_get(prefix + "cert:" + cid)
    # Navigation saves unchanged data. An identical reviewed revision is still valid
    # during the quiet period, even though a new job cannot start yet.
    if cached and rev == "check:" + cached[0]:
        rev = cached[0]
    elif rev.startswith("check:") and not checks:
        return reply
    if checks:
        saved = db.kv_get(prefix + "checks:" + cid)
        if saved and saved[0] == rev.removeprefix("check:"):
            reply["check"] = saved[1].get(f"step{step}")
            if rev.startswith("check:"):
                return reply
    if cached and cached[0] == rev:
        result = db.kv_get(cached[1])
        if isinstance(result, dict):
            reply["result"] = result["photos"]
            reply["findings"] = result["findings"]
            reply["revision"] = _hash(prefix + rev) if record else rev
        else:
            reply["result"] = result
        if not checks or "check" in reply:
            return reply
    if checks and (worker["state"] == "busy" or not _has_budget(worker, now) or cached and cached[0] == rev):
        if "check" in reply:
            return reply
        rev = "check:" + rev.removeprefix("check:")
    if worker["queue"].get(cid) != rev:
        def enqueue(current):
            if _online(current, db.now()) and current["state"] != "error" and len(current["queue"]) < 20:
                current["queue"][cid] = rev
            return current

        db.kv_update(worker_key, enqueue)
    return reply


def _has_budget(worker, now):
    starts = [t for t in worker["starts"] if t > now - 3600]
    return len(starts) < 20 and (not starts or now - starts[-1] >= 60)


def _prepare(worker, now, *, busy=False):
    """Snapshot outside any write lock. Recheck the revision before handing it out."""
    if not _online(worker, now) or not worker["queue"]:
        return None
    budget = not busy and _has_budget(worker, now)
    first = next(((cid, rev) for cid, rev in worker["queue"].items()
                  if budget or rev.startswith("check:")), None)
    if not first:
        return None
    cid, rev = first
    if not _current(cid, rev, now):
        return cid, rev, None, {}
    try:
        from .astra_review import snapshot

        evidence = snapshot(config.DATA_DIR / "gskt.db", cid)
        bindings = {}
        batch = evidence.get("cases")
        if batch and not rev.startswith("check:"):
            from .astra_judge import compare_images
            from .sequence import order
            images = order([dict(r) for r in db.query(
                "SELECT id,filename,taken_at,taken_src,pool_path,pool_seq,created_at,ai,key_main,key_thumb "
                "FROM images WHERE cert_id=? AND purged=0 ORDER BY created_at,id", (cid,))])
            if not _current(cid, rev, db.now()):
                return cid, rev, None, {}
            bindings = {str(c[0]): images[c[0]-1]["id"] for c in batch}
            if any(images[c[0]-1]["key_main"] or images[c[0]-1]["key_thumb"] for c in batch[:3]):
                data = json.loads(db.query_one("SELECT data FROM certificates WHERE id=?", (cid,))["data"])
                try:
                    asyncio.run(asyncio.wait_for(compare_images(batch, images, data), timeout=6))
                except (asyncio.TimeoutError, OSError):
                    pass
        return cid, rev, evidence, bindings
    except (Exception, SystemExit):  # A bad/deleted draft must not strand other jobs or completions.
        return cid, rev, None, {}


def _put(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO kv(key,value) VALUES(?,?)", (key, json.dumps(value)))


def _current(cid, rev, now, conn=None):
    partial = rev.startswith("check:")
    actual = _revision(cid, now, conn, partial=partial)
    return actual == rev or (partial and actual == rev.removeprefix("check:"))


def _dispatch(conn, worker, prepared, now, prefix):
    cid, rev, evidence, bindings = prepared
    partial = rev.startswith("check:")
    if worker["queue"].get(cid) != rev or (not partial and not _has_budget(worker, now)):
        return None
    del worker["queue"][cid]
    if not evidence or not _current(cid, rev, now, conn):
        return None
    if "step1" in evidence:
        from .astra_review import summary
        _put(conn, prefix + "checks:" + cid, [rev.removeprefix("check:"), summary(evidence)])
    if partial:
        return None
    batch = evidence.get("cases") or []
    cache_input = [cid, rev, bindings, evidence] if batch else evidence
    key = prefix + "result:" + _hash(json.dumps(cache_input, sort_keys=True))
    _put(conn, prefix + "cert:" + cid, [rev, key])
    if conn.execute("SELECT 1 FROM kv WHERE key=?", (key,)).fetchone():
        return None
    allowed = [c["photo"] for c in evidence["step3"]["candidates"]
               if c["eligible"] is True and (c["has_sn"] is True or c.get("has_metadata") is True)]
    if batch:
        allowed = [case[0] for case in batch]
    if not allowed:
        _put(conn, key, [])
        return None
    job_id = secrets.token_hex(16)
    worker["active"] = {"id": job_id, "at": now, "key": key, "allowed": allowed}
    if batch:
        worker["active"].update(cases=batch, bindings=bindings, cert=cid, rev=rev)
    worker["starts"].append(now)
    _put(conn, key, None)  # A failed/lost job must not trigger another spend.
    return {"id": job_id, "evidence": evidence}


def _tick(message, digest=None):
    state = message["state"]
    if state not in ("ready", "busy", "error"):
        return None
    prefix = _prefix(digest)
    worker_key = prefix + "worker"
    prepared = _prepare(db.kv_get(worker_key), db.now(), busy=state == "busy") if state != "error" else None
    # Recheck approval after the potentially slow second OCR pass, before dispatch.
    with _transaction() as conn:
        now = db.now()
        if digest and not conn.execute(
                "SELECT 1 FROM review_devices WHERE digest=? AND browser IS NOT NULL AND expires>?",
                (digest, now)).fetchone():
            raise HTTPException(401, "Device expired or disconnected")
        row = conn.execute("SELECT value FROM kv WHERE key=?", (worker_key,)).fetchone()
        worker = json.loads(row[0]) if row else {}
        if not _online(worker, now):
            worker = {"queue": {}, "starts": worker.get("starts", [])}
        active = worker.get("active")
        done = message.get("completed")
        if active and isinstance(done, dict) and done.get("id") == active["id"]:
            photos = done.get("photos")
            if active.get("cases"):
                if _current(active["cert"], "check:" + active["rev"], now, conn):
                    from .astra_judge import finding
                    cases = {c[0]: c for c in active["cases"]}
                    findings = []
                    votes = done.get("decisions")
                    if isinstance(votes, list) and len(votes) <= 5:
                        for vote in votes:
                            if not (isinstance(vote, list) and len(vote) == 2 and all(type(n) is int for n in vote)):
                                continue
                            case = cases.pop(vote[0], None)
                            decision = finding(case, vote[1]) if case else None
                            if decision:
                                findings.append(dict(decision, image=active["bindings"][str(vote[0])]))
                        _put(conn, active["key"], dict(photos=[f["photo"] for f in findings], findings=findings))
            elif isinstance(photos, list):
                result = dict.fromkeys(p for p in photos if type(p) is int and p in active["allowed"])
                _put(conn, active["key"], list(result))
            worker.pop("active")
        elif active and state == "ready" and not done and now - active["at"] >= 60:
            worker.pop("active")  # Reconnected idle worker; the old job was lost.
        worker["starts"] = [t for t in worker["starts"] if t > now - 3600]
        job = None
        if prepared and (not worker.get("active") or prepared[1].startswith("check:")):
            job = _dispatch(conn, worker, prepared, now, prefix)
        worker.update(at=now, state="busy" if worker.get("active") and state == "ready" else state)
        _put(conn, worker_key, worker)
        return job


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("pair", "worker", "status"))
    command = parser.parse_args().command
    if command == "status":
        worker = db.kv_get(WORKER)
        now = db.now()
        state = worker["state"] if _online(worker, now) else "offline"
        print(json.dumps({"state": state, "age_s": round(now - worker["at"]) if worker else None}))
        return
    if command == "pair":
        print(issue_token())
        return
    for line in sys.stdin:
        try:
            job = _tick(json.loads(line))
        except (TypeError, KeyError, ValueError, sqlite3.Error):
            job = None
        print(json.dumps({"job": job}), flush=True)


if __name__ == "__main__":
    main()
