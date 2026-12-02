# 巴菲特 A 股三 Agent 投资系统（Google Antigravity）

6 万元低频价值账户的 **伯克希尔式三 Agent 投资管理工作区**。架构遵循 **确定性状态文件（JSON）+ 确定性工具（FastMCP + AkShare + PyMuPDF）+ 常驻铁律（Rules）+ 三大投资流程（Skills）+ 工程级防篡改（Hooks）+ 定时调度（Automations）**。行情、红线、手数校验 100% 由确定性代码执行；选股、财报估值、动态仓位三大核心投资判断全部由 **Gemini 4 Neon (Extra High)** 大模型从第一性原理自主完成；最终下单键与真实账本确认权始终留给人工。

## 三 Agent 伯克希尔协作架构

| 角色 | 对应 Skill | 调度频率 | 核心职责 | 专属写入边界 |
| :--- | :--- | :--- | :--- | :--- |
| **Agent 1：巴菲特选股猎手** | `buffett-stock-scout` | 每周六 10:00（`Weekly Buffett Stock Scout`）或手动触发 | 全市场硬初筛（非金融优先）→ 直读多期财报与巨潮 PDF 五维尽调 → 宁缺毋滥每次入池 0–2 只（池上限 35 只） | 仅可经 `add_watchlist_candidate` 扩充 `watchlist.json` + 写 `logs/scout/` |
| **Agent 2：巴菲特财报分析师** | `buffett-earnings-valuation` | 工作日收盘触发（嵌套于 `Daily Buffett A-Share Review`）或手动触发 | 检测观察池新披露财报 → 直读多期财报包与官方 PDF 原文 → 重估内在价值、三档击球线与证伪红牌 | 仅可经 `apply_watchlist_revaluation` 更新 `watchlist.json` + 写 `logs/earnings/` |
| **Agent 3：巴菲特组合 CIO** | `daily-buffett-review` | 工作日 14:30 尾盘（`Daily Buffett A-Share Review`）或手动触发 | 14:30 尾盘净值/折价排行/红线扫描 → 结合安全边际、机会成本与现金期权自主决策仓位 → 经 `simulate_plan` 校验后输出 14:57 前挂单与 15:30 前逆回购方案并推送微信 | 只读账本与观察池，仅写 `logs/YYYY-MM-DD.md` + 推微信 |

> **人工护城河（Hook 工程拦截）**：三大 Agent 在任何定时或分析任务中都**严禁修改真实持仓账本 `data/portfolio.json`**，也禁止裸改 `data/watchlist.json`。只有你在券商实际成交或收到分红后口头确认，才通过 `record-trade` / `scripts/ledger.py` 经弹窗批准入账。

## 目录结构

```text
├── AGENTS.md                                      # 常驻巴菲特红线与铁律（always_on）
├── .agents/
│   ├── mcp_config.example.json                    # 工作区 MCP 注册配置模板（复制为 mcp_config.json 并改本机路径）
│   ├── hooks.json                                 # PreToolUse 账本与观察池保护钩子注册
│   ├── hooks/guard_portfolio.py                   # 拦截定时复盘/选股及未确认成交对账本/观察池的裸改
│   ├── rules/valuation-guardrails.md              # 银行/保险/制造业/消费/公用事业/周期差异化财报审计规则
│   └── skills/
│       ├── buffett-stock-scout/                   # Agent 1：巴菲特全市场选股扩池 SOP
│       ├── buffett-earnings-valuation/            # Agent 2：巴菲特财报第一性原理估值 SOP
│       ├── daily-buffett-review/                  # Agent 3：每日收盘复盘与动态仓位决策 SOP
│       └── record-trade/                          # 人工成交后自然语言回写账本 SOP
├── mcp_servers/
│   ├── ashare_mcp.py                              # FastMCP 服务端（14 个确定性工具）
│   ├── stock_scout.py                             # CSIndex 官方池 + 腾讯批量行情全市场硬初筛引擎
│   ├── portfolio_core.py                          # 市值、红线 headroom、除权折算、达标解锁与多笔组合校验
│   ├── buffett_valuation.py                       # 多期原始财报包提取、重估/入池审计落盘（备份+归档+回滚）
│   ├── pdf_extractor.py                           # 巨潮官方财报 PDF 下载、缓存与按行业抽页
│   └── pyproject.toml
├── scripts/
│   ├── ledger.py                                  # 人工确认成交/分红/逆回购后的账本 CLI（含 undo）
│   └── watchlist_cli.py                           # 观察池查看、初筛预览、新财报检测、移出、解冻与 undo CLI
└── data/
    ├── portfolio.example.json                     # 真实持仓账本模板（复制为 data/portfolio.json 使用）
    └── watchlist.example.json                     # 观察池与风控参数模板（复制为 data/watchlist.json 使用）
```

> 注：个人真实持仓（`data/portfolio.json`）、观察池（`data/watchlist.json`）、研报档案（`data/research/`）、运行日志（`logs/`）、密钥（`.env`）与本机 MCP 路径（`.agents/mcp_config.json`）均已在 `.gitignore` 中忽略，不会提交到仓库。

## 快速开始（Quick Start）

1. **克隆仓库并创建 Python 虚拟环境（Python >= 3.10）**：
   ```bash
   git clone https://github.com/NICERTYU/buffett-ashare-agent.git
   cd buffett-ashare-agent
   python3 -m venv mcp_servers/.venv
   mcp_servers/.venv/bin/pip install -U pip
   mcp_servers/.venv/bin/pip install -e ./mcp_servers
   ```
2. **初始化配置文件（从模板复制）**：
   ```bash
   cp .env.example .env
   cp .agents/mcp_config.example.json .agents/mcp_config.json
   cp data/portfolio.example.json data/portfolio.json
   cp data/watchlist.example.json data/watchlist.json
   ```
3. **填写个人路径与推送渠道**：
   - 编辑 `.agents/mcp_config.json`，将 `/ABSOLUTE/PATH/TO/buffett-ashare-agent` 替换为本机实际绝对路径；
   - 按需编辑 `.env`，填写飞书 / 企业微信 / 钉钉 / Server 酱 Webhook（留空则自动降级写入本地 `logs/notify-outbox.md`）；
   - 编辑 `data/portfolio.json` 填入你的初始现金与持仓，编辑 `data/watchlist.json` 配置风控参数与初始观察池。
4. **在 Google Antigravity（或支持 MCP + Skills 的 Agent 客户端）中打开本工作区**，确认 `ashare-buffett-tools` MCP 服务已加载，即可对话触发 `运行 buffett-stock-scout` 或 `运行 daily-buffett-review`。

## 14 个 MCP 工具（`ashare-buffett-tools`）
- **Agent 1（选股扩池）**：`screen_a_share_candidates`、`add_watchlist_candidate`
- **Agent 2（财报估值与 PDF）**：`detect_new_earnings`、`get_earnings_packet`、`get_earnings_pdf_excerpts`、`apply_watchlist_revaluation`
- **Agent 3（行情、仓位与组合校验）**：`check_trading_day`、`get_a_share_snapshot`、`get_latest_announcements`、`get_repo_rate`、`run_portfolio_review`、`simulate_trade`、`simulate_plan`、`send_notification`

## 日常人机协同闭环
- **每周选股扩池（Agent 1）**：每周六 10:00（`Asia/Shanghai`）由 **`Weekly Buffett Stock Scout`** 自动扫描沪深主板优质非金融白马 → 直读财报与 PDF 五维尽调 → 严选 0–2 只入池并微信推报告（也可随时说 `运行 buffett-stock-scout` 手动启动）。
- **每日 14:30 尾盘复盘与财报监听（Agent 2 + Agent 3）**：工作日 14:30（`Asia/Shanghai` 尾盘决策窗）由 **`Daily Buffett A-Share Review`** 自动检测观察池新财报并完成重估 → 扫描净值与全池内在价值折价排行 → 由 **Gemini 4 Neon (Extra High)** 自主决策尾盘挂单与 15:30 前逆回购方案 → 写 `logs/YYYY-MM-DD.md` 并推送微信简报。
- **成交或分红到账后更新账本**：在券商 App 成交后发自然语言（例：`今天 34.0 元加仓了 1 手宁波银行，帮我更新账本`），由 `scripts/ledger.py` 先 `--dry-run` 再经 Hook 弹窗人工批准写入。
- **管理观察池 / 撤销误操作**：`scripts/watchlist_cli.py show` / `remove --code ... --reason ...` / `undo`，或 `scripts/ledger.py undo`。

## 免责声明

本项目仅供个人研究、学习与工具框架参考，不构成任何形式的投资建议、证券推荐或收益承诺。A 股市场存在波动风险，所有交易决策与实盘下单均由使用者独立判断并自行承担责任。
