"""Deterministic A-share Buffett stock-scouting universe loader & screener.

Provides raw, verifiable, market-wide hard screening for Agent 1 (Buffett Stock Scout)
so Gemini 4 Neon (Extra High) never invents tickers from memory.
Uses CSIndex official constituent lists (cached weekly) + Tencent batch quotes (fast,
zero EastMoney push2 SSL failures).
"""
from __future__ import annotations

import datetime as dt
import json
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import akshare as ak

import portfolio_core as core

CST = ZoneInfo("Asia/Shanghai")
UNIVERSE_CACHE_DIR = core.DATA_DIR / "cache" / "universes"

UNIVERSE_INDICES: Dict[str, List[Tuple[str, str]]] = {
    "core": [
        ("000300", "沪深300"),
        ("000922", "中证红利"),
        ("000932", "中证消费"),
        ("000933", "中证医药"),
    ],
    "dividend": [("000922", "中证红利")],
    "consumer": [("000932", "中证消费")],
    "healthcare": [("000933", "中证医药")],
    "csi500": [("000905", "中证500")],
    "all": [
        ("000300", "沪深300"),
        ("000905", "中证500"),
        ("000922", "中证红利"),
        ("000932", "中证消费"),
        ("000933", "中证医药"),
    ],
}

# Heuristic name tags to allow optional exclude_financials filtering at hard-screen stage
FINANCIAL_NAME_HINTS = (
    "银行", "农商", "保险", "人寿", "太保", "平安", "人保", "新华",
    "证券", "期货", "信托", "金控", "金租", "租赁", "资本", "中金", "中信建投",
    "东方财富", "广发", "海通", "申万", "国泰", "银河",
)


def _clean_code(code: str) -> str:
    digits = "".join(ch for ch in str(code) if ch.isdigit())
    return digits.zfill(6) if digits else str(code).strip()


def _prefix(code: str) -> str:
    c = _clean_code(code)
    if c.startswith(("6", "9")):
        return "sh"
    if c.startswith(("0", "2", "3")):
        return "sz"
    return "bj"


def _to_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s in ("-", "--", "nan", "None"):
        return None
    try:
        return float(s)
    except Exception:
        return None


def _fetch_index_cons(index_code: str) -> List[Tuple[str, str]]:
    """Fetch official CSIndex constituents (cached 7 days under data/cache/universes/)."""
    today = dt.datetime.now(CST).date()
    cache_file = UNIVERSE_CACHE_DIR / f"csindex_{index_code}.json"
    if cache_file.exists():
        try:
            obj = json.loads(cache_file.read_text(encoding="utf-8"))
            fetched = dt.date.fromisoformat(obj["fetched_on"])
            if (today - fetched).days <= 7 and obj.get("items"):
                return [(x[0], x[1]) for x in obj["items"]]
        except Exception:
            pass

    df = ak.index_stock_cons_csindex(symbol=index_code)
    items: List[Tuple[str, str]] = []
    if df is not None and not df.empty:
        for _, r in df.iterrows():
            c = _clean_code(r.get("成分券代码", ""))
            n = str(r.get("成分券名称", "")).strip()
            if len(c) == 6 and c.isdigit():
                items.append((c, n))
    try:
        UNIVERSE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(
            json.dumps({"fetched_on": today.isoformat(), "items": items}, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception:
        pass
    return items


def _batch_tencent_fundamentals(codes: List[str], chunk_size: int = 60) -> Dict[str, Dict[str, Any]]:
    """Batch-fetch price, PE(TTM), PB, market cap, TTM dividend yield & 52w high via Tencent qt.gtimg.cn."""
    out: Dict[str, Dict[str, Any]] = {}
    for i in range(0, len(codes), chunk_size):
        chunk = codes[i : i + chunk_size]
        syms = [f"{_prefix(c)}{c}" for c in chunk]
        url = "https://qt.gtimg.cn/q=" + ",".join(syms)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                text = resp.read().decode("gbk", errors="ignore")
        except Exception:
            time.sleep(0.3)
            continue
        for line in text.splitlines():
            if '="' not in line:
                continue
            payload = line.split('="', 1)[1].rsplit('"', 1)[0]
            parts = payload.split("~")
            if len(parts) < 68:
                continue
            code = _clean_code(parts[2])
            name = parts[1].strip()
            price = _to_float(parts[3])
            pct_chg = _to_float(parts[32])
            pe_ttm = _to_float(parts[39])
            float_cap_yi = _to_float(parts[44])
            total_cap_yi = _to_float(parts[45])
            pb = _to_float(parts[46])
            div_yield_pct = _to_float(parts[64])
            high_52w = _to_float(parts[67])
            if not price or price <= 0:
                continue
            out[code] = {
                "code": code,
                "name": name,
                "price": core.r2(price),
                "pct_chg": core.r2(pct_chg) if pct_chg is not None else None,
                "pe_ttm": core.r2(pe_ttm) if pe_ttm is not None else None,
                "pb": core.r2(pb) if pb is not None else None,
                "total_market_cap_yi": core.r2(total_cap_yi) if total_cap_yi is not None else None,
                "float_market_cap_yi": core.r2(float_cap_yi) if float_cap_yi is not None else None,
                "dividend_yield_pct": core.r2(div_yield_pct) if div_yield_pct is not None else 0.0,
                "high_52w": core.r2(high_52w) if high_52w and high_52w > 0 else None,
            }
    return out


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
    """Screen A-share blue chips & dividend leaders to feed Agent 1 (Buffett Stock Scout)."""
    uni_key = str(universe or "core").strip().lower()
    if uni_key not in UNIVERSE_INDICES:
        raise ValueError(f"不支持的 universe={universe}，可选: {sorted(UNIVERSE_INDICES.keys())}")

    watchlist = core.load_json(core.WATCHLIST_PATH)
    existing_codes = {_clean_code(s["code"]) for s in watchlist.get("stocks", [])}
    sector_counts: Dict[str, int] = {}
    for s in watchlist.get("stocks", []):
        if s.get("role") == "blacklist":
            continue
        sec = str(s.get("sector") or "unknown")
        grp = sec.split("_")[0]
        sector_counts[grp] = sector_counts.get(grp, 0) + 1

    # Gather constituent union with source tags
    tags_by_code: Dict[str, List[str]] = {}
    name_hint: Dict[str, str] = {}
    fetch_errors: List[str] = []
    for idx_code, idx_name in UNIVERSE_INDICES[uni_key]:
        try:
            for c, n in _fetch_index_cons(idx_code):
                tags_by_code.setdefault(c, [])
                if idx_name not in tags_by_code[c]:
                    tags_by_code[c].append(idx_name)
                if n:
                    name_hint[c] = n
        except Exception as e:
            fetch_errors.append(f"{idx_name}({idx_code}): {type(e).__name__}: {e}")

    all_codes = sorted(tags_by_code.keys())
    quotes = _batch_tencent_fundamentals(all_codes)

    candidates: List[Dict[str, Any]] = []
    for c in all_codes:
        if c in existing_codes:
            continue
        q = quotes.get(c)
        if not q:
            continue
        name = q["name"] or name_hint.get(c, c)
        if "ST" in name.upper() or "退" in name:
            continue
        b_key, b_label = core.board_of(c)
        if main_board_only and b_key not in ("sh_main", "sz_main"):
            continue
        if exclude_financials and any(h in name for h in FINANCIAL_NAME_HINTS):
            continue

        price = q["price"]
        lot_cost = core.r2(price * 100.0)
        if max_1_lot_cny and max_1_lot_cny > 0 and lot_cost > max_1_lot_cny:
            continue
        mcap = q.get("total_market_cap_yi") or 0.0
        if min_market_cap_yi and mcap < min_market_cap_yi:
            continue
        pe = q.get("pe_ttm")
        pb = q.get("pb")
        dy = q.get("dividend_yield_pct") or 0.0
        if pe is None or pe <= 0 or (pe_max and pe > pe_max):
            continue
        if pb is None or pb <= 0 or (pb_max and pb > pb_max):
            continue
        if dy < min_dividend_yield_pct:
            continue

        implied_roe_pct = core.r2((pb / pe) * 100.0)
        if implied_roe_pct < min_implied_roe_pct:
            continue

        high_52w = q.get("high_52w")
        dd_pct = core.r2((price / high_52w - 1.0) * 100.0) if (high_52w and high_52w > 0) else None
        # Transparent preliminary ranking proxy (merely sorts the shortlist for LLM inspection, never decides admission!)
        # Rewards: high implied ROE, high dividend yield, reasonable PE, and pullback from 52w high
        ey = 100.0 / pe
        pullback_bonus = min(abs(dd_pct), 30.0) * 0.15 if (dd_pct is not None and dd_pct < 0) else 0.0
        screen_score = round(min(implied_roe_pct, 30.0) * 0.35 + min(dy, 8.0) * 1.6 + min(ey, 15.0) * 0.6 + pullback_bonus, 2)

        candidates.append(
            {
                "code": c,
                "name": name,
                "board": b_label,
                "universe_tags": tags_by_code.get(c, []),
                "price": price,
                "lot_cost_cny": lot_cost,
                "pct_chg": q["pct_chg"],
                "pe_ttm": pe,
                "pb": pb,
                "implied_roe_pct": implied_roe_pct,
                "dividend_yield_pct": dy,
                "total_market_cap_yi": mcap,
                "high_52w": high_52w,
                "drawdown_from_52w_high_pct": dd_pct,
                "screen_rank_score": screen_score,
            }
        )

    candidates.sort(key=lambda x: x["screen_rank_score"], reverse=True)
    max_cap = int((watchlist.get("risk_limits") or {}).get("max_watchlist_size", 35))
    return {
        "ok": bool(all_codes),
        "as_of": dt.datetime.now(CST).date().isoformat(),
        "universe": uni_key,
        "scanned_universe_count": len(all_codes),
        "quotes_fetched": len(quotes),
        "passed_hard_screen": len(candidates),
        "current_watchlist_count": len(watchlist.get("stocks", [])),
        "max_watchlist_size": max_cap,
        "remaining_watchlist_slots": max(0, max_cap - len(watchlist.get("stocks", []))),
        "current_watchlist_sector_breakdown": sector_counts,
        "fetch_errors": fetch_errors,
        "candidates": candidates[: max(1, min(int(limit), 40))],
    }
