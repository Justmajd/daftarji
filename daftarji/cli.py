"""Command line.
  python -m daftarji.cli generate        # build the synthetic shops and statements
  python -m daftarji.cli prepare-demo    # fresh ledger; June–October already reconciled, November is live
  python -m daftarji.cli build-demo      # rebuild that ledger from the statements and save the prepared copy
  python -m daftarji.cli eval            # matching accuracy against the ground truth
  python -m daftarji.cli sync-sheet      # write every shop's balances to the Google Sheet
  python -m daftarji.cli serve           # local WhatsApp-style simulator on http://127.0.0.1:8000
"""
from __future__ import annotations

import json
import sys

from daftarji.config import DATA_DIR, DB_PATH

PREPARED = DATA_DIR / "demo_ledger.json.gz"


def snapshot_path():
    """A copy of the freshly prepared demo: «إعادة ضبط العرض» restores it in a second instead of rebuilding."""
    return DB_PATH.with_name(DB_PATH.stem + ".clean.db")


def _fingerprint() -> str:
    """Changes whenever the demo's source data or the database schema changes."""
    import hashlib
    from daftarji.ledger.store import SCHEMA
    h = hashlib.sha256(SCHEMA.encode())
    for f in sorted((DATA_DIR / "shops").rglob("*")):
        if f.is_file() and not f.name.startswith("."):
            h.update(f.relative_to(DATA_DIR).as_posix().encode() + b"\0" + hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


def prepare_demo(live_month: str = "2026-11"):
    """Fresh demo ledger. Uses the prepared copy in the repo when it matches the data (under a second);
    otherwise rebuilds it from the statements (`build-demo` refreshes the copy)."""
    import gzip
    import sqlite3
    from daftarji.ledger.store import Ledger

    if live_month == "2026-11" and PREPARED.exists():
        with gzip.open(PREPARED, "rt", encoding="utf-8") as f:
            saved = json.load(f)
        if saved["fingerprint"] == _fingerprint():
            snapshot_path().parent.mkdir(parents=True, exist_ok=True)
            snapshot_path().unlink(missing_ok=True)
            snap = sqlite3.connect(snapshot_path())
            snap.executescript(saved["sql"])
            L = Ledger()
            snap.backup(L.db)
            snap.close()
            L.db.close()
            print(f"ledger ready at {DB_PATH} (from the prepared copy)")
            return
        print("the prepared copy does not match the data; rebuilding (run build-demo to refresh it)")
    rebuild_demo(live_month)


def build_demo():
    """Rebuild the demo and save it as the prepared copy that ships with the repo."""
    import gzip
    import sqlite3

    rebuild_demo()
    snap = sqlite3.connect(snapshot_path())
    text = json.dumps({"fingerprint": _fingerprint(), "sql": "\n".join(snap.iterdump())}, ensure_ascii=False)
    snap.close()
    PREPARED.write_bytes(gzip.compress(text.encode("utf-8"), mtime=0))
    print(f"saved {PREPARED} ({PREPARED.stat().st_size // 1024} KB)")


def rebuild_demo(live_month: str = "2026-11"):
    from daftarji.ingest.statements import ingest
    from daftarji.ledger.store import Ledger

    L = Ledger()
    L.reset_from_seeds()
    for shop in L.shops():
        base = DATA_DIR / "shops" / shop["id"]
        truth = json.loads((base / "ground_truth.json").read_text(encoding="utf-8"))
        past = [p for p in sorted((base / "statements").iterdir()) if p.stem < live_month]
        txs, _ = ingest(past)
        L.store_transfers(shop["id"], txs)
        # the months before the demo were reconciled earlier (as the owner would have approved them)
        for t in txs:
            row = truth.get(t.ref, {})
            if row.get("kind") == "debt_payment":
                aid = L.propose(shop["id"], "apply_payment", {"ref": t.ref, "customer_id": row["customer_id"],
                                                               "allocations": row["allocations"]}, "history", 100)
                L.decide(aid, True, actor="history")
            elif t.amount_fils > 0:
                L.db.execute("UPDATE transfers SET status='not_debt' WHERE shop_id=? AND ref=?", (shop["id"], t.ref))
        L.db.execute("DELETE FROM audit WHERE actor='agent' OR actor='history'")
        L.db.commit()
        print(f"{shop['id']}: {len(txs)} past transfers reconciled, {len(L.alias_memory(shop['id']))} aliases known")
    import sqlite3
    L.db.commit()
    snap = sqlite3.connect(snapshot_path())
    L.db.backup(snap)
    snap.close()
    print(f"ledger ready at {DB_PATH}")


def main(argv: list[str]):
    cmd = argv[1] if len(argv) > 1 else "help"
    if cmd == "generate":
        from daftarji.data_gen.generate import main as gen
        gen()
    elif cmd == "prepare-demo":
        prepare_demo()
    elif cmd == "build-demo":
        build_demo()
    elif cmd == "eval":
        from daftarji.eval.accuracy import main as ev
        ev()
    elif cmd == "sync-sheet":
        from daftarji.channels.sheets import SheetsClient, SheetsConfig, SheetsMirror
        from daftarji.ledger.store import Ledger
        cfg = SheetsConfig()
        if not cfg.enabled:
            print("Google Sheets is not configured: set GOOGLE_SHEET_ID and GOOGLE_SERVICE_ACCOUNT_FILE in .env "
                  "(see docs/GOOGLE_SHEETS_SETUP.md)")
            return
        SheetsMirror(Ledger(), SheetsClient(cfg)).sync_all()
        print(f"balances written to {cfg.url}")
    elif cmd == "serve":
        import uvicorn
        uvicorn.run("daftarji.app:app", host="127.0.0.1", port=int(argv[2]) if len(argv) > 2 else 8000)
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv)
