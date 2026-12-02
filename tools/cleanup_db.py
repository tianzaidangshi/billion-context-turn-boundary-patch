# -*- coding: utf-8 -*-
"""清一次老账：把「已被后来的块完全覆盖」的旧块标成 inactive。

补丁（apply.py 的第 3 处 __deactCovered）只对**之后**产生的块生效；
这个脚本清补丁之前已经叠起来的那批。

实测（540 块）：会退场 59 块，重复覆盖 20.7% → 0.2%，最深 30 层 → 2 层。

⚠️ 本脚本会直接修改数据库，并且不能撤销。先跑 --dry-run。

用法：
    python tools/cleanup_db.py --dry-run   # 只报数，不改
    python tools/cleanup_db.py             # 先备份数据库，再改
    python tools/cleanup_db.py --db <路径>  # 手动指定 index.db

改完建议重启一次 DSH，让插件重新从库里加载状态。
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import sqlite3
import time
from pathlib import Path


def default_db() -> Path:
    return Path.home() / ".local" / "share" / "billion-context" / "sessions" / "index.db"


def _ts(v):
    v = int(v)
    return dt.datetime.fromtimestamp(v / 1000 if v > 1e11 else v)


def stats(con):
    cur = con.cursor()
    rows = cur.execute(
        "select block_id, session_id, start_seq, end_seq, created_at, active from blocks"
    ).fetchall()
    cov = collections.Counter()
    for _b, _s, s, e, _c, a in rows:
        if not a or s is None or e is None or s < 0:
            continue
        for q in range(int(s), int(e) + 1):
            cov[q] += 1
    dup = sum(1 for v in cov.values() if v >= 2)
    return (len(rows), sum(1 for r in rows if r[5]), dup, max(cov.values()) if cov else 0)


def main() -> int:
    ap = argparse.ArgumentParser(description="把已被完全覆盖的旧块标成 inactive（会改数据库）")
    ap.add_argument("--dry-run", action="store_true", help="只报数，不写入")
    ap.add_argument("--db", default=None, help="手动指定 index.db 路径")
    args = ap.parse_args()

    db = Path(args.db).expanduser() if args.db else default_db()
    if not db.is_file():
        print("[x] 没找到数据库：%s" % db)
        print("    billion-context 可能还没建过库，或用的是别的路径（--db 手动指定）。")
        return 1

    print("[i] 数据库：%s" % db)
    con = sqlite3.connect(str(db))
    cur = con.cursor()
    rows = cur.execute(
        "select block_id, session_id, start_seq, end_seq, created_at, active "
        "from blocks order by created_at"
    ).fetchall()
    active = {r[0]: bool(r[5]) for r in rows}
    kill = []
    for bid, sid, s, e, c, _a in rows:
        if s is None or e is None or s < 0:
            continue
        for oid, osid, os_, oe, oc, _oa in rows:
            if oid == bid or osid != sid or not active.get(oid):
                continue
            if os_ is None or oe is None:
                continue
            if os_ >= s and oe <= e and _ts(oc) <= _ts(c):
                active[oid] = False
                kill.append(oid)

    total, act, dup, deep = stats(con)
    print("改前：块 %d，active %d，重复覆盖 %d，最深 %d 层" % (total, act, dup, deep))
    print("将退场：%d 块" % len(kill))

    if args.dry_run or not kill:
        print("[=] 没有需要退场的块。" if not kill else "[=] dry-run，未写入。")
        con.close()
        return 0

    backup = db.parent / ("index.db.bak-%s" % time.strftime("%Y%m%d-%H%M%S"))
    try:
        cur.execute("PRAGMA wal_checkpoint(FULL)")
    except Exception:
        pass
    dst = sqlite3.connect(str(backup))
    with dst:
        con.backup(dst)
    dst.close()
    print("[+] 数据库已备份到 %s" % backup)

    cur.executemany("update blocks set active=0 where block_id=?", [(b,) for b in kill])
    con.commit()

    total, act, dup, deep = stats(con)
    print("改后：块 %d，active %d，重复覆盖 %d，最深 %d 层" % (total, act, dup, deep))
    con.close()
    print("[!] 建议重启一次 DSH，让插件重新加载状态。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
