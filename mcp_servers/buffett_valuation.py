"""Deterministic financial-statement packet extraction & audited watchlist persistence.

NO hardcoded valuation / strike-price formulas live here:
  * This module fetches multi-period financial statement facts, detects newly disclosed
    report periods, and provides schema-validated atomic persistence (backup + audit log +
    Markdown archive + undo) for `data/watchlist.json`.
  * Actual Buffett intrinsic value reasoning, moat/falsification judgment, and strike-zone
    pricing are performed by the Gemini 4 Neon (XHigh) LLM following the
    `buffett-earnings-valuation` skill and `valuation-guardrails.md` rules.
  * `data/portfolio.json` is NEVER modified here.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import akshare as ak
import pandas as pd

import portfolio_core as core

CST = ZoneInfo("Asia/Shanghai")
BACKUP_DIR = core.DATA_DIR / "backups"
WATCHLIST_HISTORY = core.DATA_DIR / "watchlist_history.jsonl"
EARNINGS_LOG_DIR = core.LOGS_DIR / "earnings"
SCOUT_LOG_DIR = core.LOGS_DIR / "scout"
RESEARCH_DIR = core.DATA_DIR / "research"
FIN_CACHE_DIR = core.DATA_DIR / "cache" / "financials"

MULTI_PERIOD_INDICATORS = (
    "营业总收入",
    "归母净利润",
    "扣非净利润",
    "经营现金流量净额",
    "股东权益合计(净资产)",
    "商誉",
    "基本每股收益",
    "摊薄每股收益_最新股数",
    "每股净资产_最新股数",
    "每股经营现金流",
    "每股企业自由现金流量",
    "每股股东自由现金流量",
    "每股未分配利润",
    "净资产收益率(ROE)",
    "净资产收益率_平均_扣除非经常损益",
    "投入资本回报率",
    "毛利率",
    "销售净利率",
    "资产负债率",
    "营业总收入增长率",
    "归属母公司净利润增长率",
    "经营活动净现金/归属母公司的净利润",
    "应收账款周转天数",
    "存货周转天数",
)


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


def _fmt_period(col: str) -> Optional[str]:
    s = "".join(ch for ch in str(col) if ch.isdigit())
    if len(s) == 8:
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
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


# ------------------------------------------------------------------ data fetch
def fetch_financial_abstract(code: str, use_cache: bool = True) -> pd.DataFrame:
    """Fetch Sina financial abstract table (80 indicators across report dates), cached daily."""
    c = "".join(ch for ch in str(code) if ch.isdigit()).zfill(6)
    today_str = dt.datetime.now(CST).date().isoformat()
    cache_path = FIN_CACHE_DIR / f"{c}_{today_str}.json"
    if use_cache and cache_path.exists():
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            if data:
                return pd.DataFrame(data)
        except Exception:
            pass

    df = _retry(lambda: ak.stock_financial_abstract(symbol=c), attempts=2)
    if df is None or df.empty:
        raise RuntimeError(f"{c} 财务摘要为空")

    meta_cols = [col for col in ("选项", "指标") if col in df.columns]
    period_cols = [col for col in df.columns if col not in meta_cols][:12]
    slim = df[meta_cols + period_cols].copy()
    try:
        FIN_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(slim.to_json(orient="records", force_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return slim


def _extract_series(df: pd.DataFrame) -> Tuple[List[str], Dict[str, Dict[str, Optional[float]]]]:
    """Build {indicator_name: {YYYYMMDD: float}} map and ordered period list (newest first)."""
    period_cols = [
        c for c in df.columns
        if c not in ("选项", "指标") and len("".join(ch for ch in str(c) if ch.isdigit())) == 8
    ]
    period_cols.sort(reverse=True)
    metrics: Dict[str, Dict[str, Optional[float]]] = {}
    for _, row in df.iterrows():
        name = str(row.get("指标") or "").strip()
        if not name or name in metrics:
            continue
        metrics[name] = {p: _to_float(row.get(p)) for p in period_cols}
    return period_cols, metrics


def _get_val(metrics: Dict[str, Dict[str, Optional[float]]], names: Tuple[str, ...], period: Optional[str]) -> Optional[float]:
    if not period:
        return None
    for n in names:
        v = (metrics.get(n) or {}).get(period)
        if v is not None:
            return v
    return None


def _compute_ttm(
    metrics: Dict[str, Dict[str, Optional[float]]],
    names: Tuple[str, ...],
    latest: str,
    periods: List[str],
) -> Optional[float]:
    """Compute trailing-12-month flow figure from cumulative quarterly/annual reports."""
    v_cur = _get_val(metrics, names, latest)
    if v_cur is None:
        return None
    if latest.endswith("1231"):
        return v_cur
    yr = int(latest[:4])
    prev_fy = f"{yr - 1}1231"
    prev_yoy = f"{yr - 1}{latest[4:]}"
    if prev_fy in periods and prev_yoy in periods:
        v_fy = _get_val(metrics, names, prev_fy)
        v_py = _get_val(metrics, names, prev_yoy)
        if v_fy is not None and v_py is not None:
            return v_cur + v_fy - v_py
    q_map = {"0331": 4.0, "0630": 2.0, "0930": 4.0 / 3.0}
    mult = q_map.get(latest[4:])
    return v_cur * mult if mult else None


def parse_buffett_financials(code: str, use_cache: bool = True, include_history: bool = False) -> Dict[str, Any]:
    """Extract raw TTM + multi-period financial indicators for LLM Buffett valuation."""
    df = fetch_financial_abstract(code, use_cache=use_cache)
    periods, m = _extract_series(df)
    if not periods:
        raise RuntimeError(f"{code} 无有效财报报告期")

    latest = periods[0]
    latest_iso = _fmt_period(latest)
    yr = int(latest[:4])
    yoy_period = f"{yr - 1}{latest[4:]}" if f"{yr - 1}{latest[4:]}" in periods else None
    prev_fy = f"{yr - 1}1231" if f"{yr - 1}1231" in periods else (periods[-1] if len(periods) > 1 else None)
    prev_period = periods[1] if len(periods) > 1 else None

    np_cur = _get_val(m, ("归母净利润",), latest)
    np_ttm = _compute_ttm(m, ("归母净利润",), latest, periods)
    ded_cur = _get_val(m, ("扣非净利润",), latest)
    ded_ttm = _compute_ttm(m, ("扣非净利润",), latest, periods)
    ded_yoy_base = _get_val(m, ("扣非净利润",), yoy_period)
    ded_yoy_pct = (
        round((ded_cur / ded_yoy_base - 1.0) * 100.0, 2)
        if (ded_cur is not None and ded_yoy_base is not None and ded_yoy_base > 0)
        else None
    )

    rev_ttm = _compute_ttm(m, ("营业总收入",), latest, periods)
    ocf_ttm = _compute_ttm(m, ("经营现金流量净额",), latest, periods)
    equity_cur = _get_val(m, ("股东权益合计(净资产)",), latest)
    equity_yoy = _get_val(m, ("股东权益合计(净资产)",), yoy_period)

    bvps = _get_val(m, ("每股净资产_最新股数", "每股净资产", "摊薄每股净资产_期末股数"), latest)
    bvps_yoy = _get_val(m, ("每股净资产_最新股数", "每股净资产", "摊薄每股净资产_期末股数"), yoy_period)
    bvps_prev = _get_val(m, ("每股净资产_最新股数", "每股净资产", "摊薄每股净资产_期末股数"), prev_period)
    bvps_yoy_pct = (
        round((bvps / bvps_yoy - 1.0) * 100.0, 2)
        if (bvps is not None and bvps_yoy is not None and bvps_yoy > 0)
        else None
    )

    eps_ttm = _compute_ttm(m, ("摊薄每股收益_最新股数", "基本每股收益"), latest, periods)
    eps_cur_dil = _get_val(m, ("摊薄每股收益_最新股数",), latest)
    shares_est = (np_cur / eps_cur_dil) if (np_cur and eps_cur_dil and abs(eps_cur_dil) > 1e-9) else None
    ded_eps_ttm = (ded_ttm / shares_est) if (ded_ttm is not None and shares_est and shares_est > 0) else eps_ttm

    roe_ttm: Optional[float] = None
    if eps_ttm is not None and bvps and bvps > 0:
        avg_bvps = (bvps + bvps_yoy) / 2.0 if (bvps_yoy and bvps_yoy > 0) else bvps
        roe_ttm = round((eps_ttm / avg_bvps) * 100.0, 2)
    elif np_ttm is not None and equity_cur and equity_cur > 0:
        avg_eq = (equity_cur + equity_yoy) / 2.0 if (equity_yoy and equity_yoy > 0) else equity_cur
        roe_ttm = round((np_ttm / avg_eq) * 100.0, 2)
    roe_prev_fy = _get_val(m, ("净资产收益率(ROE)", "净资产收益率_平均"), prev_fy)

    gm_cur = _get_val(m, ("毛利率",), latest)
    gm_yoy = _get_val(m, ("毛利率",), yoy_period)
    gm_delta_pct = round(gm_cur - gm_yoy, 2) if (gm_cur is not None and gm_yoy is not None) else None

    net_margin = _get_val(m, ("销售净利率",), latest)
    debt_ratio = _get_val(m, ("资产负债率",), latest)
    rev_yoy_pct = _get_val(m, ("营业总收入增长率",), latest)
    np_yoy_pct = _get_val(m, ("归属母公司净利润增长率",), latest)

    ocf_to_np = (
        round(ocf_ttm / np_ttm, 2)
        if (ocf_ttm is not None and np_ttm is not None and np_ttm > 0)
        else _get_val(m, ("经营活动净现金/归属母公司的净利润",), latest)
    )

    roic_cur = _get_val(m, ("投入资本回报率",), latest)
    roic_fy = _get_val(m, ("投入资本回报率",), prev_fy)
    fcf_ps = (
        _get_val(m, ("每股企业自由现金流量",), latest)
        or _get_val(m, ("每股企业自由现金流量",), prev_period)
        or _get_val(m, ("每股企业自由现金流量",), prev_fy)
    )
    fcfe_ps = (
        _get_val(m, ("每股股东自由现金流量",), latest)
        or _get_val(m, ("每股股东自由现金流量",), prev_period)
        or _get_val(m, ("每股股东自由现金流量",), prev_fy)
    )

    summary: Dict[str, Any] = {
        "code": str(code).zfill(6),
        "latest_period": latest_iso,
        "latest_period_raw": latest,
        "yoy_period": _fmt_period(yoy_period) if yoy_period else None,
        "prev_fy": _fmt_period(prev_fy) if prev_fy else None,
        "bvps": core.r2(bvps) if bvps is not None else None,
        "bvps_prev": core.r2(bvps_prev) if bvps_prev is not None else None,
        "bvps_yoy_pct": bvps_yoy_pct,
        "eps_ttm": round(eps_ttm, 4) if eps_ttm is not None else None,
        "deducted_eps_ttm": round(ded_eps_ttm, 4) if ded_eps_ttm is not None else None,
        "roe_ttm_pct": roe_ttm,
        "roe_prev_fy_pct": round(roe_prev_fy, 2) if roe_prev_fy is not None else None,
        "roic_cur_pct": round(roic_cur, 2) if roic_cur is not None else None,
        "roic_fy_pct": round(roic_fy, 2) if roic_fy is not None else None,
        "gross_margin_pct": round(gm_cur, 2) if gm_cur is not None else None,
        "gross_margin_yoy_delta_pct": gm_delta_pct,
        "net_margin_pct": round(net_margin, 2) if net_margin is not None else None,
        "debt_ratio_pct": round(debt_ratio, 2) if debt_ratio is not None else None,
        "rev_yoy_pct": round(rev_yoy_pct, 2) if rev_yoy_pct is not None else None,
        "np_yoy_pct": round(np_yoy_pct, 2) if np_yoy_pct is not None else None,
        "deducted_np_yoy_pct": ded_yoy_pct,
        "ocf_to_np": round(ocf_to_np, 2) if ocf_to_np is not None else None,
        "fcf_per_share": round(fcf_ps, 2) if fcf_ps is not None else None,
        "fcfe_per_share": round(fcfe_ps, 2) if fcfe_ps is not None else None,
        "revenue_ttm_yi": core.r2(rev_ttm / 1e8) if rev_ttm is not None else None,
        "net_profit_ttm_yi": core.r2(np_ttm / 1e8) if np_ttm is not None else None,
        "deducted_np_ttm_yi": core.r2(ded_ttm / 1e8) if ded_ttm is not None else None,
        "ocf_ttm_yi": core.r2(ocf_ttm / 1e8) if ocf_ttm is not None else None,
    }

    if include_history:
        hist_periods = periods[:8]
        table: Dict[str, Dict[str, Optional[float]]] = {}
        for ind in MULTI_PERIOD_INDICATORS:
            series = m.get(ind)
            if not series:
                continue
            row_vals: Dict[str, Optional[float]] = {}
            has_any = False
            for p in hist_periods:
                v = series.get(p)
                if v is not None:
                    has_any = True
                    # Format large monetary amounts into 亿元 for LLM readability
                    if ind in ("营业总收入", "归母净利润", "扣非净利润", "经营现金流量净额", "股东权益合计(净资产)", "商誉"):
                        row_vals[_fmt_period(p) or p] = core.r2(v / 1e8)
                    else:
                        row_vals[_fmt_period(p) or p] = round(v, 4)
                else:
                    row_vals[_fmt_period(p) or p] = None
            if has_any:
                label = f"{ind}(亿元)" if ind in ("营业总收入", "归母净利润", "扣非净利润", "经营现金流量净额", "股东权益合计(净资产)", "商誉") else ind
                table[label] = row_vals
        summary["periods_included"] = [_fmt_period(p) or p for p in hist_periods]
        summary["multi_period_table"] = table

    return summary


# ----------------------------------------- atomic watchlist persistence & undo
def save_watchlist_atomic(new_watchlist: Dict[str, Any], audit_entry: Dict[str, Any]) -> Path:
    """Backup data/watchlist.json, atomically write new version, and append audit trail."""
    now = dt.datetime.now(CST)
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    backup = BACKUP_DIR / f"watchlist-{now:%Y%m%d-%H%M%S}.json"
    shutil.copy2(core.WATCHLIST_PATH, backup)

    new_watchlist["updated_at"] = now.date().isoformat()
    tmp = core.WATCHLIST_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(new_watchlist, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(core.WATCHLIST_PATH)

    record = {"ts": now.isoformat(timespec="seconds"), "backup": backup.name, **audit_entry}
    with open(WATCHLIST_HISTORY, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return backup


def undo_watchlist() -> Tuple[Path, Dict[str, Any]]:
    backups = sorted(BACKUP_DIR.glob("watchlist-*.json"))
    if not backups:
        raise ValueError("没有可回滚的 watchlist 备份")
    last = backups[-1]
    prev = core.load_json(last)
    now = dt.datetime.now(CST)
    shutil.copy2(core.WATCHLIST_PATH, BACKUP_DIR / f"undone-watchlist-{now:%Y%m%d-%H%M%S}.json")
    shutil.copy2(last, core.WATCHLIST_PATH)
    last.unlink()
    with open(WATCHLIST_HISTORY, "a", encoding="utf-8") as f:
        f.write(
            json.dumps({"ts": now.isoformat(timespec="seconds"), "type": "undo", "restored": last.name}, ensure_ascii=False)
            + "\n"
        )
    return last, prev


def validate_and_apply_llm_revaluation(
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
    financial_snapshot: Dict[str, Any],
    intrinsic_value: Optional[float] = None,
    model_name: str = "Gemini 4 Neon (Extra High)",
    role: Optional[str] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Validate LLM-produced Buffett valuation outputs and atomically update data/watchlist.json.

    Never modifies data/portfolio.json or risk_limits.
    """
    c = "".join(ch for ch in str(code) if ch.isdigit()).zfill(6)
    watchlist = core.load_json(core.WATCHLIST_PATH)
    new_wl = copy.deepcopy(watchlist)
    target = next((s for s in new_wl.get("stocks", []) if str(s["code"]) == c), None)
    if target is None:
        raise ValueError(f"watchlist.json 中未找到股票代码 {c}")

    name = target.get("name", c)
    eff_role = role or target.get("role", "watchlist")
    if eff_role not in ("core_holding", "watchlist", "observe_only", "blacklist"):
        raise ValueError(f"非法 role: {eff_role}")

    # Validate strike price ordering unless blacklist / all-None
    if eff_role == "blacklist":
        buy_zone = strong_buy = sell_zone = intrinsic_value = None
    elif buy_zone is not None:
        if buy_zone <= 0:
            raise ValueError("buy_zone 必须为正数")
        if strong_buy is not None and not (0 < strong_buy < buy_zone):
            raise ValueError(f"strong_buy ({strong_buy}) 必须满足 0 < strong_buy < buy_zone ({buy_zone})")
        if sell_zone is not None and not (buy_zone < sell_zone):
            raise ValueError(f"sell_zone ({sell_zone}) 必须大于 buy_zone ({buy_zone})")
        if intrinsic_value is not None:
            if not (buy_zone < intrinsic_value < (sell_zone or float("inf"))):
                raise ValueError(
                    f"intrinsic_value ({intrinsic_value}) 必须满足 buy_zone ({buy_zone}) < intrinsic_value < sell_zone ({sell_zone})"
                )
        elif sell_zone is not None:
            intrinsic_value = round((buy_zone + sell_zone) / 2.0, 2)

    # Validate valuation_guard keys
    allowed_guard_keys = {"pb_max", "pe_ttm_max", "dividend_yield_min"}
    clean_guard = copy.deepcopy(target.get("valuation_guard") or {})
    if valuation_guard is not None:
        bad_keys = set(valuation_guard.keys()) - allowed_guard_keys
        if bad_keys:
            raise ValueError(f"valuation_guard 含非法字段: {sorted(bad_keys)}")
        clean_guard = {k: round(float(v), 4) for k, v in valuation_guard.items() if v is not None}

    today_iso = dt.datetime.now(CST).date().isoformat()
    old_zones = {
        "strong_buy": target.get("strong_buy"),
        "buy_zone": target.get("buy_zone"),
        "intrinsic_value": target.get("intrinsic_value"),
        "sell_zone": target.get("sell_zone"),
    }
    new_zones = {
        "strong_buy": core.r2(strong_buy) if strong_buy is not None else None,
        "buy_zone": core.r2(buy_zone) if buy_zone is not None else None,
        "intrinsic_value": core.r2(intrinsic_value) if intrinsic_value is not None else None,
        "sell_zone": core.r2(sell_zone) if sell_zone is not None else None,
    }
    old_guard = copy.deepcopy(target.get("valuation_guard") or {})
    old_period = target.get("last_report_period")

    # Guard consistency advisory (does not block saving, surfaces clearly in return & diff!)
    consistency_notes: List[str] = []
    bvps = financial_snapshot.get("bvps")
    eps_ttm = financial_snapshot.get("eps_ttm")
    dps_ttm = financial_snapshot.get("dps_ttm")
    if new_zones["buy_zone"] is not None:
        bz = new_zones["buy_zone"]
        if clean_guard.get("pb_max") and bvps and bvps > 0 and (bz / bvps) > clean_guard["pb_max"]:
            consistency_notes.append(
                f"注意：buy_zone({bz}) 对应当前 PB={bz/bvps:.2f} > pb_max({clean_guard['pb_max']})，将形成更严格双保险"
            )
        if clean_guard.get("pe_ttm_max") and eps_ttm and eps_ttm > 0 and (bz / eps_ttm) > clean_guard["pe_ttm_max"]:
            consistency_notes.append(
                f"注意：buy_zone({bz}) 对应当前 PE={bz/eps_ttm:.2f} > pe_ttm_max({clean_guard['pe_ttm_max']})"
            )
        if clean_guard.get("dividend_yield_min") and dps_ttm and dps_ttm > 0 and (dps_ttm / bz) < clean_guard["dividend_yield_min"]:
            consistency_notes.append(
                f"注意：buy_zone({bz}) 按当前 TTM 分红({dps_ttm}) 对应股息率={dps_ttm/bz*100:.2f}% < dividend_yield_min({clean_guard['dividend_yield_min']*100:.2f}%)"
            )

    target["role"] = eff_role
    target["buy_zone"] = new_zones["buy_zone"]
    target["strong_buy"] = new_zones["strong_buy"]
    target["intrinsic_value"] = new_zones["intrinsic_value"]
    target["sell_zone"] = new_zones["sell_zone"]
    target["zones_basis_date"] = today_iso
    target["valuation_guard"] = clean_guard
    if thesis and thesis.strip():
        target["thesis"] = thesis.strip()
    target["last_report_period"] = report_period
    target["last_financial_snapshot"] = financial_snapshot
    target["last_valuation_model"] = model_name
    target["earnings_update_note"] = f"[{today_iso} {report_period} · {model_name}] 已完成巴菲特大模型财报重估"
    if freeze_buys:
        target["buy_frozen_by_earnings"] = True
        target["falsification_alert"] = (falsification_alert or "新财报触发巴菲特证伪红牌").strip()
    else:
        target.pop("buy_frozen_by_earnings", None)
        target.pop("falsification_alert", None)

    diff_lines = [
        f"### 巴菲特大模型财报重估｜{name}({c})",
        f"- **财报报告期**：`{old_period or '无'} → {report_period}`｜分析引擎：`{model_name}`",
        f"- **证伪审计**：{'🚫 触发证伪，已自动冻结买入（' + target.get('falsification_alert', '') + '）' if freeze_buys else '✅ 通过证伪审计'}",
        f"- **击球与内在价值**：强击球 `{old_zones['strong_buy']} → {new_zones['strong_buy']}`｜买入 `{old_zones['buy_zone']} → {new_zones['buy_zone']}`｜内在价值 `{old_zones.get('intrinsic_value')} → {new_zones['intrinsic_value']}`｜减仓 `{old_zones['sell_zone']} → {new_zones['sell_zone']}`",
        f"- **估值护栏**：`{json.dumps(old_guard, ensure_ascii=False)} → {json.dumps(clean_guard, ensure_ascii=False)}`",
        f"- **最新逻辑**：{target['thesis']}",
    ]
    if consistency_notes:
        diff_lines.append("- **护栏自检**：" + "；".join(consistency_notes))

    backup_name: Optional[str] = None
    earnings_log_rel: Optional[str] = None
    research_doc_rel: Optional[str] = None

    if not dry_run:
        backup = save_watchlist_atomic(
            new_wl,
            {
                "type": "llm_earnings_revaluation",
                "model": model_name,
                "code": c,
                "name": name,
                "old_period": old_period,
                "new_period": report_period,
                "old_zones": old_zones,
                "new_zones": new_zones,
                "old_guard": old_guard,
                "new_guard": clean_guard,
                "freeze_buys": freeze_buys,
            },
        )
        backup_name = backup.name
        diff_lines.append(
            f"\n> 已自动备份旧版至 `data/backups/{backup_name}`；如需撤销请运行 `scripts/watchlist_cli.py undo`。"
        )

        # Archive full Buffett LLM valuation report
        EARNINGS_LOG_DIR.mkdir(parents=True, exist_ok=True)
        RESEARCH_DIR.mkdir(parents=True, exist_ok=True)
        safe_name = name.replace("/", "_")
        log_file = EARNINGS_LOG_DIR / f"{today_iso}-{c}-{safe_name}.md"
        research_file = RESEARCH_DIR / f"{c}-{safe_name}.md"
        full_doc = "\n".join(diff_lines) + "\n\n---\n\n" + (analysis_markdown or "").strip() + "\n"
        log_file.write_text(full_doc, encoding="utf-8")
        research_file.write_text(full_doc, encoding="utf-8")
        earnings_log_rel = str(log_file.relative_to(core.ROOT))
        research_doc_rel = str(research_file.relative_to(core.ROOT))

    return {
        "ok": True,
        "dry_run": dry_run,
        "code": c,
        "name": name,
        "old_period": old_period,
        "report_period": report_period,
        "old_zones": old_zones,
        "new_zones": new_zones,
        "old_guard": old_guard,
        "new_guard": clean_guard,
        "freeze_buys": freeze_buys,
        "consistency_notes": consistency_notes,
        "backup": backup_name,
        "earnings_log": earnings_log_rel,
        "research_doc": research_doc_rel,
        "diff_markdown": "\n".join(diff_lines),
    }


def validate_and_add_watchlist_candidate(
    code: str,
    name: str,
    sector: str,
    report_period: str,
    buy_zone: Optional[float],
    strong_buy: Optional[float],
    sell_zone: Optional[float],
    valuation_guard: Dict[str, float],
    thesis: str,
    analysis_markdown: str,
    financial_snapshot: Dict[str, Any],
    intrinsic_value: Optional[float] = None,
    role: str = "watchlist",
    max_lots: Optional[int] = None,
    min_total_assets: Optional[float] = None,
    model_name: str = "Gemini 4 Neon (Extra High)",
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Validate and atomically add a new Buffett-vetted stock into data/watchlist.json.

    Enforces:
      * Valid 6-digit A-share code, not already present in watchlist (prevents re-adding blacklisted stocks)
      * Watchlist capacity limit (`risk_limits.max_watchlist_size`, default 35)
      * Strict strike ordering 0 < strong_buy < buy_zone < sell_zone
      * Never modifies data/portfolio.json or risk_limits
    """
    c = "".join(ch for ch in str(code) if ch.isdigit()).zfill(6)
    if len(c) != 6 or not c.isdigit():
        raise ValueError(f"非法 6 位 A 股代码: {code}")

    watchlist = core.load_json(core.WATCHLIST_PATH)
    new_wl = copy.deepcopy(watchlist)
    stocks = new_wl.setdefault("stocks", [])

    existing = next((s for s in stocks if str(s["code"]) == c), None)
    if existing is not None:
        raise ValueError(f"{existing.get('name', c)}({c}) 已在 watchlist.json 中（role={existing.get('role')}），禁止重复入池")

    max_size = int((new_wl.get("risk_limits") or {}).get("max_watchlist_size", 35))
    if len(stocks) >= max_size:
        raise ValueError(f"观察池已达容量上限 {max_size} 只（巴菲特打孔卡纪律），请先清理旧标的再入池")

    if role not in ("watchlist", "observe_only"):
        raise ValueError(f"新入池仅允许 role 为 watchlist 或 observe_only，收到: {role}")

    if not sector or not sector.strip():
        raise ValueError("sector 不能为空（例如 consumer_beverage / utility_hydropower / healthcare_otc）")

    if buy_zone is None or strong_buy is None or sell_zone is None:
        raise ValueError("新入池标的必须提供完整的 strong_buy、buy_zone 与 sell_zone")
    if not (0 < strong_buy < buy_zone < sell_zone):
        raise ValueError(f"击球价必须满足 0 < strong_buy({strong_buy}) < buy_zone({buy_zone}) < sell_zone({sell_zone})")
    if intrinsic_value is not None:
        if not (buy_zone < intrinsic_value < sell_zone):
            raise ValueError(
                f"内在价值 intrinsic_value({intrinsic_value}) 必须满足 buy_zone({buy_zone}) < intrinsic_value < sell_zone({sell_zone})"
            )
    else:
        intrinsic_value = round((buy_zone + sell_zone) / 2.0, 2)

    allowed_guard_keys = {"pb_max", "pe_ttm_max", "dividend_yield_min"}
    bad_keys = set((valuation_guard or {}).keys()) - allowed_guard_keys
    if bad_keys:
        raise ValueError(f"valuation_guard 含非法字段: {sorted(bad_keys)}")
    clean_guard = {k: round(float(v), 4) for k, v in (valuation_guard or {}).items() if v is not None}
    if not clean_guard:
        raise ValueError("必须至少设置一项 valuation_guard（pb_max / pe_ttm_max / dividend_yield_min）")

    if not thesis or len(thesis.strip()) < 15:
        raise ValueError("thesis 过短，必须包含核心护城河与主要证伪点")

    today_iso = dt.datetime.now(CST).date().isoformat()
    entry: Dict[str, Any] = {
        "code": c,
        "name": name.strip(),
        "sector": sector.strip(),
        "role": role,
        "zones_basis_date": today_iso,
        "buy_zone": core.r2(buy_zone),
        "strong_buy": core.r2(strong_buy),
        "intrinsic_value": core.r2(intrinsic_value),
        "sell_zone": core.r2(sell_zone),
        "valuation_guard": clean_guard,
        "thesis": thesis.strip(),
        "last_report_period": report_period,
        "last_financial_snapshot": financial_snapshot,
        "last_valuation_model": model_name,
        "added_at": today_iso,
        "added_by": f"Buffett Stock Scout ({model_name})",
    }
    if max_lots is not None:
        entry["max_lots"] = int(max_lots)
    if min_total_assets is not None:
        entry["min_total_assets"] = float(min_total_assets)

    # Guard consistency advisory
    consistency_notes: List[str] = []
    bvps = financial_snapshot.get("bvps")
    eps_ttm = financial_snapshot.get("eps_ttm")
    dps_ttm = financial_snapshot.get("dps_ttm")
    bz = entry["buy_zone"]
    if clean_guard.get("pb_max") and bvps and bvps > 0 and (bz / bvps) > clean_guard["pb_max"]:
        consistency_notes.append(f"buy_zone({bz}) 对应当前 PB={bz/bvps:.2f} > pb_max({clean_guard['pb_max']})")
    if clean_guard.get("pe_ttm_max") and eps_ttm and eps_ttm > 0 and (bz / eps_ttm) > clean_guard["pe_ttm_max"]:
        consistency_notes.append(f"buy_zone({bz}) 对应当前 PE={bz/eps_ttm:.2f} > pe_ttm_max({clean_guard['pe_ttm_max']})")
    if clean_guard.get("dividend_yield_min") and dps_ttm and dps_ttm > 0 and (dps_ttm / bz) < clean_guard["dividend_yield_min"]:
        consistency_notes.append(f"buy_zone({bz}) 对应当前 TTM 股息率={dps_ttm/bz*100:.2f}% < {clean_guard['dividend_yield_min']*100:.2f}%")

    # Insert before blacklist entries so blacklist stays cleanly at the bottom
    insert_idx = next((i for i, s in enumerate(stocks) if s.get("role") == "blacklist"), len(stocks))
    stocks.insert(insert_idx, entry)

    b_key, b_label = core.board_of(c)
    diff_lines = [
        f"### 巴菲特选股猎手·新入观察池｜{entry['name']}({c})",
        f"- **板块 / 行业**：{b_label} · `{entry['sector']}`｜角色：`{role}`｜选股引擎：`{model_name}`",
        f"- **财报基准**：`{report_period}`（BVPS `{bvps}` / EPS(TTM) `{eps_ttm}` / ROE `{financial_snapshot.get('roe_ttm_pct')}%` / DPS `{dps_ttm}`）",
        f"- **三档击球线与内在价值**：强击球 **`{entry['strong_buy']}`**｜买入 **`{entry['buy_zone']}`**｜内在价值中枢 **`{entry['intrinsic_value']}`**｜减仓 **`{entry['sell_zone']}`**",
        f"- **估值护栏**：`{json.dumps(clean_guard, ensure_ascii=False)}`",
        f"- **核心逻辑与证伪点**：{entry['thesis']}",
        f"- **当前观察池规模**：`{len(stocks)} / {max_size}` 只",
    ]
    if consistency_notes:
        diff_lines.append("- **护栏自检**：" + "；".join(consistency_notes))

    backup_name: Optional[str] = None
    scout_log_rel: Optional[str] = None
    research_doc_rel: Optional[str] = None

    if not dry_run:
        backup = save_watchlist_atomic(
            new_wl,
            {
                "type": "llm_scout_add",
                "model": model_name,
                "code": c,
                "name": entry["name"],
                "sector": entry["sector"],
                "zones": {"strong_buy": entry["strong_buy"], "buy_zone": entry["buy_zone"], "sell_zone": entry["sell_zone"]},
                "guard": clean_guard,
            },
        )
        backup_name = backup.name
        diff_lines.append(
            f"\n> 已自动备份旧版至 `data/backups/{backup_name}`；如不同意入池，运行 `scripts/watchlist_cli.py undo` 或 `remove --code {c}` 即可秒删。"
        )
        SCOUT_LOG_DIR.mkdir(parents=True, exist_ok=True)
        RESEARCH_DIR.mkdir(parents=True, exist_ok=True)
        safe_name = entry["name"].replace("/", "_")
        log_file = SCOUT_LOG_DIR / f"{today_iso}-{c}-{safe_name}.md"
        research_file = RESEARCH_DIR / f"{c}-{safe_name}.md"
        full_doc = "\n".join(diff_lines) + "\n\n---\n\n" + (analysis_markdown or "").strip() + "\n"
        log_file.write_text(full_doc, encoding="utf-8")
        research_file.write_text(full_doc, encoding="utf-8")
        scout_log_rel = str(log_file.relative_to(core.ROOT))
        research_doc_rel = str(research_file.relative_to(core.ROOT))

    return {
        "ok": True,
        "dry_run": dry_run,
        "code": c,
        "name": entry["name"],
        "watchlist_count": len(stocks),
        "max_watchlist_size": max_size,
        "consistency_notes": consistency_notes,
        "backup": backup_name,
        "scout_log": scout_log_rel,
        "research_doc": research_doc_rel,
        "diff_markdown": "\n".join(diff_lines),
    }
