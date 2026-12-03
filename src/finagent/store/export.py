"""CSV export of the trades dataset (and signals)."""
from __future__ import annotations

import csv
from pathlib import Path

from .db import Store


def export_table(store: Store, table: str, out_dir: str) -> Path:
    rows = store.query(f"SELECT * FROM {table}")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{table}.csv"
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if rows:
            w.writerow(rows[0].keys())
            for r in rows:
                w.writerow(list(r))
        else:
            cols = [c[1] for c in store.query(f"PRAGMA table_info({table})")]
            w.writerow(cols)
    return path
