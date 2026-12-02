<div align="center">

# 🏛️ 巴菲特 A 股三 Agent 投资系统

**Berkshire-Style 3-Agent A-Share Value Investing Workspace for Google Antigravity**

**简体中文** | [English](README_EN.md)

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![FastMCP](https://img.shields.io/badge/FastMCP-14%20Tools-0F766E?style=flat-square)](mcp_servers/ashare_mcp.py)
[![Data](https://img.shields.io/badge/Data-AkShare%20%2B%20CNINFO%20PDF-1D4ED8?style=flat-square)](mcp_servers/pyproject.toml)
[![Guardrail](https://img.shields.io/badge/Ledger%20Guard-PreToolUse%20Hook-B45309?style=flat-square)](.agents/hooks/guard_portfolio.py)
[![Human-in-the-Loop](https://img.shields.io/badge/Execution-Human--in--the--Loop-4F46E5?style=flat-square)](#guardrails)

**确定性代码守红线 · 大模型做第一性原理估值 · 人类握紧最终下单键**

[核心理念](#core-design) · [系统架构](#architecture) · [三 Agent 协作](#agents) · [风控护城河](#guardrails) · [MCP 工具](#mcp-tools) · [目录结构](#structure) · [快速开始](#quick-start) · [日常协同](#workflow) · [更新计划](#roadmap)

</div>

---

**伯克希尔式三 Agent 投资管理工作区**。整体遵循 **确定性状态文件（JSON）+ 确定性工具（FastMCP + AkShare + PyMuPDF）+ 常驻铁律（Rules）+ 标准化流程（Skills）+ 工程级防篡改（Hooks）+ 定时调度（Automations）**。

行情、除权折算、红线核算与手数校验 **100% 由确定性代码执行**；选股尽调、财报内在价值重估与动态仓位权衡全部由 **Gemini 4 Neon (Extra High)** 大模型从第一性原理自主完成；最终下单权与真实账本写入权始终留给人工。

---

<a id="core-design"></a>

## ✨ 核心设计理念

| 设计支柱 | 实现机制 | 解决的核心痛点 |
| :--- | :--- | :--- |
| **算术归代码，判断归模型** | 14 个确定性 FastMCP 工具承担行情、估值、费用、仓位与红线核算；大模型专注护城河、商业模式与安全边际推理 | 杜绝大模型幻觉编造股价/财务数字，也避免用僵硬的写死倍数公式套用不同行业 |
| **直读官方财报 PDF 原文** | 自动从巨潮资讯网（CNINFO）拉取最新定期报告 PDF 并按行业关键词抽页，配合近 8 期财务表与 5 年分红史交叉核验 | 避免被二手摘要或 IFRS 17 纸面浮亏误导，每项关键论据均可追溯至 PDF 页码 |
| **内在价值折价驱动配仓** | 守住 ≥ 10% 现金恐慌底仓与交易硬规则，将行业/单只上限转为软警戒，按全池相对内在价值折价深度动态加减仓与换仓 | 既防止满仓踏空恐慌期，又不在真正深度折价的极品护城河标的上被机械上限束缚 |
| **工程级人工护城河** | `PreToolUse` Hook（`guard_portfolio.py`）在工具层硬拦截定时/分析任务对真实账本与观察池的裸改 | 彻底隔离「AI 研究建议」与「真实资金账本」，每笔写入均有自动备份与一键 `undo` |

---

<a id="architecture"></a>

## 🏗️ 系统架构

```mermaid
flowchart TB
    subgraph Sources["官方数据源与行情层"]
        S1["CSIndex 官方指数池 & 腾讯批量行情"]
        S2["AkShare 财务指标 / 历史分红 / 国债逆回购"]
        S3["巨潮资讯网 CNINFO 公告 & 官方财报 PDF"]
    end

    subgraph MCP["FastMCP 确定性工具层（ashare-buffett-tools · 14 Tools）"]
        M1["选股硬初筛与入池审计（2 Tools）"]
        M2["财报监听 / 财务包 / PDF 抽页 / 重估落盘（4 Tools）"]
        M3["尾盘复盘 / 组合模拟 / 行情公告 / 推送（8 Tools）"]
    end

    subgraph Agents["三 Agent 协作层（Gemini 4 Neon Extra High）"]
        A1["Agent 1 · 巴菲特选股猎手（buffett-stock-scout）"]
        A2["Agent 2 · 巴菲特财报分析师（buffett-earnings-valuation）"]
        A3["Agent 3 · 巴菲特组合 CIO（daily-buffett-review）"]
    end

    subgraph State["唯一状态源与研报归档"]
        W[("data/watchlist.json 观察池")]
        P[("data/portfolio.json 真实账本")]
        L["logs/ & data/research/ 日志与研报"]
    end

    subgraph Human["人工护城河与消息推送"]
        N["手机简报：飞书 / 企微 / 钉钉 / Server 酱"]
        H["PreToolUse Hook 拦截 → 券商实盘成交 → ledger.py 审批入账"]
    end

    S1 & S2 & S3 --> MCP
    M1 <--> A1
    M2 <--> A2
    M3 <--> A3

    A1 -- "审计入池 + 自动备份" --> W
    A2 -- "财报重估 + 推 Diff" --> W
    W -. "只读" .-> A3
    P -. "只读" .-> A1 & A2 & A3

    A1 & A2 & A3 --> L
    A1 & A2 & A3 --> N
    N --> H
    H -- "人工批准后写入" --> P
```

---

<a id="agents"></a>

## 🤖 三 Agent 伯克希尔协作体系

| 角色 | 对应 Skill | 触发方式 / 推荐调度 | 核心流水线 | 专属写入边界 |
| :--- | :--- | :--- | :--- | :--- |
| **Agent 1：巴菲特选股猎手** | [`buffett-stock-scout`](.agents/skills/buffett-stock-scout/SKILL.md) | 每周六 10:00（`Weekly Buffett Stock Scout`）或手动触发 | 全市场硬初筛（非金融优先）→ 精选 3–5 只直读 8 期财报与巨潮 PDF 五维尽调 → 宁缺毋滥每次入池 0–2 只（池上限 35 只） | 仅经 `add_watchlist_candidate` 扩充 `watchlist.json` + 归档 `logs/scout/` 与 `data/research/` |
| **Agent 2：巴菲特财报分析师** | [`buffett-earnings-valuation`](.agents/skills/buffett-earnings-valuation/SKILL.md) | 嵌套于每日复盘自动检测，或随时指定个股触发 | `detect_new_earnings` 发现新季报/中报/年报 → 直读多期财报包与官方 PDF 原文 → 重估内在价值、三档击球线与证伪红牌 | 仅经 `apply_watchlist_revaluation` 更新 `watchlist.json` + 归档 `logs/earnings/` 与 `data/research/` |
| **Agent 3：巴菲特组合 CIO** | [`daily-buffett-review`](.agents/skills/daily-buffett-review/SKILL.md) | 工作日 14:30 尾盘（`Daily Buffett A-Share Review`）或手动触发 | 尾盘净值/折价排行/红线与公告扫描 → 结合安全边际、机会成本与现金期权决策仓位 → 经 `simulate_plan` 校验后输出 14:57 前挂单与 15:30 前逆回购方案 | 只读账本与观察池；仅写 `logs/YYYY-MM-DD.md` + 推送手机简报 |
| **辅助：成交记账助手** | [`record-trade`](.agents/skills/record-trade/SKILL.md) | 券商实际成交或分红到账后口头触发 | 自然语言解析成交要素 → `scripts/ledger.py --dry-run` 预演 → 弹窗人工批准后重算成本价与现金并自动备份 | 仅经人工批准写入 `data/portfolio.json` |

> [!IMPORTANT]
> **Hook 工程级账本隔离**：[`guard_portfolio.py`](.agents/hooks/guard_portfolio.py) 通过 `PreToolUse` 钩子自动拦截任何定时任务或未经实盘确认的写入操作——三大 Agent 绝对无法改写 `data/portfolio.json`，也无法用文件编辑工具裸改 `data/watchlist.json`。

---

<a id="guardrails"></a>

## 🛡️ 风控护城河：硬底线 vs 软警戒

### 1. 硬底线（代码级拦截，绝不突破）
- **恐慌底仓现金红线**：现金 + 国债逆回购占比必须 **≥ 10%**（低于 10% 禁止一切买入；10%–15% 为舒适缓冲带）。
- **物理交易与费用精度**：强制 100 股（1 手）整数倍、逐笔按真实佣金/最低 5 元/印花税/过户费校验 `cash_available`（未到期逆回购不可动用）。
- **板块权限与资产达标自动解锁**：创业板（`< 10 万`）、科创板 / 北交所 / 港股通（`< 50 万`）在总资产未达标时自动拦截；总资产跨过门槛或登记 `enabled_boards` 后自动解锁并提醒核对券商端权限。
- **除权除息防误报**：自动拉取 `zones_basis_date` 之后的分红送转，动态折算有效击球线，避免把除息跌价误判为击球信号。
- **持仓证伪最高优先级审查**：已持仓标的命中财报/公告证伪红牌时自动弹出 `falsification_sell_review`，强制直读原文裁决减仓/清仓或书面说明暂不卖出理由，绝不因浮亏死扛。

### 2. 软警戒与动态配仓（内在价值折价驱动）
- **软警戒提示（`advisories`）**：大金融 `55%`、保险合计 `32%`、单只持仓 `30%` 设为软警戒而非死上限；当极深护城河标的相对内在价值（`intrinsic_value`）大幅折价时，允许 CIO 集中下注，但必须在日志与推送中书面论证折价深度与行业相关性风险。
- **折价排行与高换低调仓**：每日输出全观察池相对内在价值折价率排行（`discount_to_iv_pct`）与折价收窄持仓（`≤ 10%`），支持阶梯减仓或「先卖后买」跨股换仓，所有组合方案均须通过 `simulate_plan` 串联校验后才可输出。

---

<a id="mcp-tools"></a>

## 🧰 14 个确定性 MCP 工具

服务端 [`mcp_servers/ashare_mcp.py`](mcp_servers/ashare_mcp.py) 注册为 `ashare-buffett-tools`，全量工具均可在 MCP 客户端中直接调用：

| 归属 | 工具名 | 功能说明 |
| :--- | :--- | :--- |
| **Agent 1 · 选股** | `screen_a_share_candidates` | 基于 CSIndex 官方成分池与腾讯批量行情做确定性硬初筛（零记忆编造代码） |
| **Agent 1 · 选股** | `add_watchlist_candidate` | 校验容量上限/黑名单/价格顺序后将新标的写入观察池，自动备份、归档研报并推送报告 |
| **Agent 2 · 财报** | `detect_new_earnings` | 扫描观察池公司是否披露更新报告期财报（只读检测） |
| **Agent 2 · 财报** | `get_earnings_packet` | 拉取单股近 8 期财务指标、5 年分红史、实时估值、近 60 日巨潮公告与当前基准 |
| **Agent 2 · 财报** | `get_earnings_pdf_excerpts` | 下载/缓存巨潮官方季报/中报/年报 PDF 并按行业关键词精准抽页 |
| **Agent 2 · 财报** | `apply_watchlist_revaluation` | 校验重估结果后原子更新 `watchlist.json`，自动备份、归档研报并推送变更 Diff |
| **Agent 3 · 复盘** | `check_trading_day` | 判定北京时间交易日、尾盘/收盘窗口状态及 3 日内到期逆回购 |
| **Agent 3 · 复盘** | `get_a_share_snapshot` | 拉取多股实时/收盘价、PE(TTM)、PB、股息率及除权除息折算因子 |
| **Agent 3 · 复盘** | `get_latest_announcements` | 拉取近 N 日巨潮资讯网公告并自动扫描巴菲特核心证伪关键词 |
| **Agent 3 · 复盘** | `get_repo_rate` | 拉取沪深国债逆回购（GC001/GC007、R-001/R-007）实时年化利率 |
| **Agent 3 · 复盘** | `run_portfolio_review` | 一次性完成净值重算、红线 headroom、全池折价排行、证伪审查与手数上限计算 |
| **Agent 3 · 复盘** | `simulate_trade` | 单笔买卖模拟，精确校验含费现金、整手、板块权限、证伪冻结与各项占比 |
| **Agent 3 · 复盘** | `simulate_plan` | 多笔组合方案（同时加仓 / 减仓 / 高换低调仓）顺序模拟与全红线校验 |
| **通用 · 通知** | `send_notification` | 自动识别飞书 / 企业微信 / 钉钉 / Server 酱推送；未配置时降级写入 `logs/notify-outbox.md` |

---

<a id="structure"></a>

## 📁 目录结构

```text
buffett-ashare-agent/
├── AGENTS.md                                      # 常驻巴菲特红线与铁律（always_on）
├── .env.example                                   # 手机推送 Webhook 环境变量模板
├── .agents/
│   ├── mcp_config.example.json                    # 工作区 MCP 注册配置模板
│   ├── hooks.json                                 # PreToolUse 账本与观察池保护钩子配置
│   ├── hooks/guard_portfolio.py                   # 工程级账本/观察池写入拦截脚本
│   ├── rules/valuation-guardrails.md              # 银行/保险/制造/消费/公用事业/周期差异化审计规则
│   └── skills/
│       ├── buffett-stock-scout/                   # Agent 1：全市场选股扩池 SOP
│       ├── buffett-earnings-valuation/            # Agent 2：财报第一性原理估值 SOP
│       ├── daily-buffett-review/                  # Agent 3：每日尾盘/收盘复盘 SOP + 日志模板
│       └── record-trade/                          # 人工实盘成交回写账本 SOP
├── mcp_servers/
│   ├── ashare_mcp.py                              # FastMCP 服务端入口（14 个工具）
│   ├── stock_scout.py                             # CSIndex 成分池 + 腾讯批量行情初筛引擎
│   ├── portfolio_core.py                          # 市值、红线、除权折算、自动解锁与多笔校验核心
│   ├── buffett_valuation.py                       # 财报包提取、原子写入、备份与审计落盘
│   ├── pdf_extractor.py                           # 巨潮官方财报 PDF 下载、缓存与按行业抽页
│   └── pyproject.toml                             # Python 依赖清单（akshare / fastmcp / pymupdf / pandas）
├── scripts/
│   ├── ledger.py                                  # 人工成交/分红/逆回购/校对成本/回滚 CLI
│   └── watchlist_cli.py                           # 观察池查看/初筛/新财报检测/移出/解冻/回滚 CLI
└── data/
    ├── portfolio.example.json                     # 真实持仓账本格式模板
    └── watchlist.example.json                     # 观察池与风控参数格式模板
```

> [!NOTE]
> **隐私与状态隔离**：真实持仓（`data/portfolio.json`）、个人观察池（`data/watchlist.json`）、研报档案（`data/research/`）、运行日志（`logs/`）、本地缓存（`data/cache/`）、自动备份（`data/backups/`）、密钥（`.env`）与本机路径配置（`.agents/mcp_config.json`）均已在 `.gitignore` 中忽略，不会误提交至 Git 仓库。

---

<a id="quick-start"></a>

## 🚀 快速开始

### 1. 克隆仓库并安装 Python 依赖（Python >= 3.10）

```bash
git clone https://github.com/NICERTYU/buffett-ashare-agent.git
cd buffett-ashare-agent

python3 -m venv mcp_servers/.venv
mcp_servers/.venv/bin/pip install -U pip
mcp_servers/.venv/bin/pip install -e ./mcp_servers
```

### 2. 从模板初始化本地配置

```bash
cp .env.example .env
cp .agents/mcp_config.example.json .agents/mcp_config.json
cp data/portfolio.example.json data/portfolio.json
cp data/watchlist.example.json data/watchlist.json
```

### 3. 填入你的路径、账本与通知渠道

1. **配置 MCP 路径**：编辑 `.agents/mcp_config.json`，将 `/ABSOLUTE/PATH/TO/buffett-ashare-agent` 替换为本机绝对路径。
2. **配置初始账本与观察池**：编辑 `data/portfolio.json`（填入可用现金、逆回购与现有持仓）和 `data/watchlist.json`（配置风控阈值与初始跟踪标的）。
3. **配置手机推送（可选）**：编辑 `.env` 填入 `WEBHOOK_URL`（自动识别飞书 / 企业微信 / 钉钉 / Server 酱）；留空时默认将简报写入本地 `logs/notify-outbox.md`。

### 4. 启动使用

在 **Google Antigravity**（或其他支持 MCP + Skills + Hooks 的 Agent 工作区）中打开本项目目录，确认 `ashare-buffett-tools` 加载正常后，即可直接对话触发：

- `运行 buffett-stock-scout` —— 执行全市场初筛与深度尽调扩充观察池
- `运行 daily-buffett-review` —— 执行财报检测、净值重算与当日复盘决策
- `用巴菲特逻辑分析 600900` —— 拉取 8 期财报与官方 PDF 做单股深度估值

---

<a id="workflow"></a>

## 🔄 日常人机协同与 CLI

### 推荐自动化节律（Asia/Shanghai）
- **每周六 10:00（Agent 1）**：运行 `Weekly Buffett Stock Scout`，扫描优质非金融白马并严选 0–2 只入池。
- **工作日 14:30（Agent 2 + Agent 3）**：运行 `Daily Buffett A-Share Review`，先检测并重估新财报，再在尾盘实盘窗口输出 14:57 前挂单与 15:30 前国债逆回购方案，并推送手机简报。
- **成交后自然语言记账**：券商实盘成交后直接发送如 `今天 28.4 元加仓了 1 手中国太保，帮我更新账本`，由 `record-trade` Skill 预演并经 Hook 弹窗批准落盘。

### 常用本地管理命令

```bash
# 查看当前账本概览 / 撤销上一次账本写入
mcp_servers/.venv/bin/python scripts/ledger.py show
mcp_servers/.venv/bin/python scripts/ledger.py undo

# 查看观察池与击球线 / 预览初筛名单 / 检测新财报
mcp_servers/.venv/bin/python scripts/watchlist_cli.py show
mcp_servers/.venv/bin/python scripts/watchlist_cli.py scout-screen
mcp_servers/.venv/bin/python scripts/watchlist_cli.py check

# 移出标的 / 人工复核后解冻证伪标记 / 回滚上一次观察池变更
mcp_servers/.venv/bin/python scripts/watchlist_cli.py remove --code 600000 --reason "移出理由"
mcp_servers/.venv/bin/python scripts/watchlist_cli.py unfreeze --code 600000 --note "复核属一次性会计波动"
mcp_servers/.venv/bin/python scripts/watchlist_cli.py undo
```

---

<a id="roadmap"></a>

## 🗺️ 后续更新计划（Roadmap）

| 模块 | 状态 | 规划方向 |
| :--- | :---: | :--- |
| **多 Agent 交互协作** | 🚧 规划中 | 从当前的定时串行流水线升级为多 Agent 实时交互与交叉质询：支持选股猎手、财报分析师、组合 CIO 与风控/反方审查角色就标的护城河、证伪风险与仓位配置展开多轮结构化辩论，留存完整决策依据链路。 |
| **Web Finance 工作台** | 🚧 规划中 | 构建可视化 Web 金融投资工作台：一站式集成账户净值与仓位总览、全观察池相对内在价值折价排行、三档击球雷达、官方财报与研报归档浏览、多 Agent 交互过程回放，以及可视化 `simulate_plan` 调仓试算与人工成交入账面板。 |

---

## ⚠️ 免责声明

> [!WARNING]
> 本项目仅供个人研究、学习与 Agent 工程框架参考，**不构成任何形式的投资建议、证券推荐或收益承诺**。A 股市场存在波动与本金亏损风险，所有投资判断与实盘下单操作均应由使用者独立决策并自行承担全部责任。

---

## 📬 联系方式

如有建议、交流或合作意向，欢迎通过邮箱联系：[807487464@qq.com](mailto:807487464@qq.com)
