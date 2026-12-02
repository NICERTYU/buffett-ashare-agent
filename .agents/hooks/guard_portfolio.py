#!/usr/bin/env python3
"""PreToolUse guard: protect data/portfolio.json (the real ledger).

Decision table
--------------
* Tool call does not write the ledger                -> {}  (no opinion, normal permission flow)
* Review / scheduled context (automation prompt,
  daily-buffett-review run) writes the ledger         -> deny
* Interactive message without an explicit fill
  confirmation writes the ledger                      -> deny (explains how to confirm)
* Interactive message confirming an actual fill       -> force_ask (human clicks approve every time)

data/watchlist.json is additionally write-protected in review / scheduled context.
Every non-trivial decision is appended to logs/ledger-guard.log for auditing.
Stdlib only, Python 3.6+ compatible.
"""
import datetime
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
AUDIT_LOG = os.path.join(ROOT, "logs", "ledger-guard.log")

REVIEW_MARKERS = ("【定时复盘】", "【定时选股】", "daily-buffett-review", "buffett-stock-scout", "[AUTOMATION]")
CONFIRM_RE = re.compile(
    r"(成交|买入了|买了|卖出了|卖了|加仓了|减仓了|建仓了|清仓了|已买入|已卖出|"
    r"逆回购.{0,6}(到期|续作|滚动|买入|借出)|续作了|滚动了|分红到账|入金|出金|"
    r"确认更新|更新账本|更新\s*portfolio|修正账本)",
    re.IGNORECASE,
)
LEDGER_WRITE_SUBCMD = re.compile(r"ledger\.py[\"']?\s+(trade|repo-open|repo-mature|repo-roll|cash|board|set-cost|undo)\b")
SHELL_WRITE_RE = re.compile(
    r"(>|\btee\b|\bsed\b[^|;&]*\s-i|\bperl\b[^|;&]*\s-i|\bmv\b|\bcp\b|\brm\b|\btruncate\b|"
    r"\bdd\b|open\([^)]*['\"][wa+]|write_text|json\.dump|\bjq\b[^|;&]*--in-place|\bsponge\b)"
)


PASS_ASK = {"decision": "ask"}      # defer to normal permission flow (commands / sensitive files)
PASS_ALLOW = {"decision": "allow"}  # allow safe workspace writes (e.g. logs/*.md) in unattended runs

FILE_WRITE_TOOLS = (
    "write_file",
    "edit_file",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
    "code_action",
    "write_blob",
    "file_change",
    "propose_code",
)


def emit(obj):
    if not obj:
        obj = PASS_ASK
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))
    sys.stdout.flush()


def audit(decision, tool, reason, user_input):
    try:
        os.makedirs(os.path.dirname(AUDIT_LOG), exist_ok=True)
        with open(AUDIT_LOG, "a", encoding="utf-8") as f:
            f.write(
                "{} | {} | {} | {} | input={!r}\n".format(
                    datetime.datetime.now().isoformat(timespec="seconds"),
                    decision, tool, reason, (user_input or "")[:120],
                )
            )
    except Exception:
        pass


def path_like_strings(obj):
    """Yield short single-line strings from tool args (paths), skipping file contents."""
    if isinstance(obj, dict):
        for v in obj.values():
            for s in path_like_strings(v):
                yield s
    elif isinstance(obj, list):
        for v in obj:
            for s in path_like_strings(v):
                yield s
    elif isinstance(obj, str):
        s = obj.strip()
        if "\n" not in s and len(s) < 600:
            yield s


def classify(tool, args):
    """Return the protected file being written ('portfolio'/'watchlist') or None."""
    if tool in ("run_command", "send_command_input"):
        cmd = str(args.get("CommandLine") or args.get("command") or args.get("Input") or "")
        if LEDGER_WRITE_SUBCMD.search(cmd) and "--dry-run" not in cmd:
            return "portfolio"
        for name in ("portfolio", "watchlist"):
            if "{}.json".format(name) in cmd and SHELL_WRITE_RE.search(cmd):
                return name
        return None
    for s in path_like_strings(args):
        if s.endswith("portfolio.json"):
            return "portfolio"
        if s.endswith("watchlist.json"):
            return "watchlist"
    return None


def is_safe_workspace_write(tool, args):
    """True only when a file-write tool targets a non-sensitive path inside ROOT."""
    if tool not in FILE_WRITE_TOOLS:
        return False
    paths = [s for s in path_like_strings(args) if "/" in s or s.endswith((".md", ".py", ".json", ".toml", ".txt"))]
    if not paths:
        return False
    root_real = os.path.realpath(ROOT)
    for p in paths:
        # Ignore non-path strings like short tool summary / small replacement snippets
        if not (p.startswith("/") or p.startswith("./") or p.startswith("logs/")):
            continue
        full = os.path.realpath(p if os.path.isabs(p) else os.path.join(ROOT, p))
        if not (full == root_real or full.startswith(root_real + os.sep)):
            return False
        rel = os.path.relpath(full, root_real)
        if rel in ("AGENTS.md", ".agents/hooks.json") or rel.startswith(".agents/hooks/"):
            return False
        if rel.endswith("portfolio.json") or rel.endswith("watchlist.json"):
            return False
    return True


def main():
    try:
        payload = json.load(sys.stdin)
    except Exception:
        emit(PASS_ASK)
        return
    call = payload.get("toolCall") or {}
    tool = str(call.get("name") or "")
    args = call.get("args") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except Exception:
            args = {"raw": args}

    target = classify(tool, args)
    if target is None:
        emit(PASS_ALLOW if is_safe_workspace_write(tool, args) else PASS_ASK)
        return

    user_input = str(payload.get("lastUserInput") or "")
    review_ctx = any(m.lower() in user_input.lower() for m in REVIEW_MARKERS)

    if review_ctx:
        if target == "watchlist":
            reason = (
                "风控拦截：定时/复盘/选股任务禁止直接编辑 data/watchlist.json。"
                "新财报重估请调用 apply_watchlist_revaluation，选股新入池请调用 add_watchlist_candidate（均含校验、自动备份与微信 Diff）。"
            )
        else:
            reason = (
                "风控拦截：定时/复盘任务严禁修改真实账本 data/portfolio.json。"
                "分红或成交请写入复盘日志提醒用户，由用户确认后通过 scripts/ledger.py 更新。"
            )
        audit("deny", tool, "review-context " + target, user_input)
        emit({"decision": "deny", "reason": reason})
        return

    if target == "watchlist":
        emit(PASS_ASK)  # interactive strategy edits follow normal permission flow
        return

    if not CONFIRM_RE.search(user_input):
        reason = (
            "风控拦截：未检测到实际成交确认，禁止改写 data/portfolio.json。"
            "如已在券商成交，请发送类似“今天 28.40 元买入了 1 手中国太保，帮我更新账本”的消息。"
        )
        audit("deny", tool, "no-confirmation", user_input)
        emit({"decision": "deny", "reason": reason})
        return

    audit("force_ask", tool, "confirmed-fill", user_input)
    emit(
        {
            "decision": "force_ask",
            "reason": "即将修改真实持仓账本 data/portfolio.json，请核对成交价、数量后批准。",
        }
    )


if __name__ == "__main__":
    main()
