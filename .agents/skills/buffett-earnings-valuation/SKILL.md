---
name: buffett-earnings-valuation
description: >-
  使用 Gemini 4 Neon (Extra High) 大模型从第一性原理阅读财报数据包，完成巴菲特深度估值、证伪审计并更新
  data/watchlist.json。当 detect_new_earnings 发现观察池公司发布新财报、或用户要求"用巴菲特逻辑分析/重估某股票"时使用。
  绝不套用写死的比例公式；所有财务数字必须来自 get_earnings_packet，写入必须经 apply_watchlist_revaluation（自动备份+微信推 Diff）。
---

# 巴菲特大模型财报估值 SOP（Gemini 4 Neon · Extra High）

本技能让大模型直接扮演巴菲特研究团队阅读原始多期财报数据，从商业本质推演内在价值与安全边际——**不依赖写死的代码系数公式**。同时严格遵守“零编造数字”与“安全审计落盘”原则。

## 硬性边界
1. **所有财务、经营与行情数字必须来自 MCP 工具 `get_earnings_packet(code)` 与 `get_earnings_pdf_excerpts(code, ...)`**（近 8 期财务指标表、5 年分红史、实时估值、官方巨潮 PDF 财报原文摘录与精确页码）；报告未披露的细项直接注明“未披露”，绝不凭记忆编造。
2. **绝不直接用 `write_file`/`edit_file` 编辑 `data/watchlist.json`**，更绝不触碰 `data/portfolio.json`。写入必须调用 MCP 工具 `apply_watchlist_revaluation(...)`（自动做价格顺序校验、旧版备份、归档长文报告并微信推变更 Diff）。
3. **仅分析/试跑对比时**，不要调用写入工具（或传 `dry_run=True`）；**发现新财报自动更新**或**用户明确要求落盘**时，调用 `apply_watchlist_revaluation(..., dry_run=False, push_diff=True)`。

---

## 执行步骤

### Step 1：拉取完整原始财报包 + 巨潮官方 PDF 原文摘录
1. 调用 `get_earnings_packet(code, announcement_days=60)`，同时加载规则 `.agents/rules/valuation-guardrails.md`。
2. **调用 `get_earnings_pdf_excerpts(code, report_type="latest")`** 直读最新一期官方财报 PDF 关键页：
   - 若最新一期为简洁季报（一季报/三季报）且未披露行业核心拆项（如银行不良/关注/逾期贷款与 CET1、保险 EV/NBV/OPAT/COR、矿企分矿种产量与单位成本、消费制造业分产品毛利），**补调一次 `get_earnings_pdf_excerpts(code, report_type="semi_annual")`（或 `"annual"`）**，必要时传 `keywords=[...]` 或 `pages=[...]` 精读关键附注。
   - 在分析报告中引用 PDF 原文数据时，必须标注 **`[PDF 第 X 页]`**。
仔细通读返回的原始证据：
- `multi_period_table`（近 8 期营收、归母/扣非净利、经营现金流、净资产、商誉、EPS、BVPS、ROE/扣非ROE、ROIC、毛利率、净利率、负债率、FCF、应收/存货周转天数）
- `financial_summary`（最新 TTM 与同比变化）
- `dividend_history_5y`（近 5 年分红连续性与稳定性）
- `market_snapshot`（当前价、PE、PB、市值、TTM 股息率）
- `recent_announcements`（近 60 日公告：业绩报告、回购/减持、并购、处罚/诉讼）
- `watchlist_entry`（此前记录的击球线、护栏与原 `thesis` 证伪点）

### Step 2：巴菲特五维第一性原理深度分析（严禁机械乘系数）

逐维输出结构化推理：

1. **商业模式与护城河体检**
   - 护城河属于哪类（低成本优势 / 品牌定价权 / 客户转换成本 / 网络效应 / 区域垄断），还是**资本黑洞**（高负债 + 长期负 FCF + 靠融资续命）？
   - 对比近 6–8 期 `ROE / 扣非ROE / ROIC / 毛利率 / 净利率 / 资产负债率`：护城河是在**变宽、走平还是被侵蚀**？
2. **盈利含金量与股东盈余（Owner Earnings）**
   - 对比 `归母净利润` vs `扣非净利润`：是否存在大额非经常损益或金融资产纸面浮盈？
   - 检视 `经营活动净现金/归母净利润`、`每股经营现金流`、`每股企业/股东自由现金流`、`应收/存货周转天数`：赚到的是真金白银还是纸面利润？
   - 检视 `5 年分红史` 与公告中的 `回购注销`：管理层对小股东是否厚道？
3. **分行业核心估值锚（结合 `valuation-guardrails.md`）**
   - **银行**：PB-ROE 折扣 + 资本内生（BVPS 增厚、ROE 稳定性、息差与拨备前瞻风险，警惕外源股权融资抽血）。
   - **保险**：**严禁被 IFRS 17 股市浮亏幻觉误导**；以净资产稳步增厚、产险浮存金成本、营运利润代理（长期稳定/增长的现金分红 DPS）与 P/EV 安全垫为锚。
   - **券商**：强周期属性，绝不按牛市暴利或未兑现直投浮盈给高估值，坚持以剔除干扰后的净资产破净折价为锚。
   - **优质消费 / 制造业**：以可持续的**股东盈余 / 扣非盈利能力** + 自由现金流收益率（FCF Yield）+ 资本回报率（ROIC）定合理内在价值区间，再打 7–8 折安全边际。
   - **资源 / 能源 / 航运周期股**：**严防“周期顶低 PE、高 PB”陷阱！** 必须穿透当前商品/运价高景气，按**跨周期正常化 ROE / 正常化盈利 + 净资产 BVPS 沉淀 + 底部股息保护**估算内在价值，绝不因景气顶单年净利暴增 50% 就大幅抬高击球价。
   - **黑名单标的（如南方航空）**：检视商业模式是否发生根本逆转；若仍是高负债资本黑洞，维持 `role: "blacklist"` 与 `buy_zone: null`。
4. **逐条证伪审计（生死线）**
   - 把 `watchlist_entry.thesis` 中原本写明的每一条“主要证伪点”，结合新财报数据与近 60 日公告逐条核验。
   - 若命中核心证伪红牌（如护城河实质恶化、盈利质量崩塌、分红政策恶化、大额减持/立案/非标/高价毁灭性并购）→ 设定 `freeze_buys = true`，写明 `falsification_alert`（防止盲目接飞刀）。
5. **内在价值锚、格雷厄姆/巴菲特传统安全边际定锚与估值护栏一致性自检**
   - 给出明确的（**严守格雷厄姆/巴菲特深安全边际纪律**）：
     - **`intrinsic_value`**（巴菲特保守内在价值中枢，供 Agent 3 实时计算折价率 `discount_to_iv_pct` 驱动动态调仓减仓，必须满足 `buy_zone < intrinsic_value < sell_zone`）
     - **`buy_zone`**（左侧击球价：高确定性现金牛/银行/保险/水电/消费龙头至少低于内在价值 **`20%–22%`**；周期/重资产/高波动标的至少低于内在价值 **`22%–25%`**）
     - **`strong_buy`**（强击球价：极端恐慌深折价区，高确定性标的至少低于内在价值 **`30%–32%`**；周期/高波动标的至少低于内在价值 **`32%–35%`**，必须 `< buy_zone`）
     - **`sell_zone`**（减仓/止盈价：明显高估透支未来，必须 `> intrinsic_value`）
     - **`valuation_guard`**（`pb_max` / `pe_ttm_max` / `dividend_yield_min`）
     - **更新后的 `thesis`**（1–2 句凝练核心护城河 + 最新主要证伪点）
   - **护栏自检**：核对按当前 `BVPS` / `EPS(TTM)` / `DPS(TTM)` 在 `buy_zone` 与 `strong_buy` 处是否能通过你设的 `valuation_guard`；若刻意设更严苛的“双保险”（例如要求未来分红继续增长或更深折价才放行），在报告中明确写出原因。

### Step 3：校验落盘与微信推送
调用 `apply_watchlist_revaluation(...)`：
- 将你推演出的 `intrinsic_value`、`buy_zone`、`strong_buy`、`sell_zone`、`valuation_guard`、`thesis`、`freeze_buys`、`falsification_alert` 以及完整的 Markdown 分析报告（`analysis_markdown`）交给工具；
- 工具会自动校验逻辑合法性、备份旧版 `watchlist.json` 至 `data/backups/`、写入新版本、将完整研报归档到 `logs/earnings/` 与 `data/research/`，并推送精简变更 Diff 到微信。
