---
name: daily-buffett-review
description: >-
  每日 A 股收盘复盘与仓位决策标准流程。当用户要求"运行/执行 daily-buffett-review"、"今日复盘"、
  "收盘检查持仓/击球点"，或定时任务消息包含【定时复盘】时使用。按固定流水线读取账本、拉取 MCP 行情、
  重算仓位、击球与证伪扫描、计算手数，写入 logs/YYYY-MM-DD.md 并推送手机简报。只写日志与发通知，绝不修改账本。
---

# 每日巴菲特复盘 SOP

严格按以下 6 步顺序执行，每一步失败都按"异常处理"中止，不跳步、不即兴发挥。
工作区根目录即本项目根目录；所有相对路径以此为准。

## 硬性边界（先读）
- 允许写：`logs/YYYY-MM-DD.md`（以及调用 `send_notification`）。
- `data/watchlist.json`：**仅允许**在发现新财报时由大模型按 `buffett-earnings-valuation` skill 深度分析后，通过 MCP 工具 `apply_watchlist_revaluation` 审计落盘（自动备份 + 归档研报 + 微信推 Diff）；禁止用文件编辑工具裸改。
- `data/portfolio.json`：**绝对禁止修改**（hook 会硬拦截；持仓分红除息日仅在日志与微信中提醒，等用户确认到账后再记账）。
- 所有数字原样引用 MCP 返回值，不要自己重新计算占比或手数。

## Step 1 读取状态 + 交易日检查
1. 读取 `data/portfolio.json` 与 `data/watchlist.json`（用文件读取工具，确认 JSON 能解析）。
2. 调用 `check_trading_day()`。
   - `is_trading_day=false`：写一行日志 `logs/YYYY-MM-DD.md`："休市日，未执行评估。下一交易日 X"。
     若 `repo_due_soon` 非空（逆回购 3 日内到期）仍需推送提醒；否则**不推送**，结束。
   - `actionable_window=false`（交易日 `14:25` 前早盘/午盘初，`trading_window="intraday_early"`）：在日志顶部标注"盘中早段数据，仅供参考"，并在结论中禁止给出挂单建议。
   - `trading_window="tail_session"`（交易日 **`14:25–15:00` 尾盘实盘决策窗**，对应每日 `14:30` 定时复盘）：**允许正式执行全套估值决策与仓位方案**，在日志顶部注明“尾盘实盘复盘（14:57 尾盘集合竞价前挂单参考，国债逆回购 15:30 前可操作）”。
   - `trading_window="post_close"`（`15:00` 收盘后）：正常执行收盘复盘。

## Step 2 新财报检测 + 大模型巴菲特重估 + 拉取行情数据
1. **先调用 `detect_new_earnings()`**：
   - 自动扫描观察池 20 只标的是否披露了更新报告期的财报（季报/中报/年报）。
   - **若 `new_report_count > 0`**：对 `new_reports[]` 中的每一只标的，严格加载并执行 `buffett-earnings-valuation` skill：
     1. 调用 `get_earnings_packet(code)` 拉取完整多期财务数据包与近 60 日公告，并调用 `get_earnings_pdf_excerpts(code, report_type="latest")`（必要时补读 `semi_annual`/`annual`）直读官方财报 PDF 核心经营与附注页；
     2. 由大模型按巴菲特第一性原理独立完成护城河、股东盈余、周期定位、证伪审计与击球价重估（不套写死公式）；
     3. 调用 `apply_watchlist_revaluation(..., push_diff=True)` 自动备份并写入 `data/watchlist.json`、归档完整研报至 `logs/earnings/` 与 `data/research/`，并推送变更 Diff 到微信。
   - 若 `new_report_count == 0`：无新财报，直接进入下一步。
2. 再调用 `run_portfolio_review()`——它会使用最新的 `watchlist.json` 与 `portfolio.json`，拉取全部持仓+观察池行情（收盘价、PE(TTM)、PB、股息率、涨跌幅、除权检测、板块资金自动解锁状态、持仓今日分红除息提醒）、重算仓位、红线校验、击球判定和手数计算。
3. 若返回 `ok=false`、`data_complete=false` 或 `data_stale=true` → 跳到"异常处理"。
4. 对**所有持仓股 + 本次 signal≠hold 的观察股 + 本次有新财报更新的标的**逐只调用 `get_latest_announcements(code, days=3)`。

## Step 3 重算仓位（直接取 `run_portfolio_review` 的 `status`）
记录：总资产、各持仓市值/占比/浮盈、大金融占比、保险占比、现金+逆回购占比、`breaches` 列表。

## Step 4 击球与证伪扫描
1. **持仓证伪强制卖出审查（Priority 0，最高优先级）**：检查 `falsification_exits[]` 及 `signals[]` 中 `signal == "falsification_sell_review"`（或持仓近 3 日公告命中核心证伪红牌）。只要**已持仓标的**命中基本面证伪，严禁只说“冻结买入”就草草了事，必须在 Step 5 强制给出明确卖出裁决。
2. 击球与高估减仓：读取 `signals[]`，每只标的的 `signal`（falsification_sell_review / strong_buy / buy / sell / near_buy / hold / no_data）与 `action`。
   - 若 `ex_rights_today=true` 或 `zone_adjust_factor≠1`，在日志写明"击球线已按除权折算"。
3. 公告证伪：检查公告返回的 `risk_flags`，并阅读标题判断是否命中核心证伪信号
   （不良率骤升、大额减持、立案/处罚、业绩预亏/变脸、毛利率大幅下滑、分红政策恶化）。
   - 命中且涉及财报数据时，加载规则 `valuation-guardrails` 做细分审计。
   - **未持仓观察股**命中证伪：撤销买入建议，标记"证伪待核实"；**已持仓股**命中证伪：直接升级进入 Step 5 的 `falsification_sell_review` 强制卖出裁决。

## Step 5 Gemini 4 Neon (Extra High) 巴菲特内在价值折价驱动仓位管理（方案 B：自由配仓 + 软警戒）
代码工具只提供客观事实（`falsification_exits` 持仓证伪审查、`valuation_ranking` 全池相对内在价值折价率排行、`rebalance_watches` 折价收窄持仓、`advisories` 行业/单只软警戒、`status.headroom` 硬现金可用额、`candidates[]` 触发标的与 `max_feasible_buy_lots` / `max_feasible_sell_lots` 硬上限），**大金融 55% / 保险 32% / 单只 30% 不再硬拦，仅保留 10% 现金硬底线与物理交易规则；买哪只、买几手、是否突破软警戒集中下注、是否随折价收窄阶梯减仓或高换低调仓，全部由你（Gemini 4 Neon Extra High）按“低于内在价值的程度”自主决策**：

0. **持仓证伪强制卖出裁决（Priority 0，高于一切买入与调仓）**：
   - 当 `falsification_exits` 非空，或持仓近 3 日公告命中核心证伪红牌时，你必须结合 `get_earnings_packet` / `get_earnings_pdf_excerpts` 或公告原文，从第一性原理做出**二元性质裁决**：
     - **A. 护城河永久破坏 / 诚信污点 / 资本结构不可逆恶化**（如造假立案、核心资产质量失控、商业模式塌陷、分红实质毁约）→ **果断给出减仓或一次性清仓方案**（严禁因“目前账面浮亏”而不舍得卖），调用 `simulate_plan` 校验卖出含费净回款、已实现盈亏与交易后占比，并在日志与微信中明确给出挂单手数与参考价格区间；
     - **B. 非核心/一次性会计扰动或误判**（如 IFRS 17 股市浮亏幻觉、不伤主业的一次性损益）→ 必须书面写明**为何不是永久性证伪**、明确给出“暂不卖出，维持持有”，并提示人工复核后通过 `scripts/watchlist_cli.py unfreeze --code <代码> --note "..."` 解冻。
   - 严禁回避裁决；微信推送标题必须带 **`⚠️ 持仓证伪审查`** 醒目标记。
1. **现金硬底线优先（`breaches` 非空）**：现金 + 逆回购低于 `10%` 时严禁任何买入；软警戒（`advisories` 如大金融 > 55%、保险 > 32%、单只 > 30%）**不禁止买入**，但你必须在决策理由中正面说明为何该标的的折价深度与确定性足以覆盖集中度/相关性风险。
2. **内在价值折价驱动动态配仓与加减仓**：
   - 通览 `valuation_ranking`（全观察池从“相对内在价值折价最深”到“溢价最高”排序），先排除证伪红牌标的与受板块权限锁定标的；
   - **越低估越敢下重手**：对照 `discount_to_iv_pct`（低于内在价值百分比）、股息率与护城河确定性，深度折价（如跌入 `strong_buy`、折价 ≥ 20%–30%）时可自主分配更多手数（`1 ~ max_feasible_buy_lots`），无需受限于写死的行业硬顶；同时兼顾现金期权价值，为未来更大恐慌或非金融极品白马预留弹药；
   - **随折价收窄阶梯减仓 / 跨股高换低调仓**：当已持仓标的进入 `rebalance_watches`（折价收窄至 `≤ 10%`，安全边际变薄）或触及 `sell_zone`（溢价高估）时，结合全池折价排行决定：
     - **继续持股吃息**：若仍属顶级复利机器且无显著更优机会，无需为小幅波动减仓（守住低换手纪律）；
     - **阶梯减仓落袋**：若已接近或高于内在价值、分红吸引力下降，可自主分批卖出部分手数增厚现金；
     - **高换低调仓（先卖后买）**：若观察池存在同等及以上护城河、且相对内在价值折价显著更深（建议折价率剪刀差 ≥ `15` 个百分点，扣除往返交易成本后优势明显）的击球标的，可用 `simulate_plan` 串联校验“先卖折价收窄持仓、后买深度折价标的”的换仓方案。
3. **强制确定性方案校验（`simulate_plan`）**：
   - 你提出的任何单笔或多笔组合方案（加仓、阶梯减仓、高换低调仓），**必须调用 `simulate_plan(orders)` 并确认 `feasible=true`**！
   - 若 `feasible=false`（触及现金 < 10%、可用现金不足、未开通板块或证伪冻结），调整方案直到 `feasible=true`；若返回 `advisories`（软警戒提示），必须在复盘日志与微信简报中如实披露交易后占比及集中下注理由；最终报告必须原样引用 `simulate_plan` 返回的含费资金与交易后各项占比。
4. **逆回购流动性管理**：`status.reverse_repo[]` 中 `due_within_3d=true` 或 `due_today=true` 时调用 `get_repo_rate()`，统筹到期资金优先分配给高确定性折价击球方案还是按 GC001/GC007、R-001/R-007 利率滚动续作。
5. **低换手纪律**：若无标的触及击球/减仓线、无证伪红牌且持仓折价/机会成本无需调仓，结论必须是 **"今日无操作，继续持股吃息"**（即使某持仓进入 `rebalance_watches`，若评估后决定继续持股吃息也须简明交代折价对比理由）。

## Step 6 落盘与推送
1. 按 [log_template.md](resources/log_template.md) 写入 `logs/YYYY-MM-DD.md`（同日重复运行则覆盖）。
2. 调用 `send_notification(title, markdown_body)`：
   - title：`巴菲特复盘 MM-DD｜<一句话结论>`（例：`巴菲特复盘 11-27｜今日无操作，继续持股吃息`）。
   - body ≤ 600 字：结论、需要动手的挂单（代码/方向/手数/价格区间/所需资金）、红线状态一行、证伪提醒、逆回购提醒。
3. 若推送返回 `sent=false`，在日志末尾追加"推送失败：<原因>"，不要重试超过 1 次。
4. 最后在对话中输出与推送相同的精简结论。

## 异常处理（任何一步）
- 行情工具报错 / 超时 / `data_complete=false` / `data_stale=true`：
  日志写 `⚠️ 数据异常，已中止评估：<错误原文>`，推送标题 `巴菲特复盘 MM-DD｜⚠️ 数据异常，今日不评估`，结束。
- 禁止用网页搜索、记忆或估算替代缺失行情。
