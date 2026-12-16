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


