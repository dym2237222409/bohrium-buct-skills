#!/usr/bin/env python3
"""
deduplicate_refs.py — Explainable 4-tier bibliography deduplication
(including Bilingual CJK<->Pinyin CNKI-to-English matching, PDF full-text
enrichment, Transitive Anti-False-Merge Guard, and Pre-Linked Citation Draft
generation) for scipdf-citation-manager. Zero external dependencies.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_RULES = SCRIPT_DIR.parent / "resources" / "dedup_rules.json"
RE_CJK = re.compile(r"[\u4e00-\u9fff]")

# Compound Chinese surnames -> Pinyin variants
COMPOUND_SURNAME_PINYIN: Dict[str, Tuple[str, ...]] = {
    "欧阳": ("ouyang",),
    "司马": ("sima",),
    "上官": ("shangguan",),
    "诸葛": ("zhuge",),
    "皇甫": ("huangfu",),
    "长孙": ("zhangsun",),
    "慕容": ("murong",),
    "司徒": ("situ",),
    "司空": ("sikong",),
    "夏侯": ("xiahou",),
    "东方": ("dongfang",),
    "公孙": ("gongsun",),
    "令狐": ("linghu",),
    "轩辕": ("xuanyuan",),
    "端木": ("duanmu",),
    "呼延": ("huyan",),
}

# ~180 common Chinese surnames -> Pinyin variants (including polyphonic & Wade-Giles/HK/TW common romanizations where helpful)
CJK_SURNAME_PINYIN: Dict[str, Tuple[str, ...]] = {
    "张": ("zhang", "chang"),
    "王": ("wang", "wong"),
    "李": ("li", "lee"),
    "刘": ("liu", "lau"),
    "陈": ("chen", "chan"),
    "杨": ("yang", "yeung"),
    "赵": ("zhao", "chao"),
    "黄": ("huang", "wong"),
    "周": ("zhou", "chou", "chow"),
    "吴": ("wu", "ng"),
    "徐": ("xu", "hsu"),
    "孙": ("sun",),
    "胡": ("hu",),
    "朱": ("zhu", "chu"),
    "高": ("gao", "kao"),
    "林": ("lin", "lam"),
    "何": ("he", "ho"),
    "郭": ("guo", "kwok"),
    "马": ("ma",),
    "罗": ("luo", "lo"),
    "梁": ("liang", "leung"),
    "宋": ("song", "sung"),
    "郑": ("zheng", "cheng"),
    "谢": ("xie", "hsieh", "tse"),
    "韩": ("han",),
    "唐": ("tang", "tong"),
    "冯": ("feng", "fung"),
    "于": ("yu",),
    "董": ("dong", "tung"),
    "萧": ("xiao", "hsiao"),
    "肖": ("xiao", "hsiao"),
    "程": ("cheng",),
    "曹": ("cao", "tsao"),
    "袁": ("yuan", "yuen"),
    "邓": ("deng", "tang"),
    "许": ("xu", "hsu", "hui"),
    "傅": ("fu",),
    "付": ("fu",),
    "沈": ("shen", "sham"),
    "曾": ("zeng", "tseng", "tsang"),
    "彭": ("peng", "pang"),
    "吕": ("lv", "lu", "lyu", "lui"),
    "苏": ("su", "so"),
    "卢": ("lu", "lo"),
    "蒋": ("jiang", "chiang"),
    "蔡": ("cai", "tsai", "choi"),
    "贾": ("jia", "chia"),
    "丁": ("ding", "ting"),
    "魏": ("wei",),
    "薛": ("xue", "hsueh"),
    "叶": ("ye", "yeh", "yip"),
    "阎": ("yan", "yen"),
    "闫": ("yan", "yen"),
    "余": ("yu",),
    "潘": ("pan", "poon"),
    "杜": ("du", "tu"),
    "戴": ("dai", "tai"),
    "夏": ("xia", "hsia"),
    "钟": ("zhong", "chung"),
    "汪": ("wang",),
    "田": ("tian", "tien"),
    "任": ("ren", "jen"),
    "姜": ("jiang", "chiang"),
    "范": ("fan",),
    "方": ("fang", "fong"),
    "石": ("shi", "shih"),
    "姚": ("yao", "yiu"),
    "谭": ("tan", "tam"),
    "廖": ("liao", "liu"),
    "邹": ("zou", "tsou"),
    "熊": ("xiong", "hsiung"),
    "金": ("jin", "chin", "kim"),
    "陆": ("lu", "luk"),
    "郝": ("hao",),
    "孔": ("kong", "kung"),
    "白": ("bai", "pai"),
    "崔": ("cui", "tsui"),
    "康": ("kang",),
    "毛": ("mao",),
    "邱": ("qiu", "chiu"),
    "秦": ("qin", "chin"),
    "江": ("jiang", "chiang"),
    "史": ("shi", "shih"),
    "顾": ("gu", "ku"),
    "侯": ("hou",),
    "邵": ("shao",),
    "孟": ("meng",),
    "龙": ("long", "lung"),
    "万": ("wan",),
    "段": ("duan", "tuan"),
    "雷": ("lei", "lui"),
    "钱": ("qian", "chien"),
    "汤": ("tang",),
    "尹": ("yin",),
    "黎": ("li", "lai"),
    "易": ("yi",),
    "常": ("chang",),
    "武": ("wu",),
    "乔": ("qiao", "chiao"),
    "贺": ("he", "ho"),
    "赖": ("lai",),
    "龚": ("gong", "kung"),
    "文": ("wen", "man"),
    "庞": ("pang",),
    "樊": ("fan",),
    "兰": ("lan",),
    "殷": ("yin",),
    "施": ("shi", "shih"),
    "陶": ("tao",),
    "洪": ("hong", "hung"),
    "翟": ("zhai", "di"),
    "安": ("an",),
    "颜": ("yan", "yen"),
    "倪": ("ni",),
    "严": ("yan", "yen"),
    "牛": ("niu",),
    "温": ("wen", "wan"),
    "芦": ("lu",),
    "季": ("ji", "chi"),
    "俞": ("yu",),
    "章": ("zhang", "chang"),
    "鲁": ("lu",),
    "葛": ("ge", "ko"),
    "伍": ("wu", "ng"),
    "韦": ("wei", "wai"),
    "申": ("shen",),
    "尤": ("you", "yu"),
    "毕": ("bi", "pi"),
    "聂": ("nie", "nieh"),
    "丛": ("cong",),
    "焦": ("jiao", "chiao"),
    "向": ("xiang", "hsiang"),
    "柳": ("liu",),
    "邢": ("xing", "hsing"),
    "路": ("lu",),
    "岳": ("yue",),
    "齐": ("qi", "chi"),
    "梅": ("mei", "mui"),
    "莫": ("mo", "mok"),
    "庄": ("zhuang", "chuang"),
    "辛": ("xin", "hsin"),
    "管": ("guan", "kuan"),
    "祝": ("zhu", "chu"),
    "左": ("zuo", "tso"),
    "涂": ("tu",),
    "谷": ("gu", "ku"),
    "祁": ("qi", "chi"),
    "时": ("shi", "shih"),
    "舒": ("shu",),
    "耿": ("geng", "keng"),
    "牟": ("mou", "mu"),
    "卜": ("bu", "pu"),
    "詹": ("zhan", "chan"),
    "关": ("guan", "kwan"),
    "苗": ("miao",),
    "凌": ("ling",),
    "费": ("fei",),
    "纪": ("ji", "chi"),
    "靳": ("jin", "chin"),
    "盛": ("sheng",),
    "童": ("tong", "tung"),
    "欧": ("ou", "au"),
    "甄": ("zhen", "chen"),
    "项": ("xiang",),
    "曲": ("qu", "chu"),
    "成": ("cheng",),
    "游": ("you", "yu"),
    "阳": ("yang",),
    "裴": ("pei",),
    "席": ("xi", "hsi"),
    "卫": ("wei",),
    "查": ("zha", "cha"),
    "屈": ("qu", "chu"),
    "鲍": ("bao", "pao"),
    "覃": ("qin", "tan"),
    "霍": ("huo", "fok"),
    "翁": ("weng", "ung"),
    "隋": ("sui",),
    "甘": ("gan", "kam"),
    "景": ("jing", "ching"),
    "薄": ("bo", "bao"),
    "单": ("shan", "dan"),
    "包": ("bao", "pao"),
    "司": ("si", "szu"),
    "柏": ("bai", "bo"),
    "宁": ("ning",),
    "柯": ("ke", "ko"),
    "阮": ("ruan", "yuen"),
    "桂": ("gui", "kuei"),
    "闵": ("min",),
    "解": ("xie", "jie"),
    "强": ("qiang",),
    "柴": ("chai",),
    "华": ("hua",),
    "车": ("che",),
    "冉": ("ran",),
    "房": ("fang",),
    "边": ("bian",),
    "饶": ("rao",),
    "瞿": ("qu",),
    "戚": ("qi",),
    "古": ("gu",),
    "米": ("mi",),
    "池": ("chi",),
    "滕": ("teng",),
    "晋": ("jin",),
    "邬": ("wu",),
    "臧": ("zang",),
    "褚": ("chu", "zhu"),
    "简": ("jian",),
    "娄": ("lou",),
    "穆": ("mu",),
    "党": ("dang",),
    "燕": ("yan",),
    "郎": ("lang",),
    "屠": ("tu",),
    "连": ("lian",),
    "郁": ("yu",),
    "商": ("shang",),
    "蒙": ("meng",),
    "喻": ("yu",),
    "窦": ("dou",),
    "冷": ("leng",),
    "卓": ("zhuo",),
    "仇": ("qiu", "chou"),
    "艾": ("ai",),
    "蓝": ("lan",),
    "巩": ("gong",),
    "乐": ("yue", "le"),
    "虞": ("yu",),
    "卞": ("bian",),
    "封": ("feng",),
    "楚": ("chu",),
    "佟": ("tong",),
    "匡": ("kuang",),
    "宗": ("zong",),
    "应": ("ying",),
    "鞠": ("ju",),
    "桑": ("sang",),
    "荆": ("jing",),
    "沙": ("sha",),
    "朴": ("piao", "park", "pu"),
}


def norm_title(title: str) -> str:
    s = (title or "").lower().strip()
    s = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def title_similarity(t1: str, t2: str) -> float:
    n1, n2 = norm_title(t1), norm_title(t2)
    if not n1 or not n2:
        return 0.0
    if n1 == n2:
        return 1.0
    return round(difflib.SequenceMatcher(None, n1, n2).ratio(), 4)


def single_author_surname_tokens(author: str) -> Set[str]:
    a_s = re.sub(r"[\s·•]+", " ", (author or "").strip()).strip()
    if not a_s:
        return set()
    cjk_chars = "".join(RE_CJK.findall(a_s))
    if cjk_chars:
        tokens: Set[str] = {cjk_chars}
        if len(cjk_chars) >= 3 and cjk_chars[:2] in COMPOUND_SURNAME_PINYIN:
            sname = cjk_chars[:2]
            tokens.add(sname)
            tokens.update(COMPOUND_SURNAME_PINYIN[sname])
        else:
            sname = cjk_chars[0]
            tokens.add(sname)
            if sname in CJK_SURNAME_PINYIN:
                tokens.update(CJK_SURNAME_PINYIN[sname])
        return tokens
    if "," in a_s:
        last = a_s.split(",", 1)[0].strip().lower()
        return {re.sub(r"[^a-z\-']", "", last)} if last else set()
    parts = a_s.split()
    if not parts:
        return set()
    # Handle GB/T style "WANG M" or "ZHANG W X" where first token is surname and trailing tokens are 1-letter initials
    if len(parts) >= 2 and all(len(p.rstrip(".")) == 1 for p in parts[1:]) and len(parts[0]) > 1:
        last = parts[0].strip().lower()
    else:
        last = parts[-1].strip().lower()
    clean_last = re.sub(r"[^a-z\-']", "", last)
    return {clean_last} if clean_last else set()


def extract_surnames(authors: List[str]) -> Set[str]:
    out: Set[str] = set()
    for a in authors:
        out.update(single_author_surname_tokens(a))
    return out


def author_overlap(a1: List[str], a2: List[str]) -> float:
    list1 = [single_author_surname_tokens(a) for a in a1 if single_author_surname_tokens(a)]
    list2 = [single_author_surname_tokens(a) for a in a2 if single_author_surname_tokens(a)]
    if not list1 or not list2:
        return 0.0
    used_j: Set[int] = set()
    matched = 0
    for s1 in list1:
        for j, s2 in enumerate(list2):
            if j not in used_j and (s1 & s2):
                matched += 1
                used_j.add(j)
                break
    denom = min(len(list1), len(list2))
    return round(matched / denom, 4) if denom else 0.0


def first_author_surnames(authors: List[str]) -> Set[str]:
    if not authors:
        return set()
    return single_author_surname_tokens(authors[0])


def first_page_of(pages: str) -> str:
    if not pages:
        return ""
    m = re.match(r"^\s*([A-Za-z]?\d+)", pages.strip())
    return m.group(1).lower() if m else ""


def is_preprint_record(rec: Dict[str, Any], indicators: List[str]) -> bool:
    if rec.get("entry_type") == "preprint":
        return True
    hay = f"{rec.get('venue', '')} {rec.get('doi', '')} {rec.get('url', '')} {rec.get('arxiv_id', '')}".lower()
    return any(ind in hay for ind in indicators) or bool(rec.get("arxiv_id") and not rec.get("doi"))


def is_preprint_doi(doi: str) -> bool:
    d = (doi or "").lower()
    return (
        d.startswith("10.48550/arxiv")
        or d.startswith("10.1101/")
        or d.startswith("10.26434/chemrxiv")
        or d.startswith("10.21203/rs.")
    )


def version_rank(rec: Dict[str, Any], pref_order: List[str], indicators: List[str]) -> Tuple[int, int, int, int]:
    is_pdf_only = 1 if rec.get("source_format") == "pdf_fulltext" else 0
    etype = "preprint" if is_preprint_record(rec, indicators) else rec.get("entry_type", "misc")
    try:
        rank = pref_order.index(etype)
    except ValueError:
        rank = len(pref_order)
    has_non_preprint_doi = 0 if (rec.get("doi") and not is_preprint_doi(rec["doi"])) else 1
    filled_count = sum(1 for k in ("authors", "title", "year", "venue", "volume", "issue", "pages", "doi", "abstract") if rec.get(k))
    return (is_pdf_only, rank, has_non_preprint_doi, -filled_count)


def evaluate_pair(
    r1: Dict[str, Any],
    r2: Dict[str, Any],
    rules: Dict[str, Any],
) -> Tuple[str, str, Dict[str, Any]]:
    th = rules.get("thresholds", {})
    indicators = rules.get("preprint_venue_indicators", [])

    d1, d2 = r1.get("doi", ""), r2.get("doi", "")
    a1_id, a2_id = r1.get("arxiv_id", ""), r2.get("arxiv_id", "")
    pm1, pm2 = r1.get("pmid", ""), r2.get("pmid", "")

    t_en_sim = max(
        title_similarity(r1.get("title_en", ""), r2.get("title_en", "")),
        title_similarity(r1.get("title_en", ""), r2.get("title", "")),
        title_similarity(r1.get("title", ""), r2.get("title_en", "")),
    )
    t_sim = max(
        title_similarity(r1.get("title", ""), r2.get("title", "")),
        t_en_sim,
        title_similarity(r1.get("title_zh", ""), r2.get("title_zh", "")),
    )
    a_ov = author_overlap(r1.get("authors", []), r2.get("authors", []))
    y1 = int(r1["year"]) if str(r1.get("year", "")).isdigit() else None
    y2 = int(r2["year"]) if str(r2.get("year", "")).isdigit() else None
    y_diff = abs(y1 - y2) if (y1 is not None and y2 is not None) else 0
    fa1, fa2 = first_author_surnames(r1.get("authors", [])), first_author_surnames(r2.get("authors", []))
    same_fa = bool(fa1 and fa2 and (fa1 & fa2))

    diag = {"title_similarity": t_sim, "author_overlap": a_ov, "year_diff": y_diff}

    # Tier 1: Exact Persistent ID (DOI / arXiv / PMID)
    if d1 and d2 and d1 == d2:
        return "MERGE", "Tier1_ExactDOI", diag
    if a1_id and a2_id and a1_id == a2_id:
        return "MERGE", "Tier1_ExactArXivID", diag
    if pm1 and pm2 and pm1 == pm2:
        return "MERGE", "Tier1_ExactPMID", diag

    # Anti-False-Merge Guard 1: Two distinct valid non-preprint DOIs
    if d1 and d2 and d1 != d2 and not is_preprint_doi(d1) and not is_preprint_doi(d2):
        return "KEEP_SEPARATE", "Guard_DistinctValidDOIs", diag

    # Tier 2: Preprint <-> Published Version
    p1 = is_preprint_record(r1, indicators)
    p2 = is_preprint_record(r2, indicators)
    if (
        (p1 != p2)
        and t_sim >= float(th.get("preprint_published_title_similarity", 0.90))
        and a_ov >= float(th.get("author_overlap_min", 0.50))
        and y_diff <= int(th.get("preprint_max_year_diff", 2))
    ):
        return "MERGE", "Tier2_PreprintPublishedMatch", diag

    # Tier 2B: Reference Full-Text PDF <-> Structured Bibliographic Entry
    is_pdf_pair = (r1.get("source_format") == "pdf_fulltext") != (r2.get("source_format") == "pdf_fulltext")
    if is_pdf_pair and t_sim >= float(th.get("pdf_fulltext_title_similarity", 0.88)) and (
        not r1.get("authors") or not r2.get("authors") or a_ov >= 0.50
    ) and y_diff <= 2:
        return "MERGE", "Tier2B_FullTextPDFMetadataMatch", diag

    # Tier 3A: Cross-DB / Same-Work High Title Match
    if (
        t_sim >= float(th.get("cross_db_title_similarity", 0.92))
        and (a_ov >= float(th.get("author_overlap_min", 0.50)) or (not r1.get("authors") or not r2.get("authors")))
        and y_diff <= int(th.get("cross_db_max_year_diff", 1))
    ):
        return "MERGE", "Tier3_CrossDBTitleAuthorMatch", diag

    # Tier 3B: Bilingual Cross-Database Match (CNKI Chinese <-> English Entry)
    is_bilingual_pair = (r1.get("language") != r2.get("language")) or (bool(r1.get("title_zh")) != bool(r2.get("title_zh")))
    if is_bilingual_pair:
        if (
            t_en_sim >= float(th.get("bilingual_title_en_similarity", 0.88))
            and (a_ov >= float(th.get("author_overlap_min", 0.50)) or not r1.get("authors") or not r2.get("authors"))
            and y_diff <= 1
        ):
            return "MERGE", "Tier3B_BilingualTitleEnMatch", diag

        vol1, vol2 = str(r1.get("volume") or "").strip(), str(r2.get("volume") or "").strip()
        iss1, iss2 = str(r1.get("issue") or "").strip(), str(r2.get("issue") or "").strip()
        fp1, fp2 = first_page_of(r1.get("pages", "")), first_page_of(r2.get("pages", ""))
        issue_compatible = (not iss1 or not iss2 or iss1 == iss2)
        if (
            y1 is not None
            and y2 is not None
            and y1 == y2
            and same_fa
            and a_ov >= float(th.get("author_overlap_min", 0.50))
            and vol1
            and vol1 == vol2
            and fp1
            and fp1 == fp2
            and issue_compatible
        ):
            return "MERGE", "Tier3B_BilingualAuthorYearVolPageMatch", diag

    # Anti-False-Merge Guard 2: Same first author + same year, distinct title
    if same_fa and y1 is not None and y2 is not None and y1 == y2 and t_sim < float(th.get("same_author_same_year_distinct_title_ceiling", 0.75)):
        return "KEEP_SEPARATE", "Guard_SameAuthorSameYearDistinctWork", diag

    return "NO_MATCH", "DistinctRecords", diag


def merge_cluster(
    cluster_idx: int,
    members: List[Dict[str, Any]],
    reasons: List[Dict[str, Any]],
    rules: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    pref_order = rules.get("version_preference_order", [])
    indicators = rules.get("preprint_venue_indicators", [])
    ordered = sorted(members, key=lambda r: version_rank(r, pref_order, indicators))
    primary = dict(ordered[0])
    ref_id = f"REF{cluster_idx:03d}"

    field_provenance: Dict[str, str] = {}
    field_conflicts: List[Dict[str, Any]] = []
    merged_versions: List[Dict[str, Any]] = []

    enrich_fields = (
        "title_zh", "title_en", "volume", "issue", "pages", "doi", "arxiv_id",
        "pmid", "url", "abstract", "fulltext_excerpt", "venue", "booktitle",
        "publisher", "school", "year",
    )
    for f in enrich_fields:
        if primary.get(f):
            field_provenance[f] = primary["raw_id"]

    orig_numbers: List[int] = []
    for m in ordered:
        on = m.get("orig_number")
        if isinstance(on, int) and on not in orig_numbers:
            orig_numbers.append(on)

    for other in ordered[1:]:
        merged_versions.append({
            "raw_id": other["raw_id"],
            "cite_key": other["cite_key"],
            "source_file": other["source_file"],
            "entry_type": other["entry_type"],
            "title": other.get("title", ""),
            "year": other.get("year", ""),
            "doi": other.get("doi", ""),
            "arxiv_id": other.get("arxiv_id", ""),
        })
        for f in enrich_fields:
            pval = str(primary.get(f) or "").strip()
            oval = str(other.get(f) or "").strip()
            if not oval:
                continue
            if not pval or (f == "venue" and pval == "PDF Full-Text Source" and oval != "PDF Full-Text Source"):
                primary[f] = oval
                field_provenance[f] = other["raw_id"]
            elif f in ("year", "pages", "volume") and pval != oval:
                is_preprint_pair = is_preprint_record(other, indicators) and not is_preprint_record(primary, indicators)
                is_pdf_other = other.get("source_format") == "pdf_fulltext"
                if not (is_preprint_pair and f == "year") and not is_pdf_other:
                    field_conflicts.append({
                        "ref_id": ref_id,
                        "field": f,
                        "canonical_value": pval,
                        "canonical_source": primary["raw_id"],
                        "conflicting_value": oval,
                        "conflicting_source": other["raw_id"],
                    })

    if not primary.get("authors"):
        for other in ordered[1:]:
            if other.get("authors"):
                primary["authors"] = other["authors"]
                field_provenance["authors"] = other["raw_id"]
                break

    eff_venue = primary.get("venue") or primary.get("booktitle") or primary.get("publisher") or primary.get("school") or (
        f"arXiv:{primary['arxiv_id']}" if primary.get("arxiv_id") else ""
    )
    missing = [
        fld
        for fld, val in (
            ("authors", primary.get("authors")),
            ("title", primary.get("title")),
            ("year", primary.get("year")),
            ("venue", eff_venue or primary.get("url")),
        )
        if not val
    ]
    canonical = {
        "ref_id": ref_id,
        "canonical_raw_id": primary["raw_id"],
        "cite_keys": list(dict.fromkeys(m["cite_key"] for m in ordered if m.get("cite_key"))),
        "orig_numbers": orig_numbers,
        "merged_raw_ids": [m["raw_id"] for m in ordered],
        "source_files": sorted(set(m["source_file"] for m in ordered)),
        "entry_type": primary["entry_type"],
        "language": primary["language"],
        "authors": primary.get("authors", []),
        "title": primary.get("title", ""),
        "title_zh": primary.get("title_zh", ""),
        "title_en": primary.get("title_en", ""),
        "year": primary.get("year", ""),
        "venue": primary.get("venue", ""),
        "booktitle": primary.get("booktitle", ""),
        "publisher": primary.get("publisher", ""),
        "school": primary.get("school", ""),
        "volume": primary.get("volume", ""),
        "issue": primary.get("issue", ""),
        "pages": primary.get("pages", ""),
        "doi": primary.get("doi", ""),
        "arxiv_id": primary.get("arxiv_id", ""),
        "pmid": primary.get("pmid", ""),
        "url": primary.get("url", ""),
        "abstract": primary.get("abstract", ""),
        "fulltext_excerpt": primary.get("fulltext_excerpt", ""),
        "missing_fields": missing,
        "field_provenance": field_provenance,
        "merged_versions": merged_versions,
        "merge_rationale": reasons,
    }
    return canonical, field_conflicts


def expand_numeric_spec(spec: str, num_map: Dict[str, str], max_valid_num: int) -> Optional[List[str]]:
    """Expand '1, 3-5' into ['REF001', 'REF003', 'REF004', 'REF005'] if all numbers validly resolve."""
    rids: List[str] = []
    parts = [p.strip() for p in spec.split(",") if p.strip()]
    if not parts:
        return None
    for part in parts:
        m_rng = re.match(r"^(\d+)\s*[-–—]\s*(\d+)$", part)
        if m_rng:
            a, b = int(m_rng.group(1)), int(m_rng.group(2))
            if a < 1 or b < a or b - a > 50 or b > max_valid_num:
                return None
            nums = list(range(a, b + 1))
        elif part.isdigit():
            v = int(part)
            if v < 1 or v > max_valid_num or v >= 1900:
                return None
            nums = [v]
        else:
            return None
        for v in nums:
            rid = num_map.get(str(v))
            if not rid:
                return None
            if rid not in rids:
                rids.append(rid)
    return rids if rids else None


def resolve_author_year_segment(seg: str, deduped_refs: List[Dict[str, Any]]) -> Optional[str]:
    m = re.match(
        r"^\s*([A-Z\u4e00-\u9fff][A-Za-z\u4e00-\u9fff\-']+)(?:\s*(?:and|&|和)\s*([A-Z\u4e00-\u9fff][A-Za-z\u4e00-\u9fff\-']+)|\s*(?:et\s+al\.?|等))?[,，\s]\s*((?:19|20)\d{2})([a-z])?\s*$",
        seg.strip(),
    )
    if not m:
        return None
    lead_tok = single_author_surname_tokens(m.group(1))
    sec_tok = single_author_surname_tokens(m.group(2)) if m.group(2) else set()
    yr = m.group(3)
    letter = m.group(4) or ""

    cands: List[Dict[str, Any]] = []
    for r in deduped_refs:
        if r.get("year") != yr or not r.get("authors"):
            continue
        fa = first_author_surnames(r["authors"])
        if not (fa & lead_tok):
            continue
        if sec_tok and len(r["authors"]) >= 2:
            sa = single_author_surname_tokens(r["authors"][1])
            if not (sa & sec_tok):
                continue
        cands.append(r)

    if not cands:
        return None
    cands.sort(key=lambda r: r.get("title", "").lower())
    if letter and len(cands) > (ord(letter) - ord("a")):
        return cands[ord(letter) - ord("a")]["ref_id"]
    return cands[0]["ref_id"]


def prelink_sentence_text(
    sent: Dict[str, Any],
    deduped_refs: List[Dict[str, Any]],
    key_to_ref: Dict[str, str],
    num_map: Dict[str, str],
    max_valid_num: int,
) -> Tuple[str, List[str], List[str]]:
    """
    Deterministically converts existing [k], ^[k], <sup>k</sup>, \\cite{key},
    and (Author, Year) citations in a sentence into canonical {{CITE:REFxxx}}
    placeholders so untouched sentences in Zero-Copy Patch Mode are preserved
    and renumbered automatically.
    """
    txt = sent.get("text", "")
    btype = sent.get("block_type", "prose")
    if btype in ("code_fence", "display_math", "latex_command") or "{{CITE:" in txt:
        return txt, [], []

    old_markers: List[str] = []
    linked_rids: List[str] = []
    lower_key_map = {k.lower(): v for k, v in key_to_ref.items()}

    # 1. LaTeX \cite{key1,key2} and \textsuperscript{1--3}
    def _sub_latex(m: re.Match[str]) -> str:
        full = m.group(0)
        inner_m = re.search(r"\{([^}]+)\}$", full)
        if not inner_m:
            return full
        inner = inner_m.group(1).strip()
        if full.startswith("\\textsuperscript"):
            rids = expand_numeric_spec(inner.replace("--", "-"), num_map, max_valid_num)
            if rids:
                old_markers.append(full)
                linked_rids.extend(r for r in rids if r not in linked_rids)
                return f"{{{{CITE:{','.join(rids)}}}}}"
            return full
        keys = [k.strip() for k in inner.split(",") if k.strip()]
        rids = []
        for k in keys:
            rid = key_to_ref.get(k) or lower_key_map.get(k.lower())
            if not rid:
                return full
            if rid not in rids:
                rids.append(rid)
        if rids:
            old_markers.append(full)
            linked_rids.extend(r for r in rids if r not in linked_rids)
            return f"{{{{CITE:{','.join(rids)}}}}}"
        return full

    txt = re.sub(r"\\(?:cite|citep|citet|parencite|textcite|autocite|textsuperscript)(?:\[[^\]]*\])*\{[^}]+\}", _sub_latex, txt)

    # 2. HTML <sup>1–3</sup>
    def _sub_sup(m: re.Match[str]) -> str:
        full = m.group(0)
        inner = re.sub(r"</?sup>", "", full, flags=re.IGNORECASE).strip()
        rids = expand_numeric_spec(inner, num_map, max_valid_num)
        if rids:
            old_markers.append(full)
            linked_rids.extend(r for r in rids if r not in linked_rids)
            return f"{{{{CITE:{','.join(rids)}}}}}"
        return full

    txt = re.sub(r"<sup>\s*\d+(?:\s*[-–—,]\s*\d+)*\s*</sup>", _sub_sup, txt, flags=re.IGNORECASE)

    # 3. Bracket numeric [1], [1, 2-4], ^[1] (avoiding [^footnote] and markdown links [txt](url))
    def _sub_bracket(m: re.Match[str]) -> str:
        full = m.group(0)
        end_pos = m.end()
        if end_pos < len(txt) and txt[end_pos] == "(":
            return full
        inner = full.lstrip("^").strip("[]").strip()
        rids = expand_numeric_spec(inner, num_map, max_valid_num)
        if rids:
            old_markers.append(full)
            linked_rids.extend(r for r in rids if r not in linked_rids)
            return f"{{{{CITE:{','.join(rids)}}}}}"
        return full

    txt = re.sub(r"\^?\[\s*\d+(?:\s*[-–—,]\s*\d+)*\s*\]", _sub_bracket, txt)

    # 4. Footnote citation [^1]
    def _sub_fn(m: re.Match[str]) -> str:
        full = m.group(0)
        inner = full[2:-1].strip()
        if inner.isdigit():
            rid = num_map.get(str(int(inner))) or key_to_ref.get(f"orig_{inner}")
            if rid:
                old_markers.append(full)
                if rid not in linked_rids:
                    linked_rids.append(rid)
                return f"{{{{CITE:{rid}}}}}"
        return full

    txt = re.sub(r"\[\^(\d+)\](?!:)", _sub_fn, txt)

    # 5. Author-Year parenthetical (Zhang et al., 2023; Wang & Li, 2024)
    def _sub_ay(m: re.Match[str]) -> str:
        full = m.group(0)
        inner = full[1:-1].strip()
        segs = [x.strip() for x in re.split(r"[;；]", inner) if x.strip()]
        rids: List[str] = []
        for seg in segs:
            rid = resolve_author_year_segment(seg, deduped_refs)
            if not rid:
                return full
            if rid not in rids:
                rids.append(rid)
        if rids:
            old_markers.append(full)
            linked_rids.extend(r for r in rids if r not in linked_rids)
            return f"{{{{CITE:{','.join(rids)}}}}}"
        return full

    txt = re.sub(
        r"\((?:[A-Z\u4e00-\u9fff][A-Za-z\u4e00-\u9fff\-']+(?:\s*(?:and|&|和)\s*[A-Z\u4e00-\u9fff][A-Za-z\u4e00-\u9fff\-']+|\s*(?:et\s+al\.?|等))?[,，\s]\s*(?:19|20)\d{2}[a-z]?(?:\s*[;；]\s*)?)+\)",
        _sub_ay,
        txt,
    )

    return txt, old_markers, linked_rids


def main() -> int:
    parser = argparse.ArgumentParser(description="Explainable multi-tier bibliography deduplication & citation pre-linker.")
    parser.add_argument("--parsed", type=Path, required=True, help="Path to parsed_case.json")
    parser.add_argument("--rules", type=Path, default=DEFAULT_RULES, help="Path to dedup_rules.json")
    parser.add_argument("--out", type=Path, required=True, help="Output deduped_refs.json")
    parser.add_argument("--draft-plan", type=Path, default=None, help="Optional output path for pre-linked citation_plan_draft.json")
    args = parser.parse_args()

    parsed = json.loads(args.parsed.read_text(encoding="utf-8-sig"))
    rules = json.loads(args.rules.read_text(encoding="utf-8"))
    raw_refs: List[Dict[str, Any]] = parsed.get("raw_references", [])

    n = len(raw_refs)
    tier_priority = {
        "Tier1_ExactDOI": 1,
        "Tier1_ExactArXivID": 1,
        "Tier1_ExactPMID": 1,
        "Tier2_PreprintPublishedMatch": 2,
        "Tier2B_FullTextPDFMetadataMatch": 2,
        "Tier3_CrossDBTitleAuthorMatch": 3,
        "Tier3B_BilingualTitleEnMatch": 4,
        "Tier3B_BilingualAuthorYearVolPageMatch": 4,
    }

    candidate_merges: List[Tuple[int, float, int, int, str, Dict[str, Any]]] = []
    kept_separate: List[Dict[str, Any]] = []
    forbidden_pairs: Set[Tuple[int, int]] = set()

    for i in range(n):
        for j in range(i + 1, n):
            decision, rationale, diag = evaluate_pair(raw_refs[i], raw_refs[j], rules)
            if decision == "MERGE":
                prio = tier_priority.get(rationale, 5)
                candidate_merges.append((prio, -diag["title_similarity"], i, j, rationale, diag))
            elif decision == "KEEP_SEPARATE":
                forbidden_pairs.add((i, j))
                kept_separate.append({
                    "raw_id_a": raw_refs[i]["raw_id"],
                    "raw_id_b": raw_refs[j]["raw_id"],
                    "title_a": raw_refs[i].get("title", ""),
                    "title_b": raw_refs[j].get("title", ""),
                    "guard_reason": rationale,
                    **diag,
                })

    # Union-Find with Transitive Anti-False-Merge Guard
    parent = list(range(n))
    comp_members: Dict[int, Set[int]] = {i: {i} for i in range(n)}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def can_union_safely(rx: int, ry: int) -> Tuple[bool, Optional[Tuple[int, int]]]:
        for u in comp_members[rx]:
            for v in comp_members[ry]:
                pair = (u, v) if u < v else (v, u)
                if pair in forbidden_pairs:
                    return False, pair
                du, dv = raw_refs[u].get("doi", ""), raw_refs[v].get("doi", "")
                if du and dv and du != dv and not is_preprint_doi(du) and not is_preprint_doi(dv):
                    return False, pair
        return True, None

    candidate_merges.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    merge_edges: List[Dict[str, Any]] = []

    for _, _, i, j, rationale, diag in candidate_merges:
        ri, rj = find(i), find(j)
        if ri == rj:
            merge_edges.append({
                "raw_id_a": raw_refs[i]["raw_id"],
                "raw_id_b": raw_refs[j]["raw_id"],
                "rationale": rationale,
                **diag,
            })
            continue
        ok, conflict_pair = can_union_safely(ri, rj)
        if not ok and conflict_pair is not None:
            cu, cv = conflict_pair
            kept_separate.append({
                "raw_id_a": raw_refs[i]["raw_id"],
                "raw_id_b": raw_refs[j]["raw_id"],
                "title_a": raw_refs[i].get("title", ""),
                "title_b": raw_refs[j].get("title", ""),
                "guard_reason": f"Guard_TransitiveConflictBlocked(via {raw_refs[cu]['raw_id']} vs {raw_refs[cv]['raw_id']})",
                **diag,
            })
            continue
        # Union rj into smaller root index for deterministic ordering
        if ri > rj:
            ri, rj = rj, ri
        parent[rj] = ri
        comp_members[ri].update(comp_members[rj])
        del comp_members[rj]
        merge_edges.append({
            "raw_id_a": raw_refs[i]["raw_id"],
            "raw_id_b": raw_refs[j]["raw_id"],
            "rationale": rationale,
            **diag,
        })

    clusters: Dict[int, List[int]] = {}
    for i in range(n):
        clusters.setdefault(find(i), []).append(i)

    deduped_refs: List[Dict[str, Any]] = []
    all_conflicts: List[Dict[str, Any]] = []
    raw_to_ref: Dict[str, str] = {}
    key_to_ref: Dict[str, str] = {}
    orig_num_to_ref: Dict[str, str] = {}
    seq_num_to_ref: Dict[str, str] = {}

    for c_idx, (_, idxs) in enumerate(sorted(clusters.items()), start=1):
        members = [raw_refs[i] for i in idxs]
        member_ids = {m["raw_id"] for m in members}
        c_reasons = [e for e in merge_edges if e["raw_id_a"] in member_ids and e["raw_id_b"] in member_ids]
        canonical, conflicts = merge_cluster(c_idx, members, c_reasons, rules)
        deduped_refs.append(canonical)
        all_conflicts.extend(conflicts)
        for m in members:
            raw_to_ref[m["raw_id"]] = canonical["ref_id"]
            if m.get("cite_key"):
                key_to_ref[m["cite_key"]] = canonical["ref_id"]
            if isinstance(m.get("orig_number"), int):
                orig_num_to_ref.setdefault(str(m["orig_number"]), canonical["ref_id"])

    for seq_i, r in enumerate(raw_refs, start=1):
        seq_num_to_ref[str(seq_i)] = raw_to_ref[r["raw_id"]]

    effective_num_map = dict(seq_num_to_ref)
    effective_num_map.update(orig_num_to_ref)
    max_valid_num = max([int(k) for k in effective_num_map.keys() if k.isdigit()] + [0])

    # Pre-link existing manuscript citations into citation_plan_draft.json
    draft_sentences: List[Dict[str, Any]] = []
    prelinked_count = 0
    for s in parsed.get("manuscript_sentences", []):
        new_txt, old_m, rids = prelink_sentence_text(s, deduped_refs, key_to_ref, effective_num_map, max_valid_num)
        if rids:
            prelinked_count += 1
        draft_sentences.append({
            "sentence_id": s["sentence_id"],
            "section": s.get("section", "Body"),
            "paragraph_id": s.get("paragraph_id", ""),
            "block_type": s.get("block_type", "prose"),
            "is_structural_block": s.get("is_structural_block", False),
            "is_heading": s.get("is_heading", False),
            "is_list_item": s.get("is_list_item", False),
            "is_caption": s.get("is_caption", False),
            "original_text": s.get("text", ""),
            "text_with_placeholders": new_txt,
            "action": "renumber_only" if rids else "unchanged",
            "old_citation_markers": old_m if old_m else s.get("existing_citation_markers", []),
            "prelinked_ref_ids": rids,
        })

    draft_plan_path = args.draft_plan if args.draft_plan is not None else (args.out.parent / "citation_plan_draft.json")
    draft_payload = {
        "case_id": parsed.get("case_id", "local-citation-case"),
        "target_style": parsed.get("target_style", "gbt7714_numeric"),
        "patch_mode_ready": True,
        "prelinked_sentence_count": prelinked_count,
        "note": (
            "Pre-populated draft plan with existing manuscript citations resolved to {{CITE:REFxxx}}. "
            "You may edit this file directly into citation_plan.json OR write a compact Zero-Copy Patch "
            "containing only modified/inserted/deleted sentences."
        ),
        "sentences": draft_sentences,
        "claim_alignments": [],
        "uncertainty": [],
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    draft_plan_path.parent.mkdir(parents=True, exist_ok=True)
    draft_plan_path.write_text(json.dumps(draft_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    merged_groups = [r for r in deduped_refs if len(r["merged_raw_ids"]) > 1]
    output = {
        "case_id": parsed.get("case_id", "local-citation-case"),
        "raw_count": n,
        "deduplicated_count": len(deduped_refs),
        "merged_duplicate_groups": len(merged_groups),
        "prelinked_sentence_count": prelinked_count,
        "draft_plan_path": str(draft_plan_path),
        "kept_separate_audit": kept_separate,
        "field_conflicts": all_conflicts,
        "raw_id_to_ref_id": raw_to_ref,
        "cite_key_to_ref_id": key_to_ref,
        "orig_number_to_ref_id": orig_num_to_ref,
        "sequence_number_to_ref_id": seq_num_to_ref,
        "references": deduped_refs,
    }
    args.out.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "status": "ok",
        "raw_count": n,
        "deduplicated_count": len(deduped_refs),
        "merged_duplicate_groups": len(merged_groups),
        "kept_separate_guarded": len(kept_separate),
        "field_conflicts": len(all_conflicts),
        "prelinked_sentence_count": prelinked_count,
        "draft_plan": str(draft_plan_path),
        "out": str(args.out),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
