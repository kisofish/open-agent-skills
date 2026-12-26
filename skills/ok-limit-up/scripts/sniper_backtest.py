#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一杠二 · 首板进二板秒板狙击 —— 回测引擎

策略来源：limit-up-relay-quant / references/strategy_v3_sniper.md
数据来源：本地 tushare 仓库（kpl_list 涨停池/炸板池 + 不复权日线）

买点（AND）：
  B1 T-1 涨停（主板非 ST，T-1 在涨停池内且封住）
  B2 T-1 板位 = 首板（用 T-1 涨停池的 status，不能用炸板池）
  B3 T 竞价涨幅 >= min_gap（默认 9%）
  B4 T 开盘价 < T 涨停价（竞价没封死）
  B5 T 首次触板时刻 <= 09:30:03（t_sec <= 3）
  B6 同日多只取 lu_time 最早（并列取代码小）
卖点（优先级）：
  S1 T+1 低开（open < 上一持有日收盘）→ 开盘价全卖
  S2 T+1 收盘封住涨停 → 继续持有
  S3 T+1 盘中触及涨停但没封住 → 涨停价全卖
  S4 其余 → 收盘价全卖

用法：
    python3 sniper_backtest.py                          # 默认区间（近两年）
    python3 sniper_backtest.py --start 2024-11-20 --end 2026-11-19
    python3 sniper_backtest.py --rebuild                # 重建日线缓存
    python3 sniper_backtest.py --prefix myrun           # 换输出前缀
"""
from __future__ import annotations

import argparse
from bisect import bisect_left
import gc
import json
import os
import pickle
import sys
from decimal import Decimal, ROUND_HALF_UP
import math
from pathlib import Path

import numpy as np
import pandas as pd
try: pd.options.mode.string_storage = 'python'
except Exception: pass

# ---------------------------------------------------------------------------
# 参数与路径
# ---------------------------------------------------------------------------
HERE = Path(__file__).resolve().parent          # scripts/
SKILL_DIR = HERE.parent                          # 技能根目录
DATA_ROOT = Path(os.environ.get("TS_DATA_DIR", str(Path.home() / "Documents" / "tushare-data")))
TAIL_DIR = Path(os.environ.get("YIGANG2_DATA", str(SKILL_DIR / "data")))
HIST_DIR = Path(os.environ.get("YIGANG2_HIST", str(SKILL_DIR / "data" / "history")))
CACHE = TAIL_DIR / "bars_cache.pkl"
OUT_DIR = Path(os.environ.get("YIGANG2_OUT", str(SKILL_DIR / "output")))

START = "2024-11-20"          # 评估区间起
END = "2026-11-19"            # 评估区间止（最新已发布交易日）
DATA_FROM = "2024-11-01"      # 数据加载起（含 warmup）

INITIAL_CASH = 1_000_000.0
COMMISSION = 0.0003           # 佣金 3bp 双边，最低 5 元
MIN_COMMISSION = 5.0
STAMP_TAX = 0.0005            # 印花税，仅卖出
LOT = 100
MAX_HOLD = 8                  # 持有上限（交易日），超过即按收盘卖
PCT_MAIN = 0.10               # 主板涨跌幅

MAIN_PREFIX = ("600", "601", "603", "605", "000", "001", "002", "003")

DEFAULTS = dict(max_sec=10, min_gap=8.5, max_board=99, one_per_day=True,
                low_open_thr=-0.03, max_ret5=None, max_fdr=None, min_ff=10.0, max_ff=100.0, max_pos=1, slot_w=1.0)


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def r2(x: float) -> float:
    """涨停价四舍五入（ROUND_HALF_UP，快路径与 Decimal 一致）"""
    return math.floor(x * 100.0 + 0.5 + 1e-12) / 100.0


def limit_price(pre_close: float, pct: float = PCT_MAIN) -> float:
    return math.floor(pre_close * (1.0 + pct) * 100.0 + 0.5 + 1e-12) / 100.0


def down_limit_price(pre_close: float, pct: float = PCT_MAIN) -> float:
    return math.floor(pre_close * (1.0 - pct) * 100.0 + 0.5 + 1e-12) / 100.0


def gap_tag(thr: float) -> str:
    """阈值标签：0.03 -> '3%'，0 -> '0%'。"""
    return f"{thr * 100:g}%"


def t_sec(lu_time: str) -> int:
    """首次触板时刻 -> 相对 9:30 的秒数（可为负，09:25 竞价封板为负）"""
    s = str(lu_time)
    if len(s) < 8:
        return 99999
    try:
        h, m, sec = int(s[0:2]), int(s[3:5]), int(s[6:8])
    except ValueError:
        return 99999
    return h * 3600 + m * 60 + sec - (9 * 3600 + 30 * 60)


def prev_board(status: str) -> float:
    """'首板'->1, '2连板'->2, '4天3板'->3"""
    s = str(status or "").strip()
    if not s:
        return np.nan
    if s == "首板":
        return 1
    tail = s.split("天")[-1] if "天" in s else s
    tail = tail.replace("连板", "").replace("板", "")
    try:
        return int(tail)
    except ValueError:
        return np.nan


# ---------------------------------------------------------------------------
# 数据
# ---------------------------------------------------------------------------
def load_calendar() -> list[str]:
    cal = pd.read_csv(DATA_ROOT / "trade_cal.csv")
    cal = cal[(cal.exchange == "SSE") & (cal.is_open == 1)]
    dates = sorted(cal.date.astype(str).unique())
    return [d for d in dates if DATA_FROM <= d <= END]


SENT_CACHE = TAIL_DIR / "sentiment.csv"


def build_sentiment(force: bool = False) -> pd.DataFrame:
    """每日跌停/涨停家数（全市场自算）。

    涨跌幅限制按板块 + ST：主板 10%（ST 5%）、创业板/科创板 20%、北交所 30%。
    跌停判定：收盘价 <= round(前收×(1-limit), 2) + 0.011。
    """
    if SENT_CACHE.exists() and not force:
        df = pd.read_csv(SENT_CACHE)
        df["date"] = df.date.astype(str)
        return df

    basic = pd.read_csv(DATA_ROOT / "stock_basic.csv", dtype={"ts_code": str})
    basic["st"] = basic.name.fillna("").str.upper().str.contains("ST|退")

    def board(ts: str) -> str:
        if ts.endswith(".BJ"):
            return "BJ"
        c = ts.split(".")[0]
        return "GEM" if c.startswith(("30", "68")) else "MAIN"

    basic["board"] = basic.ts_code.map(board)
    meta = basic.set_index("ts_code")[["st", "board"]]

    cols = ["ts_code", "trade_date", "close", "pre_close"]
    frames = []
    for f in sorted((DATA_ROOT / "market_panel").glob("*.csv")):
        frames.append(pd.read_csv(f, usecols=cols, dtype={"ts_code": str}))
    if HIST_DIR.exists():
        for f in sorted(HIST_DIR.glob("*.csv")):
            frames.append(pd.read_csv(f, usecols=cols, dtype={"ts_code": str}))
    for f in sorted(TAIL_DIR.glob("tail_*.csv")):
        frames.append(pd.read_csv(f, usecols=cols, dtype={"ts_code": str}))
    d = pd.concat(frames, ignore_index=True).drop_duplicates(["ts_code", "trade_date"])
    d["trade_date"] = d.trade_date.astype(str)
    d = d[d.pre_close > 0]
    d = d.join(meta, on="ts_code").dropna(subset=["board"])

    lim = np.where(d.board == "BJ", 0.30, np.where(d.board == "GEM", 0.20,
                                                   np.where(d.st, 0.05, 0.10)))
    # 四舍五入到分：floor(x*100+0.5)/100（x>0，等价 ROUND_HALF_UP）
    down_px = np.floor(d.pre_close * (1 - lim) * 100 + 0.5) / 100
    up_px = np.floor(d.pre_close * (1 + lim) * 100 + 0.5) / 100
    d["is_ld"] = (d.close <= down_px + 0.011).astype(int)
    d["is_lu"] = (d.close >= up_px - 0.011).astype(int)

    g = d.groupby("trade_date").agg(ld_all=("is_ld", "sum"), lu_all=("is_lu", "sum"))
    main_mask = (d.board == "MAIN") & (~d.st)
    g["ld_main"] = d[main_mask].groupby("trade_date").is_ld.sum().reindex(g.index).fillna(0).astype(int)
    g = g.reset_index()
    g["date"] = (g.trade_date.str[:4] + "-" + g.trade_date.str[4:6] + "-" + g.trade_date.str[6:])
    g = g[["date", "ld_main", "ld_all", "lu_all"]].sort_values("date")
    TAIL_DIR.mkdir(parents=True, exist_ok=True)
    g.to_csv(SENT_CACHE, index=False)
    return g


BREADTH_CACHE = TAIL_DIR / "breadth.csv"


def lag_map(brd: pd.DataFrame, col: str, lag: int) -> dict:
    """把某列对齐到交易日：lag=1 用 T-1（可执行），lag=0 用 T 日收盘（前视）"""
    v = {d: (float(x) if pd.notna(x) else np.nan) for d, x in zip(brd.date, brd[col])}
    if lag == 0:
        return dict(v)
    return {brd.date.iloc[i]: v.get(brd.date.iloc[i - lag]) for i in range(lag, len(brd))}


def build_breadth(force: bool = False) -> pd.DataFrame:
    """每日市场宽度/情绪指标（全部为收盘后可得，供 T+1 使用）。

    lu_main  主板非ST涨停家数（全市场日线自算）
    ld_main  主板非ST跌停家数
    max_board  当日最高连板数（kpl 涨停池 status 解析）
    n_ge2    连板 >=2 的家数
    zb_rate  炸板率 = 炸板数 /（涨停数 + 炸板数），主板非ST
    """
    if BREADTH_CACHE.exists() and not force:
        df = pd.read_csv(BREADTH_CACHE)
        df["date"] = df.date.astype(str)
        return df

    sent = build_sentiment()
    k = load_kpl()
    zt = k[k.tag_api == "涨停"]
    zb = k[k.tag_api == "炸板"]

    zt = zt.assign(pb=zt.status.map(prev_board))
    g = zt.groupby("date").agg(lu_kpl=("code", "size"), max_board=("pb", "max"),
                               n_ge2=("pb", lambda x: int((x >= 2).sum())))
    g["zb_kpl"] = zb.groupby("date").size()
    g = g.fillna({"lu_kpl": 0, "zb_kpl": 0, "max_board": 0, "n_ge2": 0})
    g["zb_rate"] = (g.zb_kpl / (g.lu_kpl + g.zb_kpl) * 100).round(2)

    out = sent.merge(g.reset_index()[["date", "lu_kpl", "zb_kpl", "max_board", "n_ge2", "zb_rate"]],
                     on="date", how="left")
    # kpl 覆盖期之外（2024-11 之前）不得填 0，否则分位数被污染
    covered = set(zt.date) | set(zb.date)
    miss = ~out.date.isin(covered)
    out.loc[miss, ["lu_kpl", "zb_kpl", "max_board", "n_ge2", "zb_rate"]] = np.nan
    out = out.rename(columns={"lu_kpl": "lu_main_kpl"})
    # ---- 昨日最高连板股在今日的竞价涨幅（9:25 即可得，真正可交易的情绪代理）----
    zt2 = zt.assign(pb=zt.status.map(prev_board))
    tops = {}
    for d, g in zt2.groupby("date"):
        mx = g.pb.max()
        if pd.notna(mx):
            tops[d] = g[g.pb == mx].ts_code.tolist()
    need = {c for lst in tops.values() for c in lst}
    frames = []
    for f in sorted((DATA_ROOT / "market_panel").glob("*.csv")):
        df = pd.read_csv(f, usecols=["ts_code", "trade_date", "open", "pre_close"], dtype={"ts_code": str})
        df = df[df.ts_code.isin(need)]
        if not df.empty:
            frames.append(df)
    if HIST_DIR.exists():
        for f in sorted(HIST_DIR.glob("*.csv")):
            df = pd.read_csv(f, usecols=["ts_code", "trade_date", "open", "pre_close"], dtype={"ts_code": str})
            df = df[df.ts_code.isin(need)]
            if not df.empty:
                frames.append(df)
    for f in sorted(TAIL_DIR.glob("tail_*.csv")):
        df = pd.read_csv(f, usecols=["ts_code", "trade_date", "open", "pre_close"], dtype={"ts_code": str})
        df = df[df.ts_code.isin(need)]
        if not df.empty:
            frames.append(df)
    px = pd.concat(frames, ignore_index=True)
    px["trade_date"] = px.trade_date.astype(str)
    px = px[(px.open > 0) & (px.pre_close > 0)].drop_duplicates(["ts_code", "trade_date"])
    px["gap"] = (px.open / px.pre_close - 1) * 100
    gapmap = {(r.ts_code, r.trade_date): r.gap for r in px.itertuples()}

    tdays = sorted(tops)
    top_gap = {}
    for i in range(1, len(tdays)):
        prev, cur = tdays[i - 1], tdays[i]
        key = cur.replace("-", "")
        gs = [gapmap[(c, key)] for c in tops[prev] if (c, key) in gapmap]
        if gs:
            top_gap[cur] = round(float(np.mean(gs)), 2)
    out["top_gap"] = out.date.map(top_gap)

    out = out[["date", "lu_main_kpl", "zb_kpl", "zb_rate", "max_board", "n_ge2",
               "lu_all", "ld_main", "ld_all", "top_gap"]].sort_values("date")
    out.to_csv(BREADTH_CACHE, index=False)
    return out


def load_kpl() -> pd.DataFrame:
    usecols = ["ts_code", "name", "trade_date", "lu_time", "open_time", "last_time",
               "status", "theme", "turnover_rate", "limit_order", "amount", "free_float"]
    frames = []
    for tag, fn in (("涨停", "tag=涨停.csv"), ("炸板", "tag=炸板.csv")):
        p = DATA_ROOT / "kpl_list" / fn
        df = pd.read_csv(p, usecols=usecols, dtype={"ts_code": str, "trade_date": str})
        td = df.trade_date.str.replace("-", "")
        df["date"] = td.str[:4] + "-" + td.str[4:6] + "-" + td.str[6:]
        df["tag_api"] = tag
        frames.append(df)
    k = pd.concat(frames, ignore_index=True)
    k["code"] = k.ts_code.str.split(".").str[0]
    k["main"] = k.code.str.startswith(MAIN_PREFIX)
    k["is_st"] = k["name"].fillna("").str.upper().str.contains("ST|退")
    k["t_sec"] = k["lu_time"].map(t_sec)
    k = k[k.main & ~k.is_st]
    return k


def load_bars(code2ts: dict[str, str], rebuild: bool = False) -> dict[str, tuple[list[str], np.ndarray]]:
    """全市场不复权日线面板：存储为 {code: (sorted_dates, float64[N,5])}，秒级反序列化"""
    if CACHE.exists() and not rebuild:
        gc.disable()
        try:
            with CACHE.open("rb") as f:
                obj = pickle.load(f)
        finally:
            gc.enable()
        if (obj.get("end") == END and obj.get("n") == len(code2ts)
                and obj.get("from") == DATA_FROM and obj.get("fmt") == "arr_v3" and obj.get("bars")):
            return obj["bars"]

    usecols = ["ts_code", "trade_date", "open", "high", "low", "close", "pre_close"]
    ts_set = set(code2ts.values())
    frames = []
    sources = sorted((DATA_ROOT / "market_panel").glob("*.csv"))
    if HIST_DIR.exists():
        sources += sorted(HIST_DIR.glob("*.csv"))
    for p in sources:
        df = pd.read_csv(p, usecols=usecols, dtype={"ts_code": str})
        df = df[df.ts_code.isin(ts_set)]
        if not df.empty:
            frames.append(df)
    for p in sorted(TAIL_DIR.glob("tail_*.csv")):
        df = pd.read_csv(p, usecols=usecols, dtype={"ts_code": str})
        df = df[df.ts_code.isin(ts_set)]
        if not df.empty:
            frames.append(df)

    panel = pd.concat(frames, ignore_index=True)
    panel["trade_date"] = panel.trade_date.astype(str)
    panel = panel.drop_duplicates(subset=["ts_code", "trade_date"], keep="last")
    panel = panel[(panel.trade_date >= DATA_FROM.replace("-", "")) & (panel.trade_date <= END.replace("-", ""))]
    panel = panel[(panel[["open", "high", "low", "close", "pre_close"]] > 0).all(axis=1)]
    panel["date"] = (panel.trade_date.str[:4] + "-" + panel.trade_date.str[4:6] + "-"
                     + panel.trade_date.str[6:])

    ts2code = {v: k for k, v in code2ts.items()}
    bars: dict[str, tuple[list[str], np.ndarray]] = {}
    for ts, g in panel.groupby("ts_code", sort=False):
        g = g.sort_values("date")
        dates_l = g["date"].tolist()
        arr = g[["open", "high", "low", "close", "pre_close"]].to_numpy(dtype=np.float64)
        bars[ts2code[ts]] = (dates_l, arr)

    TAIL_DIR.mkdir(parents=True, exist_ok=True)
    if bars:
        with CACHE.open("wb") as f:
            pickle.dump({"end": END, "n": len(code2ts), "from": DATA_FROM, "fmt": "arr_v3", "bars": bars}, f,
                        protocol=pickle.HIGHEST_PROTOCOL)

    missing = sorted(set(code2ts) - set(bars))
    if missing:
        print(f"[数据] 缺失日线的代码 {len(missing)} 个（{len(missing)/len(code2ts)*100:.1f}%，多为区间内新上市/退市）："
              f"{missing[:8]}", flush=True)
    return bars


def bar(bars: dict, code: str, d: str):
    item = bars.get(code)
    if item is None:
        return None
    dates_l, arr = item
    idx = bisect_left(dates_l, d)
    if idx < len(dates_l) and dates_l[idx] == d:
        r = arr[idx]
        return float(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4])
    return None


# ---------------------------------------------------------------------------
# 建事件表
# ---------------------------------------------------------------------------
def build_events(k: pd.DataFrame, cal: list[str], bars: dict) -> pd.DataFrame:
    zt = k[k.tag_api == "涨停"]
    pool_prev = {d: g for d, g in zt.groupby("date")}
    # 当日封板记录（涨停 + 炸板都要，炸板票也可能 9:30:00 秒板后炸开）
    day_all = {d: g for d, g in k.groupby("date")}

    rows, skipped, n_auction_sealed = [], 0, 0
    for i, d in enumerate(cal):
        if i == 0:
            continue
        prev = cal[i - 1]
        if prev not in pool_prev or d not in day_all:
            continue
        prev_codes = pool_prev[prev]
        if prev_codes.empty:
            continue
        today = day_all[d].drop_duplicates(subset=["code"])
        today_by_code = {c_: (lt_, ts_, ot_) for c_, lt_, ts_, ot_ in zip(
            today["code"].values, today["lu_time"].values, today["t_sec"].values, today["open_time"].values)}

        for (p_code, p_ts, p_name, p_status, p_theme, p_turn, p_lo, p_amt, p_ff) in zip(
            prev_codes["code"].values, prev_codes["ts_code"].values, prev_codes["name"].values,
            prev_codes["status"].values, prev_codes["theme"].values, prev_codes["turnover_rate"].values,
            prev_codes["limit_order"].values, prev_codes["amount"].values, prev_codes["free_float"].values,
        ):
            b_prev = bar(bars, p_code, prev)
            b_today = bar(bars, p_code, d)
            if b_prev is None or b_today is None:
                skipped += 1
                continue
            o, h, l, c, pc = b_today
            lim = limit_price(pc)
            if h < lim - 0.011:            # 当日没摸到涨停，不算打板事件
                continue
            rec = today_by_code.get(p_code)
            if rec is None:
                continue
            lt_raw, tsec_raw, ot_raw = rec
            lt = str(lt_raw)
            if lt < "09:30:00" and o >= lim - 0.005:
                n_auction_sealed += 1
                continue
            if not ("09:30:00" <= lt <= "09:31:00"):   # 基础候选：9:30-9:31 首封
                continue
            item = bars.get(p_code)
            ret5_v = np.nan
            if item is not None:
                idx_p = bisect_left(item[0], prev)
                if 5 <= idx_p < len(item[0]) and item[0][idx_p] == prev and item[1][idx_p - 5, 3] > 0:
                    ret5_v = (float(item[1][idx_p, 3]) / float(item[1][idx_p - 5, 3]) - 1.0) * 100.0
            rows.append(dict(
                date=d, prev_date=prev, code=p_code, name=p_name,
                symbol=p_ts, status_prev=p_status, pb=prev_board(p_status),
                first_time=lt, t_sec=int(tsec_raw),
                prev_close=pc, limit_price=lim, open=o, high=h, low=l, close=c,
                gap=round((o / pc - 1) * 100, 3),
                open_is_limit=int(o >= lim - 0.005),   # 竞价即封死（严格：开在涨停价上）
                open_time=("" if pd.isna(ot_raw) else str(ot_raw)),
                theme=str(p_theme or ""), turnover=p_turn,
                limit_order=p_lo, amount=p_amt,
                t1_fd_ratio=(float(p_lo) / float(p_amt) * 100
                             if pd.notna(p_lo) and pd.notna(p_amt) and float(p_amt) > 0 else np.nan),
                t1_ff_yi=(float(p_ff) / 1e8
                          if pd.notna(p_ff) and float(p_ff) > 0 else np.nan),
                ret5_t1=ret5_v,
            ))

    df = pd.DataFrame(rows)
    if df.empty:
        raise SystemExit("事件表为空：检查数据源")
    # B1 校验：T-1 必须封住涨停（用 T-1 自身 pre_close 复核）
    chk = []
    for r in df.itertuples():
        b = bar(bars, r.code, r.prev_date)
        chk.append(bool(b) and abs(b[3] - limit_price(b[4])) <= 0.011)
    df["b1_ok"] = chk
    df["skip"] = skipped
    df.attrs["n_auction_sealed"] = n_auction_sealed
    return df.sort_values(["date", "t_sec", "code"]).reset_index(drop=True)


# ---------------------------------------------------------------------------
# 卖点模拟
# ---------------------------------------------------------------------------
def simulate_exit(bars: dict, cal: list[str], code: str, entry_date: str,
                  cost: float, rule: str = "causal_b", max_hold: int = MAX_HOLD,
                  gap_thr: float = 0.03, low_open_thr: float = -0.03,
                  cal_idx: dict[str, int] | None = None):
    """返回 (exit_date, exit_price, reason, bars_held)"""
    i = cal_idx[entry_date] if cal_idx is not None else cal.index(entry_date)
    prev_close = cost
    held = 0
    bd = bars.get(code)
    if bd is None:
        return None, None, "end", 0
    for h in range(1, max_hold + 2):
        j = i + h
        if j >= len(cal):
            return None, None, "end", held
        d = cal[j]
        b = bar(bars, code, d)
        if b is None:                      # 停牌：不卖不估，等复牌
            continue
        o, hi, lo, c, pc = b
        held = h
        lim = limit_price(pc)
        dn_lim = down_limit_price(pc)
        sealed_ld_open = (o <= dn_lim + 1e-6) and (hi == lo)
        sealed_ld_close = (c <= dn_lim + 1e-6)
        if rule == "gap3":
            eb = bar(bars, code, entry_date)
            entry_close = eb[3] if eb is not None else cost
            gap = o / entry_close - 1 if entry_close > 0 else 0.0
            tag = gap_tag(gap_thr)
            if gap >= gap_thr - 1e-12:
                return d, o, f"开盘涨幅≥{tag}开盘卖", held
            target = r2(entry_close * (1 + gap_thr))
            if hi >= target - 1e-9:
                return d, (o if o >= target - 1e-9 else target), f"触及+{tag}限价卖", held
            if sealed_ld_close and held < max_hold:
                continue
            return d, c, f"未触及+{tag}收盘卖", held
        if rule == "next_open":
            if sealed_ld_open and held < max_hold:
                continue
            return d, o, "次日开盘", held
        if rule == "next_close":
            if sealed_ld_close and held < max_hold:
                continue
            return d, c, "次日收盘", held
        if rule == "hold_break":
            if abs(c - lim) > 1e-6 or h >= max_hold:
                if sealed_ld_close and h < max_hold:
                    continue
                return d, c, "断板收盘" if abs(c - lim) > 1e-6 else "持有上限", held
            prev_close = c
            continue
        if rule == "causal_b":
            if o < pc * (1 + low_open_thr) - 1e-6:
                if sealed_ld_open and held < max_hold:
                    continue
                return d, o, f"低开<{low_open_thr*100:g}%开盘卖", held
            if o >= lim - 1e-6:
                if held >= max_hold:
                    return d, c, "持有上限", held
                prev_close = c
                continue
            if hi >= lim - 1e-6:
                return d, lim, "摸板限价卖", held
            if sealed_ld_close and held < max_hold:
                continue
            return d, c, "收盘卖出", held
        if rule == "causal_c":
            if o < pc * (1 + low_open_thr) - 1e-6:
                if sealed_ld_open and held < max_hold:
                    continue
                return d, o, f"低开<{low_open_thr*100:g}%开盘卖", held
            if abs(c - lim) <= 1e-6:
                if held >= max_hold:
                    return d, c, "持有上限", held
                prev_close = c
                continue
            if sealed_ld_close and held < max_hold:
                continue
            return d, c, "未封收盘卖", held
        # ---- v3_legacy 规则（含 S2/S3 前视，仅作历史对照）----
        if o < pc - 1e-9:
            return d, o, "次日低开", held
        if abs(c - lim) <= 0.011:
            if held >= max_hold:
                return d, c, "持有上限", held
            prev_close = c
            continue
        if hi >= lim - 0.011:
            return d, lim, "涨停价止盈", held
        return d, c, "收盘卖出", held
    return None, None, "maxhold", max_hold


# ---------------------------------------------------------------------------
# 组合回测
# ---------------------------------------------------------------------------
def pick_signals(ev: pd.DataFrame, max_sec=10, min_gap=8.5, max_board=99,
                 max_ret5=None, max_fdr=None, min_ff=10.0, max_ff=100.0, max_pos=1,
                 ld=None, ld_max=None, ld_dir="le", filters=None) -> dict[str, list]:
    x = select(ev, max_sec, min_gap, max_board, one_per_day=True, max_pos=max_pos,
               max_ret5=max_ret5, max_fdr=max_fdr, min_ff=min_ff, max_ff=max_ff,
               ld=ld, ld_max=ld_max, ld_dir=ld_dir, filters=filters)
    out: dict[str, list] = {}
    for r in x.itertuples():
        out.setdefault(r.date, []).append(r)
    return out


def run_portfolio(ev: pd.DataFrame, bars: dict, cal: list[str],
                  start=None, end=None, exit_rule: str = "causal_b",
                  allow_reentry_on_open: bool = True, gap_thr: float = 0.03,
                  low_open_thr: float = -0.03, max_pos: int = 1, slot_w: float = 1.0,
                  **kw) -> tuple[list, list, dict, list]:
    """返回 (复利净值, 成交记录, 信号表, 等额仓位净值)"""
    start = start or START
    end = end or END
    sig = pick_signals(ev, max_pos=max_pos, **kw)
    cal_idx = {d: i for i, d in enumerate(cal)}
    win = [d for d in cal if start <= d <= end]
    cash = INITIAL_CASH
    realized_fixed = 0.0
    positions: dict[str, dict] = {}
    equity, equity_fixed, trades = [], [], []
    last_close = {}

    for d in win:
        freed_at_open = False
        sold_today = set()
        d_idx = cal_idx[d]

        # 1) 卖出（T+1 约束：d 必须晚于建仓日）
        for code in list(positions):
            pos = positions[code]
            if d <= pos["entry_date"]:
                continue
            b = bar(bars, code, d)
            if b is None:
                continue
            o, hi, lo, c, pc = b
            lim = limit_price(pc)
            dn_lim = down_limit_price(pc)
            sealed_ld_open = (o <= dn_lim + 1e-6) and (hi == lo)
            sealed_ld_close = (c <= dn_lim + 1e-6)
            held = d_idx - cal_idx[pos["entry_date"]]
            px, reason = None, None
            if exit_rule == "gap3":
                entry_close = pos.get("entry_close") or pos["entry_price"]
                gap_ratio = o / entry_close - 1 if entry_close > 0 else 0.0
                tag = gap_tag(gap_thr)
                if gap_ratio >= gap_thr - 1e-12:
                    px, reason = o, f"开盘涨幅≥{tag}开盘卖"
                    freed_at_open = True
                else:
                    target = r2(entry_close * (1 + gap_thr))
                    if hi >= target - 1e-9:
                        px = o if o >= target - 1e-9 else target
                        reason = f"触及+{tag}限价卖"
                    elif not (sealed_ld_close and held < MAX_HOLD):
                        px, reason = c, f"未触及+{tag}收盘卖"
            elif exit_rule == "causal_b":
                if o < pc * (1 + low_open_thr) - 1e-6:
                    if not (sealed_ld_open and held < MAX_HOLD):
                        px, reason = o, f"低开<{low_open_thr*100:g}%开盘卖"
                elif o >= lim - 1e-6:
                    pos["prev_close"] = c
                    if held >= MAX_HOLD:
                        px, reason = c, "持有上限"
                elif hi >= lim - 1e-6:
                    px, reason = lim, "摸板限价卖"
                elif not (sealed_ld_close and held < MAX_HOLD):
                    px, reason = c, "收盘卖出"
            elif exit_rule == "causal_c":
                if o < pc * (1 + low_open_thr) - 1e-6:
                    if not (sealed_ld_open and held < MAX_HOLD):
                        px, reason = o, f"低开<{low_open_thr*100:g}%开盘卖"
                elif abs(c - lim) <= 1e-6:
                    pos["prev_close"] = c
                    if held >= MAX_HOLD:
                        px, reason = c, "持有上限"
                elif not (sealed_ld_close and held < MAX_HOLD):
                    px, reason = c, "未封收盘卖"
            elif o < pc - 1e-9:            # v3_legacy
                px, reason = o, "次日低开"
            elif abs(c - lim) <= 0.011:
                pos["prev_close"] = c
                if held >= MAX_HOLD:
                    px, reason = c, "持有上限"
            elif hi >= lim - 0.011:
                px, reason = lim, "涨停价止盈"
            else:
                px, reason = c, "收盘卖出"
            if px is not None:
                gross = pos["size"] * px
                fee = max(gross * COMMISSION, MIN_COMMISSION) + gross * STAMP_TAX
                cash += gross - fee
                cost_basis = pos["size"] * pos["entry_price"] + pos["buy_fee"]
                pnl = gross - fee - cost_basis
                gross_f = pos["size_f"] * px
                fee_f = max(gross_f * COMMISSION, MIN_COMMISSION) + gross_f * STAMP_TAX
                realized_fixed += gross_f - fee_f - (pos["size_f"] * pos["entry_price"] + pos["buy_fee_f"])
                trades.append(dict(
                    entry_date=pos["entry_date"], exit_date=d, side="long",
                    size=pos["size"], entry_price=round(pos["entry_price"], 2),
                    exit_price=round(px, 2), pnl=round(pnl, 2),
                    pnl_pct=round(pnl / cost_basis * 100, 3),
                    holding_bars=held, symbol=pos["symbol"],
                    symbol_name=pos["name"], display_symbol=pos["name"],
                    exit_reason=reason, gap=pos["gap"], t_sec=pos["t_sec"],
                    boards=pos["pb"], theme=pos["theme"],
                ))
                positions.pop(code)
                sold_today.add(code)

        # 2) 开仓
        mv_prev = sum(p["size"] * last_close.get(c, p["entry_price"]) for c, p in positions.items())
        eq_prev = cash + mv_prev
        cands = sig.get(d, [])
        if cands and len(positions) < max_pos:
            if max_pos == 1 and sold_today and not (exit_rule == "gap3" and allow_reentry_on_open and freed_at_open):
                cands = []
            for r in cands:
                if len(positions) >= max_pos:
                    break
                if r.code in positions or r.code in sold_today:
                    continue
                px = r.limit_price
                budget = min(eq_prev * slot_w, cash)
                size = int(budget / (px * (1 + COMMISSION)) // LOT) * LOT
                size_f = int((INITIAL_CASH * slot_w) / (px * (1 + COMMISSION)) // LOT) * LOT
                if size > 0 and size_f > 0:
                    buy_fee = max(size * px * COMMISSION, MIN_COMMISSION)
                    cash -= size * px + buy_fee
                    b_e = bar(bars, r.code, d)
                    entry_close = b_e[3] if b_e is not None else px
                    positions[r.code] = dict(
                        code=r.code, symbol=r.symbol, name=r.name,
                        entry_date=d, entry_price=px, size=size, size_f=size_f,
                        buy_fee=buy_fee, buy_fee_f=max(size_f * px * COMMISSION, MIN_COMMISSION),
                        prev_close=px, entry_close=entry_close,
                        gap=r.gap, t_sec=r.t_sec, pb=r.pb, theme=r.theme)

        # 3) 收盘估值（两个口径）
        mv, mvf_pnl = 0.0, 0.0
        for c, pos in positions.items():
            b = bar(bars, c, d)
            mark = b[3] if b is not None else last_close.get(c, pos["entry_price"])
            last_close[c] = mark
            mv += pos["size"] * mark
            mvf_pnl += pos["size_f"] * mark - pos["size_f"] * pos["entry_price"] - pos["buy_fee_f"]
        equity.append({"date": d, "value": round(cash + mv, 2)})
        equity_fixed.append({"date": d, "value": round(INITIAL_CASH + realized_fixed + mvf_pnl, 2)})

    # 4) 样本末端强平
    for code in list(positions):
        pos = positions[code]
        last_d = win[-1]
        b = bar(bars, pos["code"], last_d)
        px = b[3] if b is not None else pos["entry_price"]
        gross = pos["size"] * px
        fee = max(gross * COMMISSION, MIN_COMMISSION) + gross * STAMP_TAX
        cash += gross - fee
        cost_basis = pos["size"] * pos["entry_price"] + pos["buy_fee"]
        pnl = gross - fee - cost_basis
        gross_f = pos["size_f"] * px
        fee_f = max(gross_f * COMMISSION, MIN_COMMISSION) + gross_f * STAMP_TAX
        realized_fixed += gross_f - fee_f - (pos["size_f"] * pos["entry_price"] + pos["buy_fee_f"])
        trades.append(dict(
            entry_date=pos["entry_date"], exit_date=last_d, side="long",
            size=pos["size"], entry_price=round(pos["entry_price"], 2),
            exit_price=round(px, 2), pnl=round(pnl, 2),
            pnl_pct=round(pnl / cost_basis * 100, 3),
            holding_bars=cal.index(last_d) - cal.index(pos["entry_date"]), symbol=pos["symbol"],
            symbol_name=pos["name"], display_symbol=pos["name"],
            exit_reason="样本末端强平", gap=pos["gap"], t_sec=pos["t_sec"],
            boards=pos["pb"], theme=pos["theme"],
        ))
        positions.pop(code)
    if equity:
        equity[-1]["value"] = round(cash, 2)
        equity_fixed[-1]["value"] = round(INITIAL_CASH + realized_fixed, 2)

    return equity, trades, sig, equity_fixed


# ---------------------------------------------------------------------------
# 事件级统计（用于稳健性）
# ---------------------------------------------------------------------------
def event_stats(sub: pd.DataFrame, label: str = "") -> dict:
    s = sub.ret.dropna()
    if len(s) < 2:
        return dict(label=label, n=len(s), exp=np.nan)
    w, l = s[s > 0], s[s <= 0]
    cum = np.cumsum(s.values) / 100 + 1
    peak = np.maximum.accumulate(cum)
    mdd = float(((cum - peak) / peak).min() * 100)
    return dict(label=label, n=int(len(s)), exp=round(float(s.mean()), 2),
                win=round(float(len(w) / len(s) * 100), 1),
                pl=round(float(abs(w.mean() / l.mean())), 2) if len(l) else None,
                total=round(float(s.sum()), 1), mdd=round(mdd, 1),
                t=round(float(s.mean() / (s.std(ddof=1) / np.sqrt(len(s)))), 2) if len(s) > 2 else None)


def attach_event_returns(ev: pd.DataFrame, bars: dict, cal: list[str], rule="causal_b",
                         gap_thr: float = 0.03, low_open_thr: float = -0.03) -> pd.DataFrame:
    cal_idx = {d: i for i, d in enumerate(cal)}
    out = []
    for r in ev.itertuples():
        xd, xp, reason, held = simulate_exit(bars, cal, r.code, r.date, r.limit_price,
                                             rule, gap_thr=gap_thr, low_open_thr=low_open_thr,
                                             cal_idx=cal_idx)
        if xd is None:
            out.append((np.nan, np.nan, "nodata", 0))
            continue
        ret = (xp / r.limit_price - 1) * 100 - (COMMISSION * 2 + STAMP_TAX) * 100
        out.append((round(ret, 3), xd, reason, held))
    ev = ev.copy()
    ev[["ret", "exit_date", "exit_reason", "hold"]] = pd.DataFrame(out, index=ev.index)
    return ev


def select(ev: pd.DataFrame, max_sec=10, min_gap=8.5, max_board=99, one_per_day=True,
           max_pos=1, max_ret5=None, max_fdr=None, min_ff=10.0, max_ff=100.0,
           ld=None, ld_max=None, ld_dir="le", filters=None) -> pd.DataFrame:
    x = ev[(ev.t_sec <= max_sec) & (ev.open_is_limit == 0)
           & (ev.gap >= min_gap) & (ev.pb <= max_board) & (ev.b1_ok)]
    if max_ret5 is not None and "ret5_t1" in x.columns:
        x = x[x.ret5_t1.notna() & (x.ret5_t1 <= max_ret5)]
    if max_fdr is not None and "t1_fd_ratio" in x.columns:
        x = x[x.t1_fd_ratio.notna() & (x.t1_fd_ratio <= max_fdr)]
    if min_ff is not None and min_ff > 0 and "t1_ff_yi" in x.columns:
        x = x[x.t1_ff_yi.notna() & (x.t1_ff_yi >= min_ff)]
    if max_ff is not None and max_ff < 99999 and "t1_ff_yi" in x.columns:
        x = x[x.t1_ff_yi.notna() & (x.t1_ff_yi <= max_ff)]
    conds = list(filters or [])
    if ld is not None and ld_max is not None:
        conds.append((ld, ld_max, ld_dir))
    for m, thr, dr in conds:
        # m 是 {交易日: 指标值}；缺失日不拦（避免数据缺口误杀信号）
        vals = x.date.map(lambda d, _m=m: _m.get(d, np.nan))
        vals = vals.fillna(-np.inf if dr == "ge" else np.inf)
        x = x[vals >= thr] if dr == "ge" else x[vals <= thr]
    if one_per_day:
        x = x.sort_values(["date", "t_sec", "code"]).groupby("date", as_index=False).head(max_pos)
    return x.sort_values("date")


def robustness(ev: pd.DataFrame, bars: dict, cal: list[str], strat: dict,
               gap_thr: float = 0.03) -> dict:
    rep = {}
    base = ev[ev.b1_ok]

    # 1) 条件漏斗（统一 v3 卖点口径）
    f1 = base
    f2 = f1[f1.t_sec <= 3]
    f3 = f2[f2.open_is_limit == 0]
    f4 = f3[f3.gap >= 9.0]
    f5 = f4[f4.pb <= 1]
    f6 = f5.sort_values(["date", "t_sec", "code"]).groupby("date", as_index=False).head(1)
    rep["funnel"] = [
        event_stats(f1, "① T-1涨停 + T 9:30-9:31 首封"),
        event_stats(f2, "② 上板 ≤09:30:03"),
        event_stats(f3, "③ 且 开盘未竞价封死"),
        event_stats(f4, "④ 且 开盘涨幅 ≥9%"),
        event_stats(f5, "⑤ 且 T-1 首板"),
        event_stats(f6, "⑥ 且 每天一支"),
    ]

    # 2) 阈值敏感性
    sens = {"max_sec": [], "min_gap": [], "max_board": []}
    for ms in (1, 2, 3, 4, 5, 10):
        sens["max_sec"].append(event_stats(select(ev, max_sec=ms), f"上板≤09:30:{ms:02d}"))
    for g in (7, 8, 8.5, 9, 9.5, 10):
        sens["min_gap"].append(event_stats(select(ev, min_gap=g), f"竞价涨幅≥{g}%"))
    for b in (1, 2, 3, 99):
        lab = "昨日首板" if b == 1 else (f"≤{b}板" if b < 99 else "不限板位")
        sens["max_board"].append(event_stats(select(ev, max_board=b), lab))
    rep["sensitivity"] = sens

    # 3) 分段（样本外）
    sig = f6
    segs = []
    _s = pd.Timestamp(START)
    _mid = min(_s + pd.Timedelta(days=365), pd.Timestamp(END))
    _mid_next = (_mid + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    _segs = ((START, _mid.strftime("%Y-%m-%d"), f"前段 {START}~{_mid.strftime('%Y-%m-%d')}"),
             (_mid_next, END, f"后段 {_mid_next}~{END}"))
    for lo, hi, lab in _segs:
        segs.append(event_stats(sig[(sig.date >= lo) & (sig.date <= hi)], lab))
    rep["segments"] = segs

    # 4) 去极值
    s = sig.ret.dropna().sort_values(ascending=False)
    trimmed = (s.sum() - s.iloc[:2].sum()) / (len(s) - 2) if len(s) > 2 else np.nan
    rep["trim2"] = dict(exp_raw=round(float(s.mean()), 2), exp_trim2=round(float(trimmed), 2),
                        n=int(len(s)))

    # 5) 分月
    m = sig.copy()
    m["ym"] = m.date.str[:7]
    mm = m.groupby("ym").agg(n=("ret", "size"), exp=("ret", "mean")).reset_index()
    mm["exp"] = mm["exp"].round(2)
    rep["monthly"] = mm.to_dict("records")
    rep["monthly_pos_ratio"] = round(float((mm.exp > 0).mean() * 100), 1)

    # 6) 卖点对比（同一批信号，只换出场）
    rows = []
    for rule, lab in (("v3", "v3 规则（低开卖/封住持有/摸板卖/否则收盘）"),
                      ("gap3", f"T+1 开盘涨幅分档（≥{gap_tag(gap_thr)}开盘卖 / 否则+{gap_tag(gap_thr)}限价）"),
                      ("next_open", "次日开盘卖"),
                      ("next_close", "次日收盘卖"),
                      ("hold_break", "持有到断板收盘")):
        e = attach_event_returns(sig.drop(columns=[c for c in ("ret", "exit_date", "exit_reason", "hold") if c in sig]), bars, cal, rule, gap_thr=gap_thr)
        st = event_stats(e, lab)
        st["worst"] = round(float(e.ret.min()), 2)
        rows.append(st)
    rep["exit_rules"] = rows

    # 7) 边界样本：竞价开在涨停价（B4 剔除的那批）—— 真封死 vs 假一字
    ol = base[(base.t_sec <= 3) & (base.open_is_limit == 1)].copy()
    if len(ol):
        ol["sealed_close"] = (ol.close - ol.limit_price).abs() <= 0.011
        ol["cls"] = np.where(ol.sealed_close, "开盘在涨停价·当日最终封住",
                             "开盘在涨停价·当日没封住")
        # 假想：按开盘价买入，用同一套卖点
        rr, xd = [], []
        for r in ol.itertuples():
            d, px, _reason, _h = simulate_exit(bars, cal, r.code, r.date, r.open, "v3")
            rr.append(np.nan if d is None else (px / r.open - 1) * 100 - (COMMISSION * 2 + STAMP_TAX) * 100)
            xd.append(d)
        ol["ret_open"] = rr
        grp = []
        for c, g in ol.groupby("cls"):
            grp.append(dict(cls=c, n=int(len(g)), exp=round(float(g.ret_open.mean()), 2),
                            win=round(float((g.ret_open > 0).mean() * 100), 1),
                            median=round(float(g.ret_open.median()), 2),
                            worst=round(float(g.ret_open.min()), 2),
                            first_board_n=int((g.pb <= 1).sum()),
                            first_board_exp=round(float(g[g.pb <= 1].ret_open.mean()), 2)
                            if (g.pb <= 1).any() else None))
        blended = round(float(ol.ret_open.mean()), 2)
        blended_win = round(float((ol.ret_open > 0).mean() * 100), 1)
        blended_worst = round(float(ol.ret_open.min()), 2)
        rep["auction_edge"] = dict(total=int(len(ol)), groups=grp, blended_exp=blended,
                                   sealed_at_auction=int(ev.attrs.get("n_auction_sealed", 0)),
                                   blended_win=blended_win, blended_worst=blended_worst,
                                   sample=ol.sort_values("ret_open")[
                                       ["date", "code", "name", "status_prev", "gap", "ret_open", "open_time"]
                                   ].head(10).to_dict("records"))
        ol[["date", "code", "name", "status_prev", "gap", "t_sec", "ret_open", "cls", "open_time"]] \
            .to_csv(OUT_DIR / "auction_edge.csv", index=False, encoding="utf-8-sig")

    # 8) 极端样本
    sx = sig.dropna(subset=["ret"]).sort_values("ret")
    cols = ["date", "code", "name", "gap", "t_sec", "pb", "ret", "exit_date", "exit_reason", "theme"]
    rep["worst5"] = sx.head(5)[cols].to_dict("records")
    rep["best5"] = sx.tail(5)[cols].to_dict("records")
    return rep


def sensitivity_metric(ev: pd.DataFrame, bars: dict, cal: list[str],
                       ld: dict, thresholds, direction="le", **kw) -> list[dict]:
    """通用情绪指标阈值扫描：信号数 / 期望 / 胜率 / 组合回撤 / 被剔除样本表现

    direction="le" 表示保留 指标<=阈值（如炸板率、跌停家数）
    direction="ge" 表示保留 指标>=阈值（如涨停家数、连板高度）
    """
    base = select(ev, **kw)
    kw.setdefault("ld_dir", direction)
    rng = np.random.default_rng(20261123)
    pool = base.ret.dropna().values
    rows = []
    for t in thresholds:
        kept = select(ev, ld=ld, ld_max=t, **kw)
        dropped = base[~base.index.isin(kept.index)]
        st = event_stats(kept, str(t))
        dst = event_stats(dropped, "dropped")
        eq, tr, _sig, eqf = run_portfolio(ev, bars, cal, ld=ld, ld_max=t, **kw)
        f = np.array([x["value"] for x in eqf], dtype=float)
        peak = np.maximum.accumulate(f)
        mdd_f = float(((f - peak) / peak).min() * 100) if len(f) else np.nan
        c = np.array([x["value"] for x in eq], dtype=float)
        c_peak = np.maximum.accumulate(c)
        rows.append(dict(
            thr=(int(t) if float(t).is_integer() else round(float(t), 2)) if t < 10 ** 8 else "不过滤",
            n_signal=int(len(kept)), n_trade=int(len(tr)),
            exp=st.get("exp"), win=st.get("win"), t_val=st.get("t"),
            total_event=st.get("total"),
            comp_ret=round(float((c[-1] / INITIAL_CASH - 1) * 100), 1) if len(c) else None,
            comp_mdd=round(float(((c - c_peak) / c_peak).min() * 100), 1) if len(c) else None,
            fixed_ret=round(float((f[-1] / INITIAL_CASH - 1) * 100), 1) if len(f) else None,
            fixed_mdd=round(mdd_f, 1),
            dropped_n=int(len(dropped)), dropped_exp=dst.get("exp"),
            p_perm=(float((pool[rng.integers(0, len(pool), size=(500, len(kept.ret.dropna())))].mean(axis=1) >= st.get("exp", np.nan)).mean())
                    if len(kept.ret.dropna()) > 2 and len(pool) > len(kept.ret.dropna()) else None),
            dropped_dates=[str(x) for x in dropped.date.tolist()],
        ))
    return rows


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def export_results(equity_curve, trade_history, prefix, initial_cash,
                   start=None, end=None, output_dir=".", strategy_name="", **kw):
    """写标准三件套：equity.csv / trades.csv / summary.json（自包含实现）"""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    eq = [p for p in equity_curve if (start is None or p["date"] >= start)
          and (end is None or p["date"] <= end)]
    base = eq[0]["value"] if eq else initial_cash
    final = eq[-1]["value"] if eq else initial_cash
    total = final / base - 1
    rets = [eq[i]["value"] / eq[i - 1]["value"] - 1 for i in range(1, len(eq)) if eq[i - 1]["value"]]
    peak, mdd = -1e18, 0.0
    for pt in eq:
        peak = max(peak, pt["value"])
        if peak > 0:
            mdd = min(mdd, pt["value"] / peak - 1)
    mean_r = np.mean(rets) if rets else 0.0
    std_r = np.std(rets, ddof=1) if len(rets) > 1 else 0.0
    yearly = len(rets)
    summary = {
        "total_return_pct": total * 100,
        "annual_return_pct": ((1 + total) ** (252 / yearly) - 1) * 100 if yearly and total > -1 else None,
        "max_drawdown_pct": abs(mdd) * 100,
        "sharpe": (mean_r / std_r * np.sqrt(252)) if std_r > 0 else None,
        "win_rate_pct": (sum(1 for t in trade_history if (t.get("pnl") or 0) > 0) / len(trade_history) * 100)
                        if trade_history else 0.0,
        "total_trades": len(trade_history),
    }
    meta = dict(strategy_name=strategy_name, start=start, end=end,
                initial_cash=initial_cash, final_value=final, market="china_a")
    pd.DataFrame(eq).to_csv(out / f"{prefix}_equity.csv", index=False)
    fields = ["entry_date", "exit_date", "side", "size", "entry_price", "exit_price",
              "pnl", "pnl_pct", "holding_bars", "symbol", "symbol_name", "display_symbol"]
    pd.DataFrame(trade_history).reindex(columns=fields).to_csv(
        out / f"{prefix}_trades.csv", index=False)
    (out / f"{prefix}_summary.json").write_text(
        json.dumps({"meta": meta, "summary": summary}, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8")
    return {"equity": out / f"{prefix}_equity.csv",
            "trades": out / f"{prefix}_trades.csv",
            "summary": out / f"{prefix}_summary.json"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prefix", default="yigang2")
    ap.add_argument("--start", default=None, help="回测起始日 YYYY-MM-DD（默认：最近两年）")
    ap.add_argument("--end", default=None, help="回测结束日 YYYY-MM-DD（默认：数据最新日）")
    ap.add_argument("--preset", choices=["A", "B", "C"], default="A",
                    help="无前视优化预设：A=10s/8.5%/不限板/出场B；B=10s/8.5%/不限板/ret5<=25/2x50%/出场C；C=5s/8.5%/不限板/ret5<=25/fdr<=30/出场C")
    ap.add_argument("--max-sec", type=int, default=None)
    ap.add_argument("--min-gap", type=float, default=None)
    ap.add_argument("--max-board", type=int, default=None)
    ap.add_argument("--max-ret5", type=float, default=None, help="昨日涨停前5日涨幅上限（%%）")
    ap.add_argument("--max-fdr", type=float, default=None, help="昨日封单额/成交额上限（%%）")
    ap.add_argument("--min-ff", type=float, default=None, help="昨日自由流通市值下限（亿元，默认 10.0）")
    ap.add_argument("--max-ff", type=float, default=None, help="昨日自由流通市值上限（亿元，默认 100.0）")
    ap.add_argument("--max-pos", type=int, default=None, help="最大同时持仓只数")
    ap.add_argument("--slot-w", type=float, default=None, help="单只仓位权重")
    ap.add_argument("--low-open-thr", type=float, default=-3.0, help="T+1 低开止损阈值（%%，默认 -3.0）")
    ap.add_argument("--ld-max", type=int, default=None,
                    help="跌停家数上限：T-1 跌停家数 > 该值则不出手（None=不过滤）")
    ap.add_argument("--ld-lag", type=int, default=1, help="用 T-N 的跌停家数（1=可执行，0=前视）")
    ap.add_argument("--f-col", default=None,
                    help="通用情绪过滤列：lu_main_kpl / n_ge2 / max_board / zb_rate / ld_main")
    ap.add_argument("--f-thr", type=float, default=None, help="该列的阈值")
    ap.add_argument("--f-dir", default="le", choices=["le", "ge"], help="le=保留<=阈值，ge=保留>=阈值")
    ap.add_argument("--f-lag", type=int, default=1, help="0=T 日收盘（前视），1=T-1（可执行）")
    ap.add_argument("--exit-rule", choices=["causal_b", "causal_c", "gap3", "v3_legacy"], default=None,
                    help="causal_b=摸板限价卖(默认)；causal_c=收盘封板留否则收盘卖；gap3=T+1开盘分档")
    ap.add_argument("--gap-thr", type=float, default=3.0,
                    help="gap3 的开盘涨幅阈值（百分数，默认 3 = 3%%；0 即阈值 0%%）")
    ap.add_argument("--no-reentry", action="store_true",
                    help="gap3 下禁止开盘卖出后同日再开仓（默认允许，以匹配资金占用语义）")
    ap.add_argument("--full-sensitivity", action="store_true",
                    help="运行全部 50+ 组历史研究用情绪宽度敏感度扫描（默认仅跑核心稳健性与跌停扫描）")
    ap.add_argument("--rebuild", action="store_true")
    a = ap.parse_args()

    PRESETS = {
        "A": dict(max_sec=10, min_gap=8.5, max_board=99, max_ret5=None, max_fdr=None, min_ff=10.0, max_ff=100.0, max_pos=1, slot_w=1.0, exit_rule="causal_b"),
        "B": dict(max_sec=10, min_gap=8.5, max_board=99, max_ret5=25.0, max_fdr=None, min_ff=10.0, max_ff=100.0, max_pos=2, slot_w=0.5, exit_rule="causal_c"),
        "C": dict(max_sec=5, min_gap=8.5, max_board=99, max_ret5=25.0, max_fdr=30.0, min_ff=10.0, max_ff=100.0, max_pos=1, slot_w=1.0, exit_rule="causal_c"),
    }
    pr = PRESETS[a.preset]
    if a.max_sec is None: a.max_sec = pr["max_sec"]
    if a.min_gap is None: a.min_gap = pr["min_gap"]
    if a.max_board is None: a.max_board = pr["max_board"]
    if a.max_ret5 is None: a.max_ret5 = pr["max_ret5"]
    if a.max_fdr is None: a.max_fdr = pr["max_fdr"]
    if a.min_ff is None: a.min_ff = pr["min_ff"]
    if a.max_ff is None: a.max_ff = pr["max_ff"]
    if a.max_pos is None: a.max_pos = pr["max_pos"]
    if a.slot_w is None: a.slot_w = pr["slot_w"]
    if a.exit_rule is None: a.exit_rule = pr["exit_rule"]

    # 区间：未指定则取「数据最新日往前推两年」
    global START, END, DATA_FROM
    if a.end:
        END = a.end
    else:
        panel_days = sorted(f.stem for f in (DATA_ROOT / "market_panel").glob("*.csv"))
        hist_days = sorted(f.stem for f in HIST_DIR.glob("*.csv")) if HIST_DIR.exists() else []
        tail_days = sorted(f.stem.replace("tail_", "") for f in TAIL_DIR.glob("tail_*.csv"))
        latest = max(panel_days + hist_days + tail_days) if (panel_days or hist_days or tail_days) else None
        if latest:
            END = f"{latest[:4]}-{latest[4:6]}-{latest[6:]}"
    if a.start:
        START = a.start
    else:
        from datetime import date as _d, timedelta as _td
        y, m, dd = map(int, END.split("-"))
        START = (_d(y, m, dd) - _td(days=730)).strftime("%Y-%m-%d")
    # 数据加载起点：评估起点前 45 个自然日（够 T-1/T-2 与 T+10）
    DATA_FROM = (pd.Timestamp(START) - pd.Timedelta(days=45)).strftime("%Y-%m-%d")

    print(f"[1/6] 交易日历 {DATA_FROM} ~ {END}")
    cal = load_calendar()
    print(f"      {len(cal)} 个交易日")

    print("[2/6] 读取涨停池/炸板池")
    k = load_kpl()
    code2ts = dict(zip(k.code, k.ts_code))
    codes = set(code2ts)
    print(f"      主板非 ST 记录 {len(k)} 行 / {len(codes)} 只")

    print("[3/6] 读取不复权日线")
    bars = load_bars(code2ts, rebuild=a.rebuild)
    print(f"      {len(bars)} 只可用（覆盖 {len(bars)/len(codes)*100:.1f}%）")

    print("[4/6] 构建事件表")
    ev = build_events(k, cal, bars)
    print(f"      候选事件 {len(ev)} 条 / {ev.date.nunique()} 天")

    print("[5/6] 构建情绪因子（每日跌停家数）")
    sent = build_sentiment().sort_values("date").reset_index(drop=True)
    sent["ld_prev"] = sent.ld_main.shift(a.ld_lag)
    sent["q80"] = sent.ld_prev.rolling(60, min_periods=20).quantile(0.8)
    sent["ld_rel"] = (sent.ld_prev / sent.q80).replace([np.inf, -np.inf], np.nan)
    ld_map = {d: (float(v) if pd.notna(v) else -1.0) for d, v in zip(sent.date, sent.ld_prev)}
    ld_now = {d: (float(v) if pd.notna(v) else -1.0) for d, v in zip(sent.date, sent.ld_main)}
    ld_rel = {d: (float(v) if pd.notna(v) else -1.0) for d, v in zip(sent.date, sent.ld_rel)}
    print(f"      {len(ld_map)} 个交易日｜T-{a.ld_lag} 跌停家数 中位 {sent.ld_prev.median():.0f} / 90分位 {sent.ld_prev.quantile(.9):.0f}")

    print(f"[6/7] 回测（预设 {a.preset}｜{a.exit_rule} 规则｜max_sec={a.max_sec}s gap>={a.min_gap}% pb<={a.max_board} ff=[{a.min_ff},{a.max_ff}]亿 ret5<={a.max_ret5} fdr<={a.max_fdr} {a.max_pos}x{a.slot_w*100:.0f}%）")
    _flt = []
    if a.ld_max is not None:
        _flt.append((ld_map, a.ld_max, "le"))
        print(f"      情绪闸门 1：跌停家数 ≤ {a.ld_max:g}（T-1）")
    if a.f_col and a.f_thr is not None:
        brd0 = build_breadth().sort_values("date").reset_index(drop=True)
        _flt.append((lag_map(brd0, a.f_col, a.f_lag), a.f_thr, a.f_dir))
        print(f"      情绪闸门 2：{a.f_col} {'≥' if a.f_dir == 'ge' else '≤'} {a.f_thr:g}"
              f"（{'T 日收盘，前视' if a.f_lag == 0 else f'T-{a.f_lag}'}）")
    ld_kw = dict(filters=_flt) if _flt else {}
    equity, trades, sig, equity_fixed = run_portfolio(
        ev, bars, cal, max_sec=a.max_sec, min_gap=a.min_gap, max_board=a.max_board,
        max_ret5=a.max_ret5, max_fdr=a.max_fdr, min_ff=a.min_ff, max_ff=a.max_ff,
        max_pos=a.max_pos, slot_w=a.slot_w,
        exit_rule=a.exit_rule, allow_reentry_on_open=not a.no_reentry,
        gap_thr=a.gap_thr / 100, low_open_thr=a.low_open_thr / 100, **ld_kw)
    tr = pd.DataFrame(trades)
    print(f"      信号 {len(sig)} 天 | 成交 {len(tr)} 笔 | 结束净值 {equity[-1]['value']:,.0f}")

    out = export_results(
        equity_curve=equity, trade_history=tr.to_dict("records"),
        prefix=a.prefix, initial_cash=INITIAL_CASH, start=START, end=END,
        market="china_a", output_dir=str(OUT_DIR),
        strategy_name=f"首板秒板狙击（{a.exit_rule} 卖点）", symbol="A股主板", is_flat_at_end=True,
    )
    print(f"      导出 {[Path(v).name for v in out.values()]}")

    # 追加策略字段（卖点原因/竞价涨幅/上板秒数/板位），供仪表盘展示
    tpath = Path(out["trades"])
    td = pd.read_csv(tpath, dtype={"symbol": str})
    extra = tr[["entry_date", "exit_date", "symbol", "exit_reason", "gap", "t_sec", "boards"]]
    td = td.drop(columns=[c for c in extra.columns if c in td.columns and c not in
                          ("entry_date", "exit_date", "symbol")])
    td = td.merge(extra, on=["entry_date", "exit_date", "symbol"], how="left")
    td.to_csv(tpath, index=False, encoding="utf-8")

    print("[7/7] 稳健性检验 + 情绪因子敏感度")
    evx = attach_event_returns(ev, bars, cal, a.exit_rule, gap_thr=a.gap_thr / 100, low_open_thr=a.low_open_thr / 100)
    rep = robustness(evx, bars, cal, dict(max_sec=a.max_sec, min_gap=a.min_gap),
                     gap_thr=a.gap_thr / 100)
    rep["meta"] = dict(start=START, end=END, initial_cash=INITIAL_CASH,
                       commission=COMMISSION, stamp=STAMP_TAX, lot=LOT,
                       max_sec=a.max_sec, min_gap=a.min_gap, max_board=a.max_board,
                       exit_rule=a.exit_rule, gap_thr_pct=a.gap_thr,
                       allow_reentry_on_open=not a.no_reentry,
                       n_signals=len(sig), n_trades=len(tr),
                       data_coverage=round(len(bars) / len(codes) * 100, 1))

    # 等额仓位口径（固定 100 万名义本金，不滚雪球）
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(equity_fixed).to_csv(OUT_DIR / f"{a.prefix}_equity_fixed.csv", index=False)
    fv = [p["value"] for p in equity_fixed]
    f_ret = (fv[-1] / INITIAL_CASH - 1) * 100
    f_peaks = np.maximum.accumulate(np.array(fv))
    f_mdd = float(((np.array(fv) - f_peaks) / f_peaks).min() * 100)
    f_daily = pd.Series(fv).pct_change().dropna()
    rep["equal_weight"] = dict(
        total_pct=round(float(f_ret), 2),
        annual_pct=round(float(((fv[-1] / INITIAL_CASH) ** (252 / len(fv)) - 1) * 100), 2),
        mdd=round(f_mdd, 2),
        sharpe=round(float(f_daily.mean() / f_daily.std(ddof=1) * np.sqrt(252)), 3) if f_daily.std() > 0 else None,
        sum_pct=round(float(tr.pnl_pct.sum()), 2),
        avg_pct=round(float(tr.pnl_pct.mean()), 2),
        median_pct=round(float(tr.pnl_pct.median()), 2),
        worst=round(float(tr.pnl_pct.min()), 2),
        best=round(float(tr.pnl_pct.max()), 2),
        max_consec_loss=int(max((len(list(g)) for v, g in
                                 __import__("itertools").groupby(tr.pnl_pct <= 0) if v), default=0)),
        avg_hold=round(float(tr.holding_bars.mean()), 2),
        win=round(float((tr.pnl_pct > 0).mean() * 100), 1),
    )
    rep["limitdown"] = sensitivity_metric(evx, bars, cal, ld_map,
                                             [10, 20, 30, 40, 60, 100, 10 ** 9],
                                             max_sec=a.max_sec, min_gap=a.min_gap,
                                             max_board=a.max_board)
    _retmap = {(r.date, r.code): r.ret for r in evx.itertuples()}
    rep["signals"] = [dict(date=str(d), code=str(r.code), name=str(r.name),
                           ld_prev=(ld_map.get(str(d)) if ld_map.get(str(d), -1) >= 0 else None),
                           ret=(float(_retmap[(str(d), str(r.code))])
                                if pd.notna(_retmap.get((str(d), str(r.code)))) else None))
                      for d, lst in sig.items() for r in lst]
    if a.full_sensitivity:
        rep["limitdown_lag0"] = sensitivity_metric(evx, bars, cal, ld_now,
                                                      [10, 20, 30, 40, 60, 10 ** 9],
                                                      max_sec=a.max_sec, min_gap=a.min_gap,
                                                      max_board=a.max_board)
        rep["limitdown_rel"] = sensitivity_metric(evx, bars, cal, ld_rel,
                                                     [0.6, 0.8, 1.0, 1.2, 10 ** 9],
                                                     max_sec=a.max_sec, min_gap=a.min_gap,
                                                     max_board=a.max_board)
        brd = build_breadth().sort_values("date").reset_index(drop=True)
        SPECS = (("lu_main_kpl", [35, 45, 55, 65, 80], "ge"),
                 ("n_ge2", [8, 12, 16, 20, 24], "ge"),
                 ("max_board", [4, 5, 6, 7, 8], "ge"),
                 ("zb_rate", [20, 25, 30, 35, 40], "le"))
        for tag, lg in (("breadth", 1), ("breadth_t0", 0)):
            rep[tag] = {col: sensitivity_metric(evx, bars, cal, lag_map(brd, col, lg), thrs,
                                                direction=dr, max_sec=a.max_sec,
                                                min_gap=a.min_gap, max_board=a.max_board)
                        for col, thrs, dr in SPECS}
        tg = lag_map(brd, "top_gap", 0)
        rep["topgap"] = sensitivity_metric(evx, bars, cal, tg, [-5, 0, 3, 5, 7], direction="ge",
                                           max_sec=a.max_sec, min_gap=a.min_gap, max_board=a.max_board)
        _sig3 = select(evx, ld=tg, ld_max=3, ld_dir="ge", max_sec=a.max_sec, min_gap=a.min_gap,
                       max_board=a.max_board)
        rep["topgap_segments"] = [
            event_stats(_sig3[(_sig3.date >= lo) & (_sig3.date <= hi)], lab)
            for lo, hi, lab in (("2024-11-20", "2025-11-19", "第1年"), ("2025-11-20", "2026-11-19", "第2年"))
        ]
        rep["topgap_meta"] = dict(coverage=int(brd.top_gap.notna().sum()),
                                  median=float(brd.top_gap.median()))
    rep["limitdown_meta"] = dict(lag=a.ld_lag, ld_max_used=a.ld_max,
                                 basis="ld_main（主板非ST跌停家数，全市场日线自算）",
                                 periods=int(len(sent)),
                                 median=float(sent.ld_prev.median()),
                                 p90=float(sent.ld_prev.quantile(0.9)))

    (OUT_DIR / f"{a.prefix}_robustness.json").write_text(
        json.dumps(rep, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    # 控制台摘要
    summ = json.loads((OUT_DIR / f"{a.prefix}_summary.json").read_text(encoding="utf-8"))["summary"]
    print("\n===== 汇总 =====")
    for kk, vv in summ.items():
        print(f"  {kk:20s} {vv}")
    print(f"  等额仓位累计        {rep['equal_weight']['sum_pct']:+.2f}%")
    print("\n===== 漏斗 =====")
    for r in rep["funnel"]:
        print(f"  {r['label']:32s} n={r['n']:4d} 期望={r.get('exp')}% 胜率={r.get('win')}%")
    print("\n===== 分段 =====")
    for r in rep["segments"]:
        print(f"  {r['label']:26s} n={r['n']:3d} 期望={r.get('exp')}% 胜率={r.get('win')}%")
    print(f"\n  去极值：原始 {rep['trim2']['exp_raw']}% → 去最好2笔 {rep['trim2']['exp_trim2']}%")
    print(f"  盈利月份占比 {rep['monthly_pos_ratio']}%")
    print("\n===== 跌停家数阈值敏感度（T-%d 跌停数）=====" % a.ld_lag)
    def _f(v, spec):
        return format(v, spec) if isinstance(v, (int, float)) and v == v else "—"

    print(f"  {'阈值':>8} {'信号':>4} {'期望':>7} {'胜率':>6} {'等额累计':>9} {'等额回撤':>9} {'被剔n':>5} {'被剔期望':>9} {'置换p':>7}")
    for r in rep["limitdown"]:
        pv = r.get("p_perm")
        print(f"  {str(r['thr']):>8} {r['n_signal']:>4} {_f(r['exp'], '.2f'):>7} "
              f"{_f(r['win'], '.1f'):>6} {_f(r['fixed_ret'], '.0f'):>9} {_f(r['fixed_mdd'], '.1f'):>9} "
              f"{r['dropped_n']:>5} {_f(r['dropped_exp'], '.2f'):>9} "
              f"{(f'{pv:.3f}' if pv is not None else '—'):>7}")
    print("\n===== 四个宽度指标横评（置换 p 值 <0.10 才算有迹象）=====")
    for col, rows in rep.get("breadth", {}).items():
        for r in rows:
            pv = r.get("p_perm")
            if r["thr"] == "不过滤":
                continue
            print(f"  {col:14s} {str(r['thr']):>4} n={r['n_signal']:>3} 期望={_f(r['exp'], '.2f')} "
                  f"被剔={r['dropped_n']:>3} 被剔期望={_f(r['dropped_exp'], '.2f')} "
                  f"p={pv if pv is None else round(pv,3)}")
    if rep.get("auction_edge"):
        print(f"\n===== 竞价即在涨停价（B4 剔除）｜另有 {rep['auction_edge']['sealed_at_auction']} 条 09:25 竞价封死已在候选层排除 =====")
        for g in rep["auction_edge"]["groups"]:
            print(f"  {g['cls']:30s} n={g['n']:3d} 期望={g['exp']:+6.2f}% 胜率={g['win']:5.1f}%")
        print(f"  合并（若全按开盘价买入）: {rep['auction_edge']['blended_exp']:+.2f}%")


if __name__ == "__main__":
    main()
