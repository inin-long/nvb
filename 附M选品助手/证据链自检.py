# -*- coding: utf-8 -*-
"""证据链自检：直接读本地数据库，统计是否满足"≥20 条交互 / ≥5 条推翻"。

用法（在 新品买手台 根目录执行）:
    python 附M选品助手/证据链自检.py
    python 附M选品助手/证据链自检.py --db 复核实验/买手追问.sqlite3
"""
import argparse
import json
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from merge_logs import check_locked, export_sessions  # noqa: E402

TARGET_LOCKED = 20
TARGET_OVERRIDE = 5
TARGET_TURNS = 20


def load(db_path):
    db = sqlite3.connect(str(db_path))
    db.row_factory = sqlite3.Row
    sessions = []
    for row in db.execute("SELECT * FROM reviews WHERE kind='interactive' ORDER BY created_at, id"):
        turns = [json.loads(t["entry"]) for t in
                 db.execute("SELECT entry FROM followups WHERE session_id=? ORDER BY seq", (row["id"],))]
        sessions.append(dict(id=row["id"], market=row["market"], created_at=row["created_at"],
                             run_kind=row["kind"], card=json.loads(row["card"]), turns=turns,
                             decision=json.loads(row["decision"]) if row["decision"] else None))
    db.close()
    return sessions


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(HERE.parent / "复核实验" / "买手追问.sqlite3"))
    a = ap.parse_args()
    path = Path(a.db)
    if not path.exists():
        sys.exit("找不到数据库：%s（先用「启动新品买手台.bat」打开过一次）" % path)

    sessions = load(path)
    locked = [s for s in sessions if s["decision"]]
    open_ = [s for s in sessions if not s["decision"]]

    bad = []
    for s in locked:
        try:
            check_locked(s)
        except Exception as exc:  # noqa: BLE001
            bad.append((s["card"]["item_id"], str(exc)))

    tally = export_sessions(locked)["interactive"]

    print("数据库：%s" % path)
    print("会话 %d 个：已锁定 %d，未锁定 %d" % (len(sessions), len(locked), len(open_)))
    print("按官方计数口径：锁定 %d / 追问 %d 条 / 追问后改判 %d 次 / 引用外部证据改变判断 %d 次"
          % (tally["locked_sessions"], tally["followups"], tally["overrides_after_followup"],
             tally["explicit_external_change"]))
    print()

    ok = True
    for label, got, need in (("锁定会话（≥20 条真实交互）", tally["locked_sessions"], TARGET_LOCKED),
                             ("追问轮数", tally["followups"], TARGET_TURNS),
                             ("追问后改判（≥5 条分歧被推翻）", tally["overrides_after_followup"], TARGET_OVERRIDE)):
        mark = "通过" if got >= need else "不足"
        ok = ok and got >= need
        print("  [%s] %s：%d（目标 %d）" % (mark, label, got, need))

    no_turn = [s["card"]["item_id"] for s in locked if not s["turns"]]
    if no_turn:
        print("\n注意：以下已锁定会话没有任何追问，不计入交互轮数：")
        print("  " + "、".join(no_turn))

    if bad:
        print("\n以下会话无法通过导出校验（导出时会报错，需重开补正）：")
        for item, err in bad:
            print("  %s：%s" % (item, err))

    if open_:
        print("\n未锁定的会话（不会进入证据链，可继续处理或忽略）：")
        for s in open_:
            print("  %s  %s  创建于 %s  已有追问 %d 条"
                  % (s["card"]["item_id"], s["market"], s["created_at"][:19], len(s["turns"])))

    print("\n结论：%s" % ("满足提交要求，可以导出。" if ok and not bad
                        else "尚未满足，按上面的不足项继续做。"))


if __name__ == "__main__":
    main()
