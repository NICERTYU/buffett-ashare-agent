#!/usr/bin/env python3
"""Local FastMCP server for the Buffett A-share portfolio agent.

Exposes deterministic, AkShare-backed tools so the LLM never guesses prices,
valuations, dividend adjustments, position weights, or trade lot counts:

  * check_trading_day       - A-share trading calendar + market close + repo maturity check
  * get_a_share_snapshot    - price, pct_chg, PE(TTM), PB, TTM dividend yield, ex-rights anti-false-alarm
  * get_latest_announcements- CNINFO disclosures with Buffett falsification keyword scan
  * get_repo_rate           - GC001/GC007 & R-001/R-007 live/daily repo annualized yields
  * run_portfolio_review    - one-shot MTM, red-line audit, dividend-adjusted zone signals & lot sizing
  * simulate_trade          - dry-run any buy/sell against all portfolio guardrails
  * send_notification       - Feishu / WeCom / DingTalk / ServerChan push (or local outbox dry-run)
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import hashlib
import hmac
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import akshare as ak
import pandas as pd
from fastmcp import FastMCP

SERVER_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SERVER_DIR))
import portfolio_core as core  # noqa: E402
import buffett_valuation as bval  # noqa: E402
import pdf_extractor as pdfex  # noqa: E402
import stock_scout as scout  # noqa: E402

CST = ZoneInfo("Asia/Shanghai")
CACHE_DIR = core.DATA_DIR / "cache"
CALENDAR_CACHE = CACHE_DIR / "trade_calendar.json"

RISK_KEYWORDS = (
    "减持", "质押", "司法冻结", "立案", "行政处罚", "警示函", "监管函",
    "问询函", "关注函", "预亏", "预减", "业绩修正", "业绩预告更正",
    "会计差错", "更正", "非标", "保留意见", "退市", "风险警示",
    "取消分红", "不分配", "重大诉讼", "仲裁", "计提减值", "资产减值",
    "违规担保", "辞职", "离任", "被调查", "留置", "终止上市",
)

mcp = FastMCP("ashare-buffett-tools")


# ---------------------------------------------------------------------- helpers
def _now_cst() -> dt.datetime:
    return dt.datetime.now(CST)


def _load_dotenv() -> None:
    env_file = core.ROOT / ".env"
    if not env_file.exists():
        return
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and not os.environ.get(k, "").strip():
            os.environ[k] = v


def _clean_code(code: str) -> str:
    digits = "".join(ch for ch in str(code) if ch.isdigit())
    return digits.zfill(6) if digits else str(code).strip()


def _market_prefix(code: str) -> str:
    c = _clean_code(code)
    if c.startswith(("6", "9")):
        return "sh"
    if c.startswith(("0", "2", "3")):
        return "sz"
    return "bj"


def _to_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        if pd.isna(val):
            return None
    except Exception:
        pass
    try:
        s = str(val).strip().replace(",", "").replace("%", "")
        if not s or s in ("-", "--", "nan", "None"):
            return None
        return float(s)
    except Exception:
        return None


def _to_date(val: Any) -> Optional[dt.date]:
    if val is None:
        return None
    try:
        if pd.isna(val):
            return None
    except Exception:
        pass
    if isinstance(val, dt.datetime):
        return val.date()
    if isinstance(val, dt.date):
        return val
    s = str(val).strip()[:10]
    try:
        return dt.date.fromisoformat(s)
    except Exception:
        return None


def _retry(fn, attempts: int = 2, delay: float = 0.6):
    last_err: Optional[Exception] = None
    for i in range(attempts):
        try:
            return fn()
        except Exception as e:
            last_err = e
            if i + 1 < attempts:
                time.sleep(delay)
    assert last_err is not None
    raise last_err


# ------------------------------------------------------------ trading calendar
def _load_trade_dates() -> List[dt.date]:
    today = _now_cst().date()
    if CALENDAR_CACHE.exists():
        try:
            cached = json.loads(CALENDAR_CACHE.read_text(encoding="utf-8"))
            if cached.get("fetched_on") == today.isoformat() and cached.get("dates"):
                return [dt.date.fromisoformat(d) for d in cached["dates"]]
        except Exception:
            pass
    df = _retry(lambda: ak.calendar_trade_date_hist_sina(), attempts=2)
    dates = sorted({d for d in (_to_date(x) for x in df["trade_date"]) if d is not None})
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        CALENDAR_CACHE.write_text(
            json.dumps({"fetched_on": today.isoformat(), "dates": [d.isoformat() for d in dates]}),
            encoding="utf-8",
        )
    except Exception:
        pass
    return dates


def _trading_day_info(target_date: Optional[dt.date] = None) -> Dict[str, Any]:
    now = _now_cst()
    d = target_date or now.date()
    dates = _load_trade_dates()
    dset = set(dates)
    is_td = d in dset
    prev_td = max((x for x in dates if x < d), default=None)
    next_td = min((x for x in dates if x > d), default=None)
    if d < now.date():
        market_closed = True
        tail_session_ready = is_td
        trading_window = "post_close" if is_td else "closed_holiday"
    elif d > now.date():
        market_closed = False
        tail_session_ready = False
        trading_window = "future"
    elif not is_td:
        market_closed = True
        tail_session_ready = False
        trading_window = "closed_holiday"
    else:
        market_closed = now.hour > 15 or (now.hour == 15 and now.minute >= 5)
        tail_session_ready = now.hour > 14 or (now.hour == 14 and now.minute >= 25)
        trading_window = "post_close" if market_closed else ("tail_session" if tail_session_ready else "intraday_early")

    actionable_window = bool(is_td and (market_closed or tail_session_ready))
    expected_data_date = d if (is_td and (market_closed or tail_session_ready)) else (d if is_td else prev_td)
    weekdays = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

    repo_due_soon: List[Dict[str, Any]] = []
    try:
        portfolio = core.load_json(core.PORTFOLIO_PATH)
        for rp in portfolio.get("reverse_repo", []) or []:
            md = dt.date.fromisoformat(str(rp["maturity_date"]))
            days = (md - d).days
            if days <= 3:
                repo_due_soon.append({**rp, "days_to_maturity": days, "due_today": days == 0, "overdue": days < 0})
    except Exception:
        pass

    return {
        "date": d.isoformat(),
        "weekday": weekdays[d.weekday()],
        "now_cst": now.isoformat(timespec="seconds"),
        "is_trading_day": is_td,
        "market_closed": market_closed,
        "tail_session_ready": tail_session_ready,
        "actionable_window": actionable_window,
        "trading_window": trading_window,
        "prev_trading_day": prev_td.isoformat() if prev_td else None,
        "next_trading_day": next_td.isoformat() if next_td else None,
        "expected_data_date": expected_data_date.isoformat() if expected_data_date else None,
        "repo_due_soon": repo_due_soon,
    }


# ------------------------------------------------------------------- market IO
def _fetch_tencent_realtime(codes: List[str]) -> Dict[str, Dict[str, Any]]:
    """Fast batch quote from Tencent qt.gtimg.cn (stdlib urllib, works live & post-close)."""
    if not codes:
        return {}
    syms = [f"{_market_prefix(c)}{_clean_code(c)}" for c in codes]
    url = "https://qt.gtimg.cn/q=" + ",".join(syms)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        text = resp.read().decode("gbk", errors="ignore")
    out: Dict[str, Dict[str, Any]] = {}
    for line in text.splitlines():
        if '="' not in line:
            continue
        payload = line.split('="', 1)[1].rsplit('"', 1)[0]
        parts = payload.split("~")
        if len(parts) < 47:
            continue
        code = _clean_code(parts[2])
        price = _to_float(parts[3])
        prev_close = _to_float(parts[4])
        pct_chg = _to_float(parts[32])
        pe_ttm = _to_float(parts[39])
        pb = _to_float(parts[46])
        ts_raw = str(parts[30]).strip()
        qdate = None
        if len(ts_raw) >= 8 and ts_raw[:8].isdigit():
            qdate = f"{ts_raw[:4]}-{ts_raw[4:6]}-{ts_raw[6:8]}"
        if price and price > 0:
            out[code] = {
                "name": parts[1].strip(),
                "price": core.r2(price),
                "prev_close": core.r2(prev_close) if prev_close else None,
                "pct_chg": core.r2(pct_chg) if pct_chg is not None else None,
                "pe_ttm_rt": core.r2(pe_ttm) if pe_ttm is not None else None,
                "pb_rt": core.r2(pb) if pb is not None else None,
                "data_date": qdate,
                "timestamp": ts_raw,
                "source": "tencent_realtime",
            }
    return out


def _fetch_daily_hist(code: str, start: dt.date, end: dt.date, adjust: str = "") -> Tuple[pd.DataFrame, str]:
    """Fetch daily kline with fallback chain: tx -> em -> sina."""
    c = _clean_code(code)
    sym = f"{_market_prefix(c)}{c}"
    s_str, e_str = start.strftime("%Y%m%d"), end.strftime("%Y%m%d")

    errors: List[str] = []
    # 1. Tencent historical kline (fast & rarely drops SSL)
    try:
        df = _retry(lambda: ak.stock_zh_a_hist_tx(symbol=sym, start_date=s_str, end_date=e_str, adjust=adjust), 2)
        if df is not None and not df.empty:
            out = pd.DataFrame(
                {
                    "date": [_to_date(x) for x in df["date"]],
                    "close": [_to_float(x) for x in df["close"]],
                    "open": [_to_float(x) for x in df["open"]],
                }
            ).dropna(subset=["date", "close"])
            if not out.empty:
                return out.sort_values("date").reset_index(drop=True), "akshare_tx"
    except Exception as e:
        errors.append(f"tx:{type(e).__name__}")

    # 2. EastMoney historical kline
    try:
        df = _retry(
            lambda: ak.stock_zh_a_hist_em(symbol=c, period="daily", start_date=s_str, end_date=e_str, adjust=adjust), 2
        )
        if df is not None and not df.empty:
            out = pd.DataFrame(
                {
                    "date": [_to_date(x) for x in df["日期"]],
                    "close": [_to_float(x) for x in df["收盘"]],
                    "open": [_to_float(x) for x in df["开盘"]],
                }
            ).dropna(subset=["date", "close"])
            if not out.empty:
                return out.sort_values("date").reset_index(drop=True), "akshare_em"
    except Exception as e:
        errors.append(f"em:{type(e).__name__}")

    # 3. Sina historical kline
    try:
        df = _retry(lambda: ak.stock_zh_a_hist_sina(symbol=sym, start_date=s_str, end_date=e_str, adjust=adjust), 2)
        if df is not None and not df.empty:
            out = pd.DataFrame(
                {
                    "date": [_to_date(x) for x in df["date"]],
                    "close": [_to_float(x) for x in df["close"]],
                    "open": [_to_float(x) for x in df["open"]],
                }
            ).dropna(subset=["date", "close"])
            if not out.empty:
                return out.sort_values("date").reset_index(drop=True), "akshare_sina"
    except Exception as e:
        errors.append(f"sina:{type(e).__name__}")

    raise RuntimeError(f"{c} 历史行情拉取失败 ({', '.join(errors)})")


def _fetch_valuation(code: str) -> Optional[Dict[str, Any]]:
    c = _clean_code(code)
    today_str = _now_cst().date().isoformat()
    cache_file = CACHE_DIR / "valuation" / f"{c}_{today_str}.json"
    if cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if cached and cached.get("valuation_date"):
                return cached
        except Exception:
            pass
    try:
        df = _retry(lambda: ak.stock_value_em(symbol=c), 2)
        if df is None or df.empty:
            return None
        row = df.iloc[-1]
        vdate = _to_date(row.get("数据日期"))
        out = {
            "valuation_date": vdate.isoformat() if vdate else None,
            "close": _to_float(row.get("当日收盘价")),
            "pe_ttm": _to_float(row.get("PE(TTM)")),
            "pe_static": _to_float(row.get("PE(静)")),
            "pb": _to_float(row.get("市净率")),
            "total_market_cap": _to_float(row.get("总市值")),
            "source": "akshare_value_em",
        }
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
        return out
    except Exception:
        return None


def _fetch_dividends(code: str) -> List[Dict[str, Any]]:
    """Return normalized corporate action rows: {ex_date, cash_per_share, bonus_per_share, status, desc}.

    Cached per trading date under data/cache/dividends/ so 20+ watchlist reviews stay fast.
    """
    c = _clean_code(code)
    today_str = _now_cst().date().isoformat()
    cache_file = CACHE_DIR / "dividends" / f"{c}_{today_str}.json"
    if cache_file.exists():
        try:
            raw = json.loads(cache_file.read_text(encoding="utf-8"))
            return [{**r, "ex_date": dt.date.fromisoformat(r["ex_date"])} for r in raw]
        except Exception:
            pass

    rows: List[Dict[str, Any]] = []
    try:
        df = _retry(lambda: ak.stock_fhps_detail_em(symbol=c), 2)
        if df is not None and not df.empty:
            for _, r in df.iterrows():
                ex_d = _to_date(r.get("除权除息日"))
                if ex_d is None:
                    continue
                cash10 = _to_float(r.get("现金分红-现金分红比例")) or 0.0
                bonus10 = _to_float(r.get("送转股份-送转总比例")) or 0.0
                status = str(r.get("方案进度") or "").strip()
                desc = str(r.get("现金分红-现金分红比例描述") or "").strip()
                rows.append(
                    {
                        "ex_date": ex_d,
                        "cash_per_share": round(cash10 / 10.0, 6),
                        "bonus_per_share": round(bonus10 / 10.0, 6),
                        "status": status,
                        "desc": desc,
                    }
                )
            rows.sort(key=lambda x: x["ex_date"])
    except Exception:
        pass

    # Fallback: Sina dividend detail
    if not rows:
        try:
            df = _retry(lambda: ak.stock_history_dividend_detail(symbol=c, indicator="分红"), 2)
            if df is not None and not df.empty:
                for _, r in df.iterrows():
                    ex_d = _to_date(r.get("除权除息日"))
                    if ex_d is None:
                        continue
                    cash10 = _to_float(r.get("派息")) or 0.0
                    bonus10 = (_to_float(r.get("送股")) or 0.0) + (_to_float(r.get("转增")) or 0.0)
                    status = str(r.get("进度") or "").strip()
                    rows.append(
                        {
                            "ex_date": ex_d,
                            "cash_per_share": round(cash10 / 10.0, 6),
                            "bonus_per_share": round(bonus10 / 10.0, 6),
                            "status": status,
                            "desc": f"10派{cash10}送转{bonus10}",
                        }
                    )
                rows.sort(key=lambda x: x["ex_date"])
        except Exception:
            pass

    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(
            json.dumps([{**r, "ex_date": r["ex_date"].isoformat()} for r in rows], ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception:
        pass
    return rows


def _compute_ex_rights(
    code: str,
    as_of: dt.date,
    price: float,
    basis_date: Optional[dt.date],
    hist_raw: Optional[pd.DataFrame],
    divs: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Compute TTM dividend yield, ex_rights_today flag, and multiplicative zone_adjust_factor."""
    one_year_ago = as_of - dt.timedelta(days=365)
    ttm_dps = sum(
        r["cash_per_share"]
        for r in divs
        if one_year_ago < r["ex_date"] <= as_of and ("实施" in r["status"] or r["ex_date"] <= as_of)
    )
    div_yield_ttm = core.r4(ttm_dps / price) if price > 0 and ttm_dps > 0 else 0.0

    ex_today_events = [r for r in divs if r["ex_date"] == as_of]
    ex_rights_today = bool(ex_today_events)

    factor = 1.0
    since_events: List[Dict[str, Any]] = []
    if basis_date is not None and basis_date < as_of:
        for r in divs:
            if basis_date < r["ex_date"] <= as_of:
                dps = r["cash_per_share"]
                bonus = r["bonus_per_share"]
                if dps <= 0 and bonus <= 0:
                    continue
                # Find raw close on the last trading day strictly before ex_date
                pre_px: Optional[float] = None
                if hist_raw is not None and not hist_raw.empty:
                    before = hist_raw[hist_raw["date"] < r["ex_date"]]
                    if not before.empty:
                        pre_px = float(before.iloc[-1]["close"])
                if not pre_px or pre_px <= dps:
                    pre_px = price + dps
                step = (pre_px - dps) / (pre_px * (1.0 + bonus))
                if 0.1 < step <= 1.05:
                    factor *= step
                since_events.append(
                    {
                        "ex_date": r["ex_date"].isoformat(),
                        "cash_per_share": round(dps, 4),
                        "bonus_per_share": round(bonus, 4),
                        "pre_ex_close": core.r2(pre_px),
                        "step_factor": core.r4(step),
                        "desc": r["desc"],
                    }
                )

    return {
        "dividend_ttm_per_share": round(ttm_dps, 4),
        "dividend_yield_ttm": div_yield_ttm,
        "dividend_yield_ttm_pct": core.pct(div_yield_ttm),
        "ex_rights_today": ex_rights_today,
        "ex_rights_today_events": [
            {"ex_date": e["ex_date"].isoformat(), "desc": e["desc"]} for e in ex_today_events
        ],
        "zone_adjust_factor": core.r4(factor),
        "ex_rights_since_basis": since_events,
    }


def _snapshot_impl(codes: List[str], basis_dates: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    clean_codes = []
    for c in codes:
        cc = _clean_code(c)
        if cc and cc not in clean_codes:
            clean_codes.append(cc)

    td = _trading_day_info()
    today = dt.date.fromisoformat(td["date"])
    expected_date = dt.date.fromisoformat(td["expected_data_date"]) if td["expected_data_date"] else today

    # Default basis_dates from watchlist.json if not explicitly supplied
    basis_map: Dict[str, dt.date] = {}
    try:
        wl = core.load_json(core.WATCHLIST_PATH)
        for s in wl.get("stocks", []):
            bd = _to_date(s.get("zones_basis_date"))
            if bd:
                basis_map[_clean_code(s["code"])] = bd
    except Exception:
        pass
    for k, v in (basis_dates or {}).items():
        bd = _to_date(v)
        if bd:
            basis_map[_clean_code(k)] = bd

    # Batch Tencent realtime quotes first (fast, provides today's close immediately after 15:00)
    rt_map: Dict[str, Dict[str, Any]] = {}
    rt_error: Optional[str] = None
    try:
        rt_map = _fetch_tencent_realtime(clean_codes)
    except Exception as e:
        rt_error = f"{type(e).__name__}: {e}"

    quotes: Dict[str, Dict[str, Any]] = {}
    missing: List[str] = []
    stale_codes: List[str] = []
    warnings: List[str] = []
    if rt_error:
        warnings.append(f"实时快照回退历史源 ({rt_error})")

    def _process_one(c: str) -> Tuple[str, Dict[str, Any], bool, bool, List[str]]:
        bdate = basis_map.get(c)
        rt = rt_map.get(c)
        rt_date = _to_date(rt["data_date"]) if rt else None
        local_warnings: List[str] = []

        # Fetch valuation & dividends (fast; dividends cached daily)
        val = _fetch_valuation(c)
        divs = _fetch_dividends(c)

        # Determine whether we need historical kline (only when realtime failed, or corporate action occurred after basis_date)
        ref_date = rt_date or today
        needs_ex_hist = bool(
            bdate is not None and any(bdate < r["ex_date"] <= ref_date for r in divs)
        )
        hist_raw: Optional[pd.DataFrame] = None
        hist_src = ""
        hist_err: Optional[str] = None
        if rt is None or needs_ex_hist:
            hist_start = (
                min(today - dt.timedelta(days=40), bdate - dt.timedelta(days=10))
                if bdate
                else today - dt.timedelta(days=40)
            )
            try:
                hist_raw, hist_src = _fetch_daily_hist(c, hist_start, today, adjust="")
            except Exception as e:
                hist_err = str(e)

        price: Optional[float] = None
        prev_close: Optional[float] = None
        pct_chg: Optional[float] = None
        data_date: Optional[dt.date] = None
        price_source = ""
        name = rt["name"] if rt else c

        hist_date = hist_raw.iloc[-1]["date"] if (hist_raw is not None and not hist_raw.empty) else None

        # Prefer the fresher date between realtime quote and daily kline
        if rt and (hist_date is None or (rt_date is not None and rt_date >= hist_date)):
            price = rt["price"]
            prev_close = rt["prev_close"]
            pct_chg = rt["pct_chg"]
            data_date = rt_date or today
            price_source = rt["source"]
        elif hist_raw is not None and not hist_raw.empty:
            price = core.r2(float(hist_raw.iloc[-1]["close"]))
            data_date = hist_date
            if len(hist_raw) >= 2:
                prev_close = core.r2(float(hist_raw.iloc[-2]["close"]))
                if prev_close > 0:
                    pct_chg = core.r2((price / prev_close - 1.0) * 100.0)
            price_source = hist_src

        if price is None or data_date is None:
            return c, {"code": c, "error": hist_err or "无行情数据"}, True, False, local_warnings

        # Valuation (EastMoney daily valuation, scaled to today's price if valuation lags by 1 trading day)
        pe_ttm: Optional[float] = None
        pe_static: Optional[float] = None
        pb: Optional[float] = None
        total_mcap: Optional[float] = None
        val_date: Optional[str] = None
        val_scaled = False
        if val:
            val_date = val["valuation_date"]
            pe_ttm = val["pe_ttm"]
            pe_static = val["pe_static"]
            pb = val["pb"]
            total_mcap = val["total_market_cap"]
            if val["close"] and val["close"] > 0 and val_date and val_date < data_date.isoformat():
                ratio = price / val["close"]
                if pe_ttm is not None:
                    pe_ttm = pe_ttm * ratio
                if pe_static is not None:
                    pe_static = pe_static * ratio
                if pb is not None:
                    pb = pb * ratio
                if total_mcap is not None:
                    total_mcap = total_mcap * ratio
                val_scaled = True
        elif rt:
            pe_ttm = rt.get("pe_ttm_rt")
            pb = rt.get("pb_rt")
            val_date = data_date.isoformat()

        # Dividends & ex-rights anti-false-alarm
        ex_info = _compute_ex_rights(c, data_date, price, bdate, hist_raw, divs)

        # Consistency check: compare exchange-adjusted prev_close vs previous raw close (from hist_raw or valuation)
        ex_suspected = False
        if not ex_info["ex_rights_today"] and rt and rt_date == data_date and prev_close and prev_close > 0:
            yest_raw_close: Optional[float] = None
            if hist_raw is not None and not hist_raw.empty:
                yest_rows = hist_raw[hist_raw["date"] < data_date]
                if not yest_rows.empty:
                    yest_raw_close = float(yest_rows.iloc[-1]["close"])
            elif (
                val
                and val.get("valuation_date") == td.get("prev_trading_day")
                and val.get("valuation_date") < data_date.isoformat()
                and val.get("close")
            ):
                yest_raw_close = float(val["close"])
            if yest_raw_close and yest_raw_close > 0 and abs(prev_close - yest_raw_close) / yest_raw_close > 0.008:
                ex_suspected = True
                local_warnings.append(
                    f"{name}({c}) 昨收({prev_close})与前日未复权收盘({yest_raw_close:.2f})存在明显差异，疑似今日除权除息，请人工核实！"
                )

        # Staleness check
        is_stale = False
        if td["is_trading_day"] and td.get("actionable_window") and data_date < expected_date:
            is_stale = True
        elif not td["is_trading_day"] and td["prev_trading_day"]:
            prev_td = dt.date.fromisoformat(td["prev_trading_day"])
            if data_date < prev_td:
                is_stale = True

        q_obj = {
            "code": c,
            "name": name,
            "price": core.r2(price),
            "prev_close": prev_close,
            "pct_chg": pct_chg,
            "data_date": data_date.isoformat(),
            "price_source": price_source,
            "pe_ttm": core.r2(pe_ttm) if pe_ttm is not None else None,
            "pe_static": core.r2(pe_static) if pe_static is not None else None,
            "pb": core.r2(pb) if pb is not None else None,
            "total_market_cap_yi": core.r2(total_mcap / 1e8) if total_mcap else None,
            "valuation_date": val_date,
            "valuation_scaled_to_today": val_scaled,
            "zones_basis_date": bdate.isoformat() if bdate else None,
            **ex_info,
            "ex_rights_suspected": ex_suspected,
        }
        return c, q_obj, False, is_stale, local_warnings

    workers = min(8, max(1, len(clean_codes)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(_process_one, clean_codes))

    for c, q_obj, is_missing, is_stale, local_warnings in results:
        quotes[c] = q_obj
        if is_missing:
            missing.append(c)
        if is_stale:
            stale_codes.append(c)
        warnings.extend(local_warnings)

    return {
        "ok": not missing,
        "data_complete": not missing,
        "data_stale": bool(stale_codes),
        "missing_codes": missing,
        "stale_codes": stale_codes,
        "trading_day": td,
        "warnings": warnings,
        "quotes": quotes,
    }


# -------------------------------------------------------------------- MCP tools
@mcp.tool()
def check_trading_day(date: Optional[str] = None) -> Dict[str, Any]:
    """检查指定日期（缺省为今日北京时间）是否为 A 股交易日、是否已收盘，以及是否有 3 日内到期的逆回购。"""
    target = dt.date.fromisoformat(date) if date else None
    return _trading_day_info(target)


@mcp.tool()
def get_a_share_snapshot(
    codes: List[str],
    basis_dates: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """拉取多只 A 股最新价格、涨跌幅、PE(TTM)、PB、TTM 股息率与除权除息防误报因子。

    Args:
        codes: 6 位 A 股代码列表，例如 ["601601", "002142"]。
        basis_dates: 可选，代码到击球线基准日 YYYY-MM-DD 的映射；缺省自动读取 data/watchlist.json。
    """
    return _snapshot_impl(codes, basis_dates)


@mcp.tool()
def get_latest_announcements(code: str, days: int = 3) -> Dict[str, Any]:
    """拉取指定 A 股近 N 日巨潮资讯网（CNINFO）公告，并自动扫描巴菲特核心证伪关键词。

    Args:
        code: 6 位 A 股代码，例如 "601601"。
        days: 回溯自然日天数，默认 3 天（建议 3~14）。
    """
    c = _clean_code(code)
    days = max(1, min(int(days), 90))
    end_d = _now_cst().date()
    start_d = end_d - dt.timedelta(days=days)
    try:
        df = _retry(
            lambda: ak.stock_zh_a_disclosure_report_cninfo(
                symbol=c,
                market="沪深京",
                start_date=start_d.strftime("%Y%m%d"),
                end_date=end_d.strftime("%Y%m%d"),
            ),
            2,
        )
    except Exception as e:
        return {
            "ok": False,
            "code": c,
            "checked_window": [start_d.isoformat(), end_d.isoformat()],
            "error": f"公告拉取失败: {type(e).__name__}: {e}",
            "announcements": [],
            "has_risk_flag": False,
        }

    items: List[Dict[str, Any]] = []
    if df is not None and not df.empty:
        for _, r in df.iterrows():
            title = str(r.get("公告标题") or "").strip()
            flags = [kw for kw in RISK_KEYWORDS if kw in title]
            pub = _to_date(r.get("公告时间"))
            items.append(
                {
                    "date": pub.isoformat() if pub else str(r.get("公告时间") or "")[:10],
                    "name": str(r.get("简称") or "").strip(),
                    "title": title,
                    "url": str(r.get("公告链接") or "").strip(),
                    "risk_flags": flags,
                }
            )
    items.sort(key=lambda x: x["date"], reverse=True)
    return {
        "ok": True,
        "code": c,
        "checked_window": [start_d.isoformat(), end_d.isoformat()],
        "count": len(items),
        "has_risk_flag": any(x["risk_flags"] for x in items),
        "announcements": items[:25],
    }


@mcp.tool()
def get_repo_rate() -> Dict[str, Any]:
    """拉取沪深交易所国债逆回购（GC001/GC007、R-001/R-007 等）最新年化利率，并给出到期滚动参考。"""
    now = _now_cst()
    rates: Dict[str, Dict[str, Any]] = {}
    sources: List[str] = []
    errors: List[str] = []

    want_sh = {"204001": "GC001", "204002": "GC002", "204003": "GC003", "204007": "GC007", "204014": "GC014"}
    want_sz = {"131810": "R-001", "131811": "R-002", "131800": "R-003", "131801": "R-007", "131802": "R-014"}

    try:
        df_sh = _retry(lambda: ak.bond_repo_sh_em(), 2)
        for _, r in df_sh.iterrows():
            code = str(r.get("代码") or "").strip()
            if code in want_sh:
                rates[want_sh[code]] = {
                    "code": code,
                    "rate_pct": _to_float(r.get("最新价")),
                    "prev_close_pct": _to_float(r.get("昨收")),
                    "high_pct": _to_float(r.get("最高")),
                    "low_pct": _to_float(r.get("最低")),
                    "source": "akshare_bond_repo_sh_em",
                }
        sources.append("bond_repo_sh_em")
    except Exception as e:
        errors.append(f"sh_em:{type(e).__name__}")

    try:
        df_sz = _retry(lambda: ak.bond_repo_sz_em(), 2)
        for _, r in df_sz.iterrows():
            code = str(r.get("代码") or "").strip()
            if code in want_sz:
                rates[want_sz[code]] = {
                    "code": code,
                    "rate_pct": _to_float(r.get("最新价")),
                    "prev_close_pct": _to_float(r.get("昨收")),
                    "high_pct": _to_float(r.get("最高")),
                    "low_pct": _to_float(r.get("最低")),
                    "source": "akshare_bond_repo_sz_em",
                }
        sources.append("bond_repo_sz_em")
    except Exception as e:
        errors.append(f"sz_em:{type(e).__name__}")

    # Fallback to Sina daily if GC001 / GC007 / R-001 / R-007 is missing
    for label, sym, code in (
        ("GC001", "sh204001", "204001"),
        ("GC007", "sh204007", "204007"),
        ("R-001", "sz131810", "131810"),
        ("R-007", "sz131801", "131801"),
    ):
        if label not in rates:
            try:
                df = _retry(lambda s=sym: ak.bond_zh_hs_daily_sina(symbol=s), 2)
                if df is not None and not df.empty:
                    last = df.iloc[-1]
                    rates[label] = {
                        "code": code,
                        "rate_pct": _to_float(last.get("close")),
                        "date": str(last.get("date"))[:10],
                        "source": "akshare_bond_zh_hs_daily_sina",
                    }
                    sources.append("bond_zh_hs_daily_sina")
            except Exception as e:
                errors.append(f"{label}_sina:{type(e).__name__}")

    # Rolling tip
    weekday = now.weekday()  # 0=Mon .. 3=Thu .. 4=Fri
    if weekday == 3:
        rolling_tip = "今日周四，操作 1 天期（GC001/R-001）通常可计周五+周末共 3 天利息，资金周五可用、下周一可取。"
    elif weekday == 4:
        rolling_tip = "今日周五，1 天期仅计 1 天息；如未来 7 天无强击球计划，可对比 7 天期（GC007/R-007）年化利率。"
    else:
        rolling_tip = "优先在 1 天期与 7 天期之间选择年化更高且不影响击球流动性的品种（深市 R-001 门槛 1000 元，沪市 GC001 门槛 1000 元）。"

    return {
        "ok": bool(rates),
        "as_of_cst": now.isoformat(timespec="seconds"),
        "rates": rates,
        "rolling_tip": rolling_tip,
        "sources": sorted(set(sources)),
        "errors": errors,
    }


@mcp.tool()
def run_portfolio_review(as_of: Optional[str] = None) -> Dict[str, Any]:
    """一次性完成每日复盘确定性计算：读取账本与观察池 -> 拉取全部行情与除权因子 -> 市值重算与红线审计 -> 击球判定与精确手数计算。"""
    portfolio, watchlist = core.load_state()
    td = _trading_day_info(dt.date.fromisoformat(as_of) if as_of else None)
    today = dt.date.fromisoformat(td["date"])

    codes: List[str] = []
    basis_dates: Dict[str, str] = {}
    for p in portfolio.get("positions", []) or []:
        c = _clean_code(p["code"])
        if c not in codes:
            codes.append(c)
    for w in watchlist.get("stocks", []) or []:
        c = _clean_code(w["code"])
        if c not in codes:
            codes.append(c)
        if w.get("zones_basis_date"):
            basis_dates[c] = str(w["zones_basis_date"])

    snap = _snapshot_impl(codes, basis_dates)
    quotes = snap["quotes"]
    prices = {c: q["price"] for c, q in quotes.items() if isinstance(q, dict) and q.get("price") is not None}

    status = core.compute_status(portfolio, watchlist, prices, today=today)
    signals = core.evaluate_signals(portfolio, watchlist, quotes, today=today)

    # Do not output actionable buy/sell suggestions if data is incomplete, stale, or market is not closed
    data_complete = bool(snap["data_complete"] and status["data_complete"])
    data_stale = bool(snap["data_stale"])
    warnings = list(snap["warnings"])
    milestone_alerts = list((status.get("board_access") or {}).get("alerts") or [])
    warnings.extend(milestone_alerts)
    actionable = bool(td.get("actionable_window", td["is_trading_day"] and td["market_closed"]))
    if not td["is_trading_day"]:
        warnings.append(f"{td['date']} 为非交易日，行情为上一交易日数据，不建议下单。")
    elif not actionable:
        warnings.append(f"当前时间 {td['now_cst']} 处于盘中早段（14:25 后进入尾盘实盘决策窗），盘中数据仅供参考，不给挂单建议。")
    elif td.get("trading_window") == "tail_session":
        warnings.append(f"当前时间 {td['now_cst']} 处于 14:25–15:00 尾盘实盘决策窗，可按限价区间在 14:57 前挂单（国债逆回购 15:30 前可操作）。")
    if data_stale:
        warnings.append(f"行情数据滞后（未更新至期望交易日 {td['expected_data_date']}）：{snap['stale_codes']}")

    falsification_exits = [s for s in signals if s.get("signal") == "falsification_sell_review"]
    for fe in falsification_exits:
        warnings.insert(
            0,
            f"⚠️ 持仓证伪卖出审查：{fe['name']}({fe['code']}) 持有 {fe.get('held_shares', fe.get('held_lots', 0) * 100)} 股，"
            f"原因：{fe.get('falsification_alert', '财报证伪红牌')}",
        )

    # Sort candidates: falsification exits first, then high-valuation sells, then rebalance watches, then buys
    _action_prio = {
        "llm_decide_falsification_exit": 0,
        "llm_decide_sell": 1,
        "llm_decide_rebalance_sell": 2,
        "llm_decide_buy": 3,
    }
    candidates = sorted(
        [s for s in signals if s.get("candidate")],
        key=lambda a: _action_prio.get(a.get("action", ""), 9),
    )
    rebalance_watches = [s for s in signals if s.get("signal") == "trim_or_rebalance_watch"]
    valuation_ranking = core.build_valuation_ranking(signals, status.get("board_access"))
    near_buy = [s for s in signals if s.get("signal") == "near_buy"]
    if not data_complete or data_stale:
        summary_action = "⚠️ 数据异常，已中止评估"
    elif not td["is_trading_day"]:
        summary_action = (
            "⚠️ 休市日（持仓存在证伪卖出审查待下一交易日处置）"
            if falsification_exits
            else "休市日，未执行交易评估"
        )
    elif not actionable:
        summary_action = (
            "⚠️ 盘中早段数据仅供参考（持仓存在证伪卖出审查，14:25 尾盘窗后立即裁决）"
            if falsification_exits
            else "盘中早段数据，仅供参考（14:25 尾盘决策窗后再执行正式复盘）"
        )
    elif candidates:
        parts = []
        for a in candidates:
            act = a.get("action")
            if act == "llm_decide_falsification_exit":
                parts.append(f"⚠️ 证伪卖出审查 {a['name']}({a['code']})[持仓 {a.get('max_feasible_sell_lots', 0)} 手]")
            elif act == "llm_decide_sell":
                parts.append(f"候选卖 {a['name']}({a['code']})[可卖上限 {a.get('max_feasible_sell_lots', 0)} 手]")
            elif act == "llm_decide_rebalance_sell":
                disc = a.get("discount_to_iv_pct")
                disc_s = f"{disc*100:+.1f}%" if disc is not None else "-"
                parts.append(f"折价收窄调仓观察 {a['name']}({a['code']})[折价 {disc_s}，持仓 {a.get('max_feasible_sell_lots', 0)} 手]")
            else:
                parts.append(f"候选买 {a['name']}({a['code']})[合规上限 {a.get('max_feasible_buy_lots', 0)} 手]")
        prefix = "⚠️ 持仓触发证伪卖出审查（最高优先级）｜" if falsification_exits else ""
        summary_action = prefix + "待 Gemini 4 Neon (Extra High) 仓位决策：" + "；".join(parts)
    else:
        summary_action = "今日无操作，继续持股吃息"

    # Dividend ex-rights reminders for held positions (NEVER modifies portfolio.json!)
    dividend_reminders: List[Dict[str, Any]] = []
    for p in portfolio.get("positions", []) or []:
        c = _clean_code(p["code"])
        q = quotes.get(c) or {}
        if q.get("ex_rights_today") and q.get("ex_rights_today_events"):
            shares = int(p["shares"])
            divs = _fetch_dividends(c)
            today_dps = sum(r["cash_per_share"] for r in divs if r["ex_date"] == today)
            est_cash = core.r2(shares * today_dps)
            dividend_reminders.append(
                {
                    "code": c,
                    "name": p.get("name", c),
                    "shares": shares,
                    "ex_date": today.isoformat(),
                    "cash_per_share": round(today_dps, 4),
                    "est_pretax_cash": est_cash,
                    "note": (
                        f"{p.get('name', c)}({c}) 今日除权除息，持有 {shares} 股预计税前分红约 {est_cash:.2f} 元；"
                        "账本未自动修改，实际到账后请核对红利税并回复“分红到账 X 元”由 ledger.py 记账。"
                    ),
                }
            )
            warnings.append(dividend_reminders[-1]["note"])

    return {
        "ok": data_complete and not data_stale,
        "trading_day": td,
        "data_complete": data_complete,
        "data_stale": data_stale,
        "warnings": warnings,
        "dividend_reminders": dividend_reminders,
        "falsification_exits": falsification_exits,
        "rebalance_watches": rebalance_watches,
        "advisories": status.get("advisories", []),
        "valuation_ranking": valuation_ranking,
        "summary_action": summary_action,
        "candidates": candidates,
        "near_buy": near_buy,
        "status": status,
        "signals": signals,
        "quotes": quotes,
    }


def _send_notification_impl(title: str, markdown_body: str) -> Dict[str, Any]:
    """Internal notification sender shared by send_notification and earnings auto-update."""
    _load_dotenv()
    url = os.environ.get("WEBHOOK_URL", "").strip()
    secret = os.environ.get("WEBHOOK_SECRET", "").strip()
    dry = os.environ.get("NOTIFY_DRY_RUN", "0").strip().lower() in ("1", "true", "yes")

    def write_outbox(reason: str) -> Dict[str, Any]:
        core.LOGS_DIR.mkdir(parents=True, exist_ok=True)
        outbox = core.LOGS_DIR / "notify-outbox.md"
        ts = _now_cst().isoformat(timespec="seconds")
        entry = f"\n---\n### [{ts}] {title}\n\n{markdown_body}\n"
        with open(outbox, "a", encoding="utf-8") as f:
            f.write(entry)
        return {
            "sent": False,
            "dry_run": True,
            "channel": "local_outbox",
            "outbox": str(outbox.relative_to(core.ROOT)),
            "reason": reason,
        }

    if dry or not url or "你的Token" in url:
        return write_outbox("WEBHOOK_URL 未配置或处于 NOTIFY_DRY_RUN=1，已写入本地 logs/notify-outbox.md")

    try:
        low = url.lower()
        if "feishu.cn" in low or "larksuite.com" in low:
            channel = "feishu"
            payload: Dict[str, Any] = {
                "msg_type": "interactive",
                "card": {
                    "header": {"title": {"tag": "plain_text", "content": title}, "template": "blue"},
                    "elements": [{"tag": "markdown", "content": markdown_body}],
                },
            }
            if secret:
                ts = str(int(time.time()))
                string_to_sign = f"{ts}\n{secret}".encode("utf-8")
                sign = base64.b64encode(hmac.new(string_to_sign, digestmod=hashlib.sha256).digest()).decode("utf-8")
                payload["timestamp"] = ts
                payload["sign"] = sign
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers = {"Content-Type": "application/json; charset=utf-8"}
            post_url = url
        elif "qyapi.weixin.qq.com" in low:
            channel = "wecom"
            payload = {"msgtype": "markdown", "markdown": {"content": f"### {title}\n{markdown_body}"}}
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers = {"Content-Type": "application/json; charset=utf-8"}
            post_url = url
        elif "oapi.dingtalk.com" in low:
            channel = "dingtalk"
            post_url = url
            if secret:
                ts = str(int(round(time.time() * 1000)))
                to_sign = f"{ts}\n{secret}".encode("utf-8")
                sign = urllib.parse.quote_plus(
                    base64.b64encode(hmac.new(secret.encode("utf-8"), to_sign, digestmod=hashlib.sha256).digest())
                )
                sep = "&" if "?" in post_url else "?"
                post_url = f"{post_url}{sep}timestamp={ts}&sign={sign}"
            payload = {"msgtype": "markdown", "markdown": {"title": title, "text": f"### {title}\n\n{markdown_body}"}}
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers = {"Content-Type": "application/json; charset=utf-8"}
        elif "ftqq.com" in low:
            channel = "serverchan"
            post_url = url
            data = urllib.parse.urlencode({"title": title, "desp": markdown_body}).encode("utf-8")
            headers = {"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"}
        else:
            channel = "generic_webhook"
            post_url = url
            data = json.dumps({"title": title, "markdown": markdown_body}, ensure_ascii=False).encode("utf-8")
            headers = {"Content-Type": "application/json; charset=utf-8"}

        req = urllib.request.Request(post_url, data=data, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=10) as resp:
            status_code = resp.getcode()
            resp_text = resp.read().decode("utf-8", errors="ignore")[:300]
        ok = 200 <= status_code < 300
        if ok and channel in ("feishu", "wecom", "dingtalk", "serverchan"):
            try:
                body = json.loads(resp_text)
                code_val = body.get("code", body.get("errcode", 0))
                if code_val not in (0, "0", None):
                    ok = False
            except Exception:
                pass
        return {"sent": ok, "channel": channel, "http_status": status_code, "response": resp_text}
    except Exception as e:
        out = write_outbox(f"Webhook 发送失败({type(e).__name__}: {e})，已降级写入本地 outbox")
        out["error"] = f"{type(e).__name__}: {e}"
        return out


def _dps_ttm_of(code: str, as_of: dt.date) -> float:
    divs = _fetch_dividends(code)
    one_year_ago = as_of - dt.timedelta(days=365)
    return round(
        sum(
            r["cash_per_share"]
            for r in divs
            if one_year_ago < r["ex_date"] <= as_of and ("实施" in r["status"] or r["ex_date"] <= as_of)
        ),
        4,
    )


def _detect_new_earnings_impl(codes: Optional[List[str]] = None) -> Dict[str, Any]:
    """Scan watchlist stocks and identify any company that published a newer financial report."""
    watchlist = core.load_json(core.WATCHLIST_PATH)
    filter_set = {_clean_code(c) for c in codes} if codes else None
    targets = [
        s for s in watchlist.get("stocks", [])
        if (filter_set is None or _clean_code(s["code"]) in filter_set)
    ]

    def _check_one(stock: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]], Optional[str]]:
        c = _clean_code(stock["code"])
        try:
            fin = bval.parse_buffett_financials(c, include_history=False)
            return stock, fin, None
        except Exception as e:
            return stock, None, f"{type(e).__name__}: {e}"

    workers = min(5, max(1, len(targets)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(_check_one, targets))

    new_reports: List[Dict[str, Any]] = []
    missing_baseline: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    unchanged_count = 0

    for stock, fin, err in results:
        c = _clean_code(stock["code"])
        if err or fin is None:
            errors.append({"code": c, "name": stock.get("name", c), "error": err or "empty"})
            continue
        latest_p = fin["latest_period"]
        prev_p = stock.get("last_report_period")
        if not prev_p:
            missing_baseline.append(
                {"code": c, "name": stock.get("name", c), "sector": stock.get("sector"), "latest_period": latest_p}
            )
        elif latest_p > str(prev_p):
            new_reports.append(
                {
                    "code": c,
                    "name": stock.get("name", c),
                    "sector": stock.get("sector"),
                    "role": stock.get("role"),
                    "prev_period": prev_p,
                    "latest_period": latest_p,
                }
            )
        else:
            unchanged_count += 1

    return {
        "ok": len(errors) < len(targets) if targets else True,
        "checked_count": len(targets),
        "unchanged_count": unchanged_count,
        "new_report_count": len(new_reports),
        "new_reports": new_reports,
        "missing_baseline": missing_baseline,
        "errors": errors,
    }


def _get_earnings_packet_impl(code: str, announcement_days: int = 60) -> Dict[str, Any]:
    """Assemble the complete raw financial-statement, dividend, valuation, and CNINFO announcement packet for LLM Buffett valuation."""
    c = _clean_code(code)
    today = _now_cst().date()
    wl = core.load_json(core.WATCHLIST_PATH)
    w_entry = next((s for s in wl.get("stocks", []) if _clean_code(s["code"]) == c), None)
    snap = _snapshot_impl([c])
    quote = snap["quotes"].get(c)
    fin = bval.parse_buffett_financials(c, include_history=True)
    dps_ttm = _dps_ttm_of(c, today)
    fin["dps_ttm"] = dps_ttm

    # Recent 5 years dividend history
    divs = _fetch_dividends(c)
    five_years_ago = today - dt.timedelta(days=365 * 5)
    div_hist = [
        {
            "ex_date": r["ex_date"].isoformat(),
            "cash_per_share": r["cash_per_share"],
            "bonus_per_share": r["bonus_per_share"],
            "status": r["status"],
            "desc": r["desc"],
        }
        for r in divs
        if r["ex_date"] >= five_years_ago
    ]

    # Recent CNINFO announcements (including periodic reports, buybacks, risk flags)
    end_d = today
    start_d = today - dt.timedelta(days=max(7, min(int(announcement_days), 180)))
    ann_items: List[Dict[str, Any]] = []
    ann_err: Optional[str] = None
    try:
        adf = _retry(
            lambda: ak.stock_zh_a_disclosure_report_cninfo(
                symbol=c, market="沪深京", start_date=start_d.strftime("%Y%m%d"), end_date=end_d.strftime("%Y%m%d")
            ),
            2,
        )
        if adf is not None and not adf.empty:
            for _, r in adf.iterrows():
                title = str(r.get("公告标题") or "").strip()
                flags = [kw for kw in RISK_KEYWORDS if kw in title]
                pub = _to_date(r.get("公告时间"))
                ann_items.append(
                    {
                        "date": pub.isoformat() if pub else str(r.get("公告时间") or "")[:10],
                        "title": title,
                        "url": str(r.get("公告链接") or "").strip(),
                        "risk_flags": flags,
                    }
                )
            ann_items.sort(key=lambda x: x["date"], reverse=True)
    except Exception as e:
        ann_err = f"{type(e).__name__}: {e}"

    # Also attach list of downloadable CNINFO periodic report PDFs
    periodic_pdfs: List[Dict[str, Any]] = []
    try:
        periodic_pdfs = pdfex.find_periodic_reports(c, lookback_days=420)[:6]
    except Exception:
        pass

    return {
        "ok": True,
        "code": c,
        "as_of": today.isoformat(),
        "watchlist_entry": w_entry,
        "market_snapshot": quote,
        "financial_summary": {k: v for k, v in fin.items() if k != "multi_period_table"},
        "multi_period_table": fin.get("multi_period_table", {}),
        "dividend_history_5y": div_hist,
        "available_periodic_reports": periodic_pdfs,
        "recent_announcements": ann_items[:30],
        "announcements_error": ann_err,
    }


def _apply_watchlist_revaluation_impl(
    code: str,
    report_period: str,
    buy_zone: Optional[float],
    strong_buy: Optional[float],
    sell_zone: Optional[float],
    valuation_guard: Optional[Dict[str, float]],
    thesis: str,
    freeze_buys: bool,
    falsification_alert: str,
    analysis_markdown: str,
    intrinsic_value: Optional[float] = None,
    model_name: str = "Gemini 4 Neon (Extra High)",
    role: Optional[str] = None,
    dry_run: bool = False,
    push_diff: bool = True,
) -> Dict[str, Any]:
    """Validate and atomically apply Gemini 4 Neon (Extra High)'s Buffett valuation into data/watchlist.json."""
    c = _clean_code(code)
    today = _now_cst().date()
    fin = bval.parse_buffett_financials(c, include_history=False)
    dps = _dps_ttm_of(c, today)
    snap_record = {
        "report_period": report_period,
        "bvps": fin.get("bvps"),
        "eps_ttm": fin.get("eps_ttm"),
        "deducted_eps_ttm": fin.get("deducted_eps_ttm"),
        "roe_ttm_pct": fin.get("roe_ttm_pct"),
        "roic_fy_pct": fin.get("roic_fy_pct"),
        "gross_margin_pct": fin.get("gross_margin_pct"),
        "ocf_to_np": fin.get("ocf_to_np"),
        "fcf_per_share": fin.get("fcf_per_share"),
        "dps_ttm": dps,
    }
    res = bval.validate_and_apply_llm_revaluation(
        code=c,
        report_period=report_period,
        buy_zone=buy_zone,
        strong_buy=strong_buy,
        sell_zone=sell_zone,
        valuation_guard=valuation_guard,
        thesis=thesis,
        freeze_buys=freeze_buys,
        falsification_alert=falsification_alert,
        analysis_markdown=analysis_markdown,
        financial_snapshot=snap_record,
        intrinsic_value=intrinsic_value,
        model_name=model_name,
        role=role,
        dry_run=dry_run,
    )
    if not dry_run and push_diff:
        title = f"巴菲特大模型重估｜{res['name']}({c}) {report_period}"
        res["notification"] = _send_notification_impl(title, res["diff_markdown"])
    return res


@mcp.tool()
def detect_new_earnings(codes: Optional[List[str]] = None) -> Dict[str, Any]:
    """扫描观察池公司是否披露了更新的财报报告期（只读检测，不写死估值公式）。发现新财报后，由大模型调用 get_earnings_packet 深入分析并调用 apply_watchlist_revaluation 更新。"""
    return _detect_new_earnings_impl(codes=codes)


@mcp.tool()
def get_earnings_packet(code: str, announcement_days: int = 60) -> Dict[str, Any]:
    """获取单只 A 股用于巴菲特深度估值的完整原始财务数据包：近 8 期财务指标表（营收/净利/扣非/现金流/BVPS/EPS/ROE/ROIC/毛利率/FCF/周转天数）、5 年分红历史、实时行情估值、近 60 日巨潮公告及当前 watchlist 基准。

    Args:
        code: 6 位 A 股代码，例如 "601899"。
        announcement_days: 拉取近多少天巨潮公告，默认 60 天。
    """
    return _get_earnings_packet_impl(code=code, announcement_days=announcement_days)


@mcp.tool()
def get_earnings_pdf_excerpts(
    code: str,
    report_type: str = "latest",
    keywords: Optional[List[str]] = None,
    pages: Optional[List[int]] = None,
    max_pages: int = 10,
    max_chars: int = 24000,
) -> Dict[str, Any]:
    """直连巨潮资讯网下载（并本地缓存）上市公司官方定期财报 PDF，按行业巴菲特维度智能抽取最核心的业务与附注原文页（带精确页码与 PDF 链接）。

    适用于提取财务摘要表缺失的关键细节：
      * 银行：不良率、关注/逾期贷款、拨备覆盖率、核心一级资本充足率(CET1)、净息差、存款成本
      * 保险：内含价值(EV)、新业务价值(NBV)、营运利润(OPAT)、产险综合成本率(COR)、核心偿付能力、总/净投资收益率
      * 矿业/能源：矿产金/铜/煤/油产量、单位销售成本、储量、资本开支与并购
      * 制造/消费：分产品营收与毛利率、出货量/产能利用率、合同负债、回购与分红方案

    Args:
        code: 6 位 A 股代码，例如 "601899"。
        report_type: "latest"（默认最新一期）/ "annual" / "semi_annual" / "q3" / "q1" / 或指定 announcement_id。
        keywords: 可选，自定义关键词列表（覆盖默认行业关键词，定向搜特定附注）。
        pages: 可选，指定 1-indexed 页码列表（例如 [12, 13, 45]）精读特定页。
        max_pages: 最多抽取页数，默认 10（范围 1–25）。
        max_chars: 最多返回字符数，默认 24000。
    """
    c = _clean_code(code)
    sector = ""
    try:
        wl = core.load_json(core.WATCHLIST_PATH)
        w_entry = next((s for s in wl.get("stocks", []) if _clean_code(s["code"]) == c), None)
        if w_entry:
            sector = str(w_entry.get("sector") or "")
    except Exception:
        pass
    return pdfex.extract_report_excerpts(
        code=c,
        sector=sector,
        report_type=report_type,
        keywords=keywords,
        pages=pages,
        max_pages=max_pages,
        max_chars=max_chars,
    )


@mcp.tool()
def screen_a_share_candidates(
    universe: str = "core",
    main_board_only: bool = True,
    max_1_lot_cny: float = 18000.0,
    min_market_cap_yi: float = 200.0,
    pe_max: float = 25.0,
    pb_max: float = 6.0,
    min_dividend_yield_pct: float = 2.5,
    min_implied_roe_pct: float = 10.0,
    exclude_financials: bool = False,
    limit: int = 20,
) -> Dict[str, Any]:
    """供 Agent 1（巴菲特选股猎手）全市场客观初筛 A 股高质低估候选股（基于中证指数成分池 + 腾讯批量估值，自动剔除 ST、亏损、未开通板块、已在观察池/黑名单的标的，并返回当前观察池各行业占比以便优先补齐非金融空白）。

    Args:
        universe: "core"（沪深300+中证红利+中证消费+中证医药，默认）/ "dividend" / "consumer" / "healthcare" / "csi500" / "all"。
        main_board_only: 默认 True，仅筛沪深主板（适配当前 6 万账户权限）。
        max_1_lot_cny: 1 手最高金额上限（默认 18000 元，适配 6 万账户 30% 单只红线；填 0 不限）。
        min_market_cap_yi: 最低总市值（亿元，默认 200 亿聚焦龙头）。
        pe_max: 最高 PE(TTM)，默认 25。
        pb_max: 最高 PB，默认 6。
        min_dividend_yield_pct: 最低 TTM 股息率（%），默认 2.5%。
        min_implied_roe_pct: 最低隐含 ROE（PB/PE，%），默认 10%。
        exclude_financials: True 时过滤金融股，优先挖掘非金融现金牛分散组合。
        limit: 返回前多少只初筛候选，默认 20。
    """
    return scout.screen_a_share_candidates(
        universe=universe,
        main_board_only=main_board_only,
        max_1_lot_cny=max_1_lot_cny,
        min_market_cap_yi=min_market_cap_yi,
        pe_max=pe_max,
        pb_max=pb_max,
        min_dividend_yield_pct=min_dividend_yield_pct,
        min_implied_roe_pct=min_implied_roe_pct,
        exclude_financials=exclude_financials,
        limit=limit,
    )


@mcp.tool()
def add_watchlist_candidate(
    code: str,
    name: str,
    sector: str,
    report_period: str,
    buy_zone: float,
    strong_buy: float,
    sell_zone: float,
    valuation_guard: Dict[str, float],
    thesis: str,
    analysis_markdown: str,
    intrinsic_value: Optional[float] = None,
    role: str = "watchlist",
    max_lots: Optional[int] = None,
    min_total_assets: Optional[float] = None,
    dry_run: bool = False,
    push_diff: bool = True,
) -> Dict[str, Any]:
    """将 Agent 1（Gemini 4 Neon Extra High 巴菲特选股猎手）经多期财报与官方 PDF 深度尽调后严选出的新标的，经结构与容量上限校验、自动备份后加入 data/watchlist.json，归档研报至 logs/scout/ 与 data/research/，并微信推送新入池报告（绝不修改 portfolio.json 或 risk_limits）。

    Args:
        code: 6 位 A 股代码。
        name: 股票简称。
        sector: 板块标识（如 utility_hydropower / consumer_staples / healthcare_otc / manufacturing_industrial / transport_tollroad）。
        report_period: 本次尽调依据的最新财报报告期（YYYY-MM-DD）。
        buy_zone: 左侧击球价。
        strong_buy: 强击球价（必须 < buy_zone）。
        sell_zone: 减仓止盈价（必须 > buy_zone）。
        valuation_guard: 估值护栏字典（pb_max / pe_ttm_max / dividend_yield_min）。
        thesis: 1–2 句核心护城河与主要证伪点。
        analysis_markdown: 完整巴菲特五维选股研报（带 PDF 页码出处）。
        intrinsic_value: 保守内在价值中枢（满足 buy_zone < intrinsic_value < sell_zone，缺省时取二者中值）。
        role: "watchlist"（默认）或 "observe_only"。
        max_lots: 可选单只最大手数限制。
        min_total_assets: 可选参考资金门槛。
        dry_run: True 时只校验不落盘不推送。
        push_diff: 写入成功后是否推微信报告，默认 True。
    """
    c = _clean_code(code)
    today = _now_cst().date()
    fin = bval.parse_buffett_financials(c, include_history=False)
    dps = _dps_ttm_of(c, today)
    snap_record = {
        "report_period": report_period,
        "bvps": fin.get("bvps"),
        "eps_ttm": fin.get("eps_ttm"),
        "deducted_eps_ttm": fin.get("deducted_eps_ttm"),
        "roe_ttm_pct": fin.get("roe_ttm_pct"),
        "roic_fy_pct": fin.get("roic_fy_pct"),
        "gross_margin_pct": fin.get("gross_margin_pct"),
        "ocf_to_np": fin.get("ocf_to_np"),
        "fcf_per_share": fin.get("fcf_per_share"),
        "dps_ttm": dps,
    }
    res = bval.validate_and_add_watchlist_candidate(
        code=c,
        name=name,
        sector=sector,
        report_period=report_period,
        buy_zone=buy_zone,
        strong_buy=strong_buy,
        sell_zone=sell_zone,
        valuation_guard=valuation_guard,
        thesis=thesis,
        analysis_markdown=analysis_markdown,
        financial_snapshot=snap_record,
        intrinsic_value=intrinsic_value,
        role=role,
        max_lots=max_lots,
        min_total_assets=min_total_assets,
        dry_run=dry_run,
    )
    if not dry_run and push_diff:
        title = f"巴菲特选股新入池｜{res['name']}({c})"
        res["notification"] = _send_notification_impl(title, res["diff_markdown"])
    return res


@mcp.tool()
def apply_watchlist_revaluation(
    code: str,
    report_period: str,
    buy_zone: Optional[float],
    strong_buy: Optional[float],
    sell_zone: Optional[float],
    valuation_guard: Optional[Dict[str, float]],
    thesis: str,
    intrinsic_value: Optional[float] = None,
    freeze_buys: bool = False,
    falsification_alert: str = "",
    analysis_markdown: str = "",
    role: Optional[str] = None,
    dry_run: bool = False,
    push_diff: bool = True,
) -> Dict[str, Any]:
    """将 Gemini 4 Neon (Extra High) 大模型基于财报包做出的巴菲特估值结论，经过结构校验与自动备份后写入 data/watchlist.json，留档完整分析报告至 logs/earnings/ 与 data/research/，并推送变更 Diff 到微信（绝不触碰 data/portfolio.json 或 risk_limits）。

    Args:
        code: 6 位 A 股代码。
        report_period: 本次分析的财报报告期（格式 YYYY-MM-DD，例如 "2026-12-31"）。
        buy_zone: 新的建仓/加仓击球价（黑名单填 null）。
        strong_buy: 新的强击球价（必须小于 buy_zone，黑名单填 null）。
        sell_zone: 新的减仓/止盈价（必须大于 buy_zone，黑名单填 null）。
        valuation_guard: 估值护栏字典，仅允许 pb_max / pe_ttm_max / dividend_yield_min。
        thesis: 更新后的一两句话核心逻辑与主要证伪点。
        intrinsic_value: 保守内在价值中枢（满足 buy_zone < intrinsic_value < sell_zone，缺省时取二者中值）。
        freeze_buys: 若财报触发核心证伪红牌，设为 True 自动冻结该股买入。
        falsification_alert: freeze_buys=True 时的红牌说明。
        analysis_markdown: 完整的巴菲特财报估值推演 Markdown 报告（归档备查）。
        role: 可选角色更新（core_holding / watchlist / observe_only / blacklist）。
        dry_run: True 时只校验并生成 Diff，不写文件也不推送。
        push_diff: 写入成功后是否推送变更 Diff 到微信，默认 True。
    """
    return _apply_watchlist_revaluation_impl(
        code=code,
        report_period=report_period,
        buy_zone=buy_zone,
        strong_buy=strong_buy,
        sell_zone=sell_zone,
        valuation_guard=valuation_guard,
        thesis=thesis,
        intrinsic_value=intrinsic_value,
        freeze_buys=freeze_buys,
        falsification_alert=falsification_alert,
        analysis_markdown=analysis_markdown,
        role=role,
        dry_run=dry_run,
        push_diff=push_diff,
    )


@mcp.tool()
def simulate_trade(code: str, side: str, lots: int, price: float) -> Dict[str, Any]:
    """模拟单笔 A 股买卖交易，确定性校验可用现金、100 股整数手、板块权限、证伪冻结与全部巴菲特红线（不修改账本）。

    Args:
        code: 6 位股票代码，例如 "601601"。
        side: "buy" 或 "sell"。
        lots: 手数（1 手 = 100 股，正整数）。
        price: 拟成交单价（人民币元）。
    """
    c = _clean_code(code)
    portfolio, watchlist = core.load_state()
    needed_codes = list({c, *(_clean_code(p["code"]) for p in portfolio.get("positions", []))})
    snap = _snapshot_impl(needed_codes)
    prices = {k: v["price"] for k, v in snap["quotes"].items() if isinstance(v, dict) and v.get("price") is not None}
    prices.setdefault(c, float(price))
    res = core.simulate_trade(portfolio, watchlist, prices, c, side, int(lots), float(price))
    res["data_complete"] = snap["data_complete"]
    return res


@mcp.tool()
def simulate_plan(orders: List[Dict[str, Any]]) -> Dict[str, Any]:
    """校验 Gemini 4 Neon (Extra High) 提出的单笔或多笔组合仓位方案（如多股同日击球择优配置、高估减仓+换仓买入），顺序精确重算每笔含费现金变动、交易后大金融/保险/单只/现金底线占比及全部红线（绝不修改账本）。

    Args:
        orders: 交易指令列表，每项为 {"code": "601318", "side": "buy"|"sell", "lots": 1, "price": 54.80}；若含换仓建议把 sell 排在 buy 前面。
    """
    portfolio, watchlist = core.load_state()
    clean_orders = [
        {
            "code": _clean_code(o["code"]),
            "side": str(o["side"]).lower().strip(),
            "lots": int(o["lots"]),
            "price": float(o["price"]),
        }
        for o in orders
    ]
    needed_codes = list({*(o["code"] for o in clean_orders), *(_clean_code(p["code"]) for p in portfolio.get("positions", []))})
    snap = _snapshot_impl(needed_codes)
    prices = {k: v["price"] for k, v in snap["quotes"].items() if isinstance(v, dict) and v.get("price") is not None}
    for o in clean_orders:
        prices.setdefault(o["code"], o["price"])
    res = core.simulate_plan(portfolio, watchlist, prices, clean_orders)
    res["data_complete"] = snap["data_complete"]
    return res


@mcp.tool()
def send_notification(title: str, markdown_body: str) -> Dict[str, Any]:
    """将每日复盘简报推送到手机（自动识别飞书 / 企业微信 / 钉钉 / Server酱 Webhook；未配置时写入本地 logs/notify-outbox.md）。

    Args:
        title: 推送标题，例如 "巴菲特复盘 11-27｜今日无操作，继续持股吃息"。
        markdown_body: Markdown 正文（建议 ≤ 600 字）。
    """
    return _send_notification_impl(title, markdown_body)


if __name__ == "__main__":
    socket.setdefaulttimeout(20)
    _load_dotenv()
    mcp.run(show_banner=False)
