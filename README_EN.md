<div align="center">

# 🏛️ Buffett A-Share 3-Agent Investment System

**Berkshire-Style 3-Agent A-Share Value Investing Workspace for Google Antigravity**

[简体中文](README.md) | **English**

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![FastMCP](https://img.shields.io/badge/FastMCP-14%20Tools-0F766E?style=flat-square)](mcp_servers/ashare_mcp.py)
[![Data](https://img.shields.io/badge/Data-AkShare%20%2B%20CNINFO%20PDF-1D4ED8?style=flat-square)](mcp_servers/pyproject.toml)
[![Guardrail](https://img.shields.io/badge/Ledger%20Guard-PreToolUse%20Hook-B45309?style=flat-square)](.agents/hooks/guard_portfolio.py)
[![Human-in-the-Loop](https://img.shields.io/badge/Execution-Human--in--the--Loop-4F46E5?style=flat-square)](#guardrails)

**Deterministic Code Enforces the Guardrails · LLMs Perform First-Principles Valuation · Humans Hold the Order Key**

[Design Philosophy](#core-design) · [Architecture](#architecture) · [3-Agent Workflow](#agents) · [Risk Guardrails](#guardrails) · [MCP Tools](#mcp-tools) · [Structure](#structure) · [Quick Start](#quick-start) · [Daily CLI](#workflow) · [Roadmap](#roadmap)

</div>

---

A **Berkshire-style 3-Agent A-share portfolio management workspace**. The architecture combines **deterministic state files (JSON)** + **deterministic tools (FastMCP + AkShare + PyMuPDF)** + **always-on guardrails (Rules)** + **standardized investment SOPs (Skills)** + **engineering-level tamper protection (Hooks)** + **scheduled automations (Automations)**.

Market quotes, ex-rights/dividend adjustments, fee calculations, risk limits, and lot sizing are **100% executed by deterministic Python code**. Stock scouting, earnings-driven intrinsic valuation, and dynamic portfolio sizing are performed from first principles by **Gemini 4 Neon (Extra High)**. Final broker execution and real ledger writes always remain strictly human-approved.

---

<a id="core-design"></a>

## ✨ Design Philosophy

| Pillar | Mechanism | Problem Solved |
| :--- | :--- | :--- |
| **Math in Code, Judgment in LLMs** | 14 deterministic FastMCP tools handle quotes, valuation metrics, trading fees, sizing, and limit checks; the LLM focuses purely on moats, business quality, and margin of safety | Eliminates LLM price/financial hallucinations while avoiding rigid hardcoded valuation formulas across diverse industries |
| **Direct Official PDF Reading** | Automatically fetches official CNINFO periodic report PDFs and extracts industry-specific pages, cross-checked against 8-period financials and 5-year dividend history | Prevents misreading secondhand summaries or IFRS 17 mark-to-market noise; every key thesis point cites exact PDF page numbers |
| **Intrinsic-Value Discount Sizing** | Enforces a hard ≥ 10% cash panic floor and physical trading rules while keeping sector/single-stock caps as soft advisories, driving dynamic sizing and rebalancing by discount to intrinsic value | Preserves dry powder for market panics without mechanically capping conviction bets on deeply discounted wide-moat businesses |
| **Engineering-Level Human Moat** | A `PreToolUse` Hook (`guard_portfolio.py`) hard-blocks scheduled or analytical runs from directly editing the real ledger or raw watchlist | Cleanly separates AI investment research from real capital state, with automatic backups and one-command `undo` on every write |

---

<a id="architecture"></a>

## 🏗️ System Architecture

```mermaid
flowchart TB
    subgraph Sources["Official Market & Filing Data Sources"]
        S1["CSIndex Official Universes & Tencent Batch Quotes"]
        S2["AkShare Multi-Period Financials / Dividends / Repo Rates"]
        S3["CNINFO Official Announcements & Periodic Report PDFs"]
    end

    subgraph MCP["FastMCP Deterministic Tool Layer (ashare-buffett-tools · 14 Tools)"]
        M1["Stock Screening & Audited Watchlist Entry (2 Tools)"]
        M2["Earnings Monitor / Packets / PDF Excerpts / Revaluation (4 Tools)"]
        M3["Portfolio Review / Multi-Order Simulation / Quotes / Push (8 Tools)"]
    end

    subgraph Agents["3-Agent Collaboration Layer (Gemini 4 Neon Extra High)"]
        A1["Agent 1 · Buffett Stock Scout (buffett-stock-scout)"]
        A2["Agent 2 · Buffett Earnings Analyst (buffett-earnings-valuation)"]
        A3["Agent 3 · Buffett Portfolio CIO (daily-buffett-review)"]
    end

    subgraph State["Single Source of Truth & Research Archive"]
        W[("data/watchlist.json Watchlist & Zones")]
        P[("data/portfolio.json Real Portfolio Ledger")]
        L["logs/ & data/research/ Reviews & Reports"]
    end

    subgraph Human["Human-in-the-Loop Guard & Notifications"]
        N["Mobile Push: Feishu / WeCom / DingTalk / ServerChan"]
        H["PreToolUse Hook Guard → Broker Fill → ledger.py Human Approval"]
    end

    S1 & S2 & S3 --> MCP
    M1 <--> A1
    M2 <--> A2
    M3 <--> A3

    A1 -- "Audited Add + Auto Backup" --> W
    A2 -- "Revaluation + Push Diff" --> W
    W -. "Read-Only" .-> A3
    P -. "Read-Only" .-> A1 & A2 & A3

    A1 & A2 & A3 --> L
    A1 & A2 & A3 --> N
    N --> H
    H -- "Write Only After Approval" --> P
```

---

<a id="agents"></a>

## 🤖 Berkshire-Style 3-Agent Collaboration

| Role | Skill | Trigger / Recommended Schedule | Core Pipeline | Strict Write Boundary |
| :--- | :--- | :--- | :--- | :--- |
| **Agent 1: Buffett Stock Scout** | [`buffett-stock-scout`](.agents/skills/buffett-stock-scout/SKILL.md) | Saturdays 10:00 CST (`Weekly Buffett Stock Scout`) or manual | Market-wide deterministic screening (non-financial priority) → 5-dimension deep dive on 3–5 finalists using 8-period packets & CNINFO PDFs → Strictly adds 0–2 businesses per run (max 35 in watchlist) | Only via `add_watchlist_candidate` into `watchlist.json` + archives to `logs/scout/` & `data/research/` |
| **Agent 2: Buffett Earnings Analyst** | [`buffett-earnings-valuation`](.agents/skills/buffett-earnings-valuation/SKILL.md) | Auto-triggered inside daily review, or manual single-stock analysis | `detect_new_earnings` spots new quarterly/interim/annual filings → Reads multi-period financials & official PDFs → Re-estimates intrinsic value, 3-tier strike zones & falsification flags | Only via `apply_watchlist_revaluation` into `watchlist.json` + archives to `logs/earnings/` & `data/research/` |
| **Agent 3: Buffett Portfolio CIO** | [`daily-buffett-review`](.agents/skills/daily-buffett-review/SKILL.md) | Trading days 14:30 CST (`Daily Buffett A-Share Review`) or manual | Tail-session NAV, discount ranking, risk limits & announcement scan → Decides sizing by margin of safety, opportunity cost & cash optionality → Validates via `simulate_plan` for pre-14:57 orders & pre-15:30 reverse repo | Read-only on ledger & watchlist; writes `logs/YYYY-MM-DD.md` + pushes mobile brief |
| **Helper: Trade Recorder** | [`record-trade`](.agents/skills/record-trade/SKILL.md) | Natural-language confirmation after real broker fill or dividend | Parses fill details → Runs `scripts/ledger.py --dry-run` preview → Prompts human approval via Hook, recalculates cost basis & cash with auto backup | Writes `data/portfolio.json` only after explicit human approval |

> [!IMPORTANT]
> **Hook-Enforced Ledger Isolation**: [`guard_portfolio.py`](.agents/hooks/guard_portfolio.py) intercepts tool calls via `PreToolUse` hooks to deny any scheduled/review run or unconfirmed write to `data/portfolio.json`, and blocks raw file edits to `data/watchlist.json`.

---

<a id="guardrails"></a>

## 🛡️ Risk Guardrails: Hard Floors vs. Soft Advisories

### 1. Hard Floors (Code-Blocked, Never Breached)
- **Panic Cash Floor**: Cash + reverse repo must stay **≥ 10%** of total assets (buys are blocked below 10%; 10%–15% serves as the comfort buffer).
- **A-Share Lot & Fee Precision**: Enforces 100-share (1-lot) multiples and checks `cash_available` inclusive of commission (with 5 CNY minimum), stamp duty, and transfer fee (unmatured reverse repo funds cannot be spent).
- **Board Eligibility & Auto-Unlock**: Automatically blocks ChiNext (`< 100k CNY`) and STAR / BSE / HK Stock Connect (`< 500k CNY`) until total assets cross the threshold (or `enabled_boards` is registered), then unlocks and reminds you to confirm broker activation.
- **Ex-Rights / Ex-Dividend Anti-False-Positive**: Pulls all corporate actions after `zones_basis_date` and adjusts effective buy/sell zones dynamically so ex-dividend price drops never trigger false buy signals.
- **Priority-0 Holding Falsification Review**: If a held position triggers an earnings or announcement falsification red flag, the engine raises `falsification_sell_review`, requiring an explicit trim/exit or documented hold verdict based on primary filings.

### 2. Soft Advisories & Dynamic Allocation (Discount-to-IV Driven)
- **Concentration Soft Advisories (`advisories`)**: Financials `55%`, insurance combined `32%`, and single-stock `30%` act as soft advisories rather than hard walls. When a wide-moat business trades at a steep discount to `intrinsic_value`, the CIO may concentrate further provided the discount depth and correlation risks are explicitly justified in both logs and alerts.
- **Discount Ranking & Rebalancing**: Ranks the entire watchlist by `discount_to_iv_pct` and highlights holdings whose margin of safety narrows to `≤ 10%`, supporting stepped trimming or sell-then-buy rotation verified sequentially through `simulate_plan`.

---

<a id="mcp-tools"></a>

## 🧰 14 Deterministic MCP Tools

Implemented in [`mcp_servers/ashare_mcp.py`](mcp_servers/ashare_mcp.py) and registered as `ashare-buffett-tools`:

| Owner | Tool Name | Purpose |
| :--- | :--- | :--- |
| **Agent 1 · Scout** | `screen_a_share_candidates` | Deterministic screening over official CSIndex universes & Tencent batch quotes (zero hallucinated tickers) |
| **Agent 1 · Scout** | `add_watchlist_candidate` | Validates capacity/blacklist/price ordering, adds candidate to watchlist with auto backup, report archive & push |
| **Agent 2 · Analyst** | `detect_new_earnings` | Scans watchlist stocks for newly disclosed financial reporting periods (read-only) |
| **Agent 2 · Analyst** | `get_earnings_packet` | Fetches 8-period financial metrics, 5-year dividend history, live valuation, 60-day CNINFO filings & baseline |
| **Agent 2 · Analyst** | `get_earnings_pdf_excerpts` | Downloads/caches official CNINFO quarterly/interim/annual PDFs and extracts industry-tailored pages |
| **Agent 2 · Analyst** | `apply_watchlist_revaluation` | Validates revaluation outputs, atomically updates `watchlist.json`, backs up, archives report & pushes Diff |
| **Agent 3 · CIO** | `check_trading_day` | Checks CST trading calendar, intraday/tail/post-close session window & reverse repos maturing within 3 days |
| **Agent 3 · CIO** | `get_a_share_snapshot` | Pulls live/close prices, PE(TTM), PB, dividend yield & ex-rights adjustment factors |
| **Agent 3 · CIO** | `get_latest_announcements` | Fetches recent CNINFO announcements and scans for core Buffett falsification keywords |
| **Agent 3 · CIO** | `get_repo_rate` | Pulls Shanghai/Shenzhen treasury reverse repo annualized yields (GC001/GC007, R-001/R-007) |
| **Agent 3 · CIO** | `run_portfolio_review` | End-to-end deterministic NAV calculation, limit headroom, IV discount ranking, falsification scan & lot caps |
| **Agent 3 · CIO** | `simulate_trade` | Simulates a single buy/sell order with exact fee-inclusive cash, lot size, board & guardrail checks |
| **Agent 3 · CIO** | `simulate_plan` | Sequentially validates multi-order plans (simultaneous buys, stepped trims, or sell-then-buy rotations) |
| **Shared · Alert** | `send_notification` | Auto-detects Feishu / WeCom / DingTalk / ServerChan webhooks; falls back to `logs/notify-outbox.md` |

---

<a id="structure"></a>

## 📁 Project Structure

```text
buffett-ashare-agent/
├── AGENTS.md                                      # Always-on Buffett portfolio guardrails & rules
├── .env.example                                   # Webhook notification environment variable template
├── .agents/
│   ├── mcp_config.example.json                    # Workspace MCP registration template
│   ├── hooks.json                                 # PreToolUse ledger & watchlist protection hook config
│   ├── hooks/guard_portfolio.py                   # Engineering-level write-guard script
│   ├── rules/valuation-guardrails.md              # Sector-specific audit rules (bank/insurance/mfg/consumer/etc.)
│   └── skills/
│       ├── buffett-stock-scout/                   # Agent 1: Market-wide stock scouting SOP
│       ├── buffett-earnings-valuation/            # Agent 2: First-principles earnings valuation SOP
│       ├── daily-buffett-review/                  # Agent 3: Daily review SOP + markdown log template
│       └── record-trade/                          # Human-confirmed broker fill recording SOP
├── mcp_servers/
│   ├── ashare_mcp.py                              # FastMCP server entry point (14 tools)
│   ├── stock_scout.py                             # CSIndex universe + Tencent batch quote screener
│   ├── portfolio_core.py                          # NAV, guardrails, ex-rights adjustment & multi-order validator
│   ├── buffett_valuation.py                       # Earnings packets, atomic writes, backups & audit trail
│   ├── pdf_extractor.py                           # CNINFO PDF downloader, cache & sector page extractor
│   └── pyproject.toml                             # Python dependencies (akshare / fastmcp / pymupdf / pandas)
├── scripts/
│   ├── ledger.py                                  # Human ledger CLI (trade / repo / cash / board / set-cost / undo)
│   └── watchlist_cli.py                           # Watchlist CLI (show / scout-screen / check / remove / unfreeze / undo)
└── data/
    ├── portfolio.example.json                     # Portfolio ledger schema template
    └── watchlist.example.json                     # Watchlist & risk limit schema template
```

> [!NOTE]
> **Privacy & State Isolation**: Real holdings (`data/portfolio.json`), personal watchlists (`data/watchlist.json`), research archives (`data/research/`), daily logs (`logs/`), caches (`data/cache/`), automatic backups (`data/backups/`), webhook secrets (`.env`), and machine-specific MCP paths (`.agents/mcp_config.json`) are all excluded via `.gitignore`.

---

<a id="quick-start"></a>

## 🚀 Quick Start

### 1. Clone and install Python dependencies (Python >= 3.10)

```bash
git clone https://github.com/NICERTYU/buffett-ashare-agent.git
cd buffett-ashare-agent

python3 -m venv mcp_servers/.venv
mcp_servers/.venv/bin/pip install -U pip
mcp_servers/.venv/bin/pip install -e ./mcp_servers
```

### 2. Initialize local configs from templates

```bash
cp .env.example .env
cp .agents/mcp_config.example.json .agents/mcp_config.json
cp data/portfolio.example.json data/portfolio.json
cp data/watchlist.example.json data/watchlist.json
```

### 3. Configure paths, portfolio, and alerts

1. **MCP Path**: Edit `.agents/mcp_config.json` and replace `/ABSOLUTE/PATH/TO/buffett-ashare-agent` with your actual local absolute path.
2. **Initial State**: Edit `data/portfolio.json` with your starting cash, reverse repo, and positions; customize `data/watchlist.json` with your risk parameters and initial watchlist.
3. **Push Notifications (Optional)**: Set `WEBHOOK_URL` in `.env` (supports Feishu, WeCom, DingTalk, and ServerChan automatically). If left blank, alerts are written locally to `logs/notify-outbox.md`.

### 4. Launch in your Agent workspace

Open this folder in **Google Antigravity** (or any agent client supporting MCP + Skills + Hooks), verify `ashare-buffett-tools` is connected, and invoke workflows naturally:

- `Run buffett-stock-scout` — Screen the A-share market and deeply vet finalists for the watchlist
- `Run daily-buffett-review` — Check for new filings, recalculate NAV, and review strike zones
- `Analyze 600900 using Buffett first principles` — Fetch 8-period financials and official PDFs for a full valuation

---

<a id="workflow"></a>

## 🔄 Daily Human-in-the-Loop Workflow & CLI

### Recommended Automation Cadence (`Asia/Shanghai`)
- **Saturdays 10:00 (Agent 1)**: Run `Weekly Buffett Stock Scout` to screen non-financial wide-moat candidates and selectively add 0–2 names.
- **Trading Days 14:30 (Agent 2 + Agent 3)**: Run `Daily Buffett A-Share Review` to catch & revalue new filings first, then generate pre-14:57 limit orders and pre-15:30 reverse repo plans with a mobile summary.
- **Post-Execution Recording**: After filling an order in your broker app, confirm it in natural language (e.g., `"Bought 1 lot of 601601 at 28.4 CNY today, please update the ledger"`). The `record-trade` skill previews via `--dry-run` and writes only after your Hook approval.

### Handy Local CLI Commands

```bash
# View current portfolio summary / undo last ledger write
mcp_servers/.venv/bin/python scripts/ledger.py show
mcp_servers/.venv/bin/python scripts/ledger.py undo

# View watchlist & strike zones / preview screener / check new earnings
mcp_servers/.venv/bin/python scripts/watchlist_cli.py show
mcp_servers/.venv/bin/python scripts/watchlist_cli.py scout-screen
mcp_servers/.venv/bin/python scripts/watchlist_cli.py check

# Remove a ticker / unfreeze after manual review / rollback last watchlist change
mcp_servers/.venv/bin/python scripts/watchlist_cli.py remove --code 600000 --reason "Removal reason"
mcp_servers/.venv/bin/python scripts/watchlist_cli.py unfreeze --code 600000 --note "Verified one-off accounting item"
mcp_servers/.venv/bin/python scripts/watchlist_cli.py undo
```

---

<a id="roadmap"></a>

## 🗺️ Roadmap

| Module | Status | Planned Capabilities |
| :--- | :---: | :--- |
| **Multi-Agent Interaction** | 🚧 Planned | Evolve from scheduled sequential pipelines into real-time multi-agent interaction and cross-examination—enabling structured multi-round debates across Stock Scout, Earnings Analyst, Portfolio CIO, and a devil's-advocate risk reviewer on moats, falsification risks, and position sizing with full decision trails. |
| **Web Finance Workbench** | 🚧 Planned | Build a visual Web finance workstation integrating real-time NAV and allocation dashboards, watchlist intrinsic-value discount rankings, 3-tier strike-zone radars, primary earnings/research report browsing, multi-agent interaction playback, and interactive `simulate_plan` rebalancing & ledger approval controls. |

---

## ⚠️ Disclaimer

> [!WARNING]
> This project is provided strictly for personal research, educational purposes, and agent engineering reference. **Nothing in this repository constitutes investment advice, security recommendations, or a guarantee of returns.** Equity investing carries market and capital-loss risk; users are solely responsible for all independent investment judgments and live brokerage executions.

---

## 📬 Contact

Questions, feedback, or collaboration ideas are welcome via email: [807487464@qq.com](mailto:807487464@qq.com)
