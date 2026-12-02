"""CNINFO official financial report PDF discovery, caching & Buffett sector-aware excerpt extraction.

Uses PyMuPDF (`pymupdf`) to pull exact operational & footnote metrics from official A-share
periodic reports (Q1/H1/Q3/Annual) that summary financial tables omit:
  * Banks     : NPL ratio, special-mention/overdue loans, provision coverage, CET1, NIM, deposit cost
  * Insurers  : EV, NBV, OPAT, P&C combined ratio (COR), core solvency, net/total investment yield
  * Miners/Oil: Gold/copper/coal/oil output, unit production cost, reserves, capex, M&A
  * Franchise : Product/regional revenue & gross margin splits, contract liabilities, capex, buybacks
"""
from __future__ import annotations

import datetime as dt
import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import akshare as ak
import pymupdf

import portfolio_core as core

CST = ZoneInfo("Asia/Shanghai")
PDF_CACHE_DIR = core.DATA_DIR / "cache" / "pdfs"

EXCLUDE_TITLE_WORDS = (
    "英文", "English", "更正", "补充", "修订", "提示性", "说明会",
    "H股", "海外监管", "董事会", "监事会", "决议", "审议", "核查意见",
    "专项报告", "审计报告", "社会责任", "可持续发展", "ESG", "估值提升",
    "提质增效", "财务报表", "内部控制", "关联交易", "募集资金",
)

REPORT_TYPE_PATTERNS: List[Tuple[str, re.Pattern]] = [
    ("semi_annual", re.compile(r"半年度报告")),
    ("annual", re.compile(r"(?<!半)年度报告")),
    ("q3", re.compile(r"(?:第)?三季度报告")),
    ("q1", re.compile(r"(?:第)?一季度报告")),
]

# Sector-specific Buffett keyword buckets: each bucket guarantees coverage across multiple dimensions
SECTOR_BUCKETS: Dict[str, List[Tuple[str, Tuple[str, ...]]]] = {
    "financial_bank": [
        ("核心财务与息差", ("净息差", "净利差", "利息净收入", "存款成本", "付息率", "加权平均净资产收益率")),
        ("资产质量与不良", ("不良贷款率", "不良贷款", "关注类", "逾期贷款", "贷款五级分类", "资产质量")),
        ("拨备与资本充足", ("拨备覆盖率", "贷款拨备率", "核心一级资本充足率", "一级资本充足率", "资本充足率")),
        ("分红与业务结构", ("利润分配", "现金分红", "零售贷款", "信用卡", "对公贷款", "普惠金融")),
    ],
    "financial_insurance": [
        ("营运利润与核心指标", ("营运利润", "OPAT", "内含价值", "新业务价值", "NBV", "有效业务价值")),
        ("产险承保与浮存金", ("综合成本率", "综合赔付率", "综合费用率", "承保利润", "财产险", "产险")),
        ("投资收益与偿付能力", ("总投资收益率", "净投资收益率", "综合投资收益率", "核心偿付能力", "综合偿付能力")),
        ("分红与寿险渠道", ("现金分红", "每股股利", "代理人", "银保渠道", "保单继续率", "寿险")),
    ],
    "financial_broker": [
        ("净资本与风控", ("净资本", "风险覆盖率", "资本杠杆率", "流动性覆盖率", "永续债", "权益乘数")),
        ("业务拆分与自营", ("公允价值变动", "投资收益", "金融资产", "财富管理", "经纪业务", "投资银行")),
        ("分红与回购", ("利润分配", "现金分红", "股份回购")),
    ],
    "materials_mining": [
        ("核心矿产产量", ("矿产金", "矿产铜", "矿产银", "矿产锌", "碳酸锂", "产量", "冶炼")),
        ("单位成本与毛利", ("单位销售成本", "单位成本", "毛利率", "矿山企业毛利率", "销售单价", "成本分析")),
        ("储量与重大项目", ("资源量", "储量", "并购", "收购", "资本开支", "在建工程", "海外")),
        ("现金流与股东回报", ("经营活动产生的现金流量净额", "现金分红", "股份回购", "资产负债率")),
    ],
    "energy": [
        ("产量与核心成本", ("桶油成本", "桶油主要成本", "原煤", "商品煤", "自产煤", "单位成本", "产量", "销量")),
        ("毛利与资本开支", ("毛利率", "资本支出", "资本开支", "储量", "储量替代率", "在建工程")),
        ("现金流与分红", ("经营活动产生的现金流量净额", "自由现金流", "现金分红", "利润分配", "分红承诺")),
    ],
    "transport": [
        ("运力与业务量", ("吞吐量", "旅客吞吐量", "货邮", "客座率", "运力", "集装箱", "箱量", "租船")),
        ("单价成本与折旧", ("单箱", "免税", "折旧", "航油", "造船", "资本开支", "航线")),
        ("现金流与负债分红", ("资产负债率", "有息负债", "经营活动产生的现金流量净额", "现金分红", "利润分配")),
    ],
    "default": [
        ("核心财务与现金流", ("主要会计数据", "扣除非经常性损益", "经营活动产生的现金流量净额", "研发投入", "加权平均净资产收益率")),
        ("分产品毛利与竞争", ("主营业务分行业", "分产品", "分地区", "毛利率", "销量", "出货量", "产能利用率")),
        ("营运资本与资本开支", ("合同负债", "预收款项", "应收账款", "存货", "购建固定资产", "资本开支", "商誉")),
        ("股东回报与风险", ("现金分红", "利润分配", "股份回购", "注销", "主要风险", "重大诉讼")),
    ],
}


def _sector_bucket_key(sector: str) -> str:
    s = str(sector or "").lower()
    if s in SECTOR_BUCKETS:
        return s
    if s.startswith("energy"):
        return "energy"
    if s.startswith("transport"):
        return "transport"
    if s.startswith("materials"):
        return "materials_mining"
    if s.startswith("financial_bank"):
        return "financial_bank"
    if s.startswith("financial_insurance"):
        return "financial_insurance"
    if s.startswith("financial"):
        return "financial_broker"
    return "default"


def _retry(fn, attempts: int = 2, delay: float = 0.6):
    last_err: Optional[Exception] = None
    for i in range(attempts):
        try:
            return fn()
        except Exception as e:
            last_err = e
            if i + 1 < attempts:
                time.sleep(delay)
    assert last_err is not None
    raise last_err


def _cninfo_pdf_url(detail_url: str, fallback_date: str) -> Tuple[str, str]:
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(detail_url).query)
    aid = (qs.get("announcementId") or [""])[0].strip()
    atime = ((qs.get("announcementTime") or [fallback_date])[0] or fallback_date).strip()[:10]
    if not aid:
        return "", ""
    return aid, f"https://static.cninfo.com.cn/finalpage/{atime}/{aid}.PDF"


def find_periodic_reports(code: str, lookback_days: int = 420) -> List[Dict[str, Any]]:
    """List official CNINFO periodic financial report PDFs (newest first), cached daily."""
    c = "".join(ch for ch in str(code) if ch.isdigit()).zfill(6)
    today = dt.datetime.now(CST).date()
    cache_file = PDF_CACHE_DIR / f"{c}_reports_{today.isoformat()}.json"
    if cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(cached, list) and cached:
                return cached
        except Exception:
            pass

    end_d = today
    start_d = end_d - dt.timedelta(days=max(90, int(lookback_days)))

    df = _retry(
        lambda: ak.stock_zh_a_disclosure_report_cninfo(
            symbol=c,
            market="沪深京",
            start_date=start_d.strftime("%Y%m%d"),
            end_date=end_d.strftime("%Y%m%d"),
        ),
        2,
    )
    if df is None or df.empty:
        return []

    items: List[Dict[str, Any]] = []
    seen_ids = set()
    for _, r in df.iterrows():
        title = str(r.get("公告标题") or "").strip()
        if not title or any(bad in title for bad in EXCLUDE_TITLE_WORDS):
            continue
        is_summary = "摘要" in title
        rtype: Optional[str] = None
        for rt, pat in REPORT_TYPE_PATTERNS:
            if pat.search(title):
                rtype = rt
                break
        if rtype is None:
            continue
        pub_date = str(r.get("公告时间") or "").strip()[:10]
        detail_url = str(r.get("公告链接") or "").strip()
        aid, pdf_url = _cninfo_pdf_url(detail_url, pub_date)
        if not aid or aid in seen_ids:
            continue
        seen_ids.add(aid)
        items.append(
            {
                "announcement_id": aid,
                "date": pub_date,
                "title": title,
                "report_type": rtype,
                "is_summary": is_summary,
                "pdf_url": pdf_url,
                "detail_url": detail_url,
            }
        )

    # Sort newest first; prefer full report over summary when same date & type
    items.sort(key=lambda x: (x["date"], not x["is_summary"]), reverse=True)
    try:
        PDF_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return items


def _download_pdf(code: str, announcement_id: str, pdf_url: str) -> Path:
    c = "".join(ch for ch in str(code) if ch.isdigit()).zfill(6)
    PDF_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    target = PDF_CACHE_DIR / f"{c}_{announcement_id}.pdf"
    if target.exists() and target.stat().st_size > 1024:
        return target

    req = urllib.request.Request(
        pdf_url,
        headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
            "Referer": "https://www.cninfo.com.cn/",
        },
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        data = resp.read()
    if len(data) < 1024 or not data[:5].startswith(b"%PDF"):
        raise RuntimeError(f"下载内容非有效 PDF（bytes={len(data)}）: {pdf_url}")
    tmp = target.with_suffix(".pdf.tmp")
    tmp.write_bytes(data)
    tmp.replace(target)
    return target


def _clean_page_text(text: str) -> str:
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln]
    return "\n".join(lines)


def _is_toc_page(text: str) -> bool:
    """Detect table-of-contents pages (dense dot leaders or '目录' header)."""
    if text.count("......") >= 4 or text.count("……") >= 4:
        return True
    head = text[:80].replace(" ", "")
    if "目录" in head and len(re.findall(r"\b\d{1,3}\b", text)) >= 8:
        return True
    return False


def extract_report_excerpts(
    code: str,
    sector: str = "",
    report_type: str = "latest",
    keywords: Optional[List[str]] = None,
    pages: Optional[List[int]] = None,
    max_pages: int = 10,
    max_chars: int = 24000,
) -> Dict[str, Any]:
    """Download (cached) CNINFO periodic report PDF and extract Buffett-relevant pages with citations."""
    c = "".join(ch for ch in str(code) if ch.isdigit()).zfill(6)
    reports = find_periodic_reports(c)
    if not reports:
        return {"ok": False, "code": c, "error": "近 420 天未在巨潮网检索到该标的定期财报 PDF"}

    # Select target report
    rt_req = str(report_type or "latest").strip().lower()
    chosen: Optional[Dict[str, Any]] = None
    if rt_req == "latest":
        chosen = next((r for r in reports if not r["is_summary"]), reports[0])
    elif rt_req in ("annual", "semi_annual", "q3", "q1"):
        chosen = next((r for r in reports if r["report_type"] == rt_req and not r["is_summary"]), None)
        if chosen is None:
            chosen = next((r for r in reports if r["report_type"] == rt_req), None)
    else:
        chosen = next((r for r in reports if r["announcement_id"] == rt_req), None)

    if chosen is None:
        return {
            "ok": False,
            "code": c,
            "error": f"未找到 report_type={report_type} 的财报 PDF",
            "available_reports": [
                {"date": r["date"], "report_type": r["report_type"], "is_summary": r["is_summary"], "title": r["title"], "announcement_id": r["announcement_id"]}
                for r in reports[:10]
            ],
        }

    pdf_path = _download_pdf(c, chosen["announcement_id"], chosen["pdf_url"])
    doc = pymupdf.open(str(pdf_path))
    total_pages = len(doc)
    max_pages = max(1, min(int(max_pages), 25))
    max_chars = max(3000, min(int(max_chars), 60000))

    page_texts: List[str] = [_clean_page_text(doc[i].get_text("text")) for i in range(total_pages)]
    doc.close()

    selected: List[Tuple[int, str]] = []  # (0-based idx, reason)
    chosen_set = set()

    def add_page(idx: int, reason: str) -> None:
        if 0 <= idx < total_pages and idx not in chosen_set and len(selected) < max_pages:
            if page_texts[idx]:
                chosen_set.add(idx)
                selected.append((idx, reason))

    # Mode A: explicit 1-based page list requested by LLM
    if pages:
        for pno in pages:
            add_page(int(pno) - 1, "指定页码")
    else:
        # Build keyword buckets
        if keywords:
            buckets = [("自定义关键词", tuple(k.strip() for k in keywords if k.strip()))]
        else:
            buckets = list(SECTOR_BUCKETS[_sector_bucket_key(sector)])

        # Mode B1: custom keywords explicitly supplied -> rank ALL pages strictly by those keywords!
        if keywords:
            all_kws = [kw for _, kws in buckets for kw in kws]
            scored: List[Tuple[int, int, List[str]]] = []
            for idx, txt in enumerate(page_texts):
                if _is_toc_page(txt) or len(txt) < 40:
                    continue
                hits = [kw for kw in all_kws if kw in txt]
                if hits:
                    num_density = min(len(re.findall(r"\d+\.\d+%?", txt)), 15)
                    scored.append((len(set(hits)) * 10 + sum(min(txt.count(kw), 3) for kw in set(hits)) * 2 + num_density, idx, sorted(set(hits))))
            scored.sort(reverse=True)
            for _, idx, hits in scored:
                add_page(idx, "自定义关键词命中: " + "、".join(hits[:6]))
                if len(selected) >= max_pages:
                    break
        # Mode B2: compact quarterly report (<= 25 pages) -> capture core opening pages + top sector hits
        elif total_pages <= 25:
            # Find core financial table & MD&A pages (usually pages 2..min(9, total))
            for idx in range(1, min(total_pages, 8)):
                if not _is_toc_page(page_texts[idx]):
                    add_page(idx, "季报核心财务与经营概览")
            # Add highest-scoring remaining pages for sector keywords
            all_kws = [kw for _, kws in buckets for kw in kws]
            scored: List[Tuple[int, int, List[str]]] = []
            for idx, txt in enumerate(page_texts):
                if idx in chosen_set or _is_toc_page(txt) or len(txt) < 80:
                    continue
                hits = [kw for kw in all_kws if kw in txt]
                if hits:
                    scored.append((len(set(hits)) * 3 + sum(min(txt.count(kw), 3) for kw in set(hits)), idx, sorted(set(hits))))
            scored.sort(reverse=True)
            for _, idx, hits in scored:
                add_page(idx, "关键词命中: " + "、".join(hits[:5]))
                if len(selected) >= max_pages:
                    break
        else:
            # Long Semi-Annual / Annual report:
            # 1) Opening "主要会计数据和财务指标" (usually within first 15 pages)
            for idx in range(min(total_pages, 18)):
                txt = page_texts[idx]
                if not _is_toc_page(txt) and ("主要会计数据" in txt or "主要财务指标" in txt):
                    add_page(idx, "主要会计数据与财务指标")
                    if idx + 1 < total_pages and not _is_toc_page(page_texts[idx + 1]):
                        add_page(idx + 1, "主要财务指标续页")
                    break

            # 2) Balanced selection across EVERY sector bucket (so we cover all Buffett dimensions!)
            per_bucket = max(1, (max_pages - len(selected)) // max(1, len(buckets)))
            for b_name, kws in buckets:
                b_scored: List[Tuple[int, int, List[str]]] = []
                for idx, txt in enumerate(page_texts):
                    if idx in chosen_set or _is_toc_page(txt) or len(txt) < 120:
                        continue
                    hits = [kw for kw in kws if kw in txt]
                    if not hits:
                        continue
                    # Bonus for numeric/table density (actual numbers rather than narrative fluff)
                    num_density = min(len(re.findall(r"\d+\.\d+%?", txt)), 25)
                    # Slight preference for management discussion & first half over deep boilerplate
                    early_bonus = 4 if idx < total_pages * 0.55 else 0
                    score = len(set(hits)) * 8 + sum(min(txt.count(kw), 3) for kw in set(hits)) * 2 + num_density + early_bonus
                    b_scored.append((score, idx, sorted(set(hits))))
                b_scored.sort(reverse=True)
                added = 0
                for _, idx, hits in b_scored:
                    add_page(idx, f"{b_name}（命中: {'、'.join(hits[:5])}）")
                    added += 1
                    if added >= per_bucket or len(selected) >= max_pages:
                        break

            # 3) Fill any remaining slots with best overall keyword hits
            if len(selected) < max_pages:
                all_kws = [kw for _, kws in buckets for kw in kws]
                extra: List[Tuple[int, int, List[str]]] = []
                for idx, txt in enumerate(page_texts):
                    if idx in chosen_set or _is_toc_page(txt) or len(txt) < 120:
                        continue
                    hits = [kw for kw in all_kws if kw in txt]
                    if hits:
                        num_density = min(len(re.findall(r"\d+\.\d+%?", txt)), 25)
                        extra.append((len(set(hits)) * 6 + num_density, idx, sorted(set(hits))))
                extra.sort(reverse=True)
                for _, idx, hits in extra:
                    add_page(idx, "补充核心页（命中: " + "、".join(hits[:5]) + "）")
                    if len(selected) >= max_pages:
                        break

    # Sort extracted pages in document order for coherent reading
    selected.sort(key=lambda x: x[0])

    chunks: List[str] = []
    used_chars = 0
    extracted_meta: List[Dict[str, Any]] = []
    for idx, reason in selected:
        txt = page_texts[idx]
        header = f"## [第 {idx + 1} 页 / 共 {total_pages} 页] {reason}\n"
        budget = max_chars - used_chars - len(header) - 20
        if budget < 300:
            break
        body = txt[:budget] + ("\n...(本页已截断，可传 pages=[{}] 单独读取)" .format(idx + 1) if len(txt) > budget else "")
        chunk = header + body
        chunks.append(chunk)
        used_chars += len(chunk) + 6
        extracted_meta.append({"page": idx + 1, "reason": reason, "chars": len(body)})

    return {
        "ok": True,
        "code": c,
        "sector_profile": _sector_bucket_key(sector),
        "report_title": chosen["title"],
        "report_date": chosen["date"],
        "report_type": chosen["report_type"],
        "is_summary": chosen["is_summary"],
        "announcement_id": chosen["announcement_id"],
        "total_pages": total_pages,
        "pdf_url": chosen["pdf_url"],
        "cached_file": str(pdf_path.relative_to(core.ROOT)),
        "extracted_pages": extracted_meta,
        "available_reports": [
            {
                "date": r["date"],
                "report_type": r["report_type"],
                "is_summary": r["is_summary"],
                "title": r["title"],
                "announcement_id": r["announcement_id"],
            }
            for r in reports[:8]
        ],
        "excerpts_markdown": "\n\n---\n\n".join(chunks),
    }
