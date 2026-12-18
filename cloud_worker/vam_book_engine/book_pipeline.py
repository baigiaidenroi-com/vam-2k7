#!/usr/bin/env python3
"""VAM Book Engine FULL (GD1 + GD2 + GD3 Immortal Pipeline — NO TRANSLATION)."""
from __future__ import annotations

import gc
import json
import math
import os
import shutil
import tempfile
import time
from typing import Any, Callable, Dict, List, Tuple

import requests
from PIL import Image

from .deep_digest import (
    build_digest_word_plain_text,
    run_book_deep_digest,
)
from .groq_editor import (
    build_notebooklm_pack,
    build_word_plain_text,
    generate_10_blocks_book_summary,
    segment_into_chapters,
    stitch_and_polish_batch_groq,
)
from .html_packager import build_book_html_bundle
from .preprocess import (
    append_searchable_image_page,
    clean_scan_page_image,
    optimize_pdf_file,
    run_rapidocr_lines,
    split_spread_image,
    upload_resumable_to_drive,
)
from .triage_layout import (
    classify_front_back_matter,
    classify_page_triage,
    detect_broken_unicode_lines,
    detect_running_headers_footers,
    extract_digital_figures,
    extract_scan_figures,
    is_running_hf_block,
    plan_sahi_horizontal_slices,
    reflow_vietnamese_paragraphs,
    score_vietnamese_text_quality,
    xy_cut_sort,
)
from .vision_reader import (
    QuotaExhaustedError,
    read_scan_pages_with_vision,
    repair_digital_broken_lines,
)

try:
    import fitz  # type: ignore
except ImportError:
    fitz = None


def _download_pdf_stream(
    download_url: str,
    token: str,
    dest_path: str,
    expected_size: int,
    on_progress: Callable[[int, int], None],
) -> int:
    headers: Dict[str, str] = {"User-Agent": "VAM-Book-Worker/8.5"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    total = 0
    last_hb = 0.0
    with requests.get(download_url, headers=headers, stream=True, timeout=(30, 300), allow_redirects=True) as r:
        r.raise_for_status()
        ctype = (r.headers.get("Content-Type") or "").lower()
        if "text/html" in ctype and not token:
            raise RuntimeError("Link Drive cong khai bi chan quet virus Google — hay chia se quyen xem cho Gmail chinh hoac Gmail 5TB!")
        clen = int(r.headers.get("Content-Length") or expected_size or 0)
        with open(dest_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 1024):
                if not chunk:
                    continue
                f.write(chunk)
                total += len(chunk)
                now = time.time()
                if now - last_hb >= 3.0:
                    last_hb = now
                    on_progress(total, clen)
    on_progress(total, max(total, expected_size))
    with open(dest_path, "rb") as f:
        head = f.read(16)
    if b"%PDF" not in head:
        raise RuntimeError(f"Tep tai ve khong phai PDF hop le (header={head[:12]!r}).")
    return total


def _extract_fitz_text_blocks(page: Any) -> List[Dict[str, Any]]:
    out = []
    try:
        for b in page.get_text("blocks") or []:
            if len(b) >= 7 and int(b[6]) == 0:
                txt = str(b[4] or "").strip()
                if txt:
                    out.append({"bbox": [float(b[0]), float(b[1]), float(b[2]), float(b[3])], "text": txt})
    except Exception:
        pass
    return out


def _render_fitz_page_pil(page: Any, dpi: int = 180) -> Image.Image:
    pix = page.get_pixmap(dpi=dpi, alpha=False)
    return Image.frombytes("RGB", [pix.width, pix.height], pix.samples)


def run_pdf_book_task(
    task: Dict[str, Any],
    call_gas: Callable[..., Dict[str, Any]],
    set_hb: Callable[..., None],
    log: Callable[[str], None],
    rem_sec: Callable[[], float],
    call_gemini_smart: Callable[..., Tuple[bool, str, str]],
    domains_cfg: Dict[str, Any],
) -> bool:
    tid = str(task.get("id") or "")
    title = str(task.get("title") or "Sach PDF").replace("📚 ", "").strip()
    cp = task.get("checkpoint") if isinstance(task.get("checkpoint"), dict) else {}
    drive_id = str(cp.get("sourceDriveId") or "").strip()
    vault_rel = str(cp.get("vaultRelPath") or f"97_VAM_BOOK_VAULT/{tid}").strip()
    book_mode = str(cp.get("bookMode") or task.get("domainCode") or "EDU_LANG").strip()
    batch_size = max(5, min(30, int(cp.get("batchSize") or 15)))

    if not drive_id or fitz is None:
        call_gas("updateTask", {
            "taskId": tid, "status": "ERROR",
            "stage": "Thiếu sourceDriveId hoặc PyMuPDF trên Worker!",
            "errorMsg": "Kiem tra Drive File ID va moi truong pymupdf.", "pct": 0
        })
        return False

    if cp.get("stateFileId"):
        try:
            ld = call_gas("bookLoadState", {"stateFileId": cp["stateFileId"]}, timeout=35)
            if ld.get("status") == "ok" and ld.get("found") and isinstance(ld.get("state"), dict):
                cp = dict(cp, **ld["state"])
                log(f"[BOOK] Restored 5TB state: doneBatches={cp.get('doneBatches', 0)}/{cp.get('totalBatches', 0)}")
        except Exception as e_ld:
            log(f"[BOOK WARN] Load old state: {e_ld}")

    batch_map: Dict[str, str] = cp.get("batchMap") if isinstance(cp.get("batchMap"), dict) else {}
    local_batches: Dict[int, Dict[str, Any]] = {}
    work_dir = tempfile.mkdtemp(prefix=f"vam_book_{tid}_")
    src_pdf = os.path.join(work_dir, "source.pdf")
    raw_clean_pdf = os.path.join(work_dir, "clean_raw.pdf")
    opt_clean_pdf = os.path.join(work_dir, "clean_searchable.pdf")

    try:
        set_hb(isBusy=True, activeTaskId=tid, phase=f"🔑 Xin vé tải Drive: {title[:38]}...", pct=2, doneItems=int(cp.get("doneBatches") or 0), totalItems=int(cp.get("totalBatches") or 0))
        tk = call_gas("bookDownloadTicket", {"fileId": drive_id}, timeout=45)
        if tk.get("status") != "ok" or not tk.get("downloadUrl"):
            raise RuntimeError(str(tk.get("message") or "Khong lay duoc ve tai PDF tu Drive!"))
        exp_size = int(tk.get("size") or cp.get("sourceSizeBytes") or 0)

        def _on_dl(got: int, tot: int) -> None:
            mb_g, mb_t = got / 1048576.0, (tot / 1048576.0) if tot > 0 else 0.0
            msg = f"⬇️ Kéo PDF ({mb_g:.1f}/{mb_t:.1f} MB)..." if mb_t > 0 else f"⬇️ Kéo PDF ({mb_g:.1f} MB)..."
            set_hb(isBusy=True, activeTaskId=tid, phase=msg, pct=min(10, max(3, int(got * 7 / max(1, tot)) + 3)))

        real_bytes = _download_pdf_stream(str(tk["downloadUrl"]), str(tk.get("token") or ""), src_pdf, exp_size, _on_dl)
        real_mb = round(real_bytes / 1048576.0, 1)

        doc = fitz.open(src_pdf)
        toc_list: List[List[Any]] = []
        phys_pages = 0
        tot_batches = 0
        need_chain = False
        try:
            phys_pages = len(doc)
            try:
                raw_toc = doc.get_toc(simple=True) or []
                toc_list = [[int(x[0]), str(x[1])[:120], int(x[2])] for x in raw_toc[:200]]
            except Exception:
                toc_list = []

            sample_hf_pages = []
            scan_phys_cnt = 0
            spread_phys_cnt = 0
            for pno in range(phys_pages):
                pg = doc[pno]
                w, h = float(pg.rect.width), float(pg.rect.height)
                if h > 10.0 and (w / h) > 1.25:
                    spread_phys_cnt += 1
                blks = _extract_fitz_text_blocks(pg)
                if sum(len(b["text"]) for b in blks) < 45 and len(pg.get_images(full=False)) >= 1:
                    scan_phys_cnt += 1
                elif len(sample_hf_pages) < 40:
                    sample_hf_pages.append({"h": h, "blocks": blks})
                if (pno + 1) % 30 == 0:
                    gc.collect()

            hf_sets = detect_running_headers_footers(sample_hf_pages)
            tot_batches = max(1, math.ceil(phys_pages / float(batch_size)))
            cp.update({
                "sourceSizeBytes": real_bytes, "sourceSizeMB": real_mb,
                "sourceVia": str(tk.get("via") or "DRIVE"),
                "totalPages": phys_pages, "totalBatches": tot_batches, "batchSize": batch_size,
                "scanPages": scan_phys_cnt, "digitalPages": max(0, phys_pages - scan_phys_cnt),
                "doubleSpreadPages": spread_phys_cnt, "hasBookmarkToc": len(toc_list) > 0, "tocCount": len(toc_list),
            })
            # Persist batch plan IMMEDIATELY so UI shows M1..M{tot_batches} right during Batch 1!
            try:
                call_gas("bookSaveCheckpoint", {
                    "taskId": tid, "vaultRelPath": vault_rel, "stateObj": cp, "status": "PROCESSING",
                    "stage": f"📦 Đã chia {tot_batches} mẻ ({phys_pages} trang · {scan_phys_cnt} scan) — Đang chạy Mẻ 1/{tot_batches}...",
                    "pct": max(6, int(len([k for k, v in batch_map.items() if k.isdigit() and v]) * 80 / max(1, tot_batches)) + 5),
                }, timeout=45)
            except Exception as e_init_cp:
                log(f"[BOOK INIT CP WARN] {e_init_cp}")

            build_clean_pdf = not bool(cp.get("cleanPdfId"))
            out_doc = fitz.open() if build_clean_pdf else None
            scan_dpi = 165 if book_mode == "EDU_LANG" else 150
            total_figs_acc = int(cp.get("figureCount") or 0)
            garbage_reocr_acc = int(cp.get("garbageReocrPages") or 0)
            boilerplate_acc = int(cp.get("boilerplatePages") or 0)

            for b_idx in range(1, tot_batches + 1):
                s_p = (b_idx - 1) * batch_size + 1
                e_p = min(phys_pages, b_idx * batch_size)
                already_done = (str(b_idx) in batch_map) and (batch_map[str(b_idx)] not in ("", "SAVING"))

                if already_done and not build_clean_pdf:
                    continue

                if rem_sec() < 460 and b_idx > 1:
                    need_chain = True
                    break

                pct_now = min(84, max(6, int(((b_idx - 1) * 80) / max(1, tot_batches)) + 5))
                set_hb(
                    isBusy=True, activeTaskId=tid,
                    phase=f"📦 Mẻ {b_idx}/{tot_batches} (Tr.{s_p}–{e_p}/{phys_pages}) — Rửa ảnh + Vision + Groq...",
                    pct=pct_now, doneItems=len([k for k, v in batch_map.items() if k.isdigit() and v]), totalItems=tot_batches,
                )

                batch_pages_data: List[Dict[str, Any]] = []
                assets_to_upload: List[Dict[str, Any]] = []
                vision_queue: List[Dict[str, Any]] = []

                for p_num in range(s_p, e_p + 1):
                    pg = doc[p_num - 1]
                    w, h = float(pg.rect.width), float(pg.rect.height)
                    is_spread = (h > 10.0) and ((w / h) > 1.25)
                    blks_raw = _extract_fitz_text_blocks(pg)
                    raw_joined_p = "\n".join(b["text"] for b in blks_raw)
                    chars = len(raw_joined_p.strip())
                    imgs = pg.get_images(full=False)
                    # Check if page has a large background scan image with a hidden GARBAGE OCR layer!
                    has_large_img = False
                    if imgs:
                        pg_area = max(1.0, w * h)
                        try:
                            for iinfo in (pg.get_image_info(xrefs=False) or []):
                                bb = iinfo.get("bbox")
                                if bb and len(bb) == 4 and (((bb[2] - bb[0]) * (bb[3] - bb[1])) / pg_area) >= 0.45:
                                    has_large_img = True
                                    break
                        except Exception:
                            has_large_img = len(imgs) >= 1
                    txt_q = score_vietnamese_text_quality(raw_joined_p) if (chars >= 25 and has_large_img) else {"isGarbageOcr": False, "score": 1.0, "reason": "clean"}
                    is_garbage_reocr = bool(has_large_img and txt_q.get("isGarbageOcr"))
                    if is_garbage_reocr:
                        garbage_reocr_acc += 1
                    is_scan = (chars < 45 and len(imgs) >= 1) or (chars < 20 and is_spread) or is_garbage_reocr

                    if not is_scan:
                        if out_doc is not None:
                            out_doc.insert_pdf(doc, from_page=p_num - 1, to_page=p_num - 1)
                        if already_done:
                            continue
                        blks_clean = [b for b in blks_raw if not is_running_hf_block(b, h, hf_sets)]
                        ordered = xy_cut_sort(blks_clean, w, h)
                        broken = detect_broken_unicode_lines(ordered)
                        draw_cnt = len(pg.get_drawings() or [])
                        triage = classify_page_triage(False, book_mode, ordered, draw_cnt, len(imgs), broken, w, h)
                        page_txt = reflow_vietnamese_paragraphs("\n\n".join(b["text"] for b in ordered))
                        if broken:
                            pil_rep = _render_fitz_page_pil(pg, dpi=200)
                            page_txt = repair_digital_broken_lines(pil_rep, w, h, page_txt, broken, call_gemini_smart, log)
                            del pil_rep
                        matter = classify_front_back_matter(page_txt, p_num, phys_pages)
                        if matter["isBoilerplate"]:
                            boilerplate_acc += 1
                        figs = extract_digital_figures(pg, p_num)
                        fig_refs = []
                        for fg in figs:
                            assets_to_upload.append({
                                "key": fg["id"], "relPath": f"{vault_rel}/figures",
                                "fileName": fg["fileName"], "mimeType": "image/jpeg", "base64": fg["base64"],
                            })
                            fig_refs.append({k: v for k, v in fg.items() if k != "base64"})
                        batch_pages_data.append({
                            "key": f"p{p_num:04d}_FULL", "physPage": p_num, "side": "FULL",
                            "triage": triage, "matterKind": matter["kind"], "text": page_txt, "figures": fig_refs,
                        })
                    else:
                        # ZERO RE-OCR ON CHAINED RUNS: For already-completed batches, copy original page in 1ms!
                        if already_done:
                            if out_doc is not None:
                                out_doc.insert_pdf(doc, from_page=p_num - 1, to_page=p_num - 1)
                            continue
                        if (p_num - s_p) % 3 == 0:
                            set_hb(
                                isBusy=True, activeTaskId=tid,
                                phase=f"🧹 Mẻ {b_idx}/{tot_batches} — Rửa ảnh & OCR trang {p_num - s_p + 1}/{e_p - s_p + 1} (Tr.{p_num}/{phys_pages})...",
                                pct=pct_now, doneItems=len([k for k, v in batch_map.items() if k.isdigit() and v]), totalItems=tot_batches,
                            )
                        pil_full = _render_fitz_page_pil(pg, dpi=scan_dpi)
                        if is_spread:
                            l_im, r_im, sp_ratio = split_spread_image(pil_full)
                            sub_pages = [("LEFT", l_im, sp_ratio), ("RIGHT", r_im, sp_ratio)]
                        else:
                            sub_pages = [("FULL", pil_full, 0.0)]

                        for side, sub_im, sp_ratio in sub_pages:
                            # Only run orientation RapidOCR check on first 2 pages or sideways pages (saves 50% CPU!)
                            need_orient = (p_num <= 2) or (sub_im.width > sub_im.height * 1.05)
                            cleaned_im, clean_meta = clean_scan_page_image(sub_im, check_orientation=need_orient)
                            ocr_lines = run_rapidocr_lines(cleaned_im, max_w=1150)
                            if out_doc is not None:
                                append_searchable_image_page(out_doc, cleaned_im, ocr_lines, dpi=scan_dpi, jpeg_quality=76)
                            ocr_blocks = [{"bbox": ln["bbox"], "text": ln["text"]} for ln in ocr_lines]
                            triage = classify_page_triage(True, book_mode, ocr_blocks, 0, 1, [], float(cleaned_im.width), float(cleaned_im.height))
                            sahi_boxes = plan_sahi_horizontal_slices(cleaned_im.width, cleaned_im.height) if triage["needSahi"] else []
                            figs_sc = extract_scan_figures(cleaned_im, ocr_lines, p_num)
                            fig_refs_sc = []
                            for fg in figs_sc:
                                key_id = f"{fg['id']}_{side.lower()}" if side != "FULL" else fg["id"]
                                fn_sc = f"{key_id}.jpg"
                                assets_to_upload.append({
                                    "key": key_id, "relPath": f"{vault_rel}/figures",
                                    "fileName": fn_sc, "mimeType": "image/jpeg", "base64": fg["base64"],
                                })
                                fig_refs_sc.append({"id": key_id, "fileName": fn_sc, "page": p_num, "side": side, "bboxNorm": fg["bboxNorm"], "w": fg["w"], "h": fg["h"]})
                            pg_key = f"p{p_num:04d}_{side}"
                            ocr_prev = "\n".join(ln["text"] for ln in ocr_lines)
                            vision_queue.append({
                                "key": pg_key, "image": cleaned_im, "triage": triage,
                                "sahiBoxes": sahi_boxes, "figures": fig_refs_sc, "ocrPreview": ocr_prev,
                            })
                            batch_pages_data.append({
                                "key": pg_key, "physPage": p_num, "side": side,
                                "cleanMeta": clean_meta, "triage": triage, "text": ocr_prev, "figures": fig_refs_sc,
                            })
                        del pil_full
                    gc.collect()

                if already_done:
                    continue

                if vision_queue:
                    vq_tot = len(vision_queue)
                    set_hb(isBusy=True, activeTaskId=tid, phase=f"👁️ Mẻ {b_idx}/{tot_batches} — Vision 0/{vq_tot} trang scan (2 luồng)...", pct=pct_now + 1, doneItems=len([k for k, v in batch_map.items() if k.isdigit() and v]), totalItems=tot_batches)
                    def _on_v_prog(d_pg: int, t_pg: int, pg_k: str) -> None:
                        sub_p = min(84, pct_now + 1 + int((d_pg / max(1, t_pg)) * max(1, int(76 / max(1, tot_batches)))))
                        set_hb(isBusy=True, activeTaskId=tid, phase=f"👁️ Mẻ {b_idx}/{tot_batches} — Vision xong {d_pg}/{t_pg} trang ({pg_k})...", pct=sub_p, doneItems=len([k for k, v in batch_map.items() if k.isdigit() and v]), totalItems=tot_batches)
                    v_map = read_scan_pages_with_vision(vision_queue, book_mode, call_gemini_smart, log, on_progress=_on_v_prog)
                    for pg_d in batch_pages_data:
                        vr = v_map.get(pg_d["key"])
                        if vr and vr.get("text"):
                            pg_d["text"] = reflow_vietnamese_paragraphs(vr["text"])
                            pg_d["visionModel"] = vr.get("model", "")
                        if not pg_d.get("matterKind"):
                            mt_sc = classify_front_back_matter(pg_d.get("text", ""), int(pg_d.get("physPage") or 1), phys_pages)
                            pg_d["matterKind"] = mt_sc["kind"]
                            if mt_sc["isBoilerplate"]:
                                boilerplate_acc += 1
                    vision_queue.clear()
                    gc.collect()

                set_hb(isBusy=True, activeTaskId=tid, phase=f"⚡ Mẻ {b_idx}/{tot_batches} — Groq rà soát dấu Việt & nối câu...", pct=pct_now + 4)
                batch_pages_data, groq_mod = stitch_and_polish_batch_groq(batch_pages_data, book_mode, call_gemini_smart, log)

                fig_id_map: Dict[str, str] = {}
                for k0 in range(0, len(assets_to_upload), 6):
                    try:
                        r_up = call_gas("bookUploadAssets", {"items": assets_to_upload[k0 : k0 + 6]}, timeout=65)
                        for res_it in (r_up.get("results") or []):
                            if res_it.get("ok") and res_it.get("fileId"):
                                fig_id_map[str(res_it["key"])] = str(res_it["fileId"])
                    except Exception as e_f:
                        log(f"[BOOK FIG WARN] Batch {b_idx}: {e_f}")
                for pg_d in batch_pages_data:
                    for fg in pg_d.get("figures") or []:
                        if fg["id"] in fig_id_map:
                            fg["driveFileId"] = fig_id_map[fg["id"]]
                total_figs_acc += len(fig_id_map)

                batch_payload = {
                    "batch": b_idx, "totalBatches": tot_batches,
                    "startPage": s_p, "endPage": e_p, "bookMode": book_mode,
                    "groqModel": groq_mod, "pages": batch_pages_data,
                }
                local_batches[b_idx] = batch_payload
                done_b = len({int(k) for k, v in batch_map.items() if k.isdigit() and v} | {b_idx})
                done_p = min(phys_pages, done_b * batch_size)
                pct_after = min(86, int(done_b * 82 / max(1, tot_batches)) + 4)
                cp.update({
                    "doneBatches": done_b, "donePages": done_p, "currentBatch": b_idx,
                    "figureCount": total_figs_acc, "garbageReocrPages": garbage_reocr_acc,
                    "boilerplatePages": boilerplate_acc, "currentPhase": "GD3_DIGITIZING", "batchMap": batch_map,
                })
                stage_msg = f"📦 Xong Mẻ {done_b}/{tot_batches} (Tr.{done_p}/{phys_pages} · 🖼️ {total_figs_acc} hình) — Đã lưu CP Drive 5TB!"
                sv = call_gas("bookSaveCheckpoint", {
                    "taskId": tid, "vaultRelPath": vault_rel,
                    "batchIndex": b_idx, "batchName": f"batch_{b_idx:03d}.json",
                    "batchContent": json.dumps(batch_payload, ensure_ascii=False),
                    "stateObj": cp, "status": "PARTIAL" if done_b < tot_batches else "PROCESSING",
                    "stage": stage_msg, "pct": pct_after, "errorMsg": "",
                }, timeout=65)
                if sv.get("status") != "ok":
                    raise RuntimeError(f"Luu CP Me {b_idx} len 5TB that bai: {sv.get('message')}")
                if sv.get("stateFileId"):
                    cp["stateFileId"] = sv["stateFileId"]
                if sv.get("vaultFolderUrl"):
                    cp["vaultFolderUrl"] = sv["vaultFolderUrl"]
                if sv.get("batchFileId"):
                    batch_map[str(b_idx)] = str(sv["batchFileId"])
                    cp["batchMap"] = batch_map
                log(f"[BOOK CP OK] {title} | Me {done_b}/{tot_batches} | figs={total_figs_acc}")

            if not need_chain and out_doc is not None and len(out_doc) > 0:
                set_hb(isBusy=True, activeTaskId=tid, phase="🗜️ Đang nén Searchable PDF & đẩy lên 5TB...", pct=88)
                out_doc.save(raw_clean_pdf, garbage=4, deflate=True)
                out_doc.close()
                out_doc = None
                _, opt_sz = optimize_pdf_file(raw_clean_pdf, opt_clean_pdf)
                clean_mb = round(opt_sz / 1048576.0, 1)
                sess = call_gas("bookCreateUploadSession", {
                    "vaultRelPath": vault_rel, "fileName": f"CLEAN_SEARCHABLE_{os.path.basename(vault_rel)[:36]}.pdf",
                    "mimeType": "application/pdf", "fileSize": opt_sz
                }, timeout=45)
                if sess.get("status") == "ok" and sess.get("uploadUrl"):
                    cid = upload_resumable_to_drive(str(sess["uploadUrl"]), opt_clean_pdf, "application/pdf")
                    if cid:
                        cp["cleanPdfId"] = cid
                        cp["cleanPdfUrl"] = f"https://drive.google.com/file/d/{cid}/view"
                        cp["cleanSizeMB"] = clean_mb
            elif out_doc is not None:
                out_doc.close()
                out_doc = None
        finally:
            doc.close()

        if need_chain:
            cp["currentPhase"] = "CHAIN_RESUME"
            call_gas("bookSaveCheckpoint", {
                "taskId": tid, "vaultRelPath": vault_rel, "stateObj": cp, "status": "PARTIAL",
                "stage": f"⏳ Hết ca 50p tại Mẻ {cp.get('doneBatches', 0)}/{tot_batches} — Tự nối ca mới tiếp tục...",
                "pct": min(86, int(int(cp.get("doneBatches") or 0) * 82 / max(1, tot_batches)) + 4),
            }, timeout=55)
            return True

        set_hb(isBusy=True, activeTaskId=tid, phase="📚 Đang lắp ghép toàn bộ Mẻ & chia Chương...", pct=90)
        all_pages: List[Dict[str, Any]] = []
        fig_url_map: Dict[str, str] = {}
        for b_i in range(1, tot_batches + 1):
            b_obj = local_batches.get(b_i)
            if not b_obj and batch_map.get(str(b_i)):
                rd = call_gas("bookReadFile", {"fileId": batch_map[str(b_i)]}, timeout=45)
                if rd.get("status") == "ok" and rd.get("content"):
                    try:
                        b_obj = json.loads(rd["content"])
                    except Exception:
                        b_obj = None
            if not b_obj:
                continue
            for pg_d in (b_obj.get("pages") or []):
                all_pages.append(pg_d)
                for fg in (pg_d.get("figures") or []):
                    if fg.get("driveFileId"):
                        fig_url_map[fg["id"]] = f"https://lh3.googleusercontent.com/d/{fg['driveFileId']}=w1200"

        chapters = segment_into_chapters(all_pages, toc_list, title)
        total_words = sum(int(c.get("wordCount") or 0) for c in chapters)

        master_obj = {
            "schemaVer": 1, "translateReady": True, "sourceLang": "vi",
            "title": title, "bookMode": book_mode, "totalPages": phys_pages,
            "totalWords": total_words, "figureCount": len(fig_url_map),
            "figUrlMap": fig_url_map, "chapters": chapters,
        }

        master_fid = str(cp.get("masterFileId") or "")
        master_url = str(cp.get("masterUrl") or "")
        if not master_fid:
            r_m = call_gas("bookSaveTextFile", {"vaultRelPath": vault_rel, "fileName": "BOOK_MASTER.json", "content": json.dumps(master_obj, ensure_ascii=False)}, timeout=65)
            master_fid = str(r_m.get("fileId") or "")
            master_url = str(r_m.get("fileUrl") or "")
            cp["masterFileId"] = master_fid
            cp["masterUrl"] = master_url

        # AUTO DEEP DIGEST (3-5 PAGES ZERO-OMISSION + VERBATIM QUOTES) FOR EVERY NEW BOOK!
        set_hb(isBusy=True, activeTaskId=tid, phase="🔬 Đang bóc sâu xuyên sách (3–5 trang/mẻ + trích dẫn nguyên văn)...", pct=89)
        digest_obj, dg_need_chain = run_book_deep_digest(
            master_obj, vault_rel, tid, cp, call_gas, set_hb, log, rem_sec, call_gemini_smart, is_standalone=False
        )
        if dg_need_chain or digest_obj is None:
            return True

        dg_stats = digest_obj.get("stats") or {}
        digest_word_txt = build_digest_word_plain_text(title, digest_obj)

        dg_chapters_for_10b = [
            {
                "idx": c["chapterIdx"], "title": c["chapterTitle"],
                "startPage": (c["windows"][0]["startPage"] if c.get("windows") else 1),
                "endPage": (c["windows"][-1]["endPage"] if c.get("windows") else 1),
                "wordCount": sum(int(w.get("digestWords") or 0) for w in (c.get("windows") or [])),
                "markdown": "\n\n".join(str(w.get("digestMd") or "") for w in (c.get("windows") or [])),
            }
            for c in (digest_obj.get("chapters") or [])
        ] or chapters

        set_hb(isBusy=True, activeTaskId=tid, phase="🧠 Groq đang tổng hợp 10 Khối Đa Ngành + Bản Word + NotebookLM...", pct=95)
        summary_10b, sum_meta = generate_10_blocks_book_summary(title, book_mode, dg_chapters_for_10b, domains_cfg, call_gemini_smart, log)
        word_plain = build_word_plain_text(title, chapters)
        nlm_pack = build_notebooklm_pack(title, book_mode, chapters, summary_10b)
        html_files, html_meta = build_book_html_bundle(title, book_mode, phys_pages, chapters, fig_url_map)

        set_hb(isBusy=True, activeTaskId=tid, phase="☁️ Đang lưu 5 thành phẩm sách + Bản Bóc Sâu 3–5 Tr lên Kho 5TB...", pct=97)
        r_dg = call_gas("bookSaveTextFile", {"vaultRelPath": vault_rel, "fileName": "BOOK_DEEP_DIGEST.json", "content": json.dumps(digest_obj, ensure_ascii=False)}, timeout=65)
        r_dw = call_gas("bookSaveTextFile", {"vaultRelPath": vault_rel, "fileName": "BOOK_DEEP_DIGEST_WORD.txt", "content": digest_word_txt}, timeout=65)
        r_w = call_gas("bookSaveTextFile", {"vaultRelPath": vault_rel, "fileName": "WORD_PLAIN_CLEAN.txt", "content": word_plain}, timeout=65)
        r_n = call_gas("bookSaveTextFile", {"vaultRelPath": vault_rel, "fileName": "NOTEBOOKLM_PACK.md", "content": nlm_pack}, timeout=65)

        html_index_url = ""
        html_index_id = ""
        for hf in html_files:
            r_h = call_gas("bookSaveTextFile", {"vaultRelPath": f"{vault_rel}/html_reader", "fileName": hf["fileName"], "content": hf["content"]}, timeout=65)
            if hf["fileName"] in ("book_reader.html", "book_index.html") and r_h.get("status") == "ok":
                html_index_id = str(r_h.get("fileId") or "")
                html_index_url = str(r_h.get("fileUrl") or "")

        chapters_index = [
            {"idx": c["idx"], "title": c["title"], "startPage": c["startPage"], "endPage": c["endPage"], "wordCount": c["wordCount"]}
            for c in chapters
        ]
        artifacts = {
            "masterFileId": master_fid, "masterUrl": master_url,
            "digestFileId": str(r_dg.get("fileId") or ""), "digestUrl": str(r_dg.get("fileUrl") or ""),
            "digestWordFileId": str(r_dw.get("fileId") or ""), "digestWordUrl": str(r_dw.get("fileUrl") or ""),
            "digestVer": 3, "digestHasCritique": True,
            "digestWindowCount": int(dg_stats.get("totalWindows") or 0),
            "digestQuoteCount": int(dg_stats.get("totalQuotes") or 0),
            "digestWords": int(dg_stats.get("digestWords") or 0),
            "digestRetentionPct": float(dg_stats.get("retentionPct") or 0.0),
            "wordFileId": str(r_w.get("fileId") or ""), "wordUrl": str(r_w.get("fileUrl") or ""),
            "nlmFileId": str(r_n.get("fileId") or ""), "nlmUrl": str(r_n.get("fileUrl") or ""),
            "htmlFileId": html_index_id, "htmlUrl": html_index_url,
            "htmlSplitMode": html_meta.get("splitMode", "SINGLE"),
            "htmlQaOk": bool((html_meta.get("qa") or {}).get("ok", True)),
            "cleanPdfId": cp.get("cleanPdfId", ""), "cleanPdfUrl": cp.get("cleanPdfUrl", ""),
            "cleanSizeMB": cp.get("cleanSizeMB", 0), "vaultFolderUrl": cp.get("vaultFolderUrl", ""),
            "translateReady": True,
        }

        set_hb(isBusy=True, activeTaskId=tid, phase="🗄️ Đang đẩy trọn bộ sách vào Tủ Hồ Sơ B3...", pct=99)
        push_res = call_gas("bookPushFinal", {
            "taskId": tid, "title": title, "bookMode": book_mode, "srcUrl": task.get("url", ""),
            "summary10b": summary_10b, "oneLiner": sum_meta.get("oneLiner", ""),
            "totalPages": phys_pages, "totalWords": total_words, "figureCount": len(fig_url_map),
            "chaptersIndex": chapters_index, "artifacts": artifacts, "wordPreview": word_plain[:28000],
        }, timeout=65)

        rec_id = str(push_res.get("recordId") or "")
        cp.update({
            "currentPhase": "DONE_100", "doneBatches": tot_batches, "donePages": phys_pages,
            "resultRecId": rec_id, "translateReady": True, "artifacts": artifacts,
        })
        fin_stage = f"✅ HOÀN TẤT 100%: {phys_pages} tr · {len(chapters)} ch · 🔬 {dg_stats.get('totalWindows', 0)} mẻ bóc sâu · 💬 {dg_stats.get('totalQuotes', 0)} trích dẫn gốc!"
        call_gas("bookSaveCheckpoint", {
            "taskId": tid, "vaultRelPath": vault_rel, "stateObj": cp,
            "status": "DONE", "stage": fin_stage, "pct": 100, "resultRecId": rec_id, "errorMsg": "",
        }, timeout=55)
        log(f"[BOOK DONE 100%] {title} -> B3 recId={rec_id}")
        return False

    except QuotaExhaustedError as qe:
        log(f"[BOOK PAUSED_QUOTA] {tid}: {qe}")
        cp["currentPhase"] = "PAUSED_QUOTA"
        try:
            call_gas("bookSaveCheckpoint", {
                "taskId": tid, "vaultRelPath": vault_rel, "stateObj": cp, "status": "PAUSED_QUOTA",
                "stage": f"🌙 Hết hạn mức ngày Gemini tại Mẻ {cp.get('doneBatches', 0)}/{cp.get('totalBatches', 0)} — Ngủ đông bảo vệ 2.000p Actions, tự chạy lại sau 5h!",
                "pct": min(86, int(int(cp.get("doneBatches") or 0) * 82 / max(1, int(cp.get("totalBatches") or 1)))),
                "errorMsg": str(qe)[:200],
            }, timeout=55)
        except Exception:
            pass
        return False
    except Exception as ex:
        log(f"[BOOK ERR] {tid}: {ex}")
        try:
            call_gas("updateTask", {
                "taskId": tid, "status": "ERROR",
                "stage": f"❌ Lỗi tại Mẻ {cp.get('doneBatches', 0)}/{cp.get('totalBatches', 0)} (đã giữ nguyên CP cũ trên 5TB)",
                "errorMsg": str(ex)[:220],
            }, timeout=35)
        except Exception:
            pass
        return False
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
        gc.collect()


def run_pdf_book_digest_only_task(
    task: Dict[str, Any],
    call_gas: Callable[..., Dict[str, Any]],
    set_hb: Callable[..., None],
    log: Callable[[str], None],
    rem_sec: Callable[[], float],
    call_gemini_smart: Callable[..., Tuple[bool, str, str]],
) -> bool:
    """Run 3-5 Page Deep Digest on an ALREADY digitized book via BOOK_MASTER.json (ZERO re-OCR!)."""
    tid = str(task.get("id") or "")
    title = str(task.get("title") or "Bóc Sâu Sách").replace("🔬 ", "").replace("📚 ", "").strip()
    cp = task.get("checkpoint") if isinstance(task.get("checkpoint"), dict) else {}
    rec_id = str(cp.get("recordId") or "").strip()
    master_fid = str(cp.get("masterFileId") or "").strip()
    vault_rel = str(cp.get("vaultRelPath") or f"97_VAM_BOOK_VAULT/DIGEST_{rec_id or tid}").strip()

    if not master_fid or not rec_id:
        call_gas("updateTask", {"taskId": tid, "status": "ERROR", "stage": "Thiếu masterFileId hoặc recordId!", "errorMsg": "Khong tim thay BOOK_MASTER.json tren Drive 5TB.", "pct": 0})
        return False

    if cp.get("stateFileId"):
        try:
            ld = call_gas("bookLoadState", {"stateFileId": cp["stateFileId"]}, timeout=35)
            if ld.get("status") == "ok" and ld.get("found") and isinstance(ld.get("state"), dict):
                cp = dict(cp, **ld["state"])
        except Exception:
            pass

    try:
        set_hb(isBusy=True, activeTaskId=tid, phase=f"📥 Đang tải BOOK_MASTER.json từ 5TB (0 OCR lại): {title[:36]}...", pct=3)
        rd = call_gas("bookReadFile", {"fileId": master_fid}, timeout=55)
        if rd.get("status") != "ok" or not rd.get("content"):
            raise RuntimeError("Khong doc duoc BOOK_MASTER.json tu Drive 5TB!")
        master_obj = json.loads(rd["content"])

        digest_obj, need_chain = run_book_deep_digest(
            master_obj, vault_rel, tid, cp, call_gas, set_hb, log, rem_sec, call_gemini_smart, is_standalone=True
        )
        if need_chain or digest_obj is None:
            return True

        dg_stats = digest_obj.get("stats") or {}
        digest_word_txt = build_digest_word_plain_text(str(master_obj.get("title") or title), digest_obj)

        set_hb(isBusy=True, activeTaskId=tid, phase="☁️ Đang lưu BOOK_DEEP_DIGEST + Bản Word lên Kho 5TB...", pct=96)
        r_dg = call_gas("bookSaveTextFile", {"vaultRelPath": vault_rel, "fileName": "BOOK_DEEP_DIGEST.json", "content": json.dumps(digest_obj, ensure_ascii=False)}, timeout=65)
        r_dw = call_gas("bookSaveTextFile", {"vaultRelPath": vault_rel, "fileName": "BOOK_DEEP_DIGEST_WORD.txt", "content": digest_word_txt}, timeout=65)

        dg_patch = {
            "digestFileId": str(r_dg.get("fileId") or ""), "digestUrl": str(r_dg.get("fileUrl") or ""),
            "digestWordFileId": str(r_dw.get("fileId") or ""), "digestWordUrl": str(r_dw.get("fileUrl") or ""),
            "digestVer": 3, "digestHasCritique": True,
            "digestWindowCount": int(dg_stats.get("totalWindows") or 0),
            "digestQuoteCount": int(dg_stats.get("totalQuotes") or 0),
            "digestWords": int(dg_stats.get("digestWords") or 0),
            "digestRetentionPct": float(dg_stats.get("retentionPct") or 0.0),
        }
        set_hb(isBusy=True, activeTaskId=tid, phase="🗄️ Đang gắn Tab Bóc Sâu 3–5 Tr vào hồ sơ B3...", pct=99)
        ps = call_gas("bookPushDigest", {"recordId": rec_id, "digestPatch": dg_patch}, timeout=45)
        if ps.get("status") != "ok":
            raise RuntimeError("Loi gan Ban Boc Sau vao B3: " + str(ps.get("message") or ""))

        tot_w = int(dg_stats.get("totalWindows") or 0)
        cp.update({"currentPhase": "DONE_100", "doneBatches": tot_w, "totalBatches": tot_w, "resultRecId": rec_id, "digestPatch": dg_patch})
        fin_stage = f"✅ HOÀN TẤT BÓC SÂU 3–5 TR: {tot_w} mẻ · 💬 {dg_stats.get('totalQuotes', 0)} trích dẫn nguyên văn · ~{dg_stats.get('digestWords', 0):,} từ!"
        call_gas("bookSaveCheckpoint", {
            "taskId": tid, "vaultRelPath": vault_rel, "stateObj": cp,
            "status": "DONE", "stage": fin_stage, "pct": 100, "resultRecId": rec_id, "errorMsg": "",
        }, timeout=55)
        log(f"[BOOK DIGEST DONE] {title} -> recId={rec_id} ({tot_w} windows, {dg_stats.get('totalQuotes', 0)} quotes)")
        return False
    except QuotaExhaustedError as qe:
        log(f"[BOOK DIGEST PAUSED_QUOTA] {tid}: {qe}")
        cp["currentPhase"] = "PAUSED_QUOTA"
        try:
            call_gas("bookSaveCheckpoint", {
                "taskId": tid, "vaultRelPath": vault_rel, "stateObj": cp, "status": "PAUSED_QUOTA",
                "stage": f"🌙 Hết hạn mức AI tại mẻ {cp.get('digestDone', 0)}/{cp.get('digestTotal', 0)} — Ngủ đông, tự chạy tiếp sau 5h!",
                "pct": int(int(cp.get("digestDone") or 0) * 95 / max(1, int(cp.get("digestTotal") or 1))),
                "errorMsg": str(qe)[:200],
            }, timeout=55)
        except Exception:
            pass
        return False
    except Exception as ex:
        log(f"[BOOK DIGEST ERR] {tid}: {ex}")
        try:
            call_gas("updateTask", {"taskId": tid, "status": "ERROR", "stage": "❌ Lỗi Bóc Sâu 3–5 Tr (giữ nguyên CP)", "errorMsg": str(ex)[:220]}, timeout=35)
        except Exception:
            pass
        return False
