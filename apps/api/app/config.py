import os
import secrets
from pathlib import Path

# Source checkout: apps/api/app + apps/web. Published releases remain self-contained
# (app + static + templates) so that the existing blue/green rollback still works.
API_DIR = Path(__file__).resolve().parent.parent
IN_WORKSPACE = API_DIR.name == "api" and API_DIR.parent.name == "apps"
BASE_DIR = API_DIR.parents[1] if IN_WORKSPACE else API_DIR
STATIC_DIR = API_DIR.parent / "web" if IN_WORKSPACE else BASE_DIR / "static"


def _load_env() -> None:
    env_file = BASE_DIR / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


_load_env()

DATA_DIR = Path(os.getenv("GSKT_DATA_DIR", str(BASE_DIR / "data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)

TEMPLATE_PATH = Path(os.getenv("GSKT_TEMPLATE", str(API_DIR / "templates" / "certificate.docx")))
SEED_CATALOG_PATH = API_DIR / "app" / "seed_catalog.json"

APP_PASSWORD = os.getenv("GSKT_PASSWORD", "")
SESSION_DAYS = int(os.getenv("GSKT_SESSION_DAYS", "14"))


def _secret() -> str:
    value = os.getenv("GSKT_SECRET")
    if value:
        return value
    key_file = DATA_DIR / "secret.key"
    if not key_file.exists():
        key_file.write_text(secrets.token_hex(32))
        key_file.chmod(0o600)
    return key_file.read_text().strip()


SECRET = _secret()

VISION_BASE_URL = os.getenv("VISION_BASE_URL", "http://127.0.0.1:8811/v1")
VISION_API_KEY = os.getenv("VISION_API_KEY", "EMPTY")
VISION_MODEL = os.getenv("VISION_MODEL", "gskt-vl")
# Requests in flight, not GPU slots: keep two ready for the 8-sequence vLLM scheduler.
VISION_CONCURRENCY = int(os.getenv("VISION_CONCURRENCY", "10"))
# must match vllm --max-model-len in scripts/start.sh (prompt + answer of one request)
VISION_MAX_LEN = int(os.getenv("VISION_MAX_LEN", "65536"))
# "none": keep only the thumbnail and the AI result (the 2000px copy is deleted once read); "full": keep everything
IMAGE_STORE = os.getenv("GSKT_IMAGE_STORE", "none")
BRAVE_API_KEY = os.getenv("BRAVE_API_KEY", "")
OPENFDA_API_KEY = os.getenv("OPENFDA_API_KEY", "")
# ask the model for label / SN boxes (two short int arrays after the transcript) so the browser can crop training data;
# off: the browser keeps the whole photo as the training image
VISION_BOXES = os.getenv("GSKT_VISION_BOXES", "0") == "1"
VISION_TIMEOUT = float(os.getenv("VISION_TIMEOUT", "120"))

RETENTION_DAYS = int(os.getenv("GSKT_RETENTION_DAYS", "90"))
MAX_SIDE = int(os.getenv("GSKT_MAX_SIDE", "2000"))
THUMB_SIDE = int(os.getenv("GSKT_THUMB_SIDE", "360"))
MAX_UPLOAD_MB = int(os.getenv("GSKT_MAX_UPLOAD_MB", "40"))
MAX_PIXELS = int(os.getenv("GSKT_MAX_PIXELS", "60000000"))
NORMALIZE_CONCURRENCY = int(os.getenv("GSKT_NORMALIZE_CONCURRENCY", "2"))
# transient vision failures (timeout, 429, 5xx) are retried with backoff base * 2^n seconds before the image is marked error
VISION_RETRIES = int(os.getenv("VISION_RETRIES", "5"))
VISION_RETRY_BASE = float(os.getenv("VISION_RETRY_BASE", "5"))
VISION_HEALTH_TIMEOUT = float(os.getenv("VISION_HEALTH_TIMEOUT", "15"))

# blue/green deploys (scripts/deploy.sh): only the holder of the worker lease runs the image queue; it renews the lease
# (and rescans for unfinished work) every WORK_SCAN s, and a successor may take an expired one, or take it at once when
# the holder's pid is gone
LEASE_TTL = float(os.getenv("GSKT_LEASE_TTL", "20"))
WORK_SCAN = float(os.getenv("GSKT_WORK_SCAN", "2"))
# on SIGTERM: finish running analyses for up to DRAIN_VISION s, then hand the queue over; let own imports finish for up to
# DRAIN_IMPORT s more, then hand them over too (the successor restarts them from the uploaded file)
DRAIN_VISION = float(os.getenv("GSKT_DRAIN_VISION_S", "240"))
DRAIN_IMPORT = float(os.getenv("GSKT_DRAIN_IMPORT_S", "300"))
