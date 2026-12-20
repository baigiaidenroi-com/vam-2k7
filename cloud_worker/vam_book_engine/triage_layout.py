#!/usr/bin/env python3
"""VAM Book Engine GD2 — 4-Tier Triage, XY-Cut++ Multi-Column Reading Order,
Header/Footer Stripper, Broken Unicode/IPA Detector, Figure Extractor & SAHI Tiling.

Steals proven algorithms from:
  - OpenDataLoader-PDF 2.7.0 (TriageProcessor, XYCutPlusPlusSorter, HeaderFooterProcessor)
  - MinerU 4.4.6 (flash_unicode_repair, 4-tier routing)
  - skill-luka-loop (figure_detector padding & caption preservation)
  - Ultralytics 8.4.245 (SAHI overlapping horizontal slices for dense IPA/vocab tables)
"""
from __future__ import annotations

import base64
import io
import re
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image

try:
    import cv2  # type: ignore
except ImportError:
    cv2 = None

_IPA_HINT_RX = re.compile(r"[/\[][^\s/\]]{1,24}[ˈˌθðʃʒŋəæɑɔʊɪɛɜʌː][^\s/\]]{0,24}[/\]]")
_NUM_STRIP_RX = re.compile(r"\d+")
_MULTI_WS_RX = re.compile(r"\s+")


def normalize_hf_pattern(text: str) -> str:
    """Normalize running header/footer string (strip page numbers) for cross-page frequency."""
    s = _NUM_STRIP_RX.sub("#", str(text or "").strip().lower())
    s = _MULTI_WS_RX.sub(" ", s).strip(" -|•·.:")
    return s[:80]


def detect_running_headers_footers(pages_blocks: List[Dict[str, Any]]) -> Dict[str, set]:
    """Identify recurring top/bottom running headers & footers across pages (>= 3 hits)."""
    top_counts: Counter = Counter()
    bot_counts: Counter = Counter()
    for p in pages_blocks:
        ph = float(p.get("h") or 842.0)
        for b in p.get("blocks") or []:
            x0, y0, x1, y1 = b["bbox"]
            txt = str(b.get("text") or "").strip()
            if not txt or len(txt) > 120:
                continue
            pat = normalize_hf_pattern(txt)
            if not pat:
                continue
            if y1 <= ph * 0.11:
                top_counts[pat] += 1
            elif y0 >= ph * 0.89:
                bot_counts[pat] += 1
    min_hits = 3 if len(pages_blocks) >= 5 else 2
    return {
        "top": {k for k, v in top_counts.items() if v >= min_hits},
        "bot": {k for k, v in bot_counts.items() if v >= min_hits},
    }


def is_running_hf_block(block: Dict[str, Any], page_h: float, hf_sets: Dict[str, set]) -> bool:
    """Return True if block is a page number or recurring header/footer."""
    x0, y0, x1, y1 = block["bbox"]
    txt = str(block.get("text") or "").strip()
    if not txt:
        return True
    # Bare page number at top/bottom 10%
    if (y1 <= page_h * 0.11 or y0 >= page_h * 0.89) and re.fullmatch(r"[-–—\s]*\d{1,4}[-–—\s]*", txt):
        return True
    pat = normalize_hf_pattern(txt)
    if y1 <= page_h * 0.11 and pat in hf_sets.get("top", set()):
        return True
    if y0 >= page_h * 0.89 and pat in hf_sets.get("bot", set()):
        return True
    return False


def xy_cut_sort(
    blocks: List[Dict[str, Any]],
    page_w: float,
    page_h: float,
    min_x_gap: float = 12.0,
    min_y_gap: float = 8.0,
    depth: int = 0,
) -> List[Dict[str, Any]]:
    """True XY-Cut++ reading-order sorter: peels full-width banners as section dividers,
    then splits multi-column zones vertically so Left column reads top-to-bottom before Right."""
    if len(blocks) <= 1 or depth > 14:
        return sorted(blocks, key=lambda b: (round(b["bbox"][1], 1), round(b["bbox"][0], 1)))

    # 1. Try clean vertical column cut FIRST (succeeds when no full-width banner crosses the gutter)
    by_x = sorted(blocks, key=lambda b: (b["bbox"][0], b["bbox"][1]))
    max_x1 = by_x[0]["bbox"][2]
    v_groups: List[List[Dict[str, Any]]] = []
    cur_v: List[Dict[str, Any]] = [by_x[0]]
    for b in by_x[1:]:
        if b["bbox"][0] - max_x1 >= min_x_gap:
            v_groups.append(cur_v)
            cur_v = [b]
            max_x1 = b["bbox"][2]
        else:
            cur_v.append(b)
            if b["bbox"][2] > max_x1:
                max_x1 = b["bbox"][2]
    v_groups.append(cur_v)

    if len(v_groups) > 1:
        out_v: List[Dict[str, Any]] = []
        for g in v_groups:
            out_v.extend(xy_cut_sort(g, page_w, page_h, min_x_gap, min_y_gap, depth + 1))
        return out_v

    # 2. Peel full-width banners/boxes as horizontal dividers around multi-column zones
    gx0 = min(b["bbox"][0] for b in blocks)
    gx1 = max(b["bbox"][2] for b in blocks)
    gw = max(1.0, gx1 - gx0)
    banners = [b for b in blocks if (b["bbox"][2] - b["bbox"][0]) >= gw * 0.62]
    narrows = [b for b in blocks if (b["bbox"][2] - b["bbox"][0]) < gw * 0.55]
    if banners and len(narrows) >= 2:
        banners_sorted = sorted(banners, key=lambda b: (b["bbox"][1], b["bbox"][0]))
        banner_ids = {id(b) for b in banners_sorted}
        non_banners = [b for b in blocks if id(b) not in banner_ids]
        out_s: List[Dict[str, Any]] = []
        prev_y = -1e9
        for bn in banners_sorted:
            bn_y0 = bn["bbox"][1]
            above = [b for b in non_banners if prev_y <= ((b["bbox"][1] + b["bbox"][3]) * 0.5) < bn_y0]
            if above:
                out_s.extend(xy_cut_sort(above, page_w, page_h, min_x_gap, min_y_gap, depth + 1))
            out_s.append(bn)
            prev_y = bn_y0
        below = [b for b in non_banners if ((b["bbox"][1] + b["bbox"][3]) * 0.5) >= prev_y]
        if below:
            out_s.extend(xy_cut_sort(below, page_w, page_h, min_x_gap, min_y_gap, depth + 1))
        if len(out_s) == len(blocks):
            return out_s

    # 3. Standard horizontal cut (single-column bands)
    by_y = sorted(blocks, key=lambda b: (b["bbox"][1], b["bbox"][0]))
    max_y1 = by_y[0]["bbox"][3]
    h_groups: List[List[Dict[str, Any]]] = []
    cur: List[Dict[str, Any]] = [by_y[0]]
    for b in by_y[1:]:
        if b["bbox"][1] - max_y1 >= min_y_gap:
            h_groups.append(cur)
            cur = [b]
            max_y1 = b["bbox"][3]
        else:
            cur.append(b)
            if b["bbox"][3] > max_y1:
                max_y1 = b["bbox"][3]
    h_groups.append(cur)

    if len(h_groups) > 1:
        out: List[Dict[str, Any]] = []
        for g in h_groups:
            out.extend(xy_cut_sort(g, page_w, page_h, min_x_gap, min_y_gap, depth + 1))
        return out

    return sorted(blocks, key=lambda b: (int(b["bbox"][1] // 10), b["bbox"][0]))

def detect_broken_unicode_lines(blocks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """MinerU flash_unicode_repair concept: find lines with CID/tofu/garbled IPA symbols."""
    bad = []
    for b in blocks:
        txt = str(b.get("text") or "")
        tofu = txt.count("\ufffd") + txt.count("\x00")
        pua = sum(1 for ch in txt if 0xE000 <= ord(ch) <= 0xF8FF)
        if tofu >= 1 or pua >= 2:
            bad.append({"bbox": b["bbox"], "text": txt[:140], "tofu": tofu, "pua": pua})
    return bad


def classify_page_triage(
    is_scan: bool,
    book_mode: str,
    blocks: List[Dict[str, Any]],
    drawings_count: int,
    img_count: int,
    broken_lines: List[Dict[str, Any]],
    page_w: float,
    page_h: float,
) -> Dict[str, Any]:
    """Conservative 4-Tier Triage (OpenDataLoader + MinerU):
       DIGITAL_CLEAN | DIGITAL_REPAIR | SCAN_PROSE | SCAN_HEAVY
    """
    full_txt = "\n".join(str(b.get("text") or "") for b in blocks)
    has_ipa = bool(_IPA_HINT_RX.search(full_txt))
    # Heuristic multi-column or table density
    mid_x = page_w * 0.5
    left_b = sum(1 for b in blocks if b["bbox"][2] < mid_x + page_w * 0.04)
    right_b = sum(1 for b in blocks if b["bbox"][0] > mid_x - page_w * 0.04)
    is_multicol = (left_b >= 3 and right_b >= 3)
    has_heavy_table = (drawings_count >= 18) or (len(blocks) >= 24)

    if not is_scan:
        if broken_lines or (book_mode == "EDU_LANG" and drawings_count >= 35 and len(blocks) >= 20):
            tier = "DIGITAL_REPAIR"
        else:
            tier = "DIGITAL_CLEAN"
        return {
            "tier": tier,
            "needVision": tier != "DIGITAL_CLEAN",
            "visionBatchCap": 1 if tier == "DIGITAL_REPAIR" else 0,
            "needSahi": False,
            "isMulticol": is_multicol,
            "hasIpa": has_ipa,
            "brokenCount": len(broken_lines),
        }

    # Turbo Scan Triage v9.9.1: Group 3 normal pages or 2 dense pages per Gemini Vision call!
    # Cuts API calls per 15-page batch from 15-45 -> 5 calls (eliminates 429 RPM stalls!).
    is_ultra_dense = bool(has_heavy_table or (has_ipa and len(blocks) >= 22))
    is_heavy = is_ultra_dense or is_multicol or (has_ipa and len(blocks) >= 12)
    tier = "SCAN_HEAVY" if is_heavy else "SCAN_PROSE"
    return {
        "tier": tier,
        "needVision": True,
        "visionBatchCap": 1 if is_ultra_dense else (2 if is_heavy else 4),
        "needSahi": bool(book_mode == "EDU_LANG" and is_ultra_dense),
        "isMulticol": is_multicol,
        "hasIpa": has_ipa,
        "brokenCount": 0,
    }


def plan_sahi_horizontal_slices(img_w: int, img_h: int, overlap: float = 0.12) -> List[List[int]]:
    """Ultralytics SAHI horizontal overlapping slices for dense IPA / vocab tables."""
    if img_h < 1400:
        return [[0, 0, img_w, img_h]]
    slices = 2 if img_h < 2500 else 3
    step = img_h / float(slices)
    ov_px = int(round(step * overlap))
    boxes = []
    for i in range(slices):
        y0 = max(0, int(round(i * step)) - (ov_px if i > 0 else 0))
        y1 = min(img_h, int(round((i + 1) * step)) + (ov_px if i < slices - 1 else 0))
        boxes.append([0, y0, img_w, y1])
    return boxes


def _merge_boxes(boxes: List[List[float]], pad: float = 10.0) -> List[List[float]]:
    if not boxes:
        return []
    cur = [list(b) for b in boxes]
    changed = True
    while changed:
        changed = False
        out: List[List[float]] = []
        used = [False] * len(cur)
        for i in range(len(cur)):
            if used[i]:
                continue
            ax0, ay0, ax1, ay1 = cur[i]
            used[i] = True
            for j in range(i + 1, len(cur)):
                if used[j]:
                    continue
                bx0, by0, bx1, by1 = cur[j]
                if not (bx0 > ax1 + pad or bx1 < ax0 - pad or by0 > ay1 + pad or by1 < ay0 - pad):
                    ax0, ay0 = min(ax0, bx0), min(ay0, by0)
                    ax1, ay1 = max(ax1, bx1), max(ay1, by1)
                    used[j] = True
                    changed = True
            out.append([ax0, ay0, ax1, ay1])
        cur = out
    return cur


def _pil_to_b64_jpeg(pil_img: Image.Image, max_w: int = 1100, quality: int = 80) -> str:
    im = pil_img.convert("RGB")
    if im.width > max_w:
        nh = max(32, int(round(im.height * (max_w / float(im.width)))))
        im = im.resize((max_w, nh), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=quality, optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def extract_digital_figures(page: Any, page_num: int, dpi: int = 160) -> List[Dict[str, Any]]:
    """Extract real embedded raster/vector figures from a digital PyMuPDF page (Luka-Loop style)."""
    w, h = float(page.rect.width), float(page.rect.height)
    page_area = max(1.0, w * h)
    raw_boxes: List[List[float]] = []

    try:
        for info in page.get_image_info(xrefs=True) or []:
            bb = info.get("bbox")
            if not bb or len(bb) != 4:
                continue
            x0, y0, x1, y1 = [float(v) for v in bb]
            bw, bh = x1 - x0, y1 - y0
            area_r = (bw * bh) / page_area
            # Skip tiny icons (<1.5%) and full-page background scans (>86%)
            if bw < 40 or bh < 40 or area_r < 0.015 or area_r > 0.86:
                continue
            raw_boxes.append([max(0.0, x0), max(0.0, y0), min(w, x1), min(h, y1)])
    except Exception:
        pass

    merged = _merge_boxes(raw_boxes, pad=8.0)
    figs = []
    for idx, bb in enumerate(merged[:6], start=1):
        pad = 6.0
        x0, y0 = max(0.0, bb[0] - pad), max(0.0, bb[1] - pad)
        x1, y1 = min(w, bb[2] + pad), min(h, bb[3] + pad)
        try:
            import fitz  # type: ignore
            pix = page.get_pixmap(clip=fitz.Rect(x0, y0, x1, y1), dpi=dpi)
            im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            figs.append({
                "id": f"fig_p{page_num:04d}_{idx:02d}",
                "fileName": f"fig_p{page_num:04d}_{idx:02d}.jpg",
                "page": page_num,
                "bboxNorm": [round(x0 / w, 4), round(y0 / h, 4), round(x1 / w, 4), round(y1 / h, 4)],
                "w": im.width,
                "h": im.height,
                "base64": _pil_to_b64_jpeg(im),
            })
        except Exception:
            continue
    return figs


def extract_scan_figures(
    pil_img: Image.Image,
    ocr_lines: List[Dict[str, Any]],
    page_num: int,
) -> List[Dict[str, Any]]:
    """Extract illustrations/diagrams from a CamScanner page via OpenCV text-mask subtraction."""
    if cv2 is None:
        return []
    w, h = pil_img.size
    page_area = float(max(1, w * h))
    # Work at ~800px width for speed & RAM efficiency
    scale = min(1.0, 800.0 / max(1, w))
    sw, sh = max(64, int(round(w * scale))), max(64, int(round(h * scale)))
    small = np.asarray(pil_img.convert("RGB").resize((sw, sh), Image.BILINEAR))
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)

    # Detect non-background visual regions; when ocr_lines is empty (Turbo Vision mode),
    # rely on color_mask ONLY so black-and-white prose text is NEVER mis-cropped as a figure!
    hsv = cv2.cvtColor(small, cv2.COLOR_RGB2HSV)
    color_mask = ((hsv[:, :, 1] > 38) & (hsv[:, :, 2] < 242)).astype(np.uint8) * 255
    edges = cv2.Canny(gray, 50, 150)
    if ocr_lines:
        dark = (gray < 190).astype(np.uint8) * 255
        mask = cv2.bitwise_or(color_mask, cv2.bitwise_or(edges, dark))
    else:
        mask = color_mask

    # Subtract detected text lines so pure prose paragraphs are excluded
    for ln in ocr_lines:
        x0, y0, x1, y1 = ln["bbox"]
        rx0, ry0 = max(0, int(x0 * scale) - 3), max(0, int(y0 * scale) - 3)
        rx1, ry1 = min(sw, int(x1 * scale) + 3), min(sh, int(y1 * scale) + 3)
        mask[ry0:ry1, rx0:rx1] = 0

    # Morphological close to group illustration strokes together
    k_sz = max(7, int(sw * 0.018))
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (k_sz, k_sz))
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)

    num_labels, _, stats, _ = cv2.connectedComponentsWithStats(closed, connectivity=8)
    s_area = float(sw * sh)
    cands: List[List[float]] = []
    for lb in range(1, num_labels):
        cx, cy, cw, ch, _ = stats[lb]
        ar = (cw * ch) / s_area
        aspect = cw / max(1.0, float(ch))
        # Must be a substantial visual region (4%..72% of page), not thin border/line
        if ar < 0.04 or ar > 0.72 or aspect > 6.5 or aspect < 0.16:
            continue
        # Require visual richness (edges or color density inside box)
        roi_edge = float(edges[cy : cy + ch, cx : cx + cw].mean())
        roi_col = float(color_mask[cy : cy + ch, cx : cx + cw].mean())
        if (not ocr_lines and roi_col < 22.0) or (ocr_lines and roi_edge < 6.0 and roi_col < 18.0):
            continue
        cands.append([cx / scale, cy / scale, (cx + cw) / scale, (cy + ch) / scale])

    merged = _merge_boxes(cands, pad=max(12.0, w * 0.015))
    figs = []
    for idx, bb in enumerate(merged[:5], start=1):
        pad = max(8.0, w * 0.01)
        x0, y0 = max(0, int(bb[0] - pad)), max(0, int(bb[1] - pad))
        x1, y1 = min(w, int(bb[2] + pad)), min(h, int(bb[3] + pad))
        if ((x1 - x0) * (y1 - y0)) / page_area > 0.78:
            continue
        crop = pil_img.crop((x0, y0, x1, y1))
        figs.append({
            "id": f"fig_p{page_num:04d}_{idx:02d}",
            "fileName": f"fig_p{page_num:04d}_{idx:02d}.jpg",
            "page": page_num,
            "bboxNorm": [round(x0 / w, 4), round(y0 / h, 4), round(x1 / w, 4), round(y1 / h, 4)],
            "w": crop.width,
            "h": crop.height,
            "base64": _pil_to_b64_jpeg(crop),
        })
    return figs


_VN_DIACRITIC_RX = re.compile(r"[àáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵđ]", re.IGNORECASE)
_WEIRD_MIXCASE_RX = re.compile(r"\b[A-Za-z]*[a-z][A-Z][A-Za-z]*\b")
_BAD_CONSONANT_CLUSTER_RX = re.compile(r"[bcdfghjklmnpqrstvwxz]{4,}", re.IGNORECASE)
_COPYRIGHT_KW_RX = re.compile(
    r"(nhà\s+xuất\s+bản|chịu\s+trách\s+nhiệm\s+xuất\s+bản|giấy\s+phép\s+xuất\s+bản|"
    r"số\s+xác\s+nhận\s+đăng\s+ký\s+xuất\s+bản|isbn[\s:\-]*978|in\s+[\d.,]+\s+cuốn|"
    r"khổ\s+\d+\s*[x×]\s*\d+|vpgd\s*:|công\s+ty\s+tnhh\s+mtv\s+in|bản\s+quyền\s+tiếng\s+việt|"
    r"in\s+xong\s+và\s+nộp\s+lưu\s+chiểu)",
    re.IGNORECASE,
)
_TOC_HEAD_RX = re.compile(r"^\s*(?:#+\s*)?(?:MỤC\s+LỤC|TABLE\s+OF\s+CONTENTS|NỘI\s+DUNG\s+CHÍNH)\s*$", re.IGNORECASE | re.MULTILINE)
_TOC_LINE_RX = re.compile(r"(?:\.{3,}|…{2,}|\s{2,})\s*\d{1,4}\s*$")
_LIST_OR_HEAD_RX = re.compile(
    r"^(?:#{1,6}\s|[\-\*•▪►]\s|\d{1,3}[\.\)]\s|[A-Za-z][\.\)]\s|\||\[\[FIG:|<!--|"
    r"(?:CHƯƠNG|PHẦN|BÀI|UNIT|LESSON|PART|CHAPTER|MỤC\s+LỤC|LƯU\s+Ý|VÍ\s+DỤ|BÀI\s+TẬP)\b)",
    re.IGNORECASE,
)


def score_vietnamese_text_quality(text: str) -> Dict[str, Any]:
    """Detect broken hidden OCR layers inside scanned PDFs (e.g. 'Me Tvfcng', 'ClJhlG', 'CON / TAM / I I / ANhl').
    Returns {isGarbageOcr: bool, score: float 0..1, reason: str, metrics: dict}.
    """
    raw = str(text or "").strip()
    if len(raw) < 25:
        return {"isGarbageOcr": True, "score": 0.0, "reason": "too_short", "metrics": {}}

    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    words = re.findall(r"[A-Za-zÀ-ỹ0-9]+", raw)
    alpha_words = [w for w in words if any(ch.isalpha() for ch in w)]
    n_words = max(1, len(alpha_words))
    n_lines = max(1, len(lines))

    # 1. Ratio of broken tiny lines (<= 2 words per line, e.g. 'CON', 'TAM', 'I I', 'TIENG', 'ANhl')
    tiny_lines = sum(1 for ln in lines if len(ln.split()) <= 2 and len(ln) <= 18)
    tiny_line_ratio = tiny_lines / float(n_lines)

    # 2. Weird mid-word case transitions (e.g. ClJhlG, ANhl, Tvfcng) excluding standard camelCase brand words
    weird_case = sum(1 for w in alpha_words if len(w) >= 3 and _WEIRD_MIXCASE_RX.fullmatch(w) and w not in ("YouTube", "iPhone", "iPad", "TikTok", "PowerPoint", "JavaScript", "ChatGPT", "NotebookLM", "CamScanner"))
    weird_case_ratio = weird_case / float(n_words)

    # 3. Impossible 4+ consonant clusters (Tvfcng, ClJhlG, etc.)
    bad_cluster = sum(1 for w in alpha_words if len(w) >= 4 and _BAD_CONSONANT_CLUSTER_RX.search(w))
    bad_cluster_ratio = bad_cluster / float(n_words)

    # 4. Vietnamese diacritic density (normal Vietnamese prose has >= 18% words with diacritics; unaccented broken OCR has ~0-3%)
    vn_accent_words = sum(1 for w in alpha_words if _VN_DIACRITIC_RX.search(w))
    vn_ratio = vn_accent_words / float(n_words)

    # 5. Tofu / control / embedded digit-or-punct inside Vietnamese words (e.g. d6i, c6, vic?c, tw;mg)
    embedded_corrupt = len(re.findall(r"[A-Za-zÀ-ỹ][0-9?;:~][A-Za-zÀ-ỹ]|\b[a-z]{1,2}[0-9][a-z]?\b", raw))
    noise_chars = raw.count("\ufffd") + raw.count("\x00") + embedded_corrupt * 2 + len(re.findall(r"(?:^|\s)[|lI]{1,2}(?:\s|$)", raw))
    noise_ratio = noise_chars / float(max(1, n_words))

    penalties = 0.0
    reasons: List[str] = []
    if weird_case_ratio >= 0.06:
        penalties += min(0.45, weird_case_ratio * 3.2)
        reasons.append(f"weird_case={weird_case_ratio:.2f}")
    if bad_cluster_ratio >= 0.05:
        penalties += min(0.45, bad_cluster_ratio * 3.5)
        reasons.append(f"bad_cluster={bad_cluster_ratio:.2f}")
    if n_lines >= 6 and tiny_line_ratio >= 0.58:
        penalties += 0.35
        reasons.append(f"tiny_lines={tiny_line_ratio:.2f}")
    if noise_ratio >= 0.08:
        penalties += min(0.45, noise_ratio * 2.8)
        reasons.append(f"noise={noise_ratio:.2f}")
    if embedded_corrupt >= 2 and (embedded_corrupt / float(n_words)) >= 0.04:
        penalties += min(0.45, (embedded_corrupt / float(n_words)) * 4.0)
        reasons.append(f"embedded_corrupt={embedded_corrupt}")
    # Only penalize missing Vietnamese diacritics if it also shows broken-OCR traits (so pure English exercises aren't falsely flagged!)
    if n_words >= 18 and vn_ratio < 0.03 and (tiny_line_ratio >= 0.45 or weird_case >= 1 or bad_cluster >= 1 or embedded_corrupt >= 2):
        penalties += 0.30
        reasons.append(f"low_vn_diacritic={vn_ratio:.2f}")

    score = max(0.0, round(1.0 - penalties, 3))
    is_garbage = score < 0.65
    return {
        "isGarbageOcr": is_garbage,
        "score": score,
        "reason": ", ".join(reasons) if reasons else "clean",
        "metrics": {
            "words": n_words, "lines": n_lines,
            "tinyLineRatio": round(tiny_line_ratio, 3),
            "weirdCaseRatio": round(weird_case_ratio, 3),
            "badClusterRatio": round(bad_cluster_ratio, 3),
            "vnRatio": round(vn_ratio, 3),
        },
    }


def classify_front_back_matter(text: str, page_num: int, total_pages: int) -> Dict[str, Any]:
    """Classify book boilerplate pages (COVER / COPYRIGHT / TOC / BLANK) vs real BODY content.
    Prevents ISBN/publisher/TOC pages from polluting Deep Digest & Quote Vault!
    """
    raw = str(text or "").strip()
    words = raw.split()
    n_words = len(words)
    if n_words < 20:
        return {"isBoilerplate": True, "kind": "BLANK" if n_words < 5 else "COVER"}

    is_front = page_num <= max(14, int(total_pages * 0.09))
    is_back = page_num >= max(total_pages - 5, int(total_pages * 0.96))

    # 1. Copyright / Publisher / ISBN / Print-run page (usually front or very last page)
    cp_hits = len(_COPYRIGHT_KW_RX.findall(raw))
    if (is_front or is_back) and (cp_hits >= 2 or (cp_hits >= 1 and n_words < 220)):
        return {"isBoilerplate": True, "kind": "COPYRIGHT"}

    # 2. Table of Contents page
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    toc_num_lines = sum(1 for ln in lines if _TOC_LINE_RX.search(ln))
    if is_front and (_TOC_HEAD_RX.search(raw) or (len(lines) >= 6 and (toc_num_lines / float(len(lines))) >= 0.42)):
        return {"isBoilerplate": True, "kind": "TOC"}

    # 3. Title / Half-title cover page (very sparse first 3 pages)
    if page_num <= 3 and n_words < 55:
        return {"isBoilerplate": True, "kind": "COVER"}

    return {"isBoilerplate": False, "kind": "BODY"}


def reflow_vietnamese_paragraphs(text: str) -> str:
    """Stitch broken mid-sentence PDF line wraps into clean readable paragraphs while preserving
    headings, lists, Markdown tables, IPA lines, dialogues and [[FIG:...]] tags."""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw.strip():
        return ""
    lines = raw.split("\n")
    out: List[str] = []
    buf = ""

    def _flush() -> None:
        nonlocal buf
        if buf.strip():
            out.append(buf.strip())
        buf = ""

    for ln in lines:
        s = ln.strip()
        if not s:
            _flush()
            continue
        # Keep structural lines intact on their own line
        if _LIST_OR_HEAD_RX.match(s) or (s.startswith("|") and s.endswith("|")) or s.startswith(">"):
            _flush()
            out.append(s)
            continue
        # Keep short ALL-CAPS section titles intact
        if len(s) <= 75 and s.isupper() and sum(ch.isalpha() for ch in s) >= 4:
            _flush()
            out.append(s)
            continue

        if not buf:
            buf = s
            continue

        # Decide whether `s` continues `buf` (mid-sentence wrap) or starts a new paragraph
        ends_sent = bool(re.search(r'[.!?…:"”»\)]$', buf))
        starts_lower = bool(s and s[0].islower())
        starts_punct_cont = bool(s and s[0] in ",;:)]")
        ends_hyphen = buf.endswith("-") and not buf.endswith(" -") and len(buf) >= 3 and buf[-2].isalpha()

        if ends_hyphen:
            buf = buf[:-1] + s
        elif starts_lower or starts_punct_cont or (not ends_sent and len(buf) < 92):
            buf = buf + " " + s
        else:
            _flush()
            buf = s

    _flush()
    return "\n\n".join(out)
