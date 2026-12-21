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


def detect_book_adaptive_template(book_title: str, book_mode: str, sample_text: str) -> Tuple[str, str]:
    """#9 Adaptive Template: Tailor Khối 5-9 structure to true book genre instead of rigid boilerplate."""
    blob = (book_title + " " + book_mode + " " + sample_text[:2500]).lower()
    if book_mode == "EDU_LANG" or re.search(r"ipa|ngữ âm|phát âm|tiếng anh|grammar|ielts|vocabulary|đánh vần", blob):
        return (
            "NGON_NGU_GIAO_AN",
            "BẮT BUỘC giữ nguyên 100% câu ví dụ tiếng Anh, phiên âm IPA (/.../), quy tắc phát âm & đáp án; "
            "Khối 6 xuất BẢNG TỪ VỰNG/QUY TẮC chuẩn dán MS Word; Khối 9 là Giáo án thực chiến 15 phút."
        )
    if book_mode == "PARENTING" or re.search(r"nuôi con|thai giáo|trẻ em|0-6 tuổi|tuần khủng hoảng|song ngữ|giáo dục sớm", blob):
        return (
            "TAM_LY_NUOI_DAY_CON",
            "Khối 6 phân tích nguyên lý tâm lý/sinh học theo ĐÚNG độ tuổi/tuần; Khối 7 là Lịch trình thực hành từng ngày/tuần; "
            "Khối 8 có Kịch bản câu thoại mẫu ('Nên nói' vs 'Tránh nói') + Phản biện 5 Lăng Kính."
        )
    if re.search(r"code|python|ai|prompt|api|app|automation|github|framework|workflow|tool", blob):
        return (
            "KY_THUAT_CONG_CU",
            "Khối 5 phân tích Kiến trúc & Tech Stack (0đ vs trả phí); Khối 6 nêu luồng vận hành; "
            "Khối 7 trích Prompt/Code/Script Copy-Ready trong block ```; Khối 8 Phản biện 5 Lăng Kính."
        )
    return (
        "THUC_HANH_CHUYEN_SAU",
        "Khối 5 phân tích mô hình cốt lõi có sơ đồ mũi tên =>; Khối 6 giải phẫu cơ chế TẠI SAO; "
        "Khối 7 phân tích Case Study có số liệu/tình huống thật kèm [Tr.X]; Khối 8 Phản biện 5 Lăng Kính."
    )


def check_concrete_evidence_gate(md_text: str) -> Tuple[bool, str]:
    """#2 Concrete-Only Evidence Gate: Reject generic fluff lacking page/time cites, numbers, tables, or actionable steps."""
    txt = str(md_text or "").strip()
    words = len(txt.split())
    if words < 750:
        return False, f"qua_ngan ({words}w < 750w)"
    has_cite = bool(re.search(r"\[(?:Tr\.?|Trang|Ch\.?)\s*\d+|\[\d{1,2}:\d{2}|Trang\s+\d+", txt, re.I))
    has_struct = bool(re.search(r"\|.+\|.+\||\bNếu\b.{3,80}\bthì\b|=>|```|Nên nói|Tránh nói", txt, re.I))
    has_recall = len(re.findall(r"(?:Câu\s*\d+|Hỏi\s*:|Bẫy|Đáp\s*:|\*\*Hỏi)", txt, re.I)) >= 3
    if not has_cite:
        return False, "thieu_dan_chung_trang_moc"
    if not has_struct:
        return False, "thieu_bang_hoac_SOP_cu_the"
    if not has_recall:
        return False, "thieu_Active_Recall_Khoi_10"
    return True, "ok"


def generate_10_blocks_book_summary(
    book_title: str,
    book_mode: str,
    chapters: List[Dict[str, Any]],
    domains_cfg: Dict[str, Any],
    call_gemini_smart: Callable[..., Tuple[bool, str, str]],
    log: Callable[[str], None],
) -> Tuple[str, Dict[str, Any]]:
    """v12.0 2-Pass Deep Reduce + Adaptive Template + Concrete Evidence Gate (Groq 8-Key Pool!)."""
    dom_info = domains_cfg.get(book_mode) or domains_cfg.get("GENERAL") or {}
    dom_lbl = str(dom_info.get("lbl") or book_mode)
    dom_blocks = str(dom_info.get("blocks") or (
        "5. Mô hình tư duy / Framework | 6. Cơ chế vận hành sâu | 7. Case Study / Ví dụ thực tế | "
        "8. Sai lầm & góc nhìn phản biện | 9. Checklist áp dụng 7 ngày | 10. Câu hỏi tự vấn & thẻ ôn Active Recall"
    ))

    # Richer chapter digests (up to 450 words/chapter preserving exact page refs, quotes, tables & IPA!)
    digests: List[str] = []
    for ch in chapters:
        ch_md = re.sub(r"<!--.*?-->|\[\[FIG:[^\]]+\]\]", "", str(ch.get("markdown") or "")).strip()
        p_span = f"Tr.{ch.get('startPage', 1)}–{ch.get('endPage', 1)}"
        if len(ch_md) <= 2800:
            digests.append(f"[Chương {ch['idx']}: {ch['title']} ({p_span})]\n{ch_md}")
        else:
            p_map = (
                f"Trích xuất CỐT LÕI CHI TIẾT (300–450 từ, tiếng Việt, KHÔNG dịch mất ví dụ tiếng Anh/IPA, giữ nguyên số liệu, câu thoại mẫu và ghi mốc [{p_span}]): "
                f"ý chính, quy tắc, ví dụ thật, lỗi sai tác giả cảnh báo.\n\nChương {ch['idx']}: {ch['title']} ({p_span})\n\n{ch_md[:14000]}"
            )
            ok_m, txt_m, _ = call_gemini_smart([{"text": p_map}], kind="DEEP", max_tokens=1536, prefer_groq=True, prefer_strong=False)
            digests.append(f"[Chương {ch['idx']}: {ch['title']} ({p_span})]\n{(txt_m if ok_m else ch_md[:2400])}")

    combined_digest = "\n\n".join(digests)[:36000]
    tpl_key, tpl_rule = detect_book_adaptive_template(book_title, book_mode, combined_digest)

    # PASS A: KHỐI 1–4 (Foundation + Chapter Map + Copy-Ready Assets + If-Then SOP!)
    prompt_a = "\n".join([
        f"Bạn là Kiến Trúc Sư Tri Thức Thực Chiến (PASS A — KHỐI 1 ĐẾN KHỐI 4). Sách: '{book_title}' | Lĩnh vực: {dom_lbl} | Khung: {tpl_key}.",
        "LUẬT CỐT TỬ: CẤM nói chung chung sáo rỗng! Mọi luận điểm phải có dẫn chứng cụ thể kèm [Tr.X], số liệu, ví dụ thực tế hoặc câu thoại/lệnh thật. 100% tiếng Việt có dấu (KHÔNG lời chào, CHỈ viết đúng Khối 1 đến Khối 4):",
        "## KHỐI 1: BẢN CHẤT & MA TRẬN CHẤM ĐIỂM 4 TIÊU CHÍ (30 GIÂY) — Bảng Markdown chấm 4 tiêu chí /10 (Thực chiến · Mật độ mới · Độ sâu · Áp dụng ngay tại VN) + Tổng điểm + Vấn đề gốc sách giải quyết & Ai nên đọc.",
        "## KHỐI 2: BẢN ĐỒ CẤU TRÚC & LUẬN ĐIỂM SÂU TỪNG CHƯƠNG — Đi qua TẤT CẢ các chương (ghi rõ [Tr.X–Y], luận điểm lõi, dẫn chứng/số liệu đắt nhất từng chương).",
        "## KHỐI 3: KHO TÀI SẢN DÙNG NGAY (COPY-READY ASSETS) — Gom sạch toàn bộ nguyên liệu copy dùng được liền: quy tắc vàng, bảng tra cứu, câu thoại mẫu ('Nên nói' vs 'Tránh nói') hoặc bảng IPA/ví dụ tiếng Anh/Prompt nguyên văn.",
        "## KHỐI 4: QUY TRÌNH THỰC THI TỪNG BƯỚC (SOP NẾU–THÌ) — Viết 5–7 bước hành động cụ thể dạng: `Bước N -> Thao tác cụ thể -> Dấu hiệu đạt -> Nếu gặp tình huống/lỗi X thì xử lý Y` (kèm [Tr.X]).",
        f"LƯU Ý CHUYÊN BIỆT: {tpl_rule}",
        "\n=== DỮ LIỆU CHƯƠNG ĐÃ BÓC ===\n" + combined_digest[:22000],
    ])

    # PASS B: KHỐI 5–10 (6 Deep Domain Blocks + 5-Lens Critique + 5 Active Recall + Traps!)
    prompt_b = "\n".join([
        f"Bạn là Chuyên Gia Đầu Ngành & Nhà Phản Biện Độc Lập (PASS B — KHỐI 5 ĐẾN KHỐI 10). Sách: '{book_title}' | Lĩnh vực: {dom_lbl} | Khung: {tpl_key}.",
        f"BẮT BUỘC viết đủ ĐÚNG 6 KHỐI từ `## KHỐI 5:` đến `## KHỐI 10:` theo khung: {dom_blocks}",
        "YÊU CẦU ĐỘ SÂU TUYỆT ĐỐI (KHÔNG lặp Khối 1–4, mỗi khối 280–500 từ, dẫn mốc [Tr.X], CẤM viết sáo rỗng):",
        f"- {tpl_rule}",
        "- RIÊNG KHỐI 8 (PHẢN BIỆN 5 LĂNG KÍNH): Phân tích sắc bén qua ĐÚNG 5 lăng kính (gắn nhãn `[Sách @Tr.X]` vs `[Phản biện chuyên gia]`): (1) Điều kiện ngầm/chi phí ẩn; (2) Ngoại lệ & đối tượng KHÔNG phù hợp; (3) Thiên kiến tác giả/bối cảnh cũ; (4) Độ vênh khi áp dụng tại Việt Nam; (5) Bảng Markdown 2 cột `Sách đề xuất` vs `Phương án thực dụng hơn tại VN`.",
        "- RIÊNG KHỐI 10 (ACTIVE RECALL & BẪY HAY NHẦM): Viết ĐÚNG 5 cặp tình huống ôn tập thực chiến theo đúng khuôn: `**Câu N:** [Tình huống thực tế] => **Đáp án chuẩn:** [...] | **⚠️ Bẫy 90% hay sai:** [...]`.",
        "\n=== DỮ LIỆU CHƯƠNG ĐÃ BÓC ===\n" + combined_digest[:22000],
    ])

    ok_a, txt_a, mod_a = call_gemini_smart([{"text": prompt_a}], kind="DEEP", max_tokens=6144, prefer_groq=True, prefer_strong=False)
    ok_b, txt_b, mod_b = call_gemini_smart([{"text": prompt_b}], kind="DEEP", max_tokens=6144, prefer_groq=True, prefer_strong=False)

    parts_ok = [x.strip() for x in (txt_a if ok_a else "", txt_b if ok_b else "") if x and len(x.strip()) > 120]
    txt_r = "\n\n".join(parts_ok).strip()
    mod_r = " + ".join(dict.fromkeys([m for m in (mod_a, mod_b) if m])) or "groq"

    # #2 Concrete-Only Evidence Gate: 1 reinforcement retry on Pass B if generic/thin!
    if txt_r:
        gate_ok, gate_reason = check_concrete_evidence_gate(txt_r)
        if not gate_ok:
            log(f"[BOOK EVIDENCE GATE] Can dao sau them ({gate_reason}) -> bo sung Pass B...")
            p_fix = prompt_b + f"\n\n[CẢNH BÁO CHẤT LƯỢNG]: Bản nháp trước bị {gate_reason}. BẮT BUỘC bổ sung mốc [Tr.X], bảng Markdown 2 cột so sánh & đủ 5 cặp Active Recall (Câu 1..5 -> Đáp án -> Bẫy sai)!"
            ok_b2, txt_b2, mod_b2 = call_gemini_smart([{"text": p_fix}], kind="DEEP", max_tokens=6144, prefer_groq=True, prefer_strong=True)
            if ok_b2 and len(txt_b2.strip()) > len(txt_b.strip() if ok_b else ""):
                txt_r = "\n\n".join([x.strip() for x in (txt_a if ok_a else "", txt_b2) if x and len(x.strip()) > 120]).strip()
                mod_r = f"{mod_a}+{mod_b2}" if mod_a else mod_b2

    if not txt_r or len(txt_r) < 250:
        log(f"[BOOK 10-BLOCK WARN] AI summary fallback: {(txt_a if not ok_a else txt_b)[:120]}")
        toc_md = "\n".join(f"- Chương {c['idx']}: {c['title']} (Tr.{c['startPage']}–{c['endPage']})" for c in chapters)
        txt_r = (
            f"## KHỐI 1: BẢN CHẤT & THÔNG ĐIỆP CỐT LÕI\nSách đã được số hóa trọn vẹn {len(chapters)} chương.\n\n"
            f"## KHỐI 2: BẢN ĐỒ CẤU TRÚC TỪNG CHƯƠNG\n{toc_md}\n\n"
            f"## KHỐI 3: KHO TÀI SẢN & HÀNH ĐỘNG ÁP DỤNG NGAY\nMở Tab Đọc Sách hoặc nút Copy Bản Word Sạch để sử dụng ngay toàn văn."
        )
        mod_r = "fallback_toc"

    one_liner = f"Sách tiếng Việt ({len(chapters)} chương · {sum(c['wordCount'] for c in chapters):,} từ · 10 Khối 2-Pass Sâu) đã số hóa hoàn chỉnh, có bản đọc Mobile, bản dán MS Word & gói NotebookLM."
    return txt_r.strip(), {"model": mod_r, "oneLiner": one_liner, "template": tpl_key}
