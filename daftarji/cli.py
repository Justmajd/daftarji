"""Command line.
  python -m daftarji.cli generate        # build the synthetic shops and statements
  python -m daftarji.cli prepare-demo    # fresh ledger; June–October already reconciled, November is live
  python -m daftarji.cli eval            # matching accuracy against the ground truth
  python -m daftarji.cli sync-sheet      # write every shop's balances to the Google Sheet
  python -m daftarji.cli serve           # local WhatsApp-style simulator on http://127.0.0.1:8000
"""
from __future__ import annotations

import json
import sys

from daftarji.config import DATA_DIR, DB_PATH


def snapshot_path():
    """A copy of the freshly prepared demo: «إعادة ضبط العرض» restores it in a second instead of rebuilding."""
    return DB_PATH.with_name(DB_PATH.stem + ".clean.db")


def prepare_demo(live_month: str = "2026-11"):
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
