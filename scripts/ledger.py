#!/usr/bin/env python3
"""Human-confirmed ledger updates for data/portfolio.json.

The ONLY sanctioned way to change the real ledger. Every write:
  1. validates the trade with the same deterministic core used by the MCP tools
     (100-share lots, enough cash, fees);
  2. backs up the previous file to data/backups/;
  3. appends an audit line to data/ledger_history.jsonl.

Protected by .agents/hooks/guard_portfolio.py: scheduled / review runs are denied,
interactive runs need an explicit fill confirmation and a human approval click.

Examples
  python3 scripts/ledger.py show
  python3 scripts/ledger.py trade --code 601601 --side buy --price 28.40 --lots 1 --dry-run
  python3 scripts/ledger.py trade --code 601601 --side buy --price 28.40 --lots 1 --fee 5
  python3 scripts/ledger.py repo-roll --maturity 2026-12-04 --new-maturity 2026-12-11 --rate 1.85 --interest 5.20
  python3 scripts/ledger.py repo-mature --maturity 2026-12-04 --interest 5.20
  python3 scripts/ledger.py repo-open --amount 10000 --maturity 2026-12-11 --rate 1.9
  python3 scripts/ledger.py cash --adjust 312.5 --note "宁波银行现金分红到账"
  python3 scripts/ledger.py undo
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "mcp_servers"))
import portfolio_core as core  # noqa: E402

BACKUP_DIR = core.DATA_DIR / "backups"
HISTORY = core.DATA_DIR / "ledger_history.jsonl"


def save(new: dict, event: dict, dry: bool) -> None:
    new["last_updated"] = dt.datetime.now().isoformat(timespec="seconds")
    if dry:
        print("\n[DRY-RUN] 未写入。交易后账本将为：")
        print(json.dumps(new, ensure_ascii=False, indent=2))
        return
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = BACKUP_DIR / f"portfolio-{stamp}.json"
    shutil.copy2(core.PORTFOLIO_PATH, backup)
    tmp = core.PORTFOLIO_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(new, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(core.PORTFOLIO_PATH)
    event = {"ts": new["last_updated"], "backup": backup.name, **event}
    with open(HISTORY, "a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")
    print(f"\n✅ 已写入 {core.PORTFOLIO_PATH.relative_to(core.ROOT)}（备份 {backup.relative_to(core.ROOT)}）")


def summary(p: dict, title: str) -> None:
    repo = sum(float(r["amount"]) for r in p.get("reverse_repo", []))
    print(f"--- {title} ---")
    print(f"可用现金 {p['cash_available']:.2f} | 逆回购 {repo:.2f}")
    for pos in p.get("positions", []):
        print(f"  {pos['name']}({pos['code']}) {pos['shares']} 股 @ 成本 {float(pos['avg_cost']):.4f}")
    for r in p.get("reverse_repo", []):
        print(f"  逆回购 {float(r['amount']):.2f} 到期 {r['maturity_date']}")


def cmd_show(a, p, w):
    summary(p, "当前账本（按成本，不含市价）")


def cmd_trade(a, p, w):
    fee_model = core.fees_of(p)
    res = core.apply_trade(p, w, a.code, a.side, a.lots or 0, a.price, fee_model, shares=a.shares)
    rec = res["record"]
    if a.fee is not None:  # 以券商交割单实际费用为准
        diff = core.r2(a.fee - rec["fees"]["total"])
        new = res["portfolio"]
        new["cash_available"] = core.r2(float(new["cash_available"]) - diff)
        pos = next((x for x in new["positions"] if str(x["code"]) == a.code), None)
        if a.side == "buy" and pos:
            pos["avg_cost"] = core.r4((float(pos["avg_cost"]) * pos["shares"] + diff) / pos["shares"])
        rec["fees"] = {"total": core.r2(a.fee), "source": "broker"}
        rec["cash_change"] = core.r2(rec["cash_change"] - diff)
    rec.update(date=a.date, note=a.note)
    summary(p, "交易前")
    print(f"\n成交: {rec['side']} {rec['name']}({rec['code']}) {rec['shares']} 股 @ {rec['price']}"
          f" | 金额 {rec['amount']:.2f} | 费用 {rec['fees']['total']:.2f} | 现金变动 {rec['cash_change']:+.2f}")
    if "realized_pnl" in rec:
        print(f"已实现盈亏 {rec['realized_pnl']:+.2f}")
    summary(res["portfolio"], "交易后")
    save(res["portfolio"], {"type": "trade", **rec}, a.dry_run)


def _find_repo(p, maturity):
    for i, r in enumerate(p.get("reverse_repo", [])):
        if str(r["maturity_date"]) == maturity:
            return i
    raise SystemExit(f"找不到到期日为 {maturity} 的逆回购")


def cmd_repo_open(a, p, w):
    if a.amount > float(p["cash_available"]) + 1e-6:
        raise SystemExit("可用现金不足以买入逆回购")
    new = json.loads(json.dumps(p))
    new["cash_available"] = core.r2(float(new["cash_available"]) - a.amount)
    new.setdefault("reverse_repo", []).append(
        {"amount": core.r2(a.amount), "maturity_date": a.maturity, "rate": a.rate, "note": a.note or ""})
    summary(new, "逆回购买入后")
    save(new, {"type": "repo-open", "amount": a.amount, "maturity": a.maturity, "rate": a.rate}, a.dry_run)


def cmd_repo_mature(a, p, w):
    new = json.loads(json.dumps(p))
    i = _find_repo(new, a.maturity)
    r = new["reverse_repo"].pop(i)
    new["cash_available"] = core.r2(float(new["cash_available"]) + float(r["amount"]) + a.interest)
    summary(new, "逆回购到期回款后")
    save(new, {"type": "repo-mature", "amount": r["amount"], "interest": a.interest, "maturity": a.maturity}, a.dry_run)


def cmd_repo_roll(a, p, w):
    new = json.loads(json.dumps(p))
    i = _find_repo(new, a.maturity)
    old = new["reverse_repo"][i]
    principal = float(old["amount"]) + a.interest
    amount = a.amount if a.amount is not None else principal
    new["cash_available"] = core.r2(float(new["cash_available"]) + principal - amount)
    if new["cash_available"] < -1e-6:
        raise SystemExit("可用现金不足以按该金额续作")
    new["reverse_repo"][i] = {"amount": core.r2(amount), "maturity_date": a.new_maturity, "rate": a.rate,
                              "note": a.note or old.get("note", "")}
    summary(new, "逆回购续作后")
    save(new, {"type": "repo-roll", "from": a.maturity, "to": a.new_maturity, "amount": amount,
               "interest": a.interest, "rate": a.rate}, a.dry_run)


def cmd_cash(a, p, w):
    new = json.loads(json.dumps(p))
    new["cash_available"] = core.r2(float(new["cash_available"]) + a.adjust)
    if new["cash_available"] < 0:
        raise SystemExit("调整后现金为负，拒绝写入")
    if a.target_capital is not None:
        new["total_capital_target"] = a.target_capital
    summary(new, "现金调整后")
    # Hint board unlocks based on book value (cost + cash + repo)
    book_total = (
        float(new["cash_available"])
        + sum(float(r["amount"]) for r in new.get("reverse_repo", []))
        + sum(int(pos["shares"]) * float(pos["avg_cost"]) for pos in new.get("positions", []))
    )
    ba = core.board_access_state(new, w, book_total)
    for alert in ba.get("alerts", []):
        print(f"🎉 {alert}")
    save(new, {"type": "cash", "adjust": a.adjust, "note": a.note}, a.dry_run)


def cmd_board(a, p, w):
    new = json.loads(json.dumps(p))
    boards = list(new.get("enabled_boards") or ["sh_main", "sz_main"])
    if a.enable and a.enable not in boards:
        boards.append(a.enable)
    if a.disable and a.disable in boards:
        boards.remove(a.disable)
    new["enabled_boards"] = boards
    print(f"已登记开通板块：{boards}")
    save(new, {"type": "board", "enable": a.enable, "disable": a.disable}, a.dry_run)


def cmd_set_cost(a, p, w):
    new = json.loads(json.dumps(p))
    updates = []
    for raw in a.item:
        if "=" not in raw:
            raise ValueError(f"--item 格式应为 代码=成本价（如 601601=30.00），收到: {raw}")
        code_s, cost_s = raw.split("=", 1)
        code = "".join(ch for ch in code_s if ch.isdigit()).zfill(6)
        cost = float(cost_s)
        if cost <= 0:
            raise ValueError(f"{code} 成本价必须为正数，收到: {cost}")
        pos = next((x for x in new.get("positions", []) if str(x["code"]) == code), None)
        if pos is None:
            raise ValueError(f"当前账本未持有 {code}，无法校对成本价")
        old_cost = float(pos["avg_cost"])
        pos["avg_cost"] = core.r4(cost)
        updates.append({"code": code, "name": pos.get("name", code), "shares": int(pos["shares"]), "old_cost": old_cost, "new_cost": pos["avg_cost"]})
    summary(p, "校对前")
    for u in updates:
        print(f"  校对 {u['name']}({u['code']}) {u['shares']} 股：avg_cost {u['old_cost']:.4f} → {u['new_cost']:.4f}")
    summary(new, "校对后")
    save(new, {"type": "set-cost", "updates": updates, "note": a.note}, a.dry_run)


def cmd_undo(a, p, w):
    backups = sorted(BACKUP_DIR.glob("portfolio-*.json"))
    if not backups:
        raise SystemExit("没有可回滚的备份")
    last = backups[-1]
    prev = core.load_json(last)
    summary(prev, f"将回滚到 {last.name}")
    if a.dry_run:
        return
    shutil.copy2(core.PORTFOLIO_PATH, BACKUP_DIR / f"undone-{dt.datetime.now():%Y%m%d-%H%M%S}.json")
    shutil.copy2(last, core.PORTFOLIO_PATH)
    last.unlink()
    with open(HISTORY, "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": dt.datetime.now().isoformat(timespec="seconds"), "type": "undo",
                            "restored": last.name}, ensure_ascii=False) + "\n")
    print("✅ 已回滚")


def main() -> None:
    ap = argparse.ArgumentParser(description="巴菲特 A 股账本（需用户确认成交后使用）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    today = dt.date.today().isoformat()

    s = sub.add_parser("show"); s.set_defaults(fn=cmd_show)

    s = sub.add_parser("trade", help="记录一笔已成交的买卖")
    s.add_argument("--code", required=True)
    s.add_argument("--side", required=True, choices=["buy", "sell"])
    s.add_argument("--price", required=True, type=float)
    s.add_argument("--lots", type=int, help="手数（1 手 = 100 股）")
    s.add_argument("--shares", type=int, help="仅用于卖出零股")
    s.add_argument("--fee", type=float, help="券商交割单实际总费用（缺省按费率估算）")
    s.add_argument("--date", default=today)
    s.add_argument("--note", default="")
    s.set_defaults(fn=cmd_trade)

    s = sub.add_parser("repo-open"); s.set_defaults(fn=cmd_repo_open)
    s.add_argument("--amount", required=True, type=float); s.add_argument("--maturity", required=True)
    s.add_argument("--rate", type=float); s.add_argument("--note", default="")

    s = sub.add_parser("repo-mature"); s.set_defaults(fn=cmd_repo_mature)
    s.add_argument("--maturity", required=True); s.add_argument("--interest", type=float, default=0.0)

    s = sub.add_parser("repo-roll"); s.set_defaults(fn=cmd_repo_roll)
    s.add_argument("--maturity", required=True); s.add_argument("--new-maturity", required=True)
    s.add_argument("--rate", type=float); s.add_argument("--interest", type=float, default=0.0)
    s.add_argument("--amount", type=float, help="续作金额，缺省=本金+利息"); s.add_argument("--note", default="")

    s = sub.add_parser("cash", help="分红到账/入金/出金等现金调整"); s.set_defaults(fn=cmd_cash)
    s.add_argument("--adjust", required=True, type=float); s.add_argument("--note", required=True)
    s.add_argument("--target-capital", type=float)

    s = sub.add_parser("board", help="登记券商端已永久开通的板块权限（如 chinext/star/bj/hk_connect）"); s.set_defaults(fn=cmd_board)
    s.add_argument("--enable", choices=["chinext", "star", "bj", "hk_connect"])
    s.add_argument("--disable", choices=["chinext", "star", "bj", "hk_connect"])

    s = sub.add_parser("set-cost", help="按券商实际持仓成本价校对 avg_cost（不改股数与现金）"); s.set_defaults(fn=cmd_set_cost)
    s.add_argument("--item", action="append", required=True, help="格式 CODE=PRICE，可重复多次（如 --item 601601=30.00）")
    s.add_argument("--note", default="按券商实际持仓成本价校对")

    s = sub.add_parser("undo", help="回滚到上一次备份"); s.set_defaults(fn=cmd_undo)

    for p_ in sub.choices.values():
        p_.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if a.cmd == "trade" and not a.lots and not a.shares:
        ap.error("trade 需要 --lots（或卖零股时 --shares）")
    p, w = core.load_state()
    try:
        a.fn(a, p, w)
    except ValueError as e:
        raise SystemExit(f"❌ 拒绝：{e}")


if __name__ == "__main__":
    main()
