#!/usr/bin/env python3
"""CLI helper for watchlist.json inspection, stock scouting, earnings detection, removal, unfreeze and rollback.

Commands:
  python3 scripts/watchlist_cli.py show
  python3 scripts/watchlist_cli.py scout-screen [--universe core] [--exclude-financials] [--limit 15]
  python3 scripts/watchlist_cli.py check [--codes 601899 002142]
  python3 scripts/watchlist_cli.py packet --code 601899
  python3 scripts/watchlist_cli.py remove --code 600900 --reason "人工复核后移出观察池"
  python3 scripts/watchlist_cli.py unfreeze --code 601601 --note "人工复核财报原文无实质证伪"
  python3 scripts/watchlist_cli.py undo
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "mcp_servers"))
import portfolio_core as core  # noqa: E402
import buffett_valuation as bval  # noqa: E402
import stock_scout as scout  # noqa: E402
import ashare_mcp as srv  # noqa: E402


def cmd_show(_args) -> None:
    wl = core.load_json(core.WATCHLIST_PATH)
    max_cap = int((wl.get("risk_limits") or {}).get("max_watchlist_size", 35))
    mode = (wl.get("risk_limits") or {}).get("concentration_mode", "soft_advisory")
    print(f"watchlist updated_at={wl.get('updated_at')} | count={len(wl.get('stocks', []))}/{max_cap} | mode={mode}")
    for s in wl.get("stocks", []):
        frozen = " [FROZEN]" if s.get("buy_frozen_by_earnings") else ""
        print(
            f"  {s['code']} {s['name']:4s} | period={s.get('last_report_period','-'):10s} "
            f"| strong={s.get('strong_buy')} buy={s.get('buy_zone')} iv={s.get('intrinsic_value','-')} sell={s.get('sell_zone')} "
            f"| role={s.get('role')}{frozen}"
        )


def cmd_scout_screen(args) -> None:
    res = scout.screen_a_share_candidates(
        universe=args.universe,
        main_board_only=not args.all_boards,
        max_1_lot_cny=args.max_lot_cny,
        min_market_cap_yi=args.min_mcap_yi,
        pe_max=args.pe_max,
        pb_max=args.pb_max,
        min_dividend_yield_pct=args.min_div,
        min_implied_roe_pct=args.min_roe,
        exclude_financials=args.exclude_financials,
        limit=args.limit,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_check(args) -> None:
    res = srv._detect_new_earnings_impl(codes=args.codes)
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_packet(args) -> None:
    res = srv._get_earnings_packet_impl(code=args.code, announcement_days=args.days)
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_remove(args) -> None:
    wl = core.load_json(core.WATCHLIST_PATH)
    code = str(args.code).strip()
    idx = next((i for i, s in enumerate(wl.get("stocks", [])) if str(s["code"]) == code), None)
    if idx is None:
        raise SystemExit(f"未找到代码 {code}")
    removed = wl["stocks"].pop(idx)
    backup = bval.save_watchlist_atomic(
        wl,
        {"type": "remove_candidate", "code": code, "name": removed.get("name"), "reason": args.reason},
    )
    print(f"✅ 已将 {removed.get('name')}({code}) 移出观察池（原因：{args.reason}），旧版已备份至 data/backups/{backup.name}")


def cmd_unfreeze(args) -> None:
    wl = core.load_json(core.WATCHLIST_PATH)
    target = next((s for s in wl.get("stocks", []) if str(s["code"]) == str(args.code)), None)
    if not target:
        raise SystemExit(f"未找到代码 {args.code}")
    target.pop("buy_frozen_by_earnings", None)
    target.pop("falsification_alert", None)
    target["earnings_update_note"] = f"[人工解冻] {args.note}"
    backup = bval.save_watchlist_atomic(wl, {"type": "unfreeze", "code": args.code, "note": args.note})
    print(f"✅ 已解冻 {target['name']}({args.code})，旧版已备份至 data/backups/{backup.name}")


def cmd_undo(_args) -> None:
    try:
        restored, _ = bval.undo_watchlist()
        print(f"✅ 已回滚 data/watchlist.json 至备份 {restored.name}")
    except ValueError as e:
        raise SystemExit(f"❌ {e}")


def main() -> None:
    ap = argparse.ArgumentParser(description="巴菲特观察池管理工具（配合三 Agent 系统）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("show", help="查看观察池当前报告期与击球线"); s.set_defaults(fn=cmd_show)

    s = sub.add_parser("scout-screen", help="运行 Agent 1 全市场硬初筛查看候选标的"); s.set_defaults(fn=cmd_scout_screen)
    s.add_argument("--universe", default="core", choices=["core", "dividend", "consumer", "healthcare", "csi500", "all"])
    s.add_argument("--all-boards", action="store_true", help="包含非主板（创业板/科创板等）")
    s.add_argument("--max-lot-cny", type=float, default=18000.0)
    s.add_argument("--min-mcap-yi", type=float, default=200.0)
    s.add_argument("--pe-max", type=float, default=25.0)
    s.add_argument("--pb-max", type=float, default=6.0)
    s.add_argument("--min-div", type=float, default=2.5)
    s.add_argument("--min-roe", type=float, default=10.0)
    s.add_argument("--exclude-financials", action="store_true")
    s.add_argument("--limit", type=int, default=15)

    s = sub.add_parser("check", help="检测观察池是否有公司披露了新财报"); s.set_defaults(fn=cmd_check)
    s.add_argument("--codes", nargs="*")

    s = sub.add_parser("packet", help="打印单只股票的完整财报估值数据包"); s.set_defaults(fn=cmd_packet)
    s.add_argument("--code", required=True); s.add_argument("--days", type=int, default=60)

    s = sub.add_parser("remove", help="人工将指定标的移出观察池（自动备份，可 undo 回滚）"); s.set_defaults(fn=cmd_remove)
    s.add_argument("--code", required=True); s.add_argument("--reason", required=True)

    s = sub.add_parser("unfreeze", help="人工复核后解冻被财报证伪冻结的标的"); s.set_defaults(fn=cmd_unfreeze)
    s.add_argument("--code", required=True); s.add_argument("--note", required=True)

    s = sub.add_parser("undo", help="一键回滚上一次写入的 watchlist.json"); s.set_defaults(fn=cmd_undo)

    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
