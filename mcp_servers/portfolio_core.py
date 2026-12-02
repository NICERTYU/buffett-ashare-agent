"""Deterministic portfolio math for the Buffett A-share agent.

Pure standard library, no network. Shared by:
  * mcp_servers/ashare_mcp.py   (read-only review / simulation tools)
  * scripts/ledger.py           (human-confirmed ledger updates)

Every number that ends up in a trade suggestion is computed here, never by the LLM.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
PORTFOLIO_PATH = DATA_DIR / "portfolio.json"
WATCHLIST_PATH = DATA_DIR / "watchlist.json"
LOGS_DIR = ROOT / "logs"

LOT = 100

DEFAULT_LIMITS: Dict[str, Any] = {
    "lot_size": 100,
    "financial_max": 0.55,          # 银行 + 保险 合计
    "single_stock_max": 0.30,       # 单只上限
    "insurance_group_max": 0.32,    # 保险合计
    "cash_floor_min": 0.10,         # 现金 + 逆回购 底线
    "cash_floor_target": 0.15,
    "blocked_boards": ["chinext", "star", "bj", "hk_connect"],  # 未开通板块权限：创业板(10万)/科创板(50万)/北交所(50万)/港股通(50万)
    "auto_unlock_boards_by_assets": True,          # 总资产达到门槛后自动放开对应板块（仍提示核对券商20日日均权限）
    "board_thresholds": {
        "chinext": 100000.0,        # 创业板 10 万
        "star": 500000.0,           # 科创板 50 万
        "bj": 500000.0,             # 北交所 50 万
        "hk_connect": 500000.0,     # 港股通 50 万
    },
    # code -> "one_lot": 允许单只占比突破 single_stock_max，但上限为 1 手 (配合 max_lots)
    "single_stock_exceptions": {},
}

DEFAULT_FEES: Dict[str, float] = {
    "commission_rate": 0.00025,     # 佣金 万2.5
    "min_commission": 5.0,          # 最低 5 元
    "stamp_duty_sell": 0.0005,      # 印花税 卖出 0.05%
    "transfer_fee_rate": 0.00001,   # 过户费 双向 0.001%
}


# --------------------------------------------------------------------------- io
def load_json(path: Path) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load_state() -> (Dict[str, Any], Dict[str, Any]):
    return load_json(PORTFOLIO_PATH), load_json(WATCHLIST_PATH)


def r2(x: float) -> float:
    return float(f"{x + 0.0:.2f}")


def r4(x: float) -> float:
    return float(f"{x + 0.0:.4f}")


def pct(x: float) -> str:
    return f"{x * 100:.2f}%"


def limits_of(watchlist: Dict[str, Any]) -> Dict[str, Any]:
    lim = dict(DEFAULT_LIMITS)
    lim.update(watchlist.get("risk_limits", {}) or {})
    return lim


def fees_of(portfolio: Dict[str, Any]) -> Dict[str, float]:
    fees = dict(DEFAULT_FEES)
    fees.update(portfolio.get("fee_model", {}) or {})
    return fees


def watch_entry(watchlist: Dict[str, Any], code: str) -> Optional[Dict[str, Any]]:
    for s in watchlist.get("stocks", []):
        if str(s.get("code")) == str(code):
            return s
    return None


def is_financial(sector: str) -> bool:
    return str(sector or "").startswith("financial")


def is_insurance(sector: str) -> bool:
    return str(sector or "") == "financial_insurance"


def board_of(code: str) -> (str, str):
    raw = str(code).strip()
    low = raw.lower()
    if low.endswith(".hk") or low.startswith("hk") or (len(raw) == 5 and raw.isdigit()):
        return "hk_connect", "港股通(需50万权限)"
    c = raw
    if c.startswith(("688", "689")):
        return "star", "科创板(需50万权限)"
    if c.startswith(("300", "301")):
        return "chinext", "创业板(需10万权限)"
    if c.startswith(("4", "8", "92")):
        return "bj", "北交所(需50万权限)"
    if c.startswith("6"):
        return "sh_main", "沪市主板"
    if c.startswith("0"):
        return "sz_main", "深市主板"
    return "other", "其他板块"


BOARD_LABELS = {
    "sh_main": "沪市主板",
    "sz_main": "深市主板",
    "chinext": "创业板",
    "star": "科创板",
    "bj": "北交所",
    "hk_connect": "港股通",
}


def board_access_state(
    portfolio: Dict[str, Any],
    watchlist: Dict[str, Any],
    total_assets: float,
) -> Dict[str, Any]:
    """Compute effective blocked/unlocked boards based on confirmed permissions + live total_assets."""
    lim = limits_of(watchlist)
    base_blocked = list(lim.get("blocked_boards") or [])
    auto_unlock = bool(lim.get("auto_unlock_boards_by_assets", True))
    thresholds = lim.get("board_thresholds") or {}
    confirmed = set(portfolio.get("enabled_boards") or ["sh_main", "sz_main"])

    effective_blocked: List[str] = []
    auto_unlocked: List[str] = []
    alerts: List[str] = []

    for b in base_blocked:
        if b in confirmed:
            continue
        th = thresholds.get(b)
        if auto_unlock and th is not None and total_assets >= float(th):
            auto_unlocked.append(b)
            label = BOARD_LABELS.get(b, b)
            alerts.append(
                f"资产达标自动解锁：{label}（总资产 {total_assets:.2f} 元 ≥ {float(th):,.0f} 元）；"
                f"下单前请确认券商端已满足前 20 交易日日均要求并开通{label}权限。"
            )
        else:
            effective_blocked.append(b)

    return {
        "total_assets": r2(total_assets),
        "auto_unlock_enabled": auto_unlock,
        "confirmed_boards": sorted(confirmed),
        "auto_unlocked_boards": auto_unlocked,
        "blocked_boards": effective_blocked,
        "thresholds": thresholds,
        "alerts": alerts,
    }


# ------------------------------------------------------------------------- fees
def trade_fees(side: str, amount: float, fee_model: Dict[str, float]) -> Dict[str, float]:
    commission = max(amount * fee_model["commission_rate"], fee_model["min_commission"])
    stamp = amount * fee_model["stamp_duty_sell"] if side == "sell" else 0.0
    transfer = amount * fee_model["transfer_fee_rate"]
    return {
        "commission": r2(commission),
        "stamp_duty": r2(stamp),
        "transfer_fee": r2(transfer),
        "total": r2(r2(commission) + r2(stamp) + r2(transfer)),
    }


# ----------------------------------------------------------------------- status
def compute_status(
    portfolio: Dict[str, Any],
    watchlist: Dict[str, Any],
    prices: Dict[str, float],
    today: Optional[dt.date] = None,
) -> Dict[str, Any]:
    """Mark the portfolio to market and run every red-line check.

    `prices` must contain a price for every held code; otherwise the status is
    flagged `data_complete=False` and no trade suggestion may be made.
    """
    today = today or dt.date.today()
    lim = limits_of(watchlist)
    lot = int(lim.get("lot_size", LOT))
    cash = float(portfolio.get("cash_available", 0))
    repos = portfolio.get("reverse_repo", []) or []
    repo_total = sum(float(r.get("amount", 0)) for r in repos)

    missing: List[str] = []
    rows: List[Dict[str, Any]] = []
    for p in portfolio.get("positions", []) or []:
        code = str(p["code"])
        shares = int(p["shares"])
        if shares <= 0:
            continue
        price = prices.get(code)
        if price is None:
            missing.append(code)
            price = float(p.get("avg_cost", 0))  # placeholder only, flagged below
        mv = shares * float(price)
        cost = shares * float(p.get("avg_cost", 0))
        rows.append(
            {
                "code": code,
                "name": p.get("name", code),
                "sector": p.get("sector", ""),
                "shares": shares,
                "lots": shares // lot,
                "avg_cost": float(p.get("avg_cost", 0)),
                "price": float(price),
                "market_value": r2(mv),
                "cost_value": r2(cost),
                "unrealized_pnl": r2(mv - cost),
                "unrealized_pnl_pct": r4((mv / cost - 1) if cost else 0.0),
            }
        )

    equity = sum(r["market_value"] for r in rows)
    total = cash + repo_total + equity
    for r in rows:
        r["weight"] = r4(r["market_value"] / total) if total else 0.0

    fin = sum(r["market_value"] for r in rows if is_financial(r["sector"]))
    ins = sum(r["market_value"] for r in rows if is_insurance(r["sector"]))
    cash_like = cash + repo_total

    checks: List[Dict[str, Any]] = []
    soft_mode = str(lim.get("concentration_mode", "soft_advisory")).lower() == "soft_advisory"

    def add(rule: str, value: float, limit: float, kind: str = "max", hard: bool = True) -> None:
        ok = value <= limit + 1e-9 if kind == "max" else value >= limit - 1e-9
        status_str = "ok" if ok else ("breach" if hard else "advisory")
        tag = "" if hard else " [软警戒·不硬拦]"
        checks.append(
            {
                "rule": rule,
                "value": r4(value),
                "limit": r4(limit),
                "type": kind,
                "severity": "hard" if hard else "soft",
                "status": status_str,
                "display": f"{pct(value)} ({'≤' if kind == 'max' else '≥'} {pct(limit)}){tag}",
            }
        )

    if total > 0:
        add("大金融(银行+保险)合计", fin / total, lim["financial_max"], hard=not soft_mode)
        add("保险合计", ins / total, lim["insurance_group_max"], hard=not soft_mode)
        add("现金+逆回购底线", cash_like / total, lim["cash_floor_min"], kind="min", hard=True)
        for r in rows:
            add(
                f"单只上限 {r['name']}({r['code']})",
                r["weight"],
                single_limit(r["code"], r["price"], total, lim),
                hard=not soft_mode,
            )
            w = watch_entry(watchlist, r["code"]) or {}
            if w.get("max_lots") is not None and r["lots"] > int(w["max_lots"]):
                is_hard_lots = int(w["max_lots"]) == 0 or not soft_mode
                checks.append(
                    {
                        "rule": f"最大手数 {r['name']}",
                        "value": r["lots"],
                        "limit": int(w["max_lots"]),
                        "type": "max",
                        "severity": "hard" if is_hard_lots else "soft",
                        "status": "breach" if is_hard_lots else "advisory",
                        "display": f"{r['lots']} 手 (≤ {w['max_lots']} 手){'' if is_hard_lots else ' [软警戒·不硬拦]'}",
                    }
                )
        for r in rows:
            if r["shares"] % lot != 0:
                checks.append({"rule": f"整手 {r['name']}", "value": r["shares"], "limit": lot, "type": "lot",
                               "severity": "soft", "status": "warn", "display": f"持股 {r['shares']} 非 {lot} 股整数倍(零股只能卖出)"})

    repo_rows = []
    for rp in repos:
        md = dt.date.fromisoformat(str(rp["maturity_date"]))
        days = (md - today).days
        repo_rows.append(
            {
                **rp,
                "days_to_maturity": days,
                "due_today": days == 0,
                "overdue": days < 0,
                "due_within_3d": 0 <= days <= 3,
            }
        )

    board_access = board_access_state(portfolio, watchlist, total)

    # Exact deterministic headroom (in CNY) under every red line for the LLM CIO to allocate freely
    fin_headroom = max(0.0, lim["financial_max"] * total - fin)
    ins_headroom = max(0.0, lim["insurance_group_max"] * total - ins)
    cash_above_10pct = max(0.0, cash_like - lim["cash_floor_min"] * total)
    cash_above_15pct = max(0.0, cash_like - lim.get("cash_floor_target", 0.15) * total)
    headroom = {
        "concentration_mode": "soft_advisory" if soft_mode else "hard_cap",
        "deployable_cash_floor_10pct": r2(min(cash, cash_above_10pct)),
        "deployable_cash_target_15pct": r2(min(cash, cash_above_15pct)),
        "financial_headroom_cny": r2(fin_headroom),
        "insurance_headroom_cny": r2(ins_headroom),
        "single_stock_cap_cny": r2(lim["single_stock_max"] * total),
        "positions_remaining_cap_cny": {
            r["code"]: r2(max(0.0, single_limit(r["code"], r["price"], total, lim) * total - r["market_value"]))
            for r in rows
        },
    }

    return {
        "as_of": today.isoformat(),
        "data_complete": not missing,
        "missing_prices": missing,
        "concentration_mode": "soft_advisory" if soft_mode else "hard_cap",
        "total_assets": r2(total),
        "equity_value": r2(equity),
        "cash_available": r2(cash),
        "reverse_repo_total": r2(repo_total),
        "weights": {
            "financial": r4(fin / total) if total else 0.0,
            "insurance": r4(ins / total) if total else 0.0,
            "cash_like": r4(cash_like / total) if total else 0.0,
            "cash_only": r4(cash / total) if total else 0.0,
        },
        "positions": rows,
        "reverse_repo": repo_rows,
        "board_access": board_access,
        "headroom": headroom,
        "checks": checks,
        "breaches": [c for c in checks if c["status"] == "breach"],
        "advisories": [c for c in checks if c["status"] == "advisory"],
        "target_capital_drift": r2(total - float(portfolio.get("total_capital_target", total))),
    }


def single_limit(code: str, price: float, total: float, lim: Dict[str, Any]) -> float:
    base = float(lim["single_stock_max"])
    exc = (lim.get("single_stock_exceptions") or {}).get(str(code))
    if exc == "one_lot" and total > 0:
        # 例外标的：允许 1 手的客观占比（再留 1% 价格波动缓冲）
        return max(base, price * int(lim.get("lot_size", LOT)) / total + 0.01)
    return base


# --------------------------------------------------------------------- simulate
def apply_trade(
    portfolio: Dict[str, Any],
    watchlist: Dict[str, Any],
    code: str,
    side: str,
    lots: int,
    price: float,
    fee_model: Optional[Dict[str, float]] = None,
    name: Optional[str] = None,
    sector: Optional[str] = None,
    shares: Optional[int] = None,
) -> Dict[str, Any]:
    """Return (new_portfolio, trade_record). Raises ValueError on impossible trades.

    `shares` overrides lots*100 only for selling odd lots (零股).
    """
    side = side.lower()
    if side not in ("buy", "sell"):
        raise ValueError("side 必须是 buy 或 sell")
    lim = limits_of(watchlist)
    lot = int(lim.get("lot_size", LOT))
    qty = int(shares) if shares is not None else int(lots) * lot
    if qty <= 0:
        raise ValueError("数量必须为正")
    if side == "buy" and qty % lot != 0:
        raise ValueError(f"A 股买入必须为 {lot} 股整数倍")
    if price <= 0:
        raise ValueError("价格必须为正")
    fee_model = fee_model or fees_of(portfolio)
    amount = qty * price
    fees = trade_fees(side, amount, fee_model)

    new = copy.deepcopy(portfolio)
    positions = new.setdefault("positions", [])
    pos = next((p for p in positions if str(p["code"]) == str(code)), None)
    w = watch_entry(watchlist, code) or {}
    record: Dict[str, Any] = {
        "code": str(code), "side": side, "shares": qty, "price": price,
        "amount": r2(amount), "fees": fees,
    }

    if side == "buy":
        need = amount + fees["total"]
        if need > float(new["cash_available"]) + 1e-6:
            raise ValueError(
                f"可用现金不足: 需要 {need:.2f}, 可用 {float(new['cash_available']):.2f}"
            )
        new["cash_available"] = r2(float(new["cash_available"]) - need)
        if pos is None:
            pos = {
                "code": str(code),
                "name": name or w.get("name", str(code)),
                "sector": sector or w.get("sector", "unknown"),
                "shares": 0,
                "avg_cost": 0.0,
            }
            positions.append(pos)
        old_cost = pos["shares"] * float(pos["avg_cost"])
        pos["shares"] = int(pos["shares"]) + qty
        pos["avg_cost"] = r4((old_cost + need) / pos["shares"])  # 成本含费用
        record["cash_change"] = r2(-need)
    else:
        if pos is None or int(pos["shares"]) < qty:
            raise ValueError(f"持仓不足: 持有 {0 if pos is None else pos['shares']} 股, 欲卖 {qty} 股")
        proceeds = amount - fees["total"]
        realized = proceeds - qty * float(pos["avg_cost"])
        pos["shares"] = int(pos["shares"]) - qty
        new["cash_available"] = r2(float(new["cash_available"]) + proceeds)
        record["cash_change"] = r2(proceeds)
        record["realized_pnl"] = r2(realized)
        if pos["shares"] == 0:
            positions.remove(pos)
    record["name"] = (pos or {}).get("name") or w.get("name", str(code))
    return {"portfolio": new, "record": record}


def simulate_trade(
    portfolio: Dict[str, Any],
    watchlist: Dict[str, Any],
    prices: Dict[str, float],
    code: str,
    side: str,
    lots: int,
    price: float,
    today: Optional[dt.date] = None,
) -> Dict[str, Any]:
    """Dry-run a trade and report every red line it would cross."""
    before = compute_status(portfolio, watchlist, prices, today)
    lim = limits_of(watchlist)
    soft_mode = str(lim.get("concentration_mode", "soft_advisory")).lower() == "soft_advisory"
    violations: List[str] = []
    extra_advisories: List[str] = []
    if side.lower() == "buy":
        b_key, b_label = board_of(code)
        ba = before["board_access"]
        if b_key in ba["blocked_boards"]:
            th = (ba.get("thresholds") or {}).get(b_key)
            if th is not None and ba.get("auto_unlock_enabled"):
                violations.append(
                    f"总资产 {before['total_assets']:.2f} 元 < {BOARD_LABELS.get(b_key, b_key)}门槛 {float(th):,.0f} 元（达标后自动解锁），暂禁止买入 {code}"
                )
            else:
                violations.append(f"账户未开通{b_label}，禁止买入 {code}")
        w_entry = watch_entry(watchlist, code) or {}
        if w_entry.get("role") == "blacklist":
            violations.append(f"{w_entry.get('name', code)} 为永久黑名单标的，严禁买入")
        if w_entry.get("buy_frozen_by_earnings"):
            alert_msg = w_entry.get("falsification_alert") or "新财报触发巴菲特证伪红牌"
            violations.append(f"{w_entry.get('name', code)} 已被财报证伪冻结买入：{alert_msg}")
        min_assets = w_entry.get("min_total_assets")
        if min_assets is not None and before["total_assets"] < float(min_assets):
            msg = f"总资产 {before['total_assets']:.2f} 元 < {w_entry.get('name', code)}参考资金门槛 {float(min_assets):,.0f} 元"
            if soft_mode:
                extra_advisories.append(msg + " [软提示]")
            else:
                violations.append(msg + "（达标后自动解锁）")
    try:
        res = apply_trade(portfolio, watchlist, code, side, lots, price)
    except ValueError as e:
        violations.append(str(e))
        return {"feasible": False, "violations": violations, "advisories": extra_advisories, "before": _brief(before)}

    px = dict(prices)
    px[str(code)] = price if str(code) not in px else px[str(code)]
    after = compute_status(res["portfolio"], watchlist, px, today)
    if side == "buy":
        before_breach = {b["rule"] for b in before["breaches"]}
        for b in after["breaches"]:
            # 买入不得新增或加重任何硬底线（如现金<10%）
            prev = next((c for c in before["checks"] if c["rule"] == b["rule"]), None)
            if b["rule"] not in before_breach or (
                prev and ((b["type"] == "max" and b["value"] > prev["value"]) or (b["type"] == "min" and b["value"] < prev["value"]))
            ):
                violations.append(f"{b['rule']} 交易后 {b['display']}")
        w = watch_entry(watchlist, code) or {}
        if w.get("max_lots") is not None:
            held = next((r["lots"] for r in after["positions"] if r["code"] == str(code)), 0)
            if held > int(w["max_lots"]):
                if int(w["max_lots"]) == 0 or not soft_mode:
                    violations.append(f"{w.get('name', code)} 最多 {w['max_lots']} 手, 交易后 {held} 手")
                else:
                    extra_advisories.append(f"{w.get('name', code)} 超过参考手数 {w['max_lots']} 手（交易后 {held} 手）[软提示]")
    advisories = [a["rule"] + " " + a["display"] for a in after.get("advisories", [])] + extra_advisories
    return {
        "feasible": not violations,
        "violations": violations,
        "advisories": advisories,
        "trade": res["record"],
        "before": _brief(before),
        "after": _brief(after),
    }


def simulate_plan(
    portfolio: Dict[str, Any],
    watchlist: Dict[str, Any],
    prices: Dict[str, float],
    orders: List[Dict[str, Any]],
    today: Optional[dt.date] = None,
) -> Dict[str, Any]:
    """Deterministically validate a multi-order allocation plan proposed by the LLM CIO.

    Each order dict has: {code, side ('buy'|'sell'), lots (int), price (float)}.
    Orders are executed sequentially (sells can be ordered first to free cash/room),
    and EVERY step + the final portfolio state are audited against all hard red lines
    (cash >= 10%, A-share lot size, available cash, board permissions, falsification freeze).
    Soft concentration guidelines (financial 55% / insurance 32% / single 30%) are reported
    in `advisories` without blocking feasible plans when concentration_mode='soft_advisory'.
    """
    before = compute_status(portfolio, watchlist, prices, today)
    lim = limits_of(watchlist)
    soft_mode = str(lim.get("concentration_mode", "soft_advisory")).lower() == "soft_advisory"
    if not orders:
        return {"feasible": True, "violations": [], "advisories": [], "steps": [], "before": _brief(before), "after": _brief(before)}

    cur_port = copy.deepcopy(portfolio)
    px = dict(prices)
    steps_out: List[Dict[str, Any]] = []
    violations: List[str] = []
    extra_advisories: List[str] = []

    for idx, od in enumerate(orders, start=1):
        code = str(od["code"]).strip()
        side = str(od["side"]).lower().strip()
        lots = int(od["lots"])
        price = float(od["price"])
        if code not in px:
            px[code] = price
        step_before = compute_status(cur_port, watchlist, px, today)

        # Pre-trade permission / freeze checks for buys
        if side == "buy":
            b_key, b_label = board_of(code)
            ba = step_before["board_access"]
            if b_key in ba["blocked_boards"]:
                th = (ba.get("thresholds") or {}).get(b_key)
                if th is not None and ba.get("auto_unlock_enabled"):
                    violations.append(
                        f"第{idx}笔: 总资产 {step_before['total_assets']:.2f} 元 < {BOARD_LABELS.get(b_key, b_key)}门槛 {float(th):,.0f} 元（达标后自动解锁），暂禁止买入 {code}"
                    )
                else:
                    violations.append(f"第{idx}笔: 账户未开通{b_label}，禁止买入 {code}")
            w_entry = watch_entry(watchlist, code) or {}
            if w_entry.get("role") == "blacklist":
                violations.append(f"第{idx}笔: {w_entry.get('name', code)} 为永久黑名单标的，严禁买入")
            if w_entry.get("buy_frozen_by_earnings"):
                alert_msg = w_entry.get("falsification_alert") or "新财报触发巴菲特证伪红牌"
                violations.append(f"第{idx}笔: {w_entry.get('name', code)} 已被财报证伪冻结买入：{alert_msg}")
            min_assets = w_entry.get("min_total_assets")
            if min_assets is not None and step_before["total_assets"] < float(min_assets):
                msg = f"第{idx}笔: 总资产 {step_before['total_assets']:.2f} 元 < {w_entry.get('name', code)}参考资金门槛 {float(min_assets):,.0f} 元"
                if soft_mode:
                    extra_advisories.append(msg + " [软提示]")
                else:
                    violations.append(msg)

        try:
            res = apply_trade(cur_port, watchlist, code, side, lots, price)
        except ValueError as e:
            violations.append(f"第{idx}笔({side} {code} {lots}手@{price}): {e}")
            return {
                "feasible": False,
                "violations": violations,
                "advisories": extra_advisories,
                "steps": steps_out,
                "before": _brief(before),
                "after": _brief(step_before),
            }
        cur_port = res["portfolio"]
        steps_out.append({"step": idx, **res["record"]})

    after = compute_status(cur_port, watchlist, px, today)
    has_buy = any(str(od.get("side", "")).lower() == "buy" for od in orders)
    if has_buy:
        before_breach = {b["rule"] for b in before["breaches"]}
        for b in after["breaches"]:
            prev = next((c for c in before["checks"] if c["rule"] == b["rule"]), None)
            if b["rule"] not in before_breach or (
                prev and ((b["type"] == "max" and b["value"] > prev["value"]) or (b["type"] == "min" and b["value"] < prev["value"]))
            ):
                violations.append(f"组合方案执行后违反硬底线：{b['rule']} {b['display']}")
        for od in orders:
            if str(od.get("side", "")).lower() != "buy":
                continue
            code = str(od["code"]).strip()
            w = watch_entry(watchlist, code) or {}
            if w.get("max_lots") is not None:
                held = next((r["lots"] for r in after["positions"] if r["code"] == code), 0)
                if held > int(w["max_lots"]):
                    if int(w["max_lots"]) == 0 or not soft_mode:
                        violations.append(f"{w.get('name', code)} 最多 {w['max_lots']} 手, 方案执行后 {held} 手")
                    else:
                        extra_advisories.append(f"{w.get('name', code)} 超过参考手数 {w['max_lots']} 手（方案后 {held} 手）[软提示]")

    advisories = [a["rule"] + " " + a["display"] for a in after.get("advisories", [])] + extra_advisories
    return {
        "feasible": not violations,
        "violations": violations,
        "advisories": advisories,
        "steps": steps_out,
        "before": _brief(before),
        "after": _brief(after),
        "after_headroom": after["headroom"],
    }


def max_buy_lots(
    portfolio: Dict[str, Any],
    watchlist: Dict[str, Any],
    prices: Dict[str, float],
    code: str,
    price: float,
    cap: int = 100,
    today: Optional[dt.date] = None,
) -> int:
    best = 0
    for n in range(1, cap + 1):
        if simulate_trade(portfolio, watchlist, prices, code, "buy", n, price, today)["feasible"]:
            best = n
        else:
            break
    return best


def _brief(status: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "total_assets": status["total_assets"],
        "cash_available": status["cash_available"],
        "weights": status["weights"],
        "position_weights": {r["code"]: r["weight"] for r in status["positions"]},
        "breaches": [b["rule"] + " " + b["display"] for b in status["breaches"]],
        "advisories": [a["rule"] + " " + a["display"] for a in status.get("advisories", [])],
    }


# ------------------------------------------------------------------------ zones
def _tick(x: float) -> float:
    return r2(math.floor(x * 100 + 1e-6) / 100)


def effective_iv_of(w: Dict[str, Any], factor: float = 1.0) -> Tuple[Optional[float], Optional[str]]:
    """Return dividend-adjusted intrinsic value anchor and its source."""
    if w.get("intrinsic_value") is not None:
        return r2(float(w["intrinsic_value"]) * factor), "watchlist"
    if w.get("buy_zone") is not None and w.get("sell_zone") is not None:
        return r2(((float(w["buy_zone"]) + float(w["sell_zone"])) / 2.0) * factor), "midpoint_fallback"
    return None, None


def valuation_band_of(discount: float) -> str:
    if discount >= 0.25:
        return "深度低估（折价≥25%）"
    if discount >= 0.12:
        return "显著折价（12%–25%）"
    if discount >= 0.0:
        return "小幅折价/接近内在价值"
    if discount >= -0.15:
        return "合理偏贵（小幅溢价）"
    return "明显高估（溢价>15%）"


def build_valuation_ranking(
    signals: List[Dict[str, Any]],
    board_access: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Rank all active watchlist stocks by discount to intrinsic value (deepest discount first)."""
    blocked = set((board_access or {}).get("blocked_boards") or [])
    rows: List[Dict[str, Any]] = []
    for s in signals:
        if s.get("role") == "blacklist" or s.get("price") is None or s.get("discount_to_iv_pct") is None:
            continue
        b_key, _ = board_of(s["code"])
        rows.append(
            {
                "code": s["code"],
                "name": s["name"],
                "sector": s["sector"],
                "held_lots": s.get("held_lots", 0),
                "price": s["price"],
                "effective_intrinsic_value": s["effective_intrinsic_value"],
                "discount_to_iv_pct": s["discount_to_iv_pct"],
                "discount_display": f"{s['discount_to_iv_pct']*100:+.2f}%",
                "valuation_band": s.get("valuation_band"),
                "signal": s.get("signal"),
                "valuation_guard_passed": s.get("valuation_guard_passed"),
                "board_blocked": b_key in blocked,
                "buy_frozen": bool(s.get("buy_frozen_by_earnings")),
            }
        )
    rows.sort(key=lambda r: r["discount_to_iv_pct"], reverse=True)
    return rows


def evaluate_signals(
    portfolio: Dict[str, Any],
    watchlist: Dict[str, Any],
    quotes: Dict[str, Dict[str, Any]],
    today: Optional[dt.date] = None,
) -> List[Dict[str, Any]]:
    """Evaluate dividend-adjusted strike zones and compute objective compliance ceilings for the LLM CIO.

    Does NOT hardcode buy/sell lot decisions: instead provides signal status, valuation guard
    checks, distance to strike zone, and exact `max_feasible_buy_lots` / `max_feasible_sell_lots`
    so Gemini 4 Neon (Extra High) can dynamically allocate capital across competing opportunities
    and validate its chosen plan via `simulate_plan`.
    """
    prices = {c: q["price"] for c, q in quotes.items() if q.get("price") is not None}
    lim = limits_of(watchlist)
    lot = int(lim.get("lot_size", LOT))
    held = {str(p["code"]): int(p["shares"]) for p in portfolio.get("positions", [])}
    out: List[Dict[str, Any]] = []

    for w in watchlist.get("stocks", []):
        code = str(w["code"])
        q = quotes.get(code) or {}
        price = q.get("price")
        held_shares = held.get(code, 0)
        held_lots = held_shares // lot
        item: Dict[str, Any] = {
            "code": code,
            "name": w.get("name", code),
            "sector": w.get("sector", ""),
            "role": w.get("role", "watchlist"),
            "held_lots": held_lots,
            "price": price,
            "thesis": w.get("thesis", ""),
        }
        frozen = bool(w.get("buy_frozen_by_earnings"))
        alert_msg = str(w.get("falsification_alert") or "新财报触发巴菲特证伪红牌")
        if frozen:
            item["buy_frozen_by_earnings"] = True
            item["falsification_alert"] = alert_msg
        if price is None:
            if frozen and held_shares > 0:
                item.update(
                    signal="falsification_sell_review",
                    candidate=True,
                    action="llm_decide_falsification_exit",
                    max_feasible_buy_lots=0,
                    max_feasible_sell_lots=held_lots,
                    held_shares=held_shares,
                    reason=f"⚠️ 持仓触发证伪红牌（{alert_msg}）但行情缺失，需立即人工核查并评估清仓/减仓",
                )
            else:
                item.update(signal="no_data", candidate=False, reason="无行情数据，禁止评估")
            out.append(item)
            continue

        f = float(q.get("zone_adjust_factor") or 1.0)
        zones = {
            k: (r2(float(w[k]) * f) if w.get(k) is not None else None)
            for k in ("buy_zone", "strong_buy", "sell_zone")
        }
        item["zones_effective"] = zones
        item["zone_adjust_factor"] = r4(f)
        if q.get("ex_rights_today"):
            item["ex_rights_today"] = True

        if zones["buy_zone"] is not None and zones["buy_zone"] > 0:
            item["distance_to_buy_pct"] = r4(price / zones["buy_zone"] - 1.0)

        eff_iv, iv_src = effective_iv_of(w, f)
        discount: Optional[float] = None
        if eff_iv is not None and eff_iv > 0:
            discount = r4(1.0 - price / eff_iv)
            item["effective_intrinsic_value"] = eff_iv
            item["iv_source"] = iv_src
            item["discount_to_iv_pct"] = discount
            item["valuation_band"] = valuation_band_of(discount)
        if held_lots > 0:
            item["max_feasible_sell_lots"] = held_lots

        signal = "hold"
        if zones["strong_buy"] is not None and price <= zones["strong_buy"]:
            signal = "strong_buy"
        elif zones["buy_zone"] is not None and price <= zones["buy_zone"]:
            signal = "buy"
        elif zones["sell_zone"] is not None and price >= zones["sell_zone"]:
            signal = "sell"
        elif zones["buy_zone"] is not None and price <= zones["buy_zone"] * 1.03:
            signal = "near_buy"
        item["signal"] = signal

        # Valuation guard audit (objective check; surfaced to the LLM CIO)
        guard = w.get("valuation_guard") or {}
        blocked: List[str] = []
        if guard.get("pb_max") is not None and q.get("pb") is not None and q["pb"] > guard["pb_max"]:
            blocked.append(f"PB {q['pb']} > {guard['pb_max']}")
        if guard.get("pe_ttm_max") is not None and q.get("pe_ttm") is not None and (
            q["pe_ttm"] <= 0 or q["pe_ttm"] > guard["pe_ttm_max"]
        ):
            blocked.append(f"PE(TTM) {q['pe_ttm']} 不在 (0, {guard['pe_ttm_max']}]")
        if guard.get("dividend_yield_min") is not None and q.get("dividend_yield_ttm") is not None and (
            q["dividend_yield_ttm"] < guard["dividend_yield_min"]
        ):
            blocked.append(f"股息率 {q['dividend_yield_ttm']*100:.2f}% < {guard['dividend_yield_min']*100:.2f}%")
        item["valuation_guard_passed"] = not blocked
        if blocked:
            item["valuation_guard_issues"] = blocked

        # Priority 0: Held position flagged by earnings falsification -> mandatory sell/exit review!
        if frozen and held_shares > 0:
            extra = "（且价格同时触及高估减仓线）" if signal == "sell" else ""
            item["price_signal"] = signal
            item["signal"] = "falsification_sell_review"
            item.update(
                candidate=True,
                action="llm_decide_falsification_exit",
                max_feasible_buy_lots=0,
                max_feasible_sell_lots=held_lots,
                held_shares=held_shares,
                reference_price_range=[_tick(price * 0.99), _tick(price * 1.005)],
                reason=(
                    f"⚠️ 持仓触发基本面证伪红牌{extra}：{alert_msg}。"
                    f"已冻结买入，当前持有 {held_shares} 股（{held_lots} 手），强制进入卖出审查"
                    "（由 Gemini 4 Neon (Extra High) 直读最新财报/PDF 裁决属永久性护城河破坏还是暂时扰动，"
                    "给出清仓、分批减仓或核实解冻方案并经 simulate_plan 校验）"
                ),
            )
            out.append(item)
            continue

        if frozen and signal in ("buy", "strong_buy"):
            item.update(
                candidate=False,
                action="none",
                max_feasible_buy_lots=0,
                reason=f"已触发财报证伪冻结买入（{alert_msg}），即使价格触线亦严禁买入",
            )
            out.append(item)
            continue

        if signal in ("buy", "strong_buy"):
            if blocked:
                item.update(
                    candidate=False,
                    action="none",
                    max_feasible_buy_lots=0,
                    reason="价格触线但估值护栏未通过: " + "; ".join(blocked),
                )
            else:
                limit_px = _tick(min(price, zones[signal if signal == "strong_buy" else "buy_zone"]))
                cap = max_buy_lots(portfolio, watchlist, prices, code, limit_px, cap=50, today=today)
                if cap <= 0:
                    sim1 = simulate_trade(portfolio, watchlist, prices, code, "buy", 1, limit_px, today)
                    item.update(
                        candidate=False,
                        action="none",
                        max_feasible_buy_lots=0,
                        reason="触及击球线但受红线/权限/现金约束无法买入 1 手: " + "; ".join(sim1.get("violations", [])),
                    )
                else:
                    item.update(
                        candidate=True,
                        action="llm_decide_buy",
                        max_feasible_buy_lots=cap,
                        reference_price_range=[_tick(limit_px * 0.99), limit_px],
                        est_1_lot_cash=r2(limit_px * lot + trade_fees("buy", limit_px * lot, fees_of(portfolio))["total"]),
                        reason=f"触及{'强击球线' if signal == 'strong_buy' else '击球线'}且估值护栏通过，合规上限 {cap} 手（具体买几手由大模型结合机会成本与组合仓位决策并经 simulate_plan 校验）",
                    )
        elif signal == "sell":
            if held_lots <= 0:
                item.update(candidate=False, action="none", max_feasible_sell_lots=0, reason="触及减仓线但未持有整手")
            else:
                lo = _tick(max(price, zones["sell_zone"]))
                item.update(
                    candidate=True,
                    action="llm_decide_sell",
                    max_feasible_sell_lots=held_lots,
                    reference_price_range=[lo, _tick(lo * 1.01)],
                    reason=f"触及减仓线，当前持有 {held_lots} 手（具体减仓手数由大模型结合估值透支程度与再配置机会决策并经 simulate_plan 校验）",
                )
        elif signal == "near_buy":
            if held_lots > 0 and discount is not None and discount <= 0.10:
                item["price_signal"] = "near_buy"
                item["signal"] = "trim_or_rebalance_watch"
                item.update(
                    candidate=True,
                    action="llm_decide_rebalance_sell",
                    max_feasible_sell_lots=held_lots,
                    reference_price_range=[_tick(price * 0.995), _tick(price * 1.01)],
                    reason=(
                        f"持仓相对内在价值({eff_iv:.2f})折价已收窄至 {discount*100:+.2f}%（≤10%），"
                        "由大模型对比全池折价排行自主决定继续吃息、阶梯减仓或高换低调仓，并经 simulate_plan 校验"
                    ),
                )
            else:
                item.update(
                    candidate=False,
                    action="none",
                    reason=f"贴近击球线（高出 {item['distance_to_buy_pct']*100:.2f}%），尚未触线，纳入机会成本观察",
                )
        else:
            if held_lots > 0 and discount is not None and discount <= 0.10:
                item["price_signal"] = "hold"
                item["signal"] = "trim_or_rebalance_watch"
                item.update(
                    candidate=True,
                    action="llm_decide_rebalance_sell",
                    max_feasible_sell_lots=held_lots,
                    reference_price_range=[_tick(price * 0.995), _tick(price * 1.01)],
                    reason=(
                        f"持仓相对内在价值({eff_iv:.2f})折价已收窄至 {discount*100:+.2f}%（≤10%），安全边际变薄；"
                        "由大模型对比全池折价排行自主决定继续持股吃息、随折价收窄阶梯减仓，或换入折价显著更深的标的（须经 simulate_plan 校验）"
                    ),
                )
            else:
                item.update(candidate=False, action="none", reason="未触及任何击球/减仓线")
        out.append(item)
    return out
