#!/usr/bin/env python3
"""VAM Book Engine v8.6.0 — Book Deep Digest (Adaptive 3-5 Page Zero-Omission Summary)
with 2-Layer Verbatim Quote Guard, Bidirectional Context Carry, Quality Gate & 5TB Checkpoint.

Goal: Let the user understand 100% of a Vietnamese book WITHOUT reading the original PDF:
  - Every argument & mechanism ("why")
  - Every idea, rule, method, list item (e.g. 6/6, never "etc.")
  - Every memorable quote VERBATIM inside "" verified against source text + (Tr.X)
  - Every real example, story, case study, statistic
  - Every tool, book title, dialogue script, English phrase & IPA
  - Every author caveat, exception, or trap
"""
from __future__ import annotations

import difflib
import gc
import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from .vision_reader import QuotaExhaustedError

_PAGE_MARK_RX = re.compile(r"<!--\s*Trang\s+(\d+)(?:\s*\([^)]*\))?\s*-->", re.IGNORECASE)
_FIG_TAG_RX = re.compile(r"\[\[FIG:[^\]]+\]\]")
_SENT_SPLIT_RX = re.compile(r"(?<=[.!?…])\s+")
_QUOTE_RX = re.compile(r'(?:"([^"\n]{24,420})"|“([^”\n]{24,420})”)')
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
        for i, m in enumerate(matches):
            pnum = int(m.group(1))
            st = m.end()
            en = matches[i + 1].start() if i + 1 < len(matches) else len(md)
            txt = _FIG_TAG_RX.sub("", md[st:en]).strip()
            pages.append({"page": pnum, "text": txt, "words": len(txt.split())})
        return pages
    # Fallback when chapter has no page markers: virtual chunks of ~420 words
    raw = _FIG_TAG_RX.sub("", md).strip()
    words = raw.split()
    if not words:
        return []
    sp = int(chapter.get("startPage") or 1)
    ep = int(chapter.get("endPage") or sp)
    step = 420
    total_v = max(1, (len(words) + step - 1) // step)
    for vi in range(total_v):
        chunk = " ".join(words[vi * step : (vi + 1) * step])
        est_p = sp + int(round((ep - sp) * (vi / max(1, total_v - 1)))) if total_v > 1 else sp
        pages.append({"page": est_p, "text": chunk, "words": len(chunk.split())})
    return pages


def build_adaptive_windows(chapters: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Build chapter-locked adaptive 3-5 page windows (~1400-2200 words/window) with 2-way context carry."""
    windows: List[Dict[str, Any]] = []
    for ch in chapters:
        ch_idx = int(ch.get("idx") or 1)
        ch_title = str(ch.get("title") or f"Chương {ch_idx}").strip()
        raw_pages = _split_chapter_into_pages(ch)
        # Filter trivial blank/cover/divider pages (< 40 words) so AI doesn't hallucinate
        real_pages = [p for p in raw_pages if p["words"] >= 40]
        if not real_pages:
            continue

        ch_wins: List[Dict[str, Any]] = []
        i = 0
        n = len(real_pages)
        while i < n:
            grp = [real_pages[i]]
            w_sum = real_pages[i]["words"]
            j = i + 1
            # Target 3..5 pages, 1400..2200 words
            while j < n and len(grp) < 5:
                nxt_w = real_pages[j]["words"]
                if len(grp) >= 3 and (w_sum >= 1650 or (w_sum + nxt_w) > 2350):
                    break
                if len(grp) >= 2 and (w_sum + nxt_w) > 2650:
                    break
                grp.append(real_pages[j])
                w_sum += nxt_w
                j += 1
            # Avoid tiny 1-page orphan at chapter end by merging if total <= 6 pages & <= 2800 words
            if (n - j) == 1 and len(grp) < 5 and (w_sum + real_pages[j]["words"]) <= 2500:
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

        # Attach bidirectional context carry within chapter (2 trailing + 2 leading sentences)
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
    """Locate best matching verbatim span in source_text for a quoted candidate."""
    q_norm = _norm_for_match(quote)
    if len(q_norm) < 18 or not source_text:
        return 0.0, ""
    s_norm = _norm_for_match(source_text)
    if q_norm in s_norm:
        # Exact normalized substring match! Recover original casing/punctuation span
        q_tokens = q_norm.split()
        first_tok = re.escape(q_tokens[0])
        last_tok = re.escape(q_tokens[-1])
        m_exact = re.search(rf"{first_tok}[\s\S]{{0,{len(quote) + 60}}}?{last_tok}", source_text, re.IGNORECASE)
        return 1.0, (m_exact.group(0).strip() if m_exact else quote)

    # Candidate windows from sentences & overlapping line chunks
    raw_segs = [x.strip() for x in re.split(r"(?<=[.!?…\n])\s+", source_text) if len(x.strip()) >= 16]
    # Also add 2-sentence joins for multi-sentence quotes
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
        # Fast Jaccard pre-filter
        ov = len(q_words & c_words) / max(1, len(q_words))
        if ov < 0.45:
            continue
        sm = difflib.SequenceMatcher(None, q_norm, c_norm)
        # If candidate is longer than quote, compare against best matching block slice
        if len(c_norm) > len(q_norm) * 1.35:
            mb = sm.find_longest_match(0, len(q_norm), 0, len(c_norm))
            ratio = (2.0 * mb.size) / max(1, len(q_norm) + min(len(c_norm), len(q_norm) + 25))
            # Refine with SequenceMatcher on sliced window
            sub_start = max(0, mb.b - mb.a)
            sub_c = c_norm[sub_start : sub_start + len(q_norm) + 15]
            ratio = max(ratio, difflib.SequenceMatcher(None, q_norm, sub_c).ratio())
        else:
            ratio = sm.ratio()
        if ratio > best_score:
            best_score = ratio
            best_span = cand.strip(" \t\r\n\"“”")
    return round(best_score, 3), best_span


def verify_and_repair_quotes(
    digest_md: str,
    raw_window_text: str,
    start_page: int,
    end_page: int,
) -> Tuple[str, List[Dict[str, Any]], Dict[str, int]]:
    """2-Layer Verbatim Quote Guard:
      - score >= 0.85 -> Verified verbatim ""
      - 0.65 <= score < 0.85 -> Auto-repaired to EXACT source substring ""
      - score < 0.65 -> Unverified paraphrase -> strips outer "" so zero fake quotes remain!
    """
    verified_quotes: List[Dict[str, Any]] = []
    seen_q: set = set()
    stats = {"verified": 0, "repaired": 0, "stripped": 0}

    def _repl(m: re.Match) -> str:
        inner = (m.group(1) or m.group(2) or "").strip()
        if len(inner) < 24:
            return m.group(0)
        score, best_span = _find_best_verbatim_span(inner, raw_window_text)
        page_lbl = f"Tr.{start_page}" if start_page == end_page else f"Tr.{start_page}–{end_page}"
        # Check if a specific (Tr.X) appears right after match
        tail_ctx = digest_md[m.end() : m.end() + 24]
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
        if score >= 0.68 and best_span and len(best_span) <= 440:
            stats["repaired"] += 1
            qk = _norm_for_match(best_span)[:80]
            if qk not in seen_q:
                seen_q.add(qk)
                verified_quotes.append({"quote": best_span, "page": page_lbl, "score": score, "repaired": True})
            return f'"{best_span}"'
        # Paraphrase / hallucinated quote -> strip "" so only true verbatim text wears quotes!
        stats["stripped"] += 1
        return inner

    fixed_md = _QUOTE_RX.sub(_repl, str(digest_md or ""))
    return fixed_md, verified_quotes, stats


def is_digest_window_shallow(digest_md: str, source_words: int) -> bool:
    """Deep Quality Gate: ensure AI did not lazily skim a dense 3-5 page batch."""
    out_words = len(str(digest_md or "").split())
    if source_words >= 1200:
        return out_words < max(240, int(source_words * 0.16))
    if source_words >= 600:
        return out_words < max(140, int(source_words * 0.17))
    return out_words < 55


def _build_digest_prompt(
    book_title: str,
    book_mode: str,
    wobj: Dict[str, Any],
    reinforce: bool = False,
) -> str:
    edu_extra = (
        "- Với sách DẠY / HỌC TIẾNG ANH: GIỮ NGUYÊN 100% câu ví dụ tiếng Anh, phiên âm IPA (/.../), quy tắc ngữ pháp, tên bộ sách/audio/app và bài tập mẫu. KHÔNG DỊCH MẤT TIẾNG ANH!\n"
        if book_mode == "EDU_LANG"
        else "- Với sách NUÔI DẠY CON / KỸ NĂNG: GIỮ NGUYÊN 100% câu thoại mẫu (Nên nói vs Tránh nói), mốc độ tuổi, case study gia đình và tên học liệu.\n"
    )
    reinf_note = (
        "\n⚠️ YÊU CẦU BỔ SUNG (BÓC SÂU TỐI ĐA — LƯỢT TRƯỚC QUÁ MỎNG): Đọc lại từng đoạn trong mẻ này, "
        "KHÔNG ĐƯỢC bỏ sót bất kỳ ý nhỏ, ví dụ hay trích dẫn nào. Viết dày dặn, cụ thể, đủ 100% để người đọc không cần mở sách gốc!\n"
        if reinforce
        else ""
    )
    ctx_prev = f"\n[NGỮ CẢNH NỐI MẠCH TRƯỚC — chỉ để hiểu mạch, KHÔNG tóm lại]: {wobj['prevContext']}" if wobj.get("prevContext") else ""
    ctx_next = f"\n[NGỮ CẢNH NỐI MẠCH SAU — chỉ để không cụt ý, KHÔNG tóm lại]: {wobj['nextContext']}" if wobj.get("nextContext") else ""

    return (
        f"BẠN LÀ CHUYÊN GIA BÓC TÁCH SÁCH ZERO-OMISSION (SÁCH TIẾNG VIỆT — KHÔNG DỊCH).\n"
        f"Cuốn sách: {book_title} | Chương {wobj['chapterIdx']}: {wobj['chapterTitle']}\n"
        f"Mẻ hiện tại: Trang {wobj['startPage']}–{wobj['endPage']} ({wobj['sourceWords']} từ gốc).\n"
        "MỤC TIÊU TỐI THƯỢNG: Người dùng KHÔNG CẦN ĐỌC SÁCH GỐC nhưng đọc bản bóc sâu mẻ này vẫn hiểu ĐẦY ĐỦ 100% mọi luận điểm, ý tưởng, ví dụ, số liệu và trích dẫn đắt giá!\n\n"
        "QUY TẮC BẮT BUỘC:\n"
        "1. Bắt đầu bằng đúng 1 dòng tiêu đề: `### [Tr. " + f"{wobj['startPage']}–{wobj['endPage']}" + "] <Tiêu đề tiểu mục súc tích phản ánh đúng nội dung mẻ>`\n"
        "2. Trình bày theo đúng khung 6 lớp dưới đây (lớp nào KHÔNG xuất hiện trong đoạn gốc thì bỏ qua, TUYỆT ĐỐI KHÔNG BỊA):\n"
        "   - **🎯 Luận điểm & Cơ chế (Vì sao):** Ghi rõ cả luận điểm chính lẫn lý lẽ/nguyên nhân tác giả giải thích.\n"
        "   - **💡 Toàn bộ Ý tưởng, Quy tắc & Phương pháp:** Tác giả liệt kê bao nhiêu bước/nguyên tắc/loại phải ghi ĐỦ 100% (cấm viết kiểu 'và nhiều cách khác...').\n"
        "   - **💬 Trích dẫn nguyên văn:** CHÉP CHÍNH XÁC 100% TỪNG CHỮ từ văn bản gốc bên dưới, đặt trong ngoặc kép `\"...\"` kèm `(Tr.X)`. Tuyệt đối KHÔNG diễn lại câu khi đã dùng dấu `\"\"`!\n"
        "   - **📌 Ví dụ thực tế, Câu chuyện & Số liệu:** Giữ trọn tình huống minh họa, nhân vật, nghiên cứu, con số cụ thể.\n"
        "   - **🛠️ Công cụ, Tài liệu, Câu thoại & Từ vựng/IPA:** Ghi đầy đủ tên sách, kênh, ứng dụng, câu thoại mẫu, bảng đối chiếu.\n"
        "   - **⚠️ Lưu ý, Ngoại lệ & Bẫy sai lầm:** Mọi cảnh báo hoặc lỗi cha mẹ/người học hay mắc mà tác giả nhắc.\n"
        + edu_extra
        + "3. Không viết lời mở đầu hay kết luận thừa. Trả thẳng nội dung Markdown của mẻ này."
        + reinf_note
        + ctx_prev
        + "\n\n=== VĂN BẢN GỐC MẺ TRANG "
        + f"{wobj['startPage']}–{wobj['endPage']}"
        + " ===\n"
        + wobj["labeledText"][:18500]
        + ctx_next
    )


def build_digest_word_plain_text(book_title: str, digest_obj: Dict[str, Any]) -> str:
    """Build 100% CLEAN PLAIN TEXT for MS Word paste (no **, no ➔, only =>, keeps \"verbatim quotes\" & IPA)."""
    stats = digest_obj.get("stats") or {}
    lines = [
        f"BAN BOC SAU XUYEN SACH (3-5 TRANG/ME): {book_title.upper()}",
        f"Tong cong: {stats.get('totalWindows', 0)} me | {stats.get('totalQuotes', 0)} trich dan nguyen van | ~{stats.get('digestWords', 0)} tu",
        "============================================================",
        "",
    ]
    for ch in digest_obj.get("chapters") or []:
        lines.append(f"CHUONG {ch['chapterIdx']}: {ch['chapterTitle']}")
        lines.append("------------------------------------------------------------")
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
                s = re.sub(r"^#{1,6}\s*", "", s)
                s = re.sub(r"^[\-\*•]\s+", "- ", s)
                s = s.replace("**", "").replace("__", "").replace("`", "")
                lines.append(s)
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
) -> Dict[str, Any]:
    by_ch: Dict[int, Dict[str, Any]] = {}
    all_quotes: List[Dict[str, Any]] = []
    tot_words = 0
    tot_verified = 0
    tot_repaired = 0
    tot_stripped = 0

    for w in windows:
        r = results_map.get(w["key"])
        if not r:
            continue
        c_idx = w["chapterIdx"]
        if c_idx not in by_ch:
            by_ch[c_idx] = {"chapterIdx": c_idx, "chapterTitle": w["chapterTitle"], "windows": []}
        by_ch[c_idx]["windows"].append({
            "key": w["key"],
            "startPage": w["startPage"],
            "endPage": w["endPage"],
            "sourceWords": w["sourceWords"],
            "digestWords": r.get("digestWords", 0),
            "model": r.get("model", ""),
            "digestMd": r.get("digestMd", ""),
            "quotes": r.get("quotes") or [],
            "quoteStats": r.get("quoteStats") or {},
        })
        tot_words += int(r.get("digestWords") or 0)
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
        "schemaVer": 1,
        "title": book_title,
        "bookMode": book_mode,
        "stats": {
            "totalChapters": len(ch_list),
            "totalWindows": sum(len(c["windows"]) for c in ch_list),
            "digestWords": tot_words,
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
    """Run adaptive 3-5 page Deep Digest across the whole book with 5TB Checkpoint every 5 windows.
    Returns (digest_obj_or_None, need_self_chain).
    """
    title = str(master_obj.get("title") or "Sach PDF").strip()
    book_mode = str(master_obj.get("bookMode") or "EDU_LANG").strip()
    chapters = master_obj.get("chapters") or []
    windows = build_adaptive_windows(chapters)
    tot_w = len(windows)
    if not tot_w:
        return assemble_digest_object(title, book_mode, [], {}), False

    # Load previous digest checkpoint from Drive 5TB if resuming
    results_map: Dict[str, Dict[str, Any]] = {}
    dg_cp_file_id = str(cp.get("digestCpFileId") or "").strip()
    if dg_cp_file_id:
        try:
            rd = call_gas("bookReadFile", {"fileId": dg_cp_file_id}, timeout=45)
            if rd.get("status") == "ok" and rd.get("content"):
                loaded = json.loads(rd["content"])
                if isinstance(loaded, dict):
                    results_map = loaded
                    log(f"[DIGEST] Restored {len(results_map)}/{tot_w} windows from 5TB CP!")
        except Exception as e_ld:
            log(f"[DIGEST WARN] Could not load old digest CP: {e_ld}")

    done_since_save = 0
    for idx_w, wobj in enumerate(windows, start=1):
        if wobj["key"] in results_map:
            continue
        if rem_sec() < 360 and len(results_map) > 0:
            # Save CP to Drive 5TB before chaining
            r_cp = call_gas("bookSaveTextFile", {
                "vaultRelPath": f"{vault_rel}/checkpoints",
                "fileName": "BOOK_DEEP_DIGEST_CP.json",
                "content": json.dumps(results_map, ensure_ascii=False),
                "existingFileId": dg_cp_file_id,
            }, timeout=65)
            if r_cp.get("status") == "ok" and r_cp.get("fileId"):
                cp["digestCpFileId"] = str(r_cp["fileId"])
            cp["digestDone"] = len(results_map)
            cp["digestTotal"] = tot_w
            cp["currentPhase"] = "DIGEST_CHAIN_RESUME"
            pct_c = int(len(results_map) * 95 / max(1, tot_w)) if is_standalone else min(94, 88 + int(len(results_map) * 6 / max(1, tot_w)))
            call_gas("bookSaveCheckpoint", {
                "taskId": task_id, "vaultRelPath": vault_rel, "stateObj": cp, "status": "PARTIAL",
                "stage": f"⏳ Hết ca 50p — Đã bóc sâu {len(results_map)}/{tot_w} mẻ (3–5 tr) · Tự nối ca tiếp...",
                "pct": pct_c,
            }, timeout=55)
            return None, True

        done_now = len(results_map)
        pct_live = int(done_now * 95 / max(1, tot_w)) if is_standalone else min(94, 88 + int(done_now * 6 / max(1, tot_w)))
        set_hb(
            isBusy=True, activeTaskId=task_id,
            phase=f"🔬 Bóc sâu mẻ {done_now + 1}/{tot_w} (Ch.{wobj['chapterIdx']} · Tr.{wobj['startPage']}–{wobj['endPage']})...",
            pct=pct_live, doneItems=done_now, totalItems=tot_w,
        )

        # Primary: Groq 8-Key Pool (fast, cheap) -> auto fallback Gemini 4-Key Pool
        prompt = _build_digest_prompt(title, book_mode, wobj, reinforce=False)
        ok, raw_out, mod = call_gemini_smart([{"text": prompt}], kind="DEEP", max_tokens=4096, prefer_groq=True, prefer_strong=False)
        if not ok:
            if _QUOTA_ERR_RX.search(str(raw_out or "")):
                # Save progress before pausing for quota
                r_cpq = call_gas("bookSaveTextFile", {
                    "vaultRelPath": f"{vault_rel}/checkpoints",
                    "fileName": "BOOK_DEEP_DIGEST_CP.json",
                    "content": json.dumps(results_map, ensure_ascii=False),
                    "existingFileId": dg_cp_file_id,
                }, timeout=65)
                if r_cpq.get("status") == "ok" and r_cpq.get("fileId"):
                    cp["digestCpFileId"] = str(r_cpq["fileId"])
                cp["digestDone"] = len(results_map)
                cp["digestTotal"] = tot_w
                raise QuotaExhaustedError(f"Het quota AI khi boc sau me {idx_w}/{tot_w}: {raw_out}")
            # Retry once with strong model on transient error
            ok, raw_out, mod = call_gemini_smart([{"text": prompt}], kind="DEEP", max_tokens=4096, prefer_groq=False, prefer_strong=True)
            if not ok:
                if _QUOTA_ERR_RX.search(str(raw_out or "")):
                    raise QuotaExhaustedError(f"Het quota AI khi boc sau me {idx_w}/{tot_w}: {raw_out}")
                log(f"[DIGEST WARN] Me {wobj['key']} loi tam -> luu trich yeu an toan: {raw_out[:120]}")
                raw_out = f"### [Tr. {wobj['startPage']}–{wobj['endPage']}] {wobj['chapterTitle']}\n\n{wobj['rawText'][:1800]}"
                mod = "raw_fallback"

        clean_out = re.sub(r"^```(?:markdown|md)?\s*\n?", "", str(raw_out or "").strip(), flags=re.IGNORECASE)
        clean_out = re.sub(r"\n?```\s*$", "", clean_out).strip()

        # Deep Quality Gate: Reinforce once if too shallow for a dense window
        if mod != "raw_fallback" and is_digest_window_shallow(clean_out, wobj["sourceWords"]):
            log(f"[DIGEST QUALITY GATE] Me {wobj['key']} hoi mong ({len(clean_out.split())}w / {wobj['sourceWords']}w) -> Reinforce...")
            p_re = _build_digest_prompt(title, book_mode, wobj, reinforce=True)
            ok2, raw2, mod2 = call_gemini_smart([{"text": p_re}], kind="DEEP", max_tokens=5120, prefer_groq=False, prefer_strong=True)
            if ok2 and len(str(raw2 or "").split()) > len(clean_out.split()):
                clean_out = re.sub(r"^```(?:markdown|md)?\s*\n?", "", str(raw2).strip(), flags=re.IGNORECASE)
                clean_out = re.sub(r"\n?```\s*$", "", clean_out).strip()
                mod = mod2

        # 2-Layer Verbatim Quote Guard
        fixed_md, v_quotes, q_stats = verify_and_repair_quotes(clean_out, wobj["rawText"], wobj["startPage"], wobj["endPage"])
        results_map[wobj["key"]] = {
            "digestMd": fixed_md,
            "digestWords": len(fixed_md.split()),
            "model": mod,
            "quotes": v_quotes,
            "quoteStats": q_stats,
        }
        done_since_save += 1

        # Save 5TB Checkpoint every 5 windows (or on last window)
        if done_since_save >= 5 or len(results_map) == tot_w:
            done_since_save = 0
            r_cp = call_gas("bookSaveTextFile", {
                "vaultRelPath": f"{vault_rel}/checkpoints",
                "fileName": "BOOK_DEEP_DIGEST_CP.json",
                "content": json.dumps(results_map, ensure_ascii=False),
                "existingFileId": dg_cp_file_id,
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
                cp["donePages"] = wobj["endPage"]
            pct_cp = int(done_all * 95 / max(1, tot_w)) if is_standalone else min(94, 88 + int(done_all * 6 / max(1, tot_w)))
            call_gas("bookSaveCheckpoint", {
                "taskId": task_id, "vaultRelPath": vault_rel, "stateObj": cp,
                "status": "PROCESSING",
                "stage": f"🔬 Bóc sâu {done_all}/{tot_w} mẻ (3–5 tr · 💬 {q_acc} trích dẫn gốc) — Đã lưu CP 5TB!",
                "pct": pct_cp, "errorMsg": "",
            }, timeout=55)
            gc.collect()

    return assemble_digest_object(title, book_mode, windows, results_map), False
