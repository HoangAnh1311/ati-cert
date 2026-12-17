"""Private Astra bridge. Only the SSH stdio process ever builds or sees evidence."""
import argparse
import hashlib
import json
import secrets
import sqlite3
import sys
from contextlib import closing

from fastapi import APIRouter, HTTPException, Request, Response

from . import config, db

router = APIRouter(prefix="/api/astra")
COOKIE = "__Host-gskt-astra"
SESSION = 30 * 86400
HEARTBEAT = 35
WORKER = "astra:worker"


def _hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


def issue_token():
    token = secrets.token_urlsafe(32)
    db.kv_set("astra:pair", [_hash(token), db.now() + 600])
    return token


@router.post("/pair")
def pair(payload: dict, response: Response):
    token = payload.get("token")

    def consume(saved):
        if not (saved and isinstance(token, str) and saved[1] > db.now()
                and secrets.compare_digest(saved[0], _hash(token))):
            raise HTTPException(403, "Invalid or expired token")
        return None

    db.kv_update("astra:pair", consume)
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
    rev = _hash(row["data"] + str((row["n"], row["touched"], row["deleted"])))
    return rev if ready else "check:" + rev


def _online(worker, now):
    return worker and now - worker["at"] < HEARTBEAT


