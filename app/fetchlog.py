"""One fetch log for every connector: logs/fetch_log.csv (source, url, fetched_at, file, rows, sha256, note)."""
import csv
import hashlib
from datetime import datetime, timezone
from pathlib import Path

LOGS = Path(__file__).parent / "logs"
FIELDS = ["source", "url", "fetched_at", "file", "rows", "sha256", "note"]


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def log(source, url, file="", rows="", note=""):
    LOGS.mkdir(parents=True, exist_ok=True)
    p = LOGS / "fetch_log.csv"
    new = not p.exists()
    digest = sha256_file(file) if file and Path(file).exists() else ""
    with open(p, "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerow({"source": source, "url": url,
                    "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "file": str(file), "rows": rows, "sha256": digest, "note": note})
    if file and Path(file).exists():
        register(file, source, url, f"connector:{source}")


def register(file, source="", url="", added_by="", **kw):
    """Catalogue the file in the store (data/atlas.db). Never breaks the fetch that called it."""
    try:
        import store
        return store.register(file, source=source, url=url, added_by=added_by, **kw)
    except Exception as e:  # noqa: BLE001
        print(f"store: could not register {file}: {e}")
        return None


def recent(n=50):
    p = LOGS / "fetch_log.csv"
    if not p.exists():
        return []
    with open(p, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))[-n:]
