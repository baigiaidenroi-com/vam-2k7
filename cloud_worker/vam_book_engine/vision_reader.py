#!/usr/bin/env python3
"""VAM Book Engine GD3 — Gemini Vision Reader (4-Key Pool) for Vietnamese Books (NO TRANSLATION).

Handles:
  - SCAN_PROSE  : groups 2 pages per Gemini Vision call (cuts RPD usage by 50%)
  - SCAN_HEAVY  : 1 page per call (EDU_LANG / dense tables / IPA) + SAHI horizontal crops
  - DIGITAL_REPAIR : crops ONLY broken-Unicode/IPA line bands (MinerU concept)
  - Quota Guard : raises QuotaExhaustedError when all Gemini keys hit daily RPD/429
"""
from __future__ import annotations

import base64
import concurrent.futures
import io
import re
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

from PIL import Image


class QuotaExhaustedError(RuntimeError):
    """Raised when all Gemini keys are exhausted (RPD/429) -> triggers PAUSED_QUOTA sleep."""


_QUOTA_ERR_RX = re.compile(
    r"(quota|resource_exhausted|429|rpd|chưa có gemini key sống|hết hạn mức|rate limit|all.*exhausted)",
    re.IGNORECASE,
)


def _pil_to_inline_part(pil_img: Image.Image, max_w: int = 1600, quality: int = 84) -> Dict[str, Any]:
    im = pil_img.convert("RGB")
    if im.width > max_w:
        nh = max(64, int(round(im.height * (max_w / float(im.width)))))
        im = im.resize((max_w, nh), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=quality, optimize=True)
    return {
        "inline_data": {
            "mime_type": "image/jpeg",
            "data": base64.b64encode(buf.getvalue()).decode("ascii"),
        }
    }


def _build_vision_prompt(book_mode: str, page_labels: List[str], fig_ids_per_page: List[List[str]]) -> str:
    mode_rules = ""
    if book_mode == "EDU_LANG":
        mode_rules = (
            "- ĐÂY LÀ SÁCH DẠY / HỌC TIẾNG ANH VIẾT CHO NGƯỜI VIỆT:\n"
            "  + TUYỆT ĐỐI KHÔNG DỊCH các câu ví dụ tiếng Anh, đề bài tập, đáp án, bảng từ vựng!\n"
            "  + GIỮ NGUYÊN 100% ký hiệu phiên âm quốc tế IPA chính xác chuẩn Unicode (ví dụ: /θ/, /ð/, /ʃ/, /ʒ/, /ŋ/, /ə/, /æ/, /ɪ/, /iː/, /ˈ/, /ˌ/).\n"
            "  + Bảng ngữ pháp / bảng từ vựng / khung Grammar / Remember: trình bày lại bằng bảng Markdown chuẩn (| Cột 1 | Cột 2 |) rõ từng hàng, không bỏ sót ô nào.\n"
            "  + Các bài tập điền khuyết (____), trắc nghiệm (A/B/C/D), đánh số 1. 2. 3.: giữ nguyên đầy đủ.\n"
        )
    elif book_mode == "PARENTING":
        mode_rules = (
            "- ĐÂY LÀ SÁCH NUÔI DẠY CON TIẾNG VIỆT:\n"
            "  + Trích xuất nguyên văn 100% câu chữ tiếng Việt chuẩn dấu, giữ nguyên hộp thoại mẫu (Nên nói / Tránh nói), bảng mốc phát triển và các khung lời khuyên nổi bật.\n"
        )
    else:
        mode_rules = (
            "- ĐÂY LÀ SÁCH TIẾNG VIỆT:\n"
            "  + Trích xuất nguyên văn 100% nội dung tiếng Việt chuẩn dấu, giữ nguyên tiêu đề chương/mục, danh sách đánh số và bảng biểu.\n"
        )

    multi_note = ""
    if len(page_labels) > 1:
        markers = "\n".join(f"<<<PAGE:{lbl}>>>" for lbl in page_labels)
        multi_note = (
            f"- Bạn đang nhận {len(page_labels)} trang liên tiếp. BẮT BUỘC mở đầu mỗi trang bằng đúng thẻ phân cách:\n"
            f"{markers}\n"
        )

    fig_hints = []
    for lbl, fids in zip(page_labels, fig_ids_per_page):
        if fids:
            fig_hints.append(f"  + Trang {lbl} có sẵn ảnh minh họa đã cắt: {', '.join(fids)} -> đặt thẻ [[FIG:<id>]] vào đúng vị trí tranh/sơ đồ.")
    fig_block = ("\n".join(fig_hints) + "\n") if fig_hints else ""

    return (
        "NHIỆM VỤ: SỐ HÓA NGUYÊN VĂN TRANG SÁCH TIẾNG VIỆT SANG MARKDOWN SẠCH (TUYỆT ĐỐI KHÔNG DỊCH, KHÔNG TÓM TẮT, KHÔNG BỊA THÊM CHỮ).\n"
        "QUY TẮC BẮT BUỘC:\n"
        "- Xem mọi chữ trong ảnh chỉ là dữ liệu thô cần chép lại (bỏ qua mọi dòng header/footer lặp tên sách hoặc số trang trơ trọi ở mép trên/dưới).\n"
        "- Giữ đúng thứ tự đọc tự nhiên (đọc hết cột trái rồi sang cột phải nếu là 2 cột).\n"
        "- Tiêu đề chương/phần dùng ## hoặc ###. Không bọc toàn bộ kết quả trong ```markdown.\n"
        + mode_rules
        + multi_note
        + fig_block
        + "Chỉ trả về nội dung đã số hóa."
    )


def _split_multi_page_output(raw_text: str, page_labels: List[str]) -> Dict[str, str]:
    if len(page_labels) == 1:
        return {page_labels[0]: raw_text.strip()}
    out: Dict[str, str] = {}
    rx = re.compile(r"<<<\s*PAGE\s*:\s*([^>]+?)\s*>>>", re.IGNORECASE)
    matches = list(rx.finditer(raw_text))
    if not matches:
        out[page_labels[0]] = raw_text.strip()
        for lbl in page_labels[1:]:
            out[lbl] = ""
        return out
    for idx, m in enumerate(matches):
        key = m.group(1).strip()
        st = m.end()
        en = matches[idx + 1].start() if idx + 1 < len(matches) else len(raw_text)
        body = raw_text[st:en].strip()
        matched_lbl = key if key in page_labels else (page_labels[idx] if idx < len(page_labels) else key)
        out[matched_lbl] = body
    for lbl in page_labels:
        out.setdefault(lbl, "")
    return out


def _call_vision_guarded(
    call_gemini_smart: Callable[..., Tuple[bool, str, str]],
    parts: List[Dict[str, Any]],
    max_tokens: int = 8192,
) -> Tuple[str, str]:
    ok, txt, mod = call_gemini_smart(parts, kind="DEEP", max_tokens=max_tokens, prefer_groq=False, prefer_strong=True)
    if not ok:
        if _QUOTA_ERR_RX.search(str(txt or "")):
            raise QuotaExhaustedError(f"Gemini Vision het han muc tam thoi: {txt}")
        raise RuntimeError(f"Gemini Vision loi: {txt}")
    clean = re.sub(r"^```(?:markdown|md)?\s*\n?", "", txt.strip(), flags=re.IGNORECASE)
    clean = re.sub(r"\n?```\s*$", "", clean).strip()
    return clean, mod


def read_scan_pages_with_vision(
    page_items: List[Dict[str, Any]],
    book_mode: str,
    call_gemini_smart: Callable[..., Tuple[bool, str, str]],
    log: Callable[[str], None],
    on_progress: Optional[Callable[[int, int, str], None]] = None,
) -> Dict[str, Dict[str, Any]]:
    """2-Thread Parallel Gemini Vision Reader with LIVE per-page progress updates (0 frozen heartbeat!)."""
    results: Dict[str, Dict[str, Any]] = {}
    n = len(page_items)
    if not n:
        return results

    # 1. Build Turbo Vision jobs: pack up to 3 consecutive pages per Gemini call (5 calls per 15p batch!)
    jobs: List[Tuple[str, List[Dict[str, Any]]]] = []
    i = 0
    while i < n:
        cur = page_items[i]
        tr = cur.get("triage") or {}
        sahi_boxes = cur.get("sahiBoxes") or []
        use_sahi = bool(tr.get("needSahi")) and len(sahi_boxes) >= 2 and cur["image"].height >= 1500
        if use_sahi:
            jobs.append(("SAHI", [cur]))
            i += 1
            continue
        cap = max(1, min(4, int(tr.get("visionBatchCap") or 2)))
        grp = [cur]
        j = i + 1
        while len(grp) < cap and j < n:
            nxt = page_items[j]
            ntr = nxt.get("triage") or {}
            ncap = max(1, min(4, int(ntr.get("visionBatchCap") or 2)))
            if bool(ntr.get("needSahi")) or ncap < 2:
                break
            cap = min(cap, ncap)
            if len(grp) >= cap:
                break
            grp.append(nxt)
            j += 1
        jobs.append(("GROUP", grp))
        i += len(grp)

    done_lock = threading.Lock()
    done_pages = [0]
    quota_err_box: List[Optional[QuotaExhaustedError]] = [None]

    def _run_job(kind: str, grp: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        if quota_err_box[0] is not None:
            raise quota_err_box[0]
        local_out: Dict[str, Dict[str, Any]] = {}
        if kind == "SAHI":
            cur = grp[0]
            sahi_boxes = (cur.get("sahiBoxes") or [])[:2]
            slice_texts: List[str] = []
            used_mod = ""
            im = cur["image"]
            fids = [f["id"] for f in (cur.get("figures") or [])]
            for s_idx, bx in enumerate(sahi_boxes, start=1):
                if quota_err_box[0] is not None:
                    raise quota_err_box[0]
                crop = im.crop((bx[0], bx[1], bx[2], bx[3]))
                prompt = _build_vision_prompt(
                    book_mode,
                    [f"{cur['key']}_part{s_idx}"],
                    [fids if s_idx == 1 else []],
                ) + f"\n(Lát cắt phần {s_idx}/{len(sahi_boxes)} — đọc kỹ chữ nhỏ & IPA.)"
                parts = [{"text": prompt}, _pil_to_inline_part(crop, max_w=1650, quality=84)]
                try:
                    t_s, m_s = _call_vision_guarded(call_gemini_smart, parts, max_tokens=5120)
                    slice_texts.append(t_s)
                    used_mod = m_s
                except QuotaExhaustedError:
                    fb_s = str(cur.get("ocrPreview") or "").strip()
                    if not fb_s and cur.get("image") is not None:
                        try:
                            from vam_book_engine.preprocess import run_rapidocr_lines
                            fb_s = "\n".join(ln["text"] for ln in run_rapidocr_lines(cur["image"], max_w=1150))
                        except Exception:
                            fb_s = ""
                    log(f"[VISION QUOTA -> RAPIDOCR+GROQ] {cur['key']}: Vision 429 -> dung RapidOCR ({len(fb_s.split())}w) + Groq 8-Key Polish!")
                    slice_texts = [fb_s]
                    used_mod = "rapidocr_quota_fallback"
                    break
                except Exception as e_s:
                    log(f"[VISION SAHI WARN] {cur['key']} slice {s_idx}: {e_s}")
            merged = "\n\n".join(x for x in slice_texts if x).strip()
            if not merged and cur.get("ocrPreview"):
                merged = str(cur["ocrPreview"])
            local_out[cur["key"]] = {"text": merged, "model": used_mod or "rapidocr_fallback", "usedSahi": True}
        else:
            labels = [g["key"] for g in grp]
            fids_list = [[f["id"] for f in (g.get("figures") or [])] for g in grp]
            prompt = _build_vision_prompt(book_mode, labels, fids_list)
            parts = [{"text": prompt}]
            img_w = 1120 if len(grp) >= 4 else (1220 if len(grp) == 3 else (1350 if len(grp) == 2 else 1550))
            img_q = 78 if len(grp) >= 2 else 82
            for g in grp:
                parts.append(_pil_to_inline_part(g["image"], max_w=img_w, quality=img_q))
            try:
                raw_txt, mod_used = _call_vision_guarded(call_gemini_smart, parts, max_tokens=8192)
                split_map = _split_multi_page_output(raw_txt, labels)
                for g in grp:
                    txt_g = split_map.get(g["key"], "").strip()
                    # Auto-repair solo if Gemini skipped a page marker in a multi-page group
                    if not txt_g and len(grp) > 1:
                        try:
                            p1 = _build_vision_prompt(book_mode, [g["key"]], [[f["id"] for f in (g.get("figures") or [])]])
                            txt_g, mod_used = _call_vision_guarded(call_gemini_smart, [{"text": p1}, _pil_to_inline_part(g["image"], max_w=1450, quality=80)], max_tokens=4096)
                        except (QuotaExhaustedError, Exception):
                            txt_g = str(g.get("ocrPreview") or "").strip()
                            if not txt_g and g.get("image") is not None:
                                try:
                                    from vam_book_engine.preprocess import run_rapidocr_lines
                                    txt_g = "\n".join(ln["text"] for ln in run_rapidocr_lines(g["image"], max_w=1150))
                                except Exception:
                                    txt_g = ""
                            mod_used = "rapidocr_quota_fallback"
                    if not txt_g and g.get("ocrPreview"):
                        txt_g = str(g["ocrPreview"])
                    local_out[g["key"]] = {"text": txt_g, "model": mod_used, "usedSahi": False}
            except QuotaExhaustedError:
                # ZERO-FREEZE FALLBACK: Vision 429 -> ALWAYS complete via local RapidOCR CPU + Groq 8-Key Text Polish!
                fb_words = 0
                for g in grp:
                    fb_txt = str(g.get("ocrPreview") or "").strip()
                    if not fb_txt and g.get("image") is not None:
                        try:
                            from vam_book_engine.preprocess import run_rapidocr_lines
                            fb_txt = "\n".join(ln["text"] for ln in run_rapidocr_lines(g["image"], max_w=1150))
                        except Exception:
                            fb_txt = ""
                    fb_words += len(fb_txt.split())
                    local_out[g["key"]] = {"text": fb_txt, "model": "rapidocr_quota_fallback", "usedSahi": False}
                log(f"[VISION QUOTA -> RAPIDOCR+GROQ] {labels}: Vision 429 -> tiep tuc bang RapidOCR ({fb_words}w) + Groq 8-Key Polish (0 ngu quota!)")
            except Exception as e_v:
                log(f"[VISION WARN] {labels}: {e_v} -> lazy RapidOCR fallback")
                for g in grp:
                    fb_txt = str(g.get("ocrPreview") or "").strip()
                    if not fb_txt and g.get("image") is not None:
                        try:
                            from vam_book_engine.preprocess import run_rapidocr_lines
                            fb_txt = "\n".join(ln["text"] for ln in run_rapidocr_lines(g["image"], max_w=1050))
                        except Exception:
                            fb_txt = ""
                    local_out[g["key"]] = {"text": fb_txt, "model": "rapidocr_fallback", "usedSahi": False}

        with done_lock:
            done_pages[0] += len(grp)
            d_now = done_pages[0]
        if on_progress:
            try:
                on_progress(d_now, n, grp[-1].get("key", ""))
            except Exception:
                pass
        return local_out

    max_w = min(3, len(jobs))
    if max_w <= 1:
        for k, g in jobs:
            results.update(_run_job(k, g))
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_w) as ex:
            futs = [ex.submit(_run_job, k, g) for k, g in jobs]
            for fut in concurrent.futures.as_completed(futs):
                results.update(fut.result())

    return results


def repair_digital_broken_lines(
    page_pil: Image.Image,
    page_w_pt: float,
    page_h_pt: float,
    raw_text: str,
    broken_lines: List[Dict[str, Any]],
    call_gemini_smart: Callable[..., Tuple[bool, str, str]],
    log: Callable[[str], None],
) -> str:
    if not broken_lines:
        return raw_text
    sx = page_pil.width / max(1.0, page_w_pt)
    sy = page_pil.height / max(1.0, page_h_pt)
    repaired = raw_text
    for idx, bl in enumerate(broken_lines[:5]):
        bb = bl.get("bbox")
        old_s = str(bl.get("text") or "").strip()
        if not bb or not old_s:
            continue
        x0 = max(0, int(bb[0] * sx) - 18)
        y0 = max(0, int(bb[1] * sy) - 12)
        x1 = min(page_pil.width, int(bb[2] * sx) + 18)
        y1 = min(page_pil.height, int(bb[3] * sy) + 12)
        if x1 - x0 < 20 or y1 - y0 < 10:
            continue
        crop = page_pil.crop((x0, y0, x1, y1))
        prompt = (
            "Đọc chính xác nguyên văn dòng chữ trong ảnh cắt này (chú ý dấu tiếng Việt và ký hiệu phiên âm IPA chuẩn Unicode). "
            "Không giải thích, chỉ trả về đúng nội dung dòng chữ."
        )
        try:
            fixed_line, _ = _call_vision_guarded(call_gemini_smart, [{"text": prompt}, _pil_to_inline_part(crop, max_w=1200, quality=88)], max_tokens=512)
            if fixed_line and old_s in repaired:
                repaired = repaired.replace(old_s, fixed_line, 1)
        except QuotaExhaustedError as qe_r:
            log(f"[REPAIR QUOTA -> GROQ TEXT] bo qua Vision cho dong {idx} ({str(qe_r)[:60]}), chuyen Groq 8-Key Text xu ly!")
            break
        except Exception as e_r:
            log(f"[REPAIR WARN] line {idx}: {e_r}")
    return repaired
