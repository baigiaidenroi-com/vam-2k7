#!/usr/bin/env python3
"""VAM Book Engine v8.7.0 (GD 2) — Narrative Zero-Omission Book Deep Digest v2:
  1. Word-density adaptive windows (900-1350 words/window, 2-5 pages, chapter-locked)
     + skips COVER / COPYRIGHT / TOC / BLANK boilerplate + 2-way context carry
  2. Narrative Study Edition prompt (max_tokens=6144, target 45-55% content retention):
     follows the book's exact natural flow, preserves 100% examples/stories/lists/tables/IPA,
     weaves contextual verbatim quotes as clean blockquotes `> "..." — (Tr.X)` (NO backticks!)
  3. Upgraded 2-Layer Verbatim Quote Guard (strips backticks, rejects ISBN/NXB boilerplate,
     >=0.92 exact verify, 0.68..0.91 auto-repair verbatim, <0.68 strip "")
  4. Chapter Synthesis Card (oneLiner + corePoints + toolsAndResources + actionSteps) per chapter
  5. 5TB Checkpoint every 5 windows + PAUSED_QUOTA protection + Clean MS Word Plain-Text export
"""
from __future__ import annotations

import difflib
import concurrent.futures
import gc
import json
import re
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

from .triage_layout import classify_front_back_matter
from .vision_reader import QuotaExhaustedError

_PAGE_MARK_RX = re.compile(
    r"<!--\s*Trang\s+(\d+)(?:\s*\([^)]*\))?(?:\s*\[MATTER:([A-Z]+)\])?\s*-->",
    re.IGNORECASE,
)
_FIG_TAG_RX = re.compile(r"\[\[FIG:[^\]]+\]\]")
_SENT_SPLIT_RX = re.compile(r"(?<=[.!?…])\s+")
_BACKTICK_QUOTE_RX = re.compile(r'`+\s*(["“][^"”\n]{12,500}["”])\s*`+')
_QUOTE_RX = re.compile(r'(?:"([^"\n]{22,480})"|“([^”\n]{22,480})”)')
_BOILERPLATE_QUOTE_RX = re.compile(
    r"(isbn[\s:\-]*978|nhà\s+xuất\s+bản|in\s+[\d.,]+\s+cuốn|khổ\s+\d+\s*[x×]\s*\d+|"
    r"vpgd\s*:|công\s+ty\s+tnhh\s+mtv\s+in|đt\s*:\s*\(?\d{2,4}\)?|chịu\s+trách\s+nhiệm\s+xuất\s+bản|"
    r"giấy\s+phép\s+xuất\s+bản|mục\s+lục|nộp\s+lưu\s+chiểu)",
    re.IGNORECASE,
)
_QUOTA_ERR_RX = re.compile(
    r"(quota|resource_exhausted|429|rpd|chưa có key sống|hết hạn mức|rate limit|all.*exhausted)",
    re.IGNORECASE,
)


def _norm_for_match(s: str) -> str:
    t = str(s or "").lower()
    t = t.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    t = re.sub(r"[^\w\sÀ-ỹ]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _extract_edge_sentences(text: str, from_end: bool = True, count: int = 2) -> str:
    clean = _FIG_TAG_RX.sub("", str(text or "")).strip()
    if not clean:
        return ""
    sents = [s.strip() for s in _SENT_SPLIT_RX.split(clean) if len(s.strip()) >= 12]
    if not sents:
        return clean[-260:] if from_end else clean[:260]
    picked = sents[-count:] if from_end else sents[:count]
    return " ".join(picked)[:360]


def _split_chapter_into_pages(chapter: Dict[str, Any]) -> List[Dict[str, Any]]:
    md = str(chapter.get("markdown") or "")
    matches = list(_PAGE_MARK_RX.finditer(md))
    pages: List[Dict[str, Any]] = []
    if matches:
        total_est = max(int(chapter.get("endPage") or 1), max(int(m.group(1)) for m in matches))
        for i, m in enumerate(matches):
            pnum = int(m.group(1))
            mk = str(m.group(2) or "").upper()
            st = m.end()
            en = matches[i + 1].start() if i + 1 < len(matches) else len(md)
            txt = _FIG_TAG_RX.sub("", md[st:en]).strip()
            if not mk:
                mk = classify_front_back_matter(txt, pnum, max(total_est, 100))["kind"]
            pages.append({"page": pnum, "text": txt, "words": len(txt.split()), "matterKind": mk})
        return pages
    # Fallback when chapter has no page markers: virtual slices of ~380 words
    raw = _FIG_TAG_RX.sub("", md).strip()
    words = raw.split()
    if not words:
        return []
    sp = int(chapter.get("startPage") or 1)
    ep = int(chapter.get("endPage") or sp)
    step = 380
    total_v = max(1, (len(words) + step - 1) // step)
    for vi in range(total_v):
        chunk = " ".join(words[vi * step : (vi + 1) * step])
        est_p = sp + int(round((ep - sp) * (vi / max(1, total_v - 1)))) if total_v > 1 else sp
        pages.append({"page": est_p, "text": chunk, "words": len(chunk.split()), "matterKind": "BODY"})
    return pages


def build_adaptive_windows(chapters: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Word-density adaptive windowing (target 900-1350 words, 2-5 pages, hard chapter lock).
    Dense textbook pages (600-850w/p) stay compact (2p/window) so AI retains 45-55% full depth!
    """
    windows: List[Dict[str, Any]] = []
    for ch in chapters:
        ch_idx = int(ch.get("idx") or 1)
        ch_title = str(ch.get("title") or f"Chương {ch_idx}").strip()
        raw_pages = _split_chapter_into_pages(ch)
        real_pages = [p for p in raw_pages if p["words"] >= 40 and str(p.get("matterKind") or "BODY") == "BODY"]
        if not real_pages:
            continue

        ch_wins: List[Dict[str, Any]] = []
        i = 0
        n = len(real_pages)
        while i < n:
            grp = [real_pages[i]]
            w_sum = real_pages[i]["words"]
            j = i + 1
            # Target 900..1350 words, strict cap <= 5 pages
            while j < n and len(grp) < 5:
                nxt_w = real_pages[j]["words"]
                # If single page is already ultra-dense (>= 1250 words), keep it solo!
                if w_sum >= 1250:
                    break
                # Stop once >= 2 pages and adding next page pushes over 1420 words
                if len(grp) >= 2 and (w_sum >= 980 or (w_sum + nxt_w) > 1420):
                    break
                # Even on page 1 -> 2, avoid creating a monster > 1650 words
                if (w_sum + nxt_w) > 1650:
                    break
                grp.append(real_pages[j])
                w_sum += nxt_w
                j += 1

            # Merge tiny 1-page orphan at chapter end only if <= 5 pages & <= 1650 words
            if (n - j) == 1 and len(grp) < 5 and real_pages[j]["words"] < 550 and (w_sum + real_pages[j]["words"]) <= 1650:
                grp.append(real_pages[j])
                w_sum += real_pages[j]["words"]
                j += 1

            p_start = grp[0]["page"]
            p_end = grp[-1]["page"]
            labeled_body = "\n\n".join(f"[TRANG {p['page']}]\n{p['text']}" for p in grp)
            raw_plain = "\n\n".join(p["text"] for p in grp)
            ch_wins.append({
                "key": f"ch{ch_idx:02d}_w{len(ch_wins) + 1:02d}_p{p_start}_{p_end}",
                "chapterIdx": ch_idx,
                "chapterTitle": ch_title,
                "winInChapter": len(ch_wins) + 1,
                "startPage": p_start,
                "endPage": p_end,
                "pageCount": len(grp),
                "sourceWords": w_sum,
                "labeledText": labeled_body,
                "rawText": raw_plain,
                "prevContext": "",
                "nextContext": "",
            })
            i = j

        for k, wobj in enumerate(ch_wins):
            if k > 0:
                wobj["prevContext"] = _extract_edge_sentences(ch_wins[k - 1]["rawText"], from_end=True, count=2)
            if k + 1 < len(ch_wins):
                wobj["nextContext"] = _extract_edge_sentences(ch_wins[k + 1]["rawText"], from_end=False, count=2)
            windows.append(wobj)

    for idx_all, wobj in enumerate(windows, start=1):
        wobj["globalIdx"] = idx_all
        wobj["globalTotal"] = len(windows)
    return windows


def _find_best_verbatim_span(quote: str, source_text: str) -> Tuple[float, str]:
    q_norm = _norm_for_match(quote)
    if len(q_norm) < 16 or not source_text:
        return 0.0, ""
    s_norm = _norm_for_match(source_text)
    if q_norm in s_norm:
        q_tokens = q_norm.split()
        first_tok = re.escape(q_tokens[0])
        last_tok = re.escape(q_tokens[-1])
        m_exact = re.search(rf"{first_tok}[\s\S]{{0,{len(quote) + 70}}}?{last_tok}", source_text, re.IGNORECASE)
        return 1.0, (m_exact.group(0).strip() if m_exact else quote)

    raw_segs = [x.strip() for x in re.split(r"(?<=[.!?…\n])\s+", source_text) if len(x.strip()) >= 16]
    cands = list(raw_segs)
    for idx in range(len(raw_segs) - 1):
        cands.append(raw_segs[idx] + " " + raw_segs[idx + 1])

    best_score = 0.0
    best_span = ""
    q_words = set(q_norm.split())
    for cand in cands:
        c_norm = _norm_for_match(cand)
        if not c_norm:
            continue
        c_words = set(c_norm.split())
        ov = len(q_words & c_words) / max(1, len(q_words))
        if ov < 0.45:
            continue
        sm = difflib.SequenceMatcher(None, q_norm, c_norm)
        if len(c_norm) > len(q_norm) * 1.35:
            mb = sm.find_longest_match(0, len(q_norm), 0, len(c_norm))
            ratio = (2.0 * mb.size) / max(1, len(q_norm) + min(len(c_norm), len(q_norm) + 25))
            sub_start = max(0, mb.b - mb.a)
            sub_c = c_norm[sub_start : sub_start + len(q_norm) + 15]
            ratio = max(ratio, difflib.SequenceMatcher(None, q_norm, sub_c).ratio())
        else:
            ratio = sm.ratio()
        if ratio > best_score:
            best_score = ratio
            best_span = cand.strip(" \t\r\n\"“”`")
    return round(best_score, 3), best_span


def sanitize_digest_markdown(raw_md: str) -> str:
    """Clean stray backticks wrapping quotes (fixes `\"...\"`), markdown fences, and duplicate blank lines."""
    s = str(raw_md or "").strip()
    s = re.sub(r"^```(?:markdown|md)?\s*\n?", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\n?```\s*$", "", s).strip()
    # Unwrap backticks around quoted text: `"..."` or `“...”` -> "..."
    s = _BACKTICK_QUOTE_RX.sub(lambda m: m.group(1), s)
    # Collapse doubled quotes ""..."" -> "..."
    s = re.sub(r'"{2,}([^"\n]{10,})"{2,}', r'"\1"', s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def verify_and_repair_quotes(
    digest_md: str,
    raw_window_text: str,
    start_page: int,
    end_page: int,
) -> Tuple[str, List[Dict[str, Any]], Dict[str, int]]:
    """Upgraded 2-Layer Verbatim Quote Guard:
      - Strips stray backticks first
      - Rejects ISBN / publisher / TOC boilerplate quotes
      - score >= 0.92 -> Verified verbatim ""
      - 0.68 <= score < 0.92 -> Auto-repaired to 100% EXACT source substring ""
      - score < 0.68 -> Unverified paraphrase -> strips outer "" (0 fake quotes!)
    """
    cleaned_in = sanitize_digest_markdown(digest_md)
    verified_quotes: List[Dict[str, Any]] = []
    seen_q: set = set()
    stats = {"verified": 0, "repaired": 0, "stripped": 0, "boilerplateRejected": 0}

    def _repl(m: re.Match) -> str:
        inner = (m.group(1) or m.group(2) or "").strip()
        if len(inner) < 22:
            return m.group(0)
        if _BOILERPLATE_QUOTE_RX.search(inner):
            stats["boilerplateRejected"] += 1
            return inner

        score, best_span = _find_best_verbatim_span(inner, raw_window_text)
        page_lbl = f"Tr.{start_page}" if start_page == end_page else f"Tr.{start_page}–{end_page}"
        tail_ctx = cleaned_in[m.end() : m.end() + 28]
        m_tr = re.search(r"\(Tr\.?\s*(\d+(?:[\-–]\d+)?)\)", tail_ctx, re.IGNORECASE)
        if m_tr:
            page_lbl = f"Tr.{m_tr.group(1)}"

        if score >= 0.92:
            stats["verified"] += 1
            qk = _norm_for_match(inner)[:80]
            if qk not in seen_q:
                seen_q.add(qk)
                verified_quotes.append({"quote": inner, "page": page_lbl, "score": score, "repaired": False})
            return f'"{inner}"'
        if score >= 0.68 and best_span and len(best_span) <= 480 and not _BOILERPLATE_QUOTE_RX.search(best_span):
            stats["repaired"] += 1
            qk = _norm_for_match(best_span)[:80]
            if qk not in seen_q:
                seen_q.add(qk)
                verified_quotes.append({"quote": best_span, "page": page_lbl, "score": score, "repaired": True})
            return f'"{best_span}"'
        stats["stripped"] += 1
        return inner

    fixed_md = _QUOTE_RX.sub(_repl, cleaned_in)
    return fixed_md, verified_quotes, stats


def is_digest_window_shallow(digest_md: str, source_words: int) -> bool:
    """Deep Quality Gate v2: enforces rich 40-55% study retention (no lazy bullet skimming!)."""
    out_words = len(str(digest_md or "").split())
    if source_words >= 900:
        return out_words < max(320, int(source_words * 0.28))
    if source_words >= 450:
        return out_words < max(160, int(source_words * 0.30))
    return out_words < 65


def _build_digest_prompt(
    book_title: str,
    book_mode: str,
    wobj: Dict[str, Any],
    reinforce: bool = False,
) -> str:
    edu_extra = (
        "- ĐẶC THÙ SÁCH TIẾNG ANH: GIỮ NGUYÊN 100% mọi câu ví dụ tiếng Anh, mẫu thoại, phiên âm IPA (/.../), "
        "tên sách/giáo trình/audio/phim/app, bài tập mẫu và bảng ngữ pháp (dùng bảng Markdown `| Cột 1 | Cột 2 |`). TUYỆT ĐỐI KHÔNG DỊCH MẤT TIẾNG ANH!\n"
        if book_mode == "EDU_LANG"
        else "- ĐẶC THÙ SÁCH NUÔI DẠY CON / KỸ NĂNG: GIỮ NGUYÊN 100% câu thoại mẫu (Nên nói vs Tránh nói), mốc độ tuổi, câu chuyện gia đình thực tế và danh mục học liệu/công cụ.\n"
    )
    reinf_note = (
        "\n⚠️ BỔ SUNG QUAN TRỌNG (LƯỢT TRƯỚC QUÁ NGẮN — BỊ THIẾU KIẾN THỨC): Hãy bóc tách SÂU VÀ ĐẦY ĐẶN HƠN GẤP ĐÔI! "
        "Giữ trọn mọi lý giải 'vì sao', mọi ví dụ minh họa, câu chuyện cụ thể, từng bước thực hành và trích dẫn nguyên văn đặt đúng chỗ!\n"
        if reinforce
        else ""
    )
    ctx_prev = f"\n[NGỮ CẢNH NỐI MẠCH TRƯỚC — chỉ để nối ý, KHÔNG tóm lại]: {wobj['prevContext']}" if wobj.get("prevContext") else ""
    ctx_next = f"\n[NGỮ CẢNH NỐI MẠCH SAU — chỉ để không cụt ý, KHÔNG tóm lại]: {wobj['nextContext']}" if wobj.get("nextContext") else ""
    target_min = max(320, int(wobj["sourceWords"] * 0.40))
    target_max = max(550, int(wobj["sourceWords"] * 0.60))

    return (
        f"BẠN LÀ BIÊN TẬP VIÊN TẠO 'BẢN TINH CHẤT ĐỌC THAY SÁCH 100%' (SÁCH TIẾNG VIỆT — KHÔNG DỊCH).\n"
        f"Cuốn sách: {book_title} | Chương {wobj['chapterIdx']}: {wobj['chapterTitle']}\n"
        f"Mẻ hiện tại: Trang {wobj['startPage']}–{wobj['endPage']} ({wobj['sourceWords']} từ gốc -> mục tiêu bản tinh chất ~{target_min}–{target_max} từ).\n"
        "MỤC TIÊU TỐI THƯỢNG: Người dùng KHÔNG CẦN MỞ SÁCH GỐC nhưng đọc bản này vẫn hiểu SÂU, RÕ MẠCH, ĐỦ 100% luận điểm, cơ chế, ví dụ, câu chuyện, công cụ và trích dẫn nguyên văn của tác giả!\n\n"
        "QUY TẮC TRÌNH BÀY (BẮT BUỘC — VIẾT MẠCH LẠC NHƯ SÁCH TINH GỌN, KHÔNG XÉ VỤN THÀNH 6 HỘP RỜI RẠC):\n"
        f"1. Dòng đầu tiên là tiêu đề mẻ: `### [Tr. {wobj['startPage']}–{wobj['endPage']}] <Tiêu đề súc tích bao trùm nội dung mẻ>`\n"
        "2. Chia nội dung theo ĐÚNG MẠCH DẠY HỌC TỰ NHIÊN của tác giả bằng các tiểu mục `#### <Tên ý chính / đề mục nhỏ>`:\n"
        "   - Diễn giải mạch lạc, gãy gọn nhưng ĐẦY ĐỦ: giữ trọn luận điểm + lý lẽ 'vì sao' + từng bước thực hành + câu chuyện/ví dụ thực tế + con số nghiên cứu + lưu ý/bẫy sai lầm.\n"
        "   - Khi tác giả liệt kê danh sách (VD: 6 bộ tài liệu, 5 bước, 4 sai lầm), BẮT BUỘC ghi đủ 100% từng mục kèm mô tả ngắn (cấm dùng 'v.v.', 'và nhiều cách khác').\n"
        "   - Bảng biểu / so sánh dùng bảng Markdown gọn đẹp.\n"
        "3. TRÍCH DẪN NGUYÊN VĂN ĐÚNG NGỮ CẢNH (RẤT QUAN TRỌNG):\n"
        "   - Khi gặp câu chốt tư duy, câu thoại mẫu hoặc định nghĩa đắt giá của tác giả, lồng NGAY DƯỚI ĐOẠN LIÊN QUAN dưới dạng trích dẫn khối:\n"
        "     `> \"Chép chính xác 100% từng ký tự từ văn bản gốc.\" — (Tr.X)`\n"
        "   - CẤM dùng dấu backtick (`` ` ``) bọc quanh câu trích dẫn! CẤM gom trích dẫn thành một đống rời rạc vô nghĩa ở cuối mẻ! CẤM trích thông tin NXB/ISBN/Mục lục!\n"
        "   - Nếu diễn giải theo ý hiểu (không chép đúng từng chữ), TUYỆT ĐỐI KHÔNG đặt trong ngoặc kép `\"\"`.\n"
        "4. NHẤN ĐỎ ĐIỂM SỐNG CÒN (TỐI ĐA 1–3 CỤM TỪ/MẺ): Dùng đúng cú pháp `!!cụm từ cảnh báo hoặc nguyên tắc cốt tử!!` (KHÔNG lạm dụng quá 3 chỗ) để làm nổi bật điều tuyệt đối không được làm sai.\n"
        "5. Kết thúc mẻ bằng ĐÚNG 1 hộp chốt gọn 2–3 dòng:\n"
        f"   `> 📌 **Chốt nhớ & Hành động (Tr.{wobj['startPage']}–{wobj['endPage']}):** <2-3 điểm hành động cụ thể rút ra từ mẻ này>`\n"
        + edu_extra
        + "5. Không viết lời mở đầu/chào hỏi. Trả thẳng nội dung Markdown."
        + reinf_note
        + ctx_prev
        + f"\n\n=== VĂN BẢN GỐC TRANG {wobj['startPage']}–{wobj['endPage']} ===\n"
        + wobj["labeledText"][:16500]
        + ctx_next
    )


def _extract_json_object_safe(raw: str) -> Optional[Dict[str, Any]]:
    s = str(raw or "").strip()
    s = re.sub(r"^```(?:json)?\s*\n?", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\n?```\s*$", "", s).strip()
    m = re.search(r"\{[\s\S]*\}", s)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _normalize_critique_blueprint(obj: Optional[Dict[str, Any]], wobj: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    o = obj if isinstance(obj, dict) else {}
    cr = o.get("critique") if isinstance(o.get("critique"), dict) else {}
    bp = o.get("blueprint") if isinstance(o.get("blueprint"), dict) else {}

    cmp_rows = []
    for r in (cr.get("compareRows") or []):
        if isinstance(r, dict):
            bs = str(r.get("bookSays") or "").strip()[:220]
            rc = str(r.get("realityCheck") or "").strip()[:260]
            if bs or rc:
                cmp_rows.append({"bookSays": bs, "realityCheck": rc})
        if len(cmp_rows) >= 3:
            break

    critique = {
        "sharpInsight": str(cr.get("sharpInsight") or "").strip()[:360],
        "compareRows": cmp_rows,
        "blindSpots": [str(x).strip()[:240] for x in (cr.get("blindSpots") or []) if str(x).strip()][:3],
        "vnContext": str(cr.get("vnContext") or "").strip()[:320],
    }
    blueprint = {
        "formulaSteps": [str(x).strip()[:95] for x in (bp.get("formulaSteps") or []) if str(x).strip()][:5],
        "redWarnings": [str(x).strip()[:220] for x in (bp.get("redWarnings") or []) if str(x).strip()][:3],
        "actionChecklist": [str(x).strip()[:220] for x in (bp.get("actionChecklist") or []) if str(x).strip()][:5],
    }
    if not critique["sharpInsight"] and not blueprint["formulaSteps"]:
        critique["sharpInsight"] = f"Tổng hợp góc nhìn phản biện & thực hành cho đoạn Trang {wobj.get('startPage', '')}–{wobj.get('endPage', '')}."
    return critique, blueprint


def generate_window_critique_and_blueprint(
    book_title: str,
    book_mode: str,
    wobj: Dict[str, Any],
    author_md: str,
    call_gemini_smart: Callable[..., Tuple[bool, str, str]],
    log: Callable[[str], None],
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Generate Sharp AI Critique + Visual Formula Blueprint for a single 2-5 page window (Schema v3)."""
    role_lens = (
        "chuyên gia sư phạm tiếng Anh & tâm lý giáo dục thực chiến tại Việt Nam"
        if book_mode == "EDU_LANG"
        else ("chuyên gia tâm lý phát triển trẻ em & khoa học giáo dục hiện đại tại Việt Nam"
              if book_mode == "PARENTING"
              else "chuyên gia tư duy phản biện, chiến lược & ứng dụng thực chiến tại Việt Nam")
    )
    prompt = (
        f"Bạn là {role_lens}. Dựa trên đoạn bóc tách sách dưới đây, hãy TƯ DUY PHẢN BIỆN SẮC SẢO và đóng gói thành "
        f"ĐÚNG 1 ĐỐI TƯỢNG JSON HỢP LỆ (không giải thích, không bọc ```json).\n"
        f"Sách: {book_title} | Chương {wobj.get('chapterIdx')}: {wobj.get('chapterTitle')} | Trang {wobj.get('startPage')}–{wobj.get('endPage')}\n\n"
        "CẤU TRÚC JSON BẮT BUỘC:\n"
        "{\n"
        '  "critique": {\n'
        '    "sharpInsight": "1-2 câu sắc bén lột trần bản chất cốt lõi hoặc góc nhìn sâu hơn tác giả (có thể dùng !!cụm từ cốt tử!! tối đa 1 chỗ)",\n'
        '    "compareRows": [\n'
        '      {"bookSays": "Điều sách khẳng định ngắn gọn", "realityCheck": "Phản biện khoa học hiện đại / Thực tế áp dụng tại VN (chỉ rõ điểm mạnh & điểm cần điều chỉnh)"}\n'
        '    ],\n'
        '    "blindSpots": ["2-3 điểm mù, ngoại lệ hoặc giả định ẩn tác giả chưa nói tới (ngắn gọn, thực tế)"],\n'
        '    "vnContext": "1-2 câu chỉ rõ cách điều chỉnh để phụ huynh/giáo viên/người đọc Việt Nam áp dụng hiệu quả nhất"\n'
        '  },\n'
        '  "blueprint": {\n'
        '    "formulaSteps": ["Bước 1 ngắn gọn (<12 từ)", "Bước 2...", "Bước 3...", "Bước 4..."],\n'
        '    "redWarnings": ["1-3 điểm sống còn TUYỆT ĐỐI KHÔNG ĐƯỢC LÀM SAI trong đoạn này (có thể nhấn !!từ khóa!!)"],\n'
        '    "actionChecklist": ["3-5 việc cụ thể làm được ngay (bắt đầu bằng động từ hành động)"]\n'
        '  }\n'
        "}\n"
        "QUY TẮC: Phản biện thẳng thắn, khách quan, hữu ích (không chê bừa, không nịnh hót); compareRows đúng 2-3 dòng; tiếng Việt chuẩn dấu (giữ nguyên thuật ngữ/ví dụ tiếng Anh & IPA nếu có).\n\n"
        + f"=== NỘI DUNG MẺ TRANG {wobj.get('startPage')}–{wobj.get('endPage')} ===\n"
        + str(author_md or "")[:9500]
    )
    ok, raw, _ = call_gemini_smart([{"text": prompt}], kind="DEEP", max_tokens=2048, prefer_groq=True, prefer_strong=False)
    if not ok:
        if _QUOTA_ERR_RX.search(str(raw or "")):
            raise QuotaExhaustedError(f"Het quota AI khi sinh Phan Bien me {wobj.get('key')}: {raw}")
        ok, raw, _ = call_gemini_smart([{"text": prompt}], kind="DEEP", max_tokens=2048, prefer_groq=False, prefer_strong=False)
        if not ok and _QUOTA_ERR_RX.search(str(raw or "")):
            raise QuotaExhaustedError(f"Het quota AI khi sinh Phan Bien me {wobj.get('key')}: {raw}")

    parsed = _extract_json_object_safe(raw) if ok else None
    if parsed is None:
        log(f"[DIGEST CRITIQUE WARN] JSON parse fallback for {wobj.get('key')}")
    return _normalize_critique_blueprint(parsed, wobj)


def generate_chapter_synthesis(
    book_title: str,
    book_mode: str,
    chapter_obj: Dict[str, Any],
    call_gemini_smart: Callable[..., Tuple[bool, str, str]],
    log: Callable[[str], None],
) -> Dict[str, Any]:
    """Generate compact Chapter Synthesis Card (oneLiner + 3-5 corePoints + toolsAndResources + actionSteps)."""
    wins = chapter_obj.get("windows") or []
    ch_title = str(chapter_obj.get("chapterTitle") or f"Chương {chapter_obj.get('chapterIdx', 1)}")
    if not wins:
        return {"oneLiner": ch_title, "corePoints": [], "toolsAndResources": [], "actionSteps": []}

    combined = "\n\n".join(str(w.get("digestMd") or "") for w in wins)[:14000]
    prompt = (
        f"Từ bản bóc sâu Chương {chapter_obj.get('chapterIdx')}: {ch_title} (Sách: {book_title}), "
        "hãy xuất ĐÚNG 1 đối tượng JSON hợp lệ (không giải thích, không bọc ```json) gồm 4 trường tiếng Việt:\n"
        '{"oneLiner":"1 câu chốt súc tích bản chất cả chương (<30 từ)",'
        '"corePoints":["3 đến 5 luận điểm xương sống quan trọng nhất của chương"],'
        '"toolsAndResources":["Tối đa 8 tên sách, giáo trình, phương pháp, câu thoại mẫu hoặc công cụ cụ thể được nhắc trong chương (rỗng nếu không có)"],'
        '"actionSteps":["2 đến 3 hành động cụ thể áp dụng được ngay từ chương này"]}\n\n'
        + combined
    )
    try:
        ok, raw, _ = call_gemini_smart([{"text": prompt}], kind="DEEP", max_tokens=1200, prefer_groq=True, prefer_strong=False)
        if ok and raw:
            m_j = re.search(r"\{[\s\S]*\}", raw)
            if m_j:
                obj = json.loads(m_j.group(0))
                if isinstance(obj, dict):
                    return {
                        "oneLiner": str(obj.get("oneLiner") or ch_title).strip()[:220],
                        "corePoints": [str(x).strip()[:220] for x in (obj.get("corePoints") or []) if str(x).strip()][:5],
                        "toolsAndResources": [str(x).strip()[:160] for x in (obj.get("toolsAndResources") or []) if str(x).strip()][:8],
                        "actionSteps": [str(x).strip()[:200] for x in (obj.get("actionSteps") or []) if str(x).strip()][:3],
                    }
    except Exception as e_syn:
        log(f"[DIGEST SYN WARN] Ch.{chapter_obj.get('chapterIdx')}: {e_syn}")

    # Clean deterministic fallback from window headings
    heads = []
    for w in wins[:5]:
        first_ln = str(w.get("digestMd") or "").splitlines()[0] if w.get("digestMd") else ""
        clean_h = re.sub(r"^#+\s*(?:\[Tr\.[^\]]+\]\s*)?", "", first_ln).strip()
        if clean_h:
            heads.append(clean_h[:160])
    return {
        "oneLiner": f"Tổng hợp {len(wins)} mẻ chi tiết (Trang {wins[0]['startPage']}–{wins[-1]['endPage']}).",
        "corePoints": heads,
        "toolsAndResources": [],
        "actionSteps": [],
    }


def build_digest_word_plain_text(book_title: str, digest_obj: Dict[str, Any]) -> str:
    """100% CLEAN PLAIN TEXT for MS Word paste: NO markdown (** / # / `), ONLY '=>', keeps \"verbatim quotes\" & IPA."""
    stats = digest_obj.get("stats") or {}
    lines = [
        f"BAN TINH CHAT DOC THAY SACH 100% + AI PHAN BIEN & SO DO (v9.0): {book_title.upper()}",
        f"Tong cong: {stats.get('totalWindows', 0)} me | {stats.get('totalQuotes', 0)} trich dan nguyen van | ~{stats.get('digestWords', 0)} tu",
        "============================================================",
        "",
    ]
    for ch in digest_obj.get("chapters") or []:
        lines.append(f"CHUONG {ch['chapterIdx']}: {ch['chapterTitle']}")
        lines.append("------------------------------------------------------------")
        syn = ch.get("synthesis") or {}
        if syn.get("oneLiner"):
            lines.append("TONG QUAN CHUONG => " + str(syn["oneLiner"]))
            for cp_pt in (syn.get("corePoints") or []):
                lines.append("  - " + str(cp_pt))
            if syn.get("toolsAndResources"):
                lines.append("CONG CU / TAI LIEU TRONG CHUONG => " + "; ".join(syn["toolsAndResources"]))
            lines.append("")
        for w in ch.get("windows") or []:
            raw = str(w.get("digestMd") or "")
            for arr in ("➔", "➜", "→", "⇒", "⟶", "⟹"):
                raw = raw.replace(arr, "=>")
            raw = re.sub(r"[✨🔥⚡📌🎯💡🚀✅❌⚠️📖📚🎓👶💬🛠️🔬]", "", raw)
            for ln in raw.splitlines():
                s = ln.strip()
                if not s:
                    lines.append("")
                    continue
                if re.fullmatch(r"\|?[\s:\-\|]+\|?", s) and "-" in s and "|" in s:
                    continue
                if s.startswith("|") and s.endswith("|"):
                    cells = [re.sub(r"[*`]+", "", c).strip() for c in s.strip("|").split("|")]
                    lines.append(" | ".join(cells))
                    continue
                s = re.sub(r"^>+\s*", "", s)
                s = re.sub(r"^#{1,6}\s*", "", s)
                s = re.sub(r"^[\-\*•]\s+", "- ", s)
                s = s.replace("!!", "").replace("**", "").replace("__", "").replace("`", "")
                lines.append(s)
            cr = w.get("critique") or {}
            bp = w.get("blueprint") or {}
            if cr.get("sharpInsight") or cr.get("compareRows") or cr.get("blindSpots"):
                lines.append("AI PHAN BIEN & DOI CHIEU THUC TE:")
                if cr.get("sharpInsight"):
                    lines.append("  => " + str(cr["sharpInsight"]).replace("!!", "").replace("**", ""))
                for r_c in (cr.get("compareRows") or []):
                    lines.append("  - Sach noi: " + str(r_c.get("bookSays", "")).replace("!!", "") + " => Thuc te/Phan bien: " + str(r_c.get("realityCheck", "")).replace("!!", ""))
                for b_c in (cr.get("blindSpots") or []):
                    lines.append("  - Diem mu: " + str(b_c).replace("!!", "").replace("**", ""))
                if cr.get("vnContext"):
                    lines.append("  - Ap dung tai VN => " + str(cr["vnContext"]).replace("!!", "").replace("**", ""))
            if bp.get("formulaSteps") or bp.get("redWarnings") or bp.get("actionChecklist"):
                lines.append("SO DO CONG THUC & VIEC CAN LAM:")
                if bp.get("formulaSteps"):
                    lines.append("  Cong thuc: " + " => ".join(str(x).replace("!!", "") for x in bp["formulaSteps"]))
                for rw in (bp.get("redWarnings") or []):
                    lines.append("  [DIEM SONG CON] " + str(rw).replace("!!", "").replace("**", ""))
                for td in (bp.get("actionChecklist") or []):
                    lines.append("  [ ] " + str(td).replace("!!", "").replace("**", ""))
            lines.append("")

    all_q = digest_obj.get("allQuotes") or []
    if all_q:
        lines.append("============================================================")
        lines.append(f"KHO TRICH DAN NGUYEN VAN DA XAC THUC ({len(all_q)} CAU)")
        lines.append("------------------------------------------------------------")
        for idx_q, q in enumerate(all_q, start=1):
            lines.append(f"{idx_q}. \"{q['quote']}\" ({q.get('page', '')} - Chuong {q.get('chapterIdx', '')})")

    out = "\n".join(lines)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip() + "\n"


def assemble_digest_object(
    book_title: str,
    book_mode: str,
    windows: List[Dict[str, Any]],
    results_map: Dict[str, Dict[str, Any]],
    synthesis_map: Optional[Dict[int, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    by_ch: Dict[int, Dict[str, Any]] = {}
    all_quotes: List[Dict[str, Any]] = []
    tot_words = tot_src_words = tot_verified = tot_repaired = tot_stripped = 0
    syn_map = synthesis_map or {}

    for w in windows:
        r = results_map.get(w["key"])
        if not r:
            continue
        c_idx = w["chapterIdx"]
        if c_idx not in by_ch:
            by_ch[c_idx] = {
                "chapterIdx": c_idx,
                "chapterTitle": w["chapterTitle"],
                "synthesis": syn_map.get(c_idx) or {},
                "windows": [],
            }
        # Extract clean short heading from first line for PC TOC quick jump
        first_ln = str(r.get("digestMd") or "").splitlines()[0] if r.get("digestMd") else ""
        win_title = re.sub(r"^#+\s*(?:\[Tr\.[^\]]+\]\s*)?", "", first_ln).strip()[:110] or f"Trang {w['startPage']}–{w['endPage']}"
        by_ch[c_idx]["windows"].append({
            "key": w["key"],
            "title": win_title,
            "startPage": w["startPage"],
            "endPage": w["endPage"],
            "sourceWords": w["sourceWords"],
            "digestWords": r.get("digestWords", 0),
            "model": r.get("model", ""),
            "digestMd": r.get("digestMd", ""),
            "quotes": r.get("quotes") or [],
            "quoteStats": r.get("quoteStats") or {},
            "critique": r.get("critique") or {},
            "blueprint": r.get("blueprint") or {},
        })
        tot_words += int(r.get("digestWords") or 0)
        tot_src_words += int(w.get("sourceWords") or 0)
        qs = r.get("quoteStats") or {}
        tot_verified += int(qs.get("verified") or 0)
        tot_repaired += int(qs.get("repaired") or 0)
        tot_stripped += int(qs.get("stripped") or 0)
        for q in (r.get("quotes") or []):
            all_quotes.append({
                "quote": q["quote"],
                "page": q.get("page", f"Tr.{w['startPage']}–{w['endPage']}"),
                "chapterIdx": c_idx,
                "chapterTitle": w["chapterTitle"],
                "repaired": bool(q.get("repaired")),
            })

    ch_list = [by_ch[k] for k in sorted(by_ch.keys())]
    return {
        "schemaVer": 3,
        "formatStyle": "master_studio_v3",
        "title": book_title,
        "bookMode": book_mode,
        "stats": {
            "totalChapters": len(ch_list),
            "totalWindows": sum(len(c["windows"]) for c in ch_list),
            "sourceWords": tot_src_words,
            "digestWords": tot_words,
            "retentionPct": round(tot_words * 100.0 / max(1, tot_src_words), 1) if tot_src_words else 0.0,
            "totalQuotes": len(all_quotes),
            "quotesVerified": tot_verified,
            "quotesRepaired": tot_repaired,
            "quotesStripped": tot_stripped,
        },
        "chapters": ch_list,
        "allQuotes": all_quotes,
    }


def run_book_deep_digest(
    master_obj: Dict[str, Any],
    vault_rel: str,
    task_id: str,
    cp: Dict[str, Any],
    call_gas: Callable[..., Dict[str, Any]],
    set_hb: Callable[..., None],
    log: Callable[[str], None],
    rem_sec: Callable[[], float],
    call_gemini_smart: Callable[..., Tuple[bool, str, str]],
    is_standalone: bool = False,
) -> Tuple[Optional[Dict[str, Any]], bool]:
    title = str(master_obj.get("title") or "Sach PDF").strip()
    book_mode = str(master_obj.get("bookMode") or "EDU_LANG").strip()
    chapters = master_obj.get("chapters") or []
    windows = build_adaptive_windows(chapters)
    tot_w = len(windows)
    if not tot_w:
        return assemble_digest_object(title, book_mode, [], {}), False

    results_map: Dict[str, Dict[str, Any]] = {}
    dg_cp_file_id = str(cp.get("digestCpFileId") or "").strip()
    if dg_cp_file_id and not cp.get("forceFreshDigest"):
        try:
            rd = call_gas("bookReadFile", {"fileId": dg_cp_file_id}, timeout=45)
            if rd.get("status") == "ok" and rd.get("content"):
                loaded = json.loads(rd["content"])
                if isinstance(loaded, dict):
                    results_map = loaded
                    log(f"[DIGEST v2] Restored {len(results_map)}/{tot_w} windows from 5TB CP!")
        except Exception as e_ld:
            log(f"[DIGEST WARN] Could not load old digest CP: {e_ld}")
    cp["forceFreshDigest"] = False

    # 2-Thread Parallel Deep Digest + Critique on Groq 8-Key Pool (2x Faster, Zero Quality Loss!)
    todo_wins = [(idx_w, wobj) for idx_w, wobj in enumerate(windows, start=1) if wobj["key"] not in results_map]
    dg_lock = threading.Lock()

    def _process_one_window(idx_w: int, wobj: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
        prompt = _build_digest_prompt(title, book_mode, wobj, reinforce=False)
        ok, raw_out, mod = call_gemini_smart([{"text": prompt}], kind="DEEP", max_tokens=6144, prefer_groq=True, prefer_strong=False)
        if not ok:
            if _QUOTA_ERR_RX.search(str(raw_out or "")):
                raise QuotaExhaustedError(f"Het quota AI khi boc sau me {idx_w}/{tot_w}: {raw_out}")
            ok, raw_out, mod = call_gemini_smart([{"text": prompt}], kind="DEEP", max_tokens=6144, prefer_groq=False, prefer_strong=True)
            if not ok:
                if _QUOTA_ERR_RX.search(str(raw_out or "")):
                    raise QuotaExhaustedError(f"Het quota AI khi boc sau me {idx_w}/{tot_w}: {raw_out}")
                log(f"[DIGEST WARN] Me {wobj['key']} loi tam -> fallback: {raw_out[:120]}")
                raw_out = f"### [Tr. {wobj['startPage']}–{wobj['endPage']}] {wobj['chapterTitle']}\n\n{wobj['rawText'][:2400]}"
                mod = "raw_fallback"
        clean_out = sanitize_digest_markdown(raw_out)
        if mod != "raw_fallback" and is_digest_window_shallow(clean_out, wobj["sourceWords"]):
            log(f"[DIGEST v2 QUALITY GATE] Me {wobj['key']} mong ({len(clean_out.split())}w/{wobj['sourceWords']}w) -> Reinforce...")
            p_re = _build_digest_prompt(title, book_mode, wobj, reinforce=True)
            ok2, raw2, mod2 = call_gemini_smart([{"text": p_re}], kind="DEEP", max_tokens=6144, prefer_groq=True, prefer_strong=True)
            if ok2 and len(str(raw2 or "").split()) > len(clean_out.split()):
                clean_out = sanitize_digest_markdown(raw2)
                mod = mod2
        fixed_md, v_quotes, q_stats = verify_and_repair_quotes(clean_out, wobj["rawText"], wobj["startPage"], wobj["endPage"])
        crit_obj, bp_obj = generate_window_critique_and_blueprint(title, book_mode, wobj, fixed_md, call_gemini_smart, log)
        return wobj["key"], {
            "digestMd": fixed_md, "digestWords": len(fixed_md.split()), "model": mod,
            "quotes": v_quotes, "quoteStats": q_stats, "critique": crit_obj, "blueprint": bp_obj,
        }

    for chunk_start in range(0, len(todo_wins), 6):
        if rem_sec() < 360 and len(results_map) > 0:
            r_cp = call_gas("bookSaveTextFile", {
                "vaultRelPath": f"{vault_rel}/checkpoints", "fileName": "BOOK_DEEP_DIGEST_V3_CP.json",
                "content": json.dumps(results_map, ensure_ascii=False), "existingFileId": dg_cp_file_id,
            }, timeout=65)
            if r_cp.get("status") == "ok" and r_cp.get("fileId"):
                cp["digestCpFileId"] = str(r_cp["fileId"])
            cp["digestDone"] = len(results_map)
            cp["digestTotal"] = tot_w
            cp["currentPhase"] = "DIGEST_CHAIN_RESUME"
            pct_c = int(len(results_map) * 90 / max(1, tot_w)) if is_standalone else min(93, 86 + int(len(results_map) * 7 / max(1, tot_w)))
            call_gas("bookSaveCheckpoint", {
                "taskId": task_id, "vaultRelPath": vault_rel, "stateObj": cp, "status": "PARTIAL",
                "stage": f"⏳ Hết ca 50p — Đã bóc sâu {len(results_map)}/{tot_w} mẻ · Tự nối ca tiếp...",
                "pct": pct_c,
            }, timeout=55)
            return None, True

        sub_batch = todo_wins[chunk_start : chunk_start + 6]
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(2, len(sub_batch))) as exd:
                futs = {exd.submit(_process_one_window, iw, wo): wo for iw, wo in sub_batch}
                for fut in concurrent.futures.as_completed(futs):
                    wo_done = futs[fut]
                    k_res, v_res = fut.result()
                    with dg_lock:
                        results_map[k_res] = v_res
                        done_now = len(results_map)
                        pct_live = int(done_now * 90 / max(1, tot_w)) if is_standalone else min(93, 86 + int(done_now * 7 / max(1, tot_w)))
                        set_hb(
                            isBusy=True, activeTaskId=task_id,
                            phase=f"🔬 Bóc sâu + Phản biện 2 luồng: {done_now}/{tot_w} mẻ (Tr.{wo_done['startPage']}–{wo_done['endPage']})...",
                            pct=pct_live, doneItems=done_now, totalItems=tot_w,
                        )
        except QuotaExhaustedError:
            r_cpq = call_gas("bookSaveTextFile", {
                "vaultRelPath": f"{vault_rel}/checkpoints", "fileName": "BOOK_DEEP_DIGEST_V3_CP.json",
                "content": json.dumps(results_map, ensure_ascii=False), "existingFileId": dg_cp_file_id,
            }, timeout=65)
            if r_cpq.get("status") == "ok" and r_cpq.get("fileId"):
                cp["digestCpFileId"] = str(r_cpq["fileId"])
            cp["digestDone"] = len(results_map)
            cp["digestTotal"] = tot_w
            raise

        r_cp = call_gas("bookSaveTextFile", {
            "vaultRelPath": f"{vault_rel}/checkpoints", "fileName": "BOOK_DEEP_DIGEST_V3_CP.json",
            "content": json.dumps(results_map, ensure_ascii=False), "existingFileId": dg_cp_file_id,
        }, timeout=65)
        if r_cp.get("status") == "ok" and r_cp.get("fileId"):
            dg_cp_file_id = str(r_cp["fileId"])
            cp["digestCpFileId"] = dg_cp_file_id
        done_all = len(results_map)
        q_acc = sum(len(v.get("quotes") or []) for v in results_map.values())
        cp["digestDone"] = done_all
        cp["digestTotal"] = tot_w
        cp["digestQuotes"] = q_acc
        if is_standalone:
            cp["doneBatches"] = done_all
            cp["totalBatches"] = tot_w
            cp["donePages"] = sub_batch[-1][1]["endPage"]
        pct_cp = int(done_all * 90 / max(1, tot_w)) if is_standalone else min(93, 86 + int(done_all * 7 / max(1, tot_w)))
        call_gas("bookSaveCheckpoint", {
            "taskId": task_id, "vaultRelPath": vault_rel, "stateObj": cp,
            "status": "PROCESSING",
            "stage": f"🔬 Bóc sâu + Phản biện 2 luồng: {done_all}/{tot_w} mẻ (💬 {q_acc} trích dẫn) — Đã lưu CP 5TB!",
            "pct": pct_cp, "errorMsg": "",
        }, timeout=55)
        gc.collect()
    # Build Chapter Synthesis Cards (1 lightweight call per chapter via Groq 8-Key Pool!)
    draft_obj = assemble_digest_object(title, book_mode, windows, results_map)
    syn_map: Dict[int, Dict[str, Any]] = {}
    ch_list = draft_obj.get("chapters") or []
    for idx_c, ch_o in enumerate(ch_list, start=1):
        set_hb(
            isBusy=True, activeTaskId=task_id,
            phase=f"🧭 Đang tạo Thẻ Tổng Quan Chương {idx_c}/{len(ch_list)}...",
            pct=(91 + int(idx_c * 4 / max(1, len(ch_list)))) if is_standalone else 94,
        )
        syn_map[int(ch_o["chapterIdx"])] = generate_chapter_synthesis(title, book_mode, ch_o, call_gemini_smart, log)

    return assemble_digest_object(title, book_mode, windows, results_map, synthesis_map=syn_map), False
