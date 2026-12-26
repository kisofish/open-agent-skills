#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一杠二 · 每日信号查询（无前视版，极速单遍扫描）

用法：
    python3 daily_signal.py                        # 查最新交易日（预设 A）
    python3 daily_signal.py --date 2026-12-16 --preset A --all
"""
from __future__ import annotations

import argparse
import csv
import math
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL_DIR = HERE.parent
DATA_ROOT = Path(os.environ.get("TS_DATA_DIR", str(Path.home() / "Documents" / "tushare-data")))
TAIL_DIR = Path(os.environ.get("YIGANG2_DATA", str(SKILL_DIR / "data")))
HIST_DIR = Path(os.environ.get("YIGANG2_HIST", str(SKILL_DIR / "data" / "history")))
MAIN_PREFIX = ("600", "601", "603", "605", "000", "001", "002", "003")


def limit_price(pre_close: float, pct: float = 0.10) -> float:
    return math.floor(pre_close * (1.0 + pct) * 100.0 + 0.5 + 1e-12) / 100.0


def down_limit_price(pre_close: float, pct: float = 0.10) -> float:
    return math.floor(pre_close * (1.0 - pct) * 100.0 + 0.5 + 1e-12) / 100.0


def t_sec(lu_time: str) -> int:
    s = str(lu_time)
    if len(s) < 8:
        return 99999
    try:
        return int(s[0:2]) * 3600 + int(s[3:5]) * 60 + int(s[6:8]) - 34200
    except ValueError:
        return 99999


def prev_board(status: str) -> float:
    s = str(status or "").strip()
    if not s:
        return float("nan")
    if s == "首板":
        return 1
    tail = (s.split("天")[-1] if "天" in s else s).replace("连板", "").replace("板", "")
    try:
        return int(tail)
    except ValueError:
        return float("nan")


def trading_days() -> list[str]:
    days = []
    with open(DATA_ROOT / "trade_cal.csv", "r", encoding="utf-8-sig") as f:
        r = csv.DictReader(f)
        for row in r:
            if row["exchange"] == "SSE" and row["is_open"] == "1":
                days.append(row["date"])
    return sorted(set(days))


def day_bars(d: str) -> dict[str, tuple[float, float, float, float, float]] | None:
    key = d.replace("-", "")
    for p in (TAIL_DIR / f"tail_{key}.csv", HIST_DIR / f"{key}.csv",
              DATA_ROOT / "market_panel" / f"{key}.csv"):
        if p.exists():
            out: dict[str, tuple[float, float, float, float, float]] = {}
            with open(p, "r", encoding="utf-8-sig") as f:
                r = csv.DictReader(f)
                for row in r:
                    out[row["ts_code"]] = (
                        float(row["open"]), float(row["high"]), float(row["low"]),
                        float(row["close"]), float(row["pre_close"]),
                    )
            return out
    return None


def load_kpl_days(target_dates: set[str]) -> dict[tuple[str, str], list[dict]]:
    res: dict[tuple[str, str], list[dict]] = {(d, t): [] for d in target_dates for t in ("涨停", "炸板")}
    prefixes = tuple(target_dates)
    for tag in ("涨停", "炸板"):
        p = DATA_ROOT / "kpl_list" / f"tag={tag}.csv"
        with open(p, "r", encoding="utf-8-sig") as f:
            header = f.readline().rstrip("\r\n").split(",")
            idx_date = header.index("date")
            idx_ts = header.index("ts_code")
            idx_name = header.index("name")
            idx_lu = header.index("lu_time")
            idx_st = header.index("status")
            idx_lo = header.index("limit_order")
            idx_amt = header.index("amount")
            idx_ff = header.index("free_float")
            for line in f:
                if not line.startswith(prefixes):
                    continue
                cols = line.rstrip("\r\n").split(",")
                if len(cols) <= idx_ff:
                    continue
                d = cols[idx_date]
                if d not in target_dates:
                    continue
                ts = cols[idx_ts]
                code = ts.split(".")[0]
                if not code.startswith(MAIN_PREFIX):
                    continue
                nm = cols[idx_name]
                nm_u = nm.upper()
                if "ST" in nm_u or "退" in nm_u:
                    continue
                res[(d, tag)].append({
                    "date": d, "ts_code": ts, "code": code, "name": nm,
                    "lu_time": cols[idx_lu], "status": cols[idx_st],
                    "limit_order": cols[idx_lo], "amount": cols[idx_amt],
                    "free_float": cols[idx_ff],
                })
    return res


def _f(x) -> float | None:
    try:
        v = float(x)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None, help="交易日 T（默认最新有数据的交易日）")
    ap.add_argument("--all", action="store_true", help="列出全部候选及未通过原因")
    ap.add_argument("--preset", choices=["A", "B", "C"], default="A")
    ap.add_argument("--min-gap", type=float, default=None)
    ap.add_argument("--max-sec", type=int, default=None)
    ap.add_argument("--max-board", type=int, default=None)
    ap.add_argument("--max-ret5", type=float, default=None)
    ap.add_argument("--max-fdr", type=float, default=None)
    ap.add_argument("--min-ff", type=float, default=None)
    ap.add_argument("--max-ff", type=float, default=None)
    ap.add_argument("--exit-rule", choices=["causal_b", "causal_c"], default=None)
    ap.add_argument("--low-open-thr", type=float, default=-3.0)
    a = ap.parse_args()

    PRESETS = {
        "A": dict(max_sec=10, min_gap=8.5, max_board=99, max_ret5=None, max_fdr=None, min_ff=10.0, max_ff=100.0, exit_rule="causal_b"),
        "B": dict(max_sec=10, min_gap=8.5, max_board=99, max_ret5=25.0, max_fdr=None, min_ff=10.0, max_ff=100.0, exit_rule="causal_c"),
        "C": dict(max_sec=5, min_gap=8.5, max_board=99, max_ret5=25.0, max_fdr=30.0, min_ff=10.0, max_ff=100.0, exit_rule="causal_c"),
    }
    pr = PRESETS[a.preset]
    for k_arg in ("max_sec", "min_gap", "max_board", "max_ret5", "max_fdr", "min_ff", "max_ff", "exit_rule"):
        if getattr(a, k_arg) is None:
            setattr(a, k_arg, pr[k_arg])

    cal = trading_days()
    T = a.date or next((d for d in reversed(cal) if day_bars(d) is not None), None)
    if T is None or T not in cal:
        raise SystemExit(f"日期 {T} 不在交易日历内")
    i = cal.index(T)
    if i == 0:
        raise SystemExit("没有前一交易日")
    PREV, PREV6 = cal[i - 1], (cal[i - 6] if i >= 6 else None)
    NXT = cal[i + 1] if i + 1 < len(cal) else None

    kpl = load_kpl_days({PREV, T})
    zt_prev = kpl[(PREV, "涨停")]
    pool_prev = [r for r in zt_prev if prev_board(r["status"]) <= a.max_board]
    print(f"T   = {T}（预设 {a.preset}｜{a.exit_rule}｜max_sec={a.max_sec}s gap>={a.min_gap}% pb<={a.max_board} ff=[{a.min_ff},{a.max_ff}]亿 ret5<={a.max_ret5} fdr<={a.max_fdr}）")
    print(f"T-1 = {PREV}：主板非ST涨停 {len(zt_prev)} 只，符合板位 {len(pool_prev)} 只\n")

    px = day_bars(T)
    if px is None:
        raise SystemExit(f"{T} 日线不在本地，请先同步数据或于 18:00 后再试。")
    px_prev = day_bars(PREV)
    px_prev6 = day_bars(PREV6) if PREV6 else None

    today_map: dict[str, dict] = {}
    for row in kpl[(T, "涨停")] + kpl[(T, "炸板")]:
        if row["code"] not in today_map:
            today_map[row["code"]] = row

    rows = []
    for r in pool_prev:
        ts = r["ts_code"]
        bt = px.get(ts)
        if bt is None:
            continue
        o, h, l, c, pc = bt
        # B1 校验：T-1 必须真实收盘封住涨停
        bp = px_prev.get(ts) if px_prev else None
        b1_ok = (bp is not None) and (abs(bp[3] - limit_price(bp[4])) <= 0.005)
        lim = limit_price(pc)
        rec = today_map.get(r["code"])
        lt = rec["lu_time"] if rec else ""
        sec = t_sec(lt) if lt and lt != "nan" else None
        gap = (o / pc - 1.0) * 100.0

        ret5 = None
        if px_prev and px_prev6 and ts in px_prev and ts in px_prev6 and px_prev6[ts][3] > 0:
            ret5 = (px_prev[ts][3] / px_prev6[ts][3] - 1.0) * 100.0
        lo_amt, amt = _f(r["limit_order"]), _f(r["amount"])
        fdr = (lo_amt / amt * 100.0) if (lo_amt is not None and amt and amt > 0) else None
        ff_raw = _f(r["free_float"])
        ff_yi = (ff_raw / 1e8) if (ff_raw is not None and ff_raw > 0) else None

        b3 = gap >= a.min_gap
        b4 = o < lim - 0.005
        b5 = (sec is not None) and (0 <= sec <= a.max_sec)
        b_r5 = True if a.max_ret5 is None else (ret5 is not None and ret5 <= a.max_ret5)
        b_fdr = True if a.max_fdr is None else (fdr is not None and fdr <= a.max_fdr)
        b_ff_lo = True if a.min_ff <= 0 else (ff_yi is not None and ff_yi >= a.min_ff)
        b_ff_hi = True if a.max_ff >= 99999 else (ff_yi is not None and ff_yi <= a.max_ff)
        ok_all = b1_ok and b3 and b4 and b5 and b_r5 and b_fdr and b_ff_lo and b_ff_hi
        why = [] if ok_all else (
            (["非昨涨停"] if not b1_ok else []) + (["竞价不足"] if not b3 else []) +
            (["竞价封死"] if not b4 else []) + (["非秒板"] if not b5 else []) +
            (["前5日超涨"] if not b_r5 else []) + (["昨日封单过大"] if not b_fdr else []) +
            (["流通市值<下限"] if not b_ff_lo else []) + (["流通市值>上限"] if not b_ff_hi else [])
        )
        rows.append(dict(code=r["code"], name=r["name"], ts=ts, pb=int(prev_board(r["status"])),
                         limit=lim, open=o, gap=gap, lu_time=lt or "-", sec=sec,
                         high=h, close=c, ff_yi=ff_yi, ok=ok_all, why="、".join(why) or "通过"))

    if not rows:
        print("昨日涨停今日无可用行情")
        return

    rows.sort(key=lambda x: (x["ok"], x["gap"]), reverse=True)
    if a.all:
        print(f"{'code':>6} {'name':<8} {'gap':>8} {'lu_time':>8} {'ff_yi':>6} {'ok':>5}  why")
        for r in rows:
            ff_s = f"{r['ff_yi']:.1f}" if r["ff_yi"] is not None else "-"
            print(f"{r['code']:>6} {r['name']:<8} {r['gap']:>8.2f} {r['lu_time']:>8} {ff_s:>6} {str(r['ok']):>5}  {r['why']}")
    sig = [r for r in rows if r["ok"]]
    print(f"\n通过全部条件的信号：{len(sig)} 只")
    if not sig:
        print("最接近的候选：")
        for r in rows[:3]:
            print(f"  {r['code']:>6} {r['name']:<8} gap={r['gap']:+.2f}% lu={r['lu_time']} ({r['why']})")
        return

    px_nxt = day_bars(NXT) if NXT else None
    for s in sorted(sig, key=lambda x: (x["sec"], x["code"])):
        print(f"\n  买点：{s['name']}（{s['code']}）")
        print(f"    买入价（涨停价）{s['limit']:.2f}｜竞价 {s['gap']:+.2f}%｜首封 {s['lu_time']}｜流通 {s['ff_yi']:.1f}亿")
        print(f"    当日收盘 {s['close']:.2f}（较买入价 {(s['close']/s['limit']-1)*100:+.2f}%）"
              f"｜最高 {s['high']:.2f}｜{'封住' if abs(s['close']-s['limit'])<=1e-6 else '炸板'}")
        if px_nxt is not None and s["ts"] in px_nxt:
            no, nh, nl, nc, npc = px_nxt[s["ts"]]
            nlim = limit_price(npc)
            ndn = down_limit_price(npc)
            if no < npc * (1 + a.low_open_thr / 100) - 1e-6:
                act = "一字跌停卖不出" if (no <= ndn + 1e-6 and nh == nl) else f"低开<{a.low_open_thr:g}%，开盘价 {no:.2f} 卖出"
            elif a.exit_rule == "causal_b":
                if no >= nlim - 1e-6:
                    act = f"一字涨停（{no:.2f}），继续持有"
                elif nh >= nlim - 1e-6:
                    act = f"摸板限价 {nlim:.2f} 卖出"
                else:
                    act = "收盘封死跌停延后卖" if nc <= ndn + 1e-6 else f"收盘价 {nc:.2f} 卖出"
            else:
                if abs(nc - nlim) <= 1e-6:
                    act = f"收盘封死涨停（{nc:.2f}），继续持有"
                else:
                    act = "收盘封死跌停延后卖" if nc <= ndn + 1e-6 else f"未封涨停，收盘价 {nc:.2f} 卖出"
            print(f"    T+1（{NXT}）：开 {no:.2f} 高 {nh:.2f} 收 {nc:.2f} → {act}")
        elif NXT:
            print(f"    T+1（{NXT}）行情未发布，卖点待定")


if __name__ == "__main__":
    main()
