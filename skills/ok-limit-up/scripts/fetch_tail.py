#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一杠二 · 补齐全市场日线缺口

本地数据仓库的 market_panel/ 只到某一天，回测与信号查询需要更新的日线。
本脚本按交易日逐日抓「全市场日线」（一次请求/日），存成 data/tail_YYYYMMDD.csv。

用法：
    python3 fetch_tail.py                 # 补齐最近 10 个交易日
    python3 fetch_tail.py --days 30
    python3 fetch_tail.py --start 2026-11-11 --end 2026-11-25
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

import pandas as pd
try: pd.options.mode.string_storage = 'python'
except Exception: pass

HERE = Path(__file__).resolve().parent
SKILL_DIR = HERE.parent
DATA_ROOT = Path(os.environ.get("TS_DATA_DIR", str(Path.home() / "Documents" / "tushare-data")))
TAIL_DIR = Path(os.environ.get("YIGANG2_DATA", str(SKILL_DIR / "data")))
TSX = Path(os.environ.get("TSX_PY", str(Path.home() / ".workbuddy" / "skills" / "tushare-proxy" / "scripts" / "tsx.py")))  # or set TSX_PY


def trading_days() -> list[str]:
    cal = pd.read_csv(DATA_ROOT / "trade_cal.csv")
    cal = cal[(cal.exchange == "SSE") & (cal.is_open == 1)]
    return sorted(cal.date.astype(str).unique())


def have(d: str) -> bool:
    key = d.replace("-", "")
    return (TAIL_DIR / f"tail_{key}.csv").exists() or (DATA_ROOT / "market_panel" / f"{key}.csv").exists()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=10)
    ap.add_argument("--start", default=None)
    ap.add_argument("--end", default=None)
    a = ap.parse_args()

    if not TSX.exists():
        raise SystemExit(f"找不到 tushare 代理脚本：{TSX}\n可用环境变量 TSX_PY 指定")
    TAIL_DIR.mkdir(parents=True, exist_ok=True)

    today = pd.Timestamp.now().strftime("%Y-%m-%d")
    cal = [d for d in trading_days() if d <= today]      # 未来日期不参与
    end = a.end or today
    start = a.start or cal[max(0, len(cal) - a.days)]
    todo = [d for d in cal if start <= d <= end and not have(d)]

    print(f"区间 {start} ~ {end}｜待补 {len(todo)} 个交易日")
    ok = 0
    for d in todo:
        key = d.replace("-", "")
        out = TAIL_DIR / f"tail_{key}.csv"
        r = subprocess.run([sys.executable, str(TSX), "call", "daily",
                            f"trade_date={key}", "-o", str(out)],
                           capture_output=True, text=True)
        rows = 0
        if out.exists():
            try:
                rows = len(pd.read_csv(out, usecols=[0]))
            except Exception:
                rows = 0
        if rows > 1000:
            print(f"  {d}  {rows} 行  ✓")
            ok += 1
        else:
            print(f"  {d}  未取到（可能尚未发布）  {r.stdout.strip()[:60]}")
            out.unlink(missing_ok=True)
    print(f"完成：补到 {ok} 天")


if __name__ == "__main__":
    main()
