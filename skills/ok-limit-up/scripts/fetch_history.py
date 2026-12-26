#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一杠二 · 按天补抓全市场历史日线（可断点续抓）

tushare 的 daily 只能「一天一次」拿全市场（按票抓反而更慢），
所以历史区间按交易日逐天抓，已存在的文件自动跳过。

用法：
    python3 fetch_history.py --start 2020-01-02 --end 2024-07-31
    python3 fetch_history.py --start 2020-01-02 --end 2024-07-31 --workers 2
    python3 fetch_history.py --status          # 只看已覆盖到哪
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pandas as pd
try: pd.options.mode.string_storage = 'python'
except Exception: pass

HERE = Path(__file__).resolve().parent
SKILL_DIR = HERE.parent
DATA_ROOT = Path(os.environ.get("TS_DATA_DIR", str(Path.home() / "Documents" / "tushare-data")))
HIST_DIR = Path(os.environ.get("YIGANG2_HIST", str(SKILL_DIR / "data" / "history")))
TSX = Path(os.environ.get("TSX_PY", str(Path.home() / ".workbuddy" / "skills" / "tushare-proxy" / "scripts" / "tsx.py")))  # or set TSX_PY


def trading_days() -> list[str]:
    cal = pd.read_csv(DATA_ROOT / "trade_cal.csv")
    cal = cal[(cal.exchange == "SSE") & (cal.is_open == 1)]
    return sorted(cal.date.astype(str).unique())


def exists_anywhere(d: str) -> bool:
    key = d.replace("-", "")
    return (HIST_DIR / f"{key}.csv").exists() or (DATA_ROOT / "market_panel" / f"{key}.csv").exists()


def fetch_one(d: str) -> tuple[str, int]:
    key = d.replace("-", "")
    out = HIST_DIR / f"{key}.csv"
    subprocess.run([sys.executable, str(TSX), "call", "daily", f"trade_date={key}", "-o", str(out)],
                   capture_output=True, text=True)
    rows = 0
    if out.exists():
        try:
            rows = len(pd.read_csv(out, usecols=[0]))
        except Exception:
            rows = 0
    if rows < 1000:                      # 残缺/未发布，删掉等下次
        out.unlink(missing_ok=True)
        return d, rows
    return d, rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default=None)
    ap.add_argument("--end", default=None)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--status", action="store_true")
    a = ap.parse_args()

    cal = trading_days()
    if a.status:
        have = [d for d in cal if exists_anywhere(d)]
        print(f"已覆盖 {len(have)} / {len(cal)} 个交易日")
        print(f"最早 {have[0] if have else '-'}  最晚 {have[-1] if have else '-'}")
        return

    if not (a.start and a.end):
        raise SystemExit("需要 --start 与 --end")
    HIST_DIR.mkdir(parents=True, exist_ok=True)
    todo = [d for d in cal if a.start <= d <= a.end and not exists_anywhere(d)]
    print(f"区间 {a.start} ~ {a.end}｜待抓 {len(todo)} 个交易日｜并发 {a.workers}"
          f"｜预计 {len(todo) * 20 / a.workers / 60:.0f} 分钟", flush=True)

    done = ok = 0
    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        futs = {ex.submit(fetch_one, d): d for d in todo}
        for f in as_completed(futs):
            d, rows = f.result()
            done += 1
            if rows >= 1000:
                ok += 1
            if done % 20 == 0 or done == len(todo):
                print(f"  {done}/{len(todo)}  成功 {ok}  最新 {d}  {rows} 行", flush=True)
    print(f"完成：{ok}/{len(todo)}")


if __name__ == "__main__":
    main()
