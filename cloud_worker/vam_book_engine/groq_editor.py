#!/usr/bin/env python3
"""VAM Book Engine GD3 — Groq 8-Key Pool Vietnamese Editor, Chapter Splitter,
10-Block Multi-Domain Summarizer, Clean MS Word Plain-Text & NotebookLM Pack Builder.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Tuple

_CHAPTER_NUM_RX = re.compile(
    r"^(?:#{1,3}\s*)?(?:CHƯƠNG|CHUONG|PHẦN|PHAN|UNIT|LESSON|PART|CHAPTER|BÀI|BAI)\s+(\d{1,3})\b([^\n]{0,95})$",
    re.IGNORECASE | re.MULTILINE,
)
_CHAPTER_ROMAN_RX = re.compile(
    r"^(?:#{1,3}\s*)?(?:CHƯƠNG|CHUONG|PHẦN|PHAN|PART|CHAPTER)\s+(I{1,3}|IV|V|VI{1,3}|IX|X|XI{1,3}|XIV|XV)\b([^\n]{0,95})$",
    re.MULTILINE,
)
_ROMAN_MAP = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10, "XI": 11, "XII": 12, "XIII": 13, "XIV": 14, "XV": 15}


def stitch_and_polish_batch_groq(
    pages: List[Dict[str, Any]],
    book_mode: str,
    call_gemini_smart: Callable[..., Tuple[bool, str, str]],
    log: Callable[[str], None],
) -> Tuple[List[Dict[str, Any]], str]:
    joined_parts = []
    for p in pages:
        lbl = f"P{p['physPage']}_{p.get('side', 'FULL')}"
        txt = str(p.get("text") or "").strip()
        if txt:
            joined_parts.append(f"<<<P:{lbl}>>>\n{txt}")
    raw_joined = "\n\n".join(joined_parts)
    if not raw_joined or len(raw_joined) < 80:
        return pages, "skip_empty"

    # v10.1 SPEED GUARD: Gemini/Groq Vision already outputs clean Vietnamese Markdown & IPA.
    # Only run Groq OCR-repair polish when a batch contains raw RapidOCR fallback pages!
    needs_polish = any(
        p.get("needsGroqPolish")
        or (
            (p.get("triage") or {}).get("tier", "").startswith("SCAN")
            and (not p.get("visionModel") or "rapidocr" in str(p.get("visionModel") or "").lower())
        )
        for p in pages
    )
    if not needs_polish:
        return pages, "vision_clean_skip"

    mode_guard = (
        "GIỮ NGUYÊN 100% câu ví dụ tiếng Anh, bài tập, đáp án và phiên âm IPA (/.../). KHÔNG DỊCH."
        if book_mode == "EDU_LANG"
        else "GIỮ NGUYÊN 100% ý nghĩa & độ dài nguyên bản tiếng Việt. KHÔNG tóm tắt, KHÔNG lược bỏ."
    )
    out_map: Dict[str, str] = {}
    used_mod = "groq"
    seg: List[str] = []
    seg_len = 0

    def _flush_seg(items_seg: List[str]) -> None:
        nonlocal used_mod
        if not items_seg:
            return
        chunk_txt = "\n\n".join(items_seg)
        prompt = (
            "Bạn là biên tập viên rà lỗi chính tả OCR sách tiếng Việt (KHÔNG DỊCH, KHÔNG TÓM TẮT).\n"
            f"- {mode_guard}\n"
            "- Sửa các lỗi nhận dạng dấu tiếng Việt rõ rệt, nối các dòng bị ngắt giữa câu, giữ nguyên các thẻ <<<P:...>>> và [[FIG:...]] và bảng Markdown.\n"
            "- Không thêm lời mở đầu/kết thúc.\n\n"
            + chunk_txt
        )
        ok, res, mod = call_gemini_smart([{"text": prompt}], kind="DEEP", max_tokens=6144, prefer_groq=True, prefer_strong=False)
        if not ok or len(res.strip()) < len(chunk_txt) * 0.55:
            log(f"[GROQ POLISH GUARD] Giu ban goc chong cat chu (ok={ok}, ratio={len(res)/max(1,len(chunk_txt)):.2f})")
            return
        used_mod = mod
        rx = re.compile(r"<<<\s*P\s*:\s*([^>]+?)\s*>>>")
        ms = list(rx.finditer(res))
        for idx_m, m in enumerate(ms):
            k = m.group(1).strip()
            st = m.end()
            en = ms[idx_m + 1].start() if idx_m + 1 < len(ms) else len(res)
            body = res[st:en].strip()
            if body:
                out_map[k] = body

    for item in joined_parts:
        if seg_len + len(item) > 10500 and seg:
            _flush_seg(seg)
            seg, seg_len = [], 0
        seg.append(item)
        seg_len += len(item)
    _flush_seg(seg)

    for p in pages:
        lbl = f"P{p['physPage']}_{p.get('side', 'FULL')}"
        if lbl in out_map and len(out_map[lbl]) >= len(str(p.get("text") or "")) * 0.55:
            p["text"] = out_map[lbl]
    return pages, used_mod


def segment_into_chapters(
    all_pages: List[Dict[str, Any]],
    toc_entries: List[List[Any]],
    book_title: str,
) -> List[Dict[str, Any]]:
    if not all_pages:
        return [{"idx": 1, "title": book_title, "startPage": 1, "endPage": 1, "pageCount": 0, "wordCount": 0, "markdown": ""}]

    phys_to_idx: Dict[int, int] = {}
    for idx, p in enumerate(all_pages):
        phys_to_idx.setdefault(int(p.get("physPage") or (idx + 1)), idx)

    starts: List[Tuple[int, str]] = []
    lvl1 = [t for t in (toc_entries or []) if len(t) >= 3 and int(t[0]) == 1 and int(t[2]) in phys_to_idx]
    if len(lvl1) >= 2:
        seen_i = set()
        for t in lvl1[:60]:
            pi = phys_to_idx[int(t[2])]
            if pi not in seen_i:
                seen_i.add(pi)
                starts.append((pi, str(t[1]).strip()[:110]))
        starts.sort(key=lambda x: x[0])

    if len(starts) < 2:
        starts = []
        last_ch_num = 0
        for idx, p in enumerate(all_pages):
            if str(p.get("matterKind") or "BODY").upper() != "BODY":
                continue
            txt = str(p.get("text") or "")
            head_zone = txt[:320]
            # Check top 5 non-empty lines only (true chapter headers start near top of page)
            top_lines = "\n".join([ln.strip() for ln in head_zone.splitlines() if ln.strip()][:5])
            m = _CHAPTER_NUM_RX.search(top_lines)
            c_num = 0
            raw_h = ""
            if m:
                c_num = int(m.group(1))
                raw_h = m.group(0)
            else:
                mr = _CHAPTER_ROMAN_RX.search(top_lines)
                if mr:
                    c_num = _ROMAN_MAP.get(mr.group(1), 0)
                    raw_h = mr.group(0)
            if not raw_h:
                continue
            ch_t = re.sub(r"^#+\s*", "", raw_h).strip()
            # Reject prose sentences & TOC dot-leaders ("Chương 5 ...... 82")
            if len(ch_t) > 95 or ch_t.endswith((".", "?", "!", ",")) or re.search(r"\.{3,}\s*\d+$", ch_t):
                continue
            # Monotonic sequence guard: never jump Ch.1 -> Ch.5 -> Ch.2 or duplicate Ch.5!
            if c_num > 0:
                if c_num <= last_ch_num or (last_ch_num > 0 and c_num > last_ch_num + 2):
                    continue
                if last_ch_num == 0 and c_num > 2:
                    continue
            if not starts or (idx - starts[-1][0]) >= 2:
                starts.append((idx, ch_t[:110]))
                if c_num > 0:
                    last_ch_num = c_num

    if len(starts) < 2:
        step = 25 if len(all_pages) > 40 else max(1, len(all_pages))
        starts = []
        for idx in range(0, len(all_pages), step):
            p_s = int(all_pages[idx].get("physPage") or (idx + 1))
            p_e = int(all_pages[min(len(all_pages) - 1, idx + step - 1)].get("physPage") or (idx + step))
            starts.append((idx, f"Phần {len(starts) + 1} (Trang {p_s}–{p_e})"))

    if starts and starts[0][0] > 0:
        starts.insert(0, (0, "Mở đầu & Giới thiệu"))

    chapters: List[Dict[str, Any]] = []
    for c_i, (st_idx, ch_title) in enumerate(starts):
        en_idx = starts[c_i + 1][0] if c_i + 1 < len(starts) else len(all_pages)
        sub_pages = all_pages[st_idx:en_idx]
        if not sub_pages:
            continue
        md_blocks = []
        for p in sub_pages:
            t_p = str(p.get("text") or "").strip()
            p_lbl = f"Trang {p['physPage']}" + (f" ({p['side']})" if p.get("side") not in ("FULL", "", None) else "")
            mk = str(p.get("matterKind") or "BODY").upper()
            if mk != "BODY":
                p_lbl = f"{p_lbl} [MATTER:{mk}]"
            fig_lines = []
            for fg in (p.get("figures") or []):
                tag = f"[[FIG:{fg['id']}]]"
                if tag not in t_p:
                    fig_lines.append(tag)
            block_txt = f"<!-- {p_lbl} -->\n" + t_p + (("\n" + "\n".join(fig_lines)) if fig_lines else "")
            md_blocks.append(block_txt.strip())
        chapters.append({
            "idx": len(chapters) + 1,
            "title": ch_title,
            "startPage": int(sub_pages[0].get("physPage") or 1),
            "endPage": int(sub_pages[-1].get("physPage") or 1),
            "pageCount": len(sub_pages),
            "wordCount": sum(len(str(p.get("text") or "").split()) for p in sub_pages),
            "markdown": "\n\n".join(md_blocks),
        })
    return chapters


def build_word_plain_text(book_title: str, chapters: List[Dict[str, Any]]) -> str:
    """100% CLEAN PLAIN TEXT for MS Word paste: NO markdown (**/*/#/`), ONLY '=>', preserves IPA /.../."""
    lines: List[str] = [
        book_title.upper(),
        "============================================================",
        "",
    ]
    for ch in chapters:
        lines.append(f"CHUONG {ch['idx']}: {ch['title']} (Trang {ch['startPage']}-{ch['endPage']})")
        lines.append("------------------------------------------------------------")
        raw = str(ch.get("markdown") or "")
        raw = re.sub(r"<!--.*?-->", "", raw)
        raw = re.sub(r"\[\[FIG:[^\]]+\]\]", "[Hinh minh hoa goc trong thu muc Drive 5TB]", raw)
        for arr in ("➔", "➜", "→", "⇒", "⟶", "⟹"):
            raw = raw.replace(arr, "=>")
        raw = re.sub(r"[✨🔥⚡📌🎯💡🚀✅❌⚠️📖📚🎓👶]", "", raw)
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
            s = re.sub(r"(?<!\*)\*([^\s*][^*]*?[^\s*])\*(?!\*)", r"\1", s)
            lines.append(s)
        lines.append("")

    out = "\n".join(lines)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip() + "\n"


def build_notebooklm_pack(book_title: str, book_mode: str, chapters: List[Dict[str, Any]], summary_10b: str) -> str:
    parts = [
        f"# {book_title}",
        f"- Lĩnh vực: {book_mode}",
        f"- Tổng số chương/phần: {len(chapters)}",
        "",
        "## MỤC LỤC CHƯƠNG",
    ]
    for ch in chapters:
        parts.append(f"- Chương {ch['idx']}: {ch['title']} (Trang {ch['startPage']}–{ch['endPage']}, ~{ch['wordCount']} từ)")
    if summary_10b:
        parts.extend(["", "---", "", "## TỔNG HỢP 10 KHỐI TRI THỨC CỐT LÕI", summary_10b])
    parts.extend(["", "---", "", "## TOÀN VĂN SÁCH ĐÃ SỐ HÓA"])
    for ch in chapters:
        clean_md = re.sub(r"<!--.*?-->", "", str(ch.get("markdown") or "")).strip()
        parts.extend(["", f"### Chương {ch['idx']}: {ch['title']} (Trang {ch['startPage']}–{ch['endPage']})", clean_md])
    return "\n".join(parts).strip() + "\n"


def generate_10_blocks_book_summary(
    book_title: str,
    book_mode: str,
    chapters: List[Dict[str, Any]],
    domains_cfg: Dict[str, Any],
    call_gemini_smart: Callable[..., Tuple[bool, str, str]],
    log: Callable[[str], None],
) -> Tuple[str, Dict[str, Any]]:
    dom_info = domains_cfg.get(book_mode) or domains_cfg.get("GENERAL") or {}
    dom_lbl = str(dom_info.get("lbl") or book_mode)
    dom_blocks = str(dom_info.get("blocks") or (
        "5. Mô hình tư duy / Framework | 6. Cơ chế vận hành sâu | 7. Case Study / Ví dụ thực tế | "
        "8. Sai lầm & góc nhìn phản biện | 9. Checklist áp dụng 7 ngày | 10. Câu hỏi tự vấn & thẻ ôn Active Recall"
    ))

    digests: List[str] = []
    for ch in chapters:
        ch_md = re.sub(r"<!--.*?-->|\[\[FIG:[^\]]+\]\]", "", str(ch.get("markdown") or "")).strip()
        if len(ch_md) <= 2200:
            digests.append(f"[Chương {ch['idx']}: {ch['title']}]\n{ch_md}")
        else:
            p_map = (
                f"Rút gọn cực súc tích (tối đa 250 từ, tiếng Việt, KHÔNG dịch mất ví dụ tiếng Anh/IPA) "
                f"ý chính, quy tắc, bảng cốt lõi của chương sau:\n\nChương {ch['idx']}: {ch['title']}\n\n{ch_md[:12000]}"
            )
            ok_m, txt_m, _ = call_gemini_smart([{"text": p_map}], kind="DEEP", max_tokens=1024, prefer_groq=True, prefer_strong=False)
            digests.append(f"[Chương {ch['idx']}: {ch['title']}]\n{(txt_m if ok_m else ch_md[:1800])}")

    combined_digest = "\n\n".join(digests)[:28000]
    reduce_prompt = (
        f"Bạn là chuyên gia đóng gói tri thức sách tiếng Việt cho hệ thống VAM Cloud Pro.\n"
        f"Cuốn sách: {book_title}\nLĩnh vực: {dom_lbl}\n\n"
        f"Hãy viết TRỌN BỘ 10 KHỐI TRI THỨC SÂU SẮC (bằng tiếng Việt; nếu là sách tiếng Anh giữ nguyên ví dụ tiếng Anh & phiên âm IPA):\n"
        f"## KHỐI 1 — BẢN CHẤT & THÔNG ĐIỆP CỐT LÕI (30 GIÂY)\n"
        f"## KHỐI 2 — BẢN ĐỒ CẤU TRÚC & LUẬN ĐIỂM TỪNG CHƯƠNG\n"
        f"## KHỐI 3 — BỘ CÔNG CỤ, QUY TẮC & HÀNH ĐỘNG ÁP DỤNG NGAY\n"
        f"## KHỐI 4 — PHẢN BIỆN, GIỚI HẠN & BẪY CẦN TRÁNH\n"
        f"Và 6 khối chuyên ngành tương ứng:\n{dom_blocks}\n"
        f"(Mỗi khối bắt buộc mở đầu đúng tiêu đề ## KHỐI N — ... từ KHỐI 1 đến KHỐI 10).\n\n"
        f"NỘI DUNG CÁC CHƯƠNG:\n{combined_digest}"
    )
    ok_r, txt_r, mod_r = call_gemini_smart([{"text": reduce_prompt}], kind="DEEP", max_tokens=6144, prefer_groq=True, prefer_strong=False)
    if not ok_r or len(txt_r.strip()) < 200:
        log(f"[BOOK 10-BLOCK WARN] AI summary fallback: {txt_r[:120]}")
        toc_md = "\n".join(f"- Chương {c['idx']}: {c['title']} (Tr.{c['startPage']}–{c['endPage']})" for c in chapters)
        txt_r = (
            f"## KHỐI 1 — BẢN CHẤT & THÔNG ĐIỆP CỐT LÕI\nSách đã được số hóa trọn vẹn {len(chapters)} chương.\n\n"
            f"## KHỐI 2 — BẢN ĐỒ CẤU TRÚC TỪNG CHƯƠNG\n{toc_md}\n\n"
            f"## KHỐI 3 — HÀNH ĐỘNG ÁP DỤNG NGAY\nMở Tab Đọc Sách hoặc nút Copy Bản Word Sạch để sử dụng ngay toàn văn."
        )
        mod_r = "fallback_toc"

    one_liner = f"Sách tiếng Việt ({len(chapters)} chương · {sum(c['wordCount'] for c in chapters):,} từ) đã số hóa hoàn chỉnh, có bản đọc Mobile, bản dán MS Word & gói NotebookLM."
    return txt_r.strip(), {"model": mod_r, "oneLiner": one_liner}
