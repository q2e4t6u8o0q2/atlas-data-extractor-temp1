"""Send every collected company to the server (same push the Yes button uses).
Run: python app/push_all.py [--only SYM,SYM] [--dry]   (reads data/nifty50_run.json, else every company in companies.json)
Needs a "server" entry in settings.json (or ATLAS_SERVER). Safe to repeat. A company missing from this PC's
companies.json is listed and skipped, never half-sent."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import factors as fx  # noqa: E402
import ingest  # noqa: E402
import server_push as sp  # noqa: E402


def main():
    only = next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--only=")), "")
    only = {x.strip().upper() for x in only.split(",") if x.strip()}
    dry = "--dry" in sys.argv
    cos = fx.companies_cfg().get("companies", {})
    cfg = sp.config()
    if not cfg and not dry:
        sys.exit("No server set (settings.json \"server\" or ATLAS_SERVER).")
    res_p = fx._data() / "push_all.json"
    res = json.loads(res_p.read_text(encoding="utf-8")) if res_p.exists() else {}
    for name, c in cos.items():
        sym = (c.get("symbol") or "").removesuffix(".NS")
        if only and sym.upper() not in only:
            continue
        if res.get(name, {}).get("ok"):
            continue
        key = f"{ingest.company_prefix(name, sym)}-FY2026-AR"
        if dry:
            print(name, sym, key)
            continue
        r = sp.push(name, key, cfg)
        res[name] = {"ok": r["ok"], "message": r["message"][:300]}
        res_p.write_text(json.dumps(res, indent=1), encoding="utf-8")
        print(name, r["ok"], r["message"][:160], flush=True)


if __name__ == "__main__":
    main()
