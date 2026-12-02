---
name: record-trade
description: >-
  用户在券商 App 实际成交后，用自然语言要求更新持仓账本时使用（例："今天 28.4 元加仓了 1 手中国太保，帮我更新 portfolio"、
  "逆回购到期续作了 7 天"、"宁波银行分红到账 312 元"）。通过 scripts/ledger.py 确定性地重算成本价、可用现金并写入 data/portfolio.json。
---

# 成交回写账本

只有用户**明确说明已经成交**时才执行；用户只是在问"要不要买"时，改用 `simulate_trade` 回答，不碰账本。
定时任务/复盘任务中禁止使用本 skill。

## 步骤
1. **解析成交要素**：代码（名称 → 以 `data/portfolio.json` / `data/watchlist.json` 中的代码为准）、方向、成交价、手数、
   日期（默认今天）、券商实际费用（用户提供才填 `--fee`）。任何要素不明确 → 先追问，不要猜。
2. **先 dry-run**（只读，不会被拦截）：
   ```bash
   mcp_servers/.venv/bin/python scripts/ledger.py trade --code 601601 --side buy --price 28.40 --lots 1 --dry-run
   ```
   把交易前/后的现金、持股、成本价展示给用户。脚本报"可用现金不足/持仓不足/非整手"时停止并说明。
3. **正式写入**（去掉 `--dry-run`）。hook 会弹出人工审批，用户批准后才执行：
   ```bash
   mcp_servers/.venv/bin/python scripts/ledger.py trade --code 601601 --side buy --price 28.40 --lots 1
   ```
4. **复核红线**：调用 MCP `run_portfolio_review()`（或交易时段外用最新收盘价），向用户报告新的
   大金融占比、单只占比、保险合计、现金+逆回购占比；若有 breach 明确提示。
5. 回复用户：成交记录、新成本价、可用现金、备份文件名（`data/backups/…`），以及如需撤销可运行 `scripts/ledger.py undo`。

## 其他账本事件
| 事件 | 命令 |
| --- | --- |
| 逆回购到期回款 | `scripts/ledger.py repo-mature --maturity 2026-12-04 --interest 5.20` |
| 逆回购续作 | `scripts/ledger.py repo-roll --maturity 2026-12-04 --new-maturity 2026-12-11 --rate 1.85 --interest 5.20` |
| 新买逆回购 | `scripts/ledger.py repo-open --amount 10000 --maturity 2026-12-11 --rate 1.9` |
| 分红到账 / 入金 / 出金 | `scripts/ledger.py cash --adjust 312.5 --note "宁波银行分红到账"` |
| 按券商实际成本校对 | `scripts/ledger.py set-cost --item 601601=30.00 --item 002142=25.00 --note "按券商实际成本价校对"` |
| 撤销上一次写入 | `scripts/ledger.py undo` |

禁止用文件编辑工具直接改 `data/portfolio.json`。
