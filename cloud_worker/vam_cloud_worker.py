#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
===========================================================================
VAM CLOUD PRO v8.3 — PARALLEL 3-WORKER OVERNIGHT ENGINE (YT + TikTok + 10-Block AI)
- Chay 3 VIDEO SONG SONG (ThreadPoolExecutor max_workers=3), 0 overlap, 0 trung key!
- Tu dong do Model SONG tu AI Studio (/v1beta/models) + ho tro ca Key AIza & AQ. (Vertex) + Groq!
- YouTube 6 tang chong chan (Transcript API list -> yt-dlp subs -> 4 client profiles + Deno + PO Token + Cookie)
- TikTok 3 tang + Slide OCR <= 14MB | STT 3 tang (Phu de -> Groq Whisper Fail-Fast -> Gemini Audio)
- Bao cao TRUC QUAN 3 luong dang chay (Tai / Boc bang / AI 10 Khoi) + Pending + Ket qua / Ly do loi chi tiet!
===========================================================================
"""
import base64
import concurrent.futures
import glob
import html
import hashlib
import json
import mimetypes
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from typing import Any, Dict, List, Optional, Tuple
import requests

GAS_URL = (os.environ.get("VAM_GAS_EXEC_URL") or "").strip()
SYNC_SECRET = (os.environ.get("VAM_SYNC_SECRET") or "").strip()
GROQ_API_KEY = (os.environ.get("GROQ_API_KEY") or "").strip()
POT_URL = (os.environ.get("POT_SERVER_URL") or "http://127.0.0.1:4416").strip()
MAX_RUNTIME_SEC = int(os.environ.get("VAM_MAX_RUNTIME_SEC") or "2200")
WARM_STANDBY_SEC = int(os.environ.get("VAM_WARM_STANDBY_SEC") or "90")
PARALLEL_WORKERS = max(1, min(3, int(os.environ.get("VAM_PARALLEL_WORKERS") or "3")))
LOCAL_EDGE_MODE = str(os.environ.get("VAM_LOCAL_EDGE_MODE") or "").strip().lower() in ("1", "true", "yes")
WORKER_LANE = (os.environ.get("VAM_WORKER_LANE") or "ALL").strip().upper()
if WORKER_LANE not in ("VIDEO", "BOOK", "FORUM", "ALL"):
    WORKER_LANE = "ALL"
LANE_WORKFLOW_MAP = {"VIDEO": "vam-lane-video.yml", "BOOK": "vam-lane-book.yml", "FORUM": "vam-lane-forum.yml", "ALL": "vam-cloud-worker.yml"}
START_TS = time.time()
PERM_LOCKED_RX = re.compile(r"available to this chann|members[- ]?only|member-only|join this channel|private video|deleted video|removed by the uploader|copyright claim|this live event will begin|sign in to confirm your age|video hội viên|khóa quyền xem", re.I)

GEMINI_KEYS: List[str] = []
GROQ_KEYS_RAW: List[str] = []
LIVE_KEYS: List[Dict[str, str]] = []  # [{"key": "...", "mode": "v1beta"|"vertex"}]
LIVE_GROQ_KEYS: List[str] = []
DEAD_KEY_IDXS = set()
DEAD_GROQ_IDXS = set()
GROQ_KEY_CD: Dict[Tuple[int, str], float] = {}
GROQ_RR = 0
LIVE_DEEP_MODELS: List[str] = []
LIVE_STT_MODELS: List[str] = []
LIVE_GROQ_CHAT_MODELS: List[str] = []
LIVE_GROQ_VISION_MODELS: List[str] = []
LIVE_GROQ_WHISPER_MODEL = "whisper-large-v3-turbo"
DOMAINS_CFG: Dict[str, Dict[str, str]] = {}
COOKIE_PATH: Optional[str] = None
CF_PROXY_URL: str = (os.environ.get("VAM_CF_PROXY_URL") or "").strip()
CF_PROXY_POOL: List[str] = [x.strip() for x in re.split(r"[\r\n]+", CF_PROXY_URL) if len(x.strip()) > 8]
CF_PROXY_RR = 0
CF_PROXY_DEAD: set = set()
AZURE_BOT_BLOCKED: bool = False
GROQ_COOLDOWN_UNTIL = 0.0
KEY_COOLDOWN: Dict[Tuple[int, str], float] = {}
RR_IDX = 0

AI_LOCK = threading.Lock()
HB_LOCK = threading.Lock()
TASK_LOCK = threading.Lock()
STOP_HB = False

HB_STATE: Dict[str, Any] = {
    "lane": WORKER_LANE,
    "workerName": ("VAM PC Edge Worker v9.5 (IP Nhà)" if LOCAL_EDGE_MODE else f"VAM Cloud Lane [{WORKER_LANE}] v9.5"),
    "isBusy": False, "isWarmStandby": False, "activeTaskId": "", "activeTaskTitle": "",
    "phase": "Khởi động...", "pct": 0, "doneItems": 0, "totalItems": 0, "errItems": 0,
    "activeSlots": [], "pendingPreview": [], "recentResults": []
}


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def rem_sec() -> float:
    return MAX_RUNTIME_SEC - (time.time() - START_TS)


_GAS_LOCK_RETRY_RX = re.compile(r"đang ghi dữ liệu|vui lòng thử lại|lock|busy|too many times|timed out|service error|internal error", re.I)


def call_gas(cmd: str, extra: Optional[Dict[str, Any]] = None, timeout: int = 65) -> Dict[str, Any]:
    body: Dict[str, Any] = {"mode": "nightWorker", "cmd": cmd, "syncSecret": SYNC_SECRET}
    if extra:
        body.update(extra)
    max_att = 6 if cmd in ("bookSaveCheckpoint", "bookPushDigest", "bookPushFinal", "push10Block", "updateTask") else 4
    last_resp: Dict[str, Any] = {"status": "error", "message": "GAS timeout"}
    for att in range(1, max_att + 1):
        try:
            r = requests.post(
                GAS_URL,
                data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "text/plain;charset=utf-8"},
                timeout=timeout,
                allow_redirects=True,
            )
            if r.status_code == 200:
                j = r.json()
                if isinstance(j, dict) and j.get("status") == "error" and _GAS_LOCK_RETRY_RX.search(str(j.get("message") or "")) and att < max_att:
                    last_resp = j
                    time.sleep(random.uniform(2.0, 3.2) * att)
                    continue
                return j
            last_resp = {"status": "error", "message": f"GAS HTTP {r.status_code}"}
        except Exception as e:
            last_resp = {"status": "error", "message": str(e)}
            if att == max_att:
                return last_resp
        time.sleep(min(15.0, random.uniform(1.8, 2.8) * att))
    return last_resp


def set_hb(**kw: Any) -> None:
    with HB_LOCK:
        HB_STATE.update(kw)


def hb_loop() -> None:
    while not STOP_HB:
        try:
            with HB_LOCK:
                snap = dict(HB_STATE)
            call_gas("heartbeat", snap, timeout=20)
        except Exception:
            pass
        for _ in range(8):
            if STOP_HB:
                break
            time.sleep(1)


def get_ytdlp_cmd() -> List[str]:
    vbin = os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "yt-dlp")
    if os.path.isfile(vbin) and os.access(vbin, os.X_OK):
        return [vbin]
    f = shutil.which("yt-dlp")
    return [f] if f else [sys.executable, "-m", "yt_dlp"]


def check_pot_alive() -> bool:
    try:
        return requests.get(f"{POT_URL.rstrip('/')}/ping", timeout=2).status_code == 200
    except Exception:
        return False


POT_ALIVE = False
HAS_DENO = bool(shutil.which("deno"))



from vam_video_engine.prompts_and_gates import (
    format_ts, clean_vtt, clean_transcript_for_ai, parse_ts_to_sec, estimate_transcript_duration,
    build_adaptive_windows, slice_transcript_window, is_map_window_shallow, build_map_3m_prompt,
    build_hierarchical_digest, extract_meta_and_clean_md, merge_10_blocks_with_deep_k2,
    find_missing_blocks, detect_video_adaptive_rule, check_video_evidence_gate, build_reduce_prompts_v3,
)
from vam_video_engine.forum_runner import (
    is_forum_url, fetch_forum_page_auto, _strip_tags_clean, parse_forum_page_content, run_forum_task,
)


def probe_live_keys_and_models() -> None:
    """Soi song song toan bo dan Key luc khoi dong: loai ngay Key chet 401/403 & do Model song that!"""
    global LIVE_KEYS, LIVE_DEEP_MODELS, LIVE_STT_MODELS
    LIVE_KEYS = []
    discovered_models: List[str] = []
    disc_lock = threading.Lock()

    def test_one_key(raw_k: str) -> Optional[Dict[str, str]]:
        k = str(raw_k or "").strip()
        if not k:
            return None
        # 1. Luon thu Google AI Studio v1beta truoc (khop 100% voi 01_Vam_KeyHub.gs — dung duoc ca AIza lan AQ.!)
        try:
            r = requests.get(f"https://generativelanguage.googleapis.com/v1beta/models?pageSize=100&key={k}", timeout=10)
            if r.status_code == 200:
                ms = r.json().get("models") or []
                with disc_lock:
                    for m in ms:
                        if "generateContent" not in (m.get("supportedGenerationMethods") or []):
                            continue
                        s = re.sub(r"^models/", "", str(m.get("name") or "")).strip()
                        if not s or re.search(r"tts|image|imagen|veo|lyria|embedding|aqa|bison|gecko|live|audio|latest$|gemini-1\.|gemini-2\.0-", s, re.I):
                            continue
                        if s not in discovered_models:
                            discovered_models.append(s)
                # Xac nhan them generateContent khong bi 403/leaked
                test_mod = next((m for m in ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-2.5-flash", "gemini-3-flash-preview") if m in discovered_models), (discovered_models[0] if discovered_models else "gemini-2.5-flash"))
                rt = requests.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{test_mod}:generateContent?key={k}",
                    json={"contents": [{"role": "user", "parts": [{"text": "OK"}]}], "generationConfig": {"maxOutputTokens": 4}},
                    timeout=12,
                )
                if rt.status_code == 200:
                    return {"key": k, "mode": "v1beta", "rank": 0}
                if rt.status_code == 503:
                    return {"key": k, "mode": "v1beta", "rank": 1}
                if rt.status_code == 429:
                    return {"key": k, "mode": "v1beta", "rank": 2}
        except Exception:
            pass

        # 2. Neu la Key AQ. ma v1beta khong nhan -> thu cong Vertex Express (aiplatform)
        if k.startswith("AQ."):
            for vmod in ("gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-3-flash-preview"):
                try:
                    rv = requests.post(
                        f"https://aiplatform.googleapis.com/v1/publishers/google/models/{vmod}:generateContent?key={k}",
                        json={"contents": [{"role": "user", "parts": [{"text": "OK"}]}], "generationConfig": {"maxOutputTokens": 4}},
                        timeout=12,
                    )
                    if rv.status_code in (200, 429, 503):
                        return {"key": k, "mode": "vertex", "rank": 0 if rv.status_code == 200 else (1 if rv.status_code == 503 else 2)}
                except Exception:
                    pass
        return None

    if GEMINI_KEYS:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(GEMINI_KEYS))) as ex:
            for res in ex.map(test_one_key, GEMINI_KEYS):
                if res:
                    LIVE_KEYS.append(res)
    # v11.0: Xep Key 200 OK (rank 0) LEN DAU nhung GIU NGUYEN tat ca Key rank 2 (dang RPM tam 60s)
    # de sau 1 phut hoi phuc la tang gap doi/gap ba luong chay xuyen dem!
    LIVE_KEYS.sort(key=lambda x: int(x.get("rank", 2)))

    # Uu tien Workhorse 500 RPD & 14.4K RPD cho lo Video SLL thay vi dot 20 RPD cua 4-Hydro!
    preferred = [
        "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-2.5-flash",
        "gemini-3-flash-preview", "gemini-2.5-flash-lite", "gemma-4-31b-it",
        "gemma-3-27b-it", "gemini-3.6-flash", "gemini-3.8-flash", "gemini-4-hydrogen"
    ]
    if discovered_models:
        ordered = [m for m in preferred if m in discovered_models] + [m for m in discovered_models if m not in preferred and ("flash" in m or m.startswith("gemma-"))]
    else:
        ordered = ["gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-3-flash-preview", "gemma-3-27b-it"]
    LIVE_DEEP_MODELS = ordered[:10]
    LIVE_STT_MODELS = [m for m in ordered if not m.startswith("gemma-")][:6] or ["gemini-2.5-flash", "gemini-2.5-flash-lite"]
    # Soi song song toan bo dan Groq Keys (/openai/v1/models) & tu do model song!
    global LIVE_GROQ_KEYS, LIVE_GROQ_CHAT_MODELS, LIVE_GROQ_VISION_MODELS, LIVE_GROQ_WHISPER_MODEL
    LIVE_GROQ_KEYS = []
    groq_found: List[str] = []
    g_lock = threading.Lock()

    def test_one_groq(gk: str) -> Optional[str]:
        k = str(gk or "").strip()
        if not k:
            return None
        try:
            rg = requests.get("https://api.groq.com/openai/v1/models", headers={"Authorization": f"Bearer {k}"}, timeout=10)
            if rg.status_code == 200:
                with g_lock:
                    for item in (rg.json().get("data") or []):
                        mid = str((item or {}).get("id") or "").strip()
                        if mid and mid not in groq_found:
                            groq_found.append(mid)
                return k
        except Exception:
            pass
        return None

    if GROQ_KEYS_RAW:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(GROQ_KEYS_RAW))) as exg:
            for rk in exg.map(test_one_groq, GROQ_KEYS_RAW):
                if rk:
                    LIVE_GROQ_KEYS.append(rk)
    g_chat_cands = [m for m in groq_found if not re.search(r"whisper|guard|tts|playai|orpheus|embed|distil", m, re.I)]
    g_prefs = ["llama-3.3-70b-versatile", "meta-llama/llama-4-maverick-17b-128e-instruct", "meta-llama/llama-4-scout-17b-16e-instruct", "openai/gpt-oss-120b", "qwen/qwen3-32b", "llama-3.1-8b-instant"]
    LIVE_GROQ_CHAT_MODELS = [m for m in g_prefs if m in g_chat_cands] + [m for m in g_chat_cands if m not in g_prefs]
    if not LIVE_GROQ_CHAT_MODELS:
        LIVE_GROQ_CHAT_MODELS = ["llama-3.3-70b-versatile", "llama-3.1-8b-instant"]
    gv_prefs = ["meta-llama/llama-4-scout-17b-16e-instruct", "meta-llama/llama-4-maverick-17b-128e-instruct"]
    LIVE_GROQ_VISION_MODELS = [m for m in gv_prefs if m in groq_found] + [m for m in groq_found if m not in gv_prefs and re.search(r"llama-4|vision|vl|pixtral|llava|multimodal", m, re.I)]
    if not LIVE_GROQ_VISION_MODELS and LIVE_GROQ_KEYS:
        LIVE_GROQ_VISION_MODELS = ["meta-llama/llama-4-scout-17b-16e-instruct"]
    if "whisper-large-v3-turbo" in groq_found:
        LIVE_GROQ_WHISPER_MODEL = "whisper-large-v3-turbo"
    elif "whisper-large-v3" in groq_found:
        LIVE_GROQ_WHISPER_MODEL = "whisper-large-v3"
    log(f"[KEYS PROBE] Gemini Live={len(LIVE_KEYS)}/{len(GEMINI_KEYS)} | Groq Live={len(LIVE_GROQ_KEYS)}/{len(GROQ_KEYS_RAW)} | Deep={LIVE_DEEP_MODELS[:4]} | GroqChat={LIVE_GROQ_CHAT_MODELS[:3]}")


def gemini_endpoint_for_entry(entry: Dict[str, str], mod: str) -> str:
    k = entry["key"]
    if entry.get("mode") == "vertex":
        return f"https://aiplatform.googleapis.com/v1/publishers/google/models/{mod}:generateContent?key={k}"
    return f"https://generativelanguage.googleapis.com/v1beta/models/{mod}:generateContent?key={k}"



def build_lane_key_order(n: int, lane: str, provider: str, rr_offset: int) -> Tuple[List[int], int]:
    """Soft Key Partitioning + Spillover for 3 parallel lanes (VIDEO | BOOK | FORUM).
    Returns (ordered_indices, home_count) so each lane starts on its own non-overlapping home slice
    and seamlessly spills over to remaining healthy keys only if home slice is on cooldown!
    """
    if n <= 1:
        return ([0] if n == 1 else []), n
    ln = (lane or "ALL").upper()
    home: List[int] = []
    if provider == "GROQ":
        if ln == "VIDEO":
            home = [i for i in range(n) if i % 3 == 0] or [0]
        elif ln == "BOOK":
            home = [i for i in range(n) if i % 3 == 1] or [n // 2]
        elif ln == "FORUM":
            home = [i for i in range(n) if i % 3 == 2] or [n - 1]
    else:  # GEMINI
        mid = max(1, n // 2)
        if ln == "VIDEO":
            home = list(range(0, mid))
        elif ln == "BOOK":
            home = list(range(mid, n))
        elif ln == "FORUM":
            home = [i for i in range(n) if i % 2 == 1] or [n - 1]
    if not home:
        home = list(range(n))
    rot_h = rr_offset % len(home)
    home_rot = home[rot_h:] + home[:rot_h]
    home_set = set(home_rot)
    spill = [i for i in range(n) if i not in home_set]
    if spill:
        rot_s = rr_offset % len(spill)
        spill = spill[rot_s:] + spill[:rot_s]
    return home_rot + spill, len(home_rot)


def call_groq_chat_pool(parts: List[Dict[str, Any]], max_tokens: int = 6144) -> Tuple[bool, str, str]:
    """Xoay vong chuan MedFlow tren TOAN BO 8+ Key Groq song x cac Model Groq song (per key+model cooldown)."""
    global GROQ_RR
    if not LIVE_GROQ_KEYS:
        return False, "Chưa có Groq Key sống", ""
    txt_p = "\n\n".join(str(p.get("text") or "") for p in parts if "text" in p).strip()
    gn, last_g = len(LIVE_GROQ_KEYS), "Groq chạm hạn mức"
    max_g_rounds = 2 if WORKER_LANE == "BOOK" else 1
    for g_rnd in range(max_g_rounds):
      soonest_g = 9999999999.0
      saw_g_rl = False
      for gmod in LIVE_GROQ_CHAT_MODELS[:5]:
        cap_chars = 16000 if "70b" in gmod or "120b" in gmod else 22000
        with AI_LOCK:
            g_off = GROQ_RR
            GROQ_RR = (GROQ_RR + 1) % max(1, gn)
        g_order, g_home_cnt = build_lane_key_order(gn, WORKER_LANE, "GROQ", g_off)
        for pos_g, gi in enumerate(g_order):
            with AI_LOCK:
                g_dead = gi in DEAD_GROQ_IDXS
                g_cd = GROQ_KEY_CD.get((gi, gmod), 0)
            if pos_g >= g_home_cnt and not g_dead and g_cd <= time.time():
                time.sleep(random.uniform(0.5, 1.1))
            if g_dead:
                continue
            if g_cd > time.time():
                saw_g_rl = True
                if g_cd < soonest_g:
                    soonest_g = g_cd
                continue
            try:
                rg = requests.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers={"Authorization": f"Bearer {LIVE_GROQ_KEYS[gi]}", "Content-Type": "application/json"},
                    json={"model": gmod, "messages": [{"role": "user", "content": txt_p[:cap_chars]}], "temperature": 0.3, "max_tokens": min(4096, max_tokens)},
                    timeout=80,
                )
                if rg.status_code == 200:
                    gtxt = str((((rg.json().get("choices") or [{}])[0].get("message") or {}).get("content")) or "").strip()
                    if gtxt:
                        return True, gtxt, f"groq#{gi+1}/{gmod}"
                elif rg.status_code == 429:
                    wait_s = 65
                    try:
                        ra = float(rg.headers.get("retry-after") or 0)
                        if ra > 0:
                            wait_s = min(300, max(35, ra + 3))
                    except Exception:
                        pass
                    saw_g_rl = True
                    with AI_LOCK:
                        GROQ_KEY_CD[(gi, gmod)] = time.time() + wait_s
                    if (time.time() + wait_s) < soonest_g:
                        soonest_g = time.time() + wait_s
                elif rg.status_code == 413:
                    # Request too large for this model's TPM -> thu model khac
                    with AI_LOCK:
                        GROQ_KEY_CD[(gi, gmod)] = time.time() + 120
                elif rg.status_code in (401, 403):
                    with AI_LOCK:
                        DEAD_GROQ_IDXS.add(gi)
                elif rg.status_code == 404:
                    with AI_LOCK:
                        GROQ_KEY_CD[(gi, gmod)] = time.time() + 1800
                last_g = f"groq#{gi+1}/{gmod} HTTP {rg.status_code}"
            except Exception as eg:
                last_g = f"groq/{gmod}: {str(eg)[:50]}"
      if g_rnd == 0 and max_g_rounds > 1 and saw_g_rl and soonest_g < 9999999999.0 and rem_sec() > 160:
        w_g = max(3.0, min(42.0, soonest_g - time.time() + 1.5))
        if w_g <= 42.0:
          log(f"[GROQ RPM WAIT] Cho {w_g:.0f}s giai toa RPM tren 8 Key Groq...")
          time.sleep(w_g)
          continue
      break
    return False, last_g, ""



def _shrink_b64_img_for_groq(b64_str: str, max_w: int = 1024, quality: int = 72) -> str:
    """Keep every base64 image compact (< 650 KB) so Groq Vision NEVER hits HTTP 413/400 payload limit!"""
    if len(b64_str) <= 680000:
        return b64_str
    try:
        import io as _io
        from PIL import Image as _PilImg
        im = _PilImg.open(_io.BytesIO(base64.b64decode(b64_str))).convert("RGB")
        if im.width > max_w:
            nh = max(64, int(round(im.height * (max_w / float(im.width)))))
            im = im.resize((max_w, nh), _PilImg.LANCZOS)
        buf = _io.BytesIO()
        im.save(buf, format="JPEG", quality=quality, optimize=True)
        return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return b64_str


def _call_groq_vision_single(content_arr: List[Dict[str, Any]], max_tokens: int = 4096) -> Tuple[bool, str, str]:
    global GROQ_RR
    gn = len(LIVE_GROQ_KEYS)
    last_gv = "Groq Vision chạm hạn mức"
    for vmod in LIVE_GROQ_VISION_MODELS[:2]:
        with AI_LOCK:
            g_off = GROQ_RR
            GROQ_RR = (GROQ_RR + 1) % max(1, gn)
        g_order, _ = build_lane_key_order(gn, WORKER_LANE, "GROQ", g_off)
        for gi in g_order:
            with AI_LOCK:
                if gi in DEAD_GROQ_IDXS or GROQ_KEY_CD.get((gi, vmod), 0) > time.time():
                    continue
            try:
                rv = requests.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers={"Authorization": f"Bearer {LIVE_GROQ_KEYS[gi]}", "Content-Type": "application/json"},
                    json={"model": vmod, "messages": [{"role": "user", "content": content_arr}], "temperature": 0.1, "max_tokens": min(4096, max_tokens)},
                    timeout=90,
                )
                if rv.status_code == 200:
                    vtxt = str((((rv.json().get("choices") or [{}])[0].get("message") or {}).get("content")) or "").strip()
                    if vtxt:
                        return True, vtxt, f"groq-vis#{gi+1}/{vmod.split('/')[-1]}"
                elif rv.status_code == 429:
                    with AI_LOCK:
                        GROQ_KEY_CD[(gi, vmod)] = time.time() + 60
                    last_gv = f"groq-vis#{gi+1} 429"
                elif rv.status_code in (401, 403):
                    with AI_LOCK:
                        DEAD_GROQ_IDXS.add(gi)
                else:
                    last_gv = f"groq-vis HTTP {rv.status_code}: {rv.text[:60]}"
            except Exception as egv:
                last_gv = f"groq-vis: {str(egv)[:50]}"
    return False, last_gv, ""


def call_groq_vision_pool(parts: List[Dict[str, Any]], max_tokens: int = 4096) -> Tuple[bool, str, str]:
    """Safe Multimodal Groq Vision fallback: auto-splits >2 images into <=2-img chunks (< 2.4MB) to guarantee 0 HTTP 413!"""
    if not LIVE_GROQ_KEYS or not LIVE_GROQ_VISION_MODELS:
        return False, "Chưa có Groq Vision model sống", ""
    prompt_txt = ""
    img_b64s: List[Tuple[str, str]] = []
    for p in (parts or []):
        if not isinstance(p, dict):
            continue
        if "text" in p:
            prompt_txt += str(p["text"])
        elif "inline_data" in p and isinstance(p["inline_data"], dict):
            mime = str(p["inline_data"].get("mime_type") or "image/jpeg")
            b64 = str(p["inline_data"].get("data") or "")
            if mime.startswith("image/") and b64:
                img_b64s.append((mime, _shrink_b64_img_for_groq(b64)))
    if not img_b64s:
        return False, "Không có ảnh để gọi Groq Vision", ""

    if len(img_b64s) == 1:
        c_arr: List[Dict[str, Any]] = [{"type": "text", "text": prompt_txt[:14000]}, {"type": "image_url", "image_url": {"url": f"data:{img_b64s[0][0]};base64,{img_b64s[0][1]}"}}]
        return _call_groq_vision_single(c_arr, max_tokens=max_tokens)
    if len(img_b64s) == 2:
        c_arr2: List[Dict[str, Any]] = [{"type": "text", "text": prompt_txt[:14000]}]
        for mime, b64 in img_b64s:
            c_arr2.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
        ok2, t2, m2 = _call_groq_vision_single(c_arr2, max_tokens=max_tokens)
        if ok2 or "429" in t2:
            return ok2, t2, m2
        # Auto-fallback to 1 image per call if 2-image payload rejected (HTTP 400/413)!
        lbls2 = re.findall(r"<<<PAGE:([^>]+)>>>", prompt_txt)
        out2, mod2 = [], ""
        for idx2, (mime, b64) in enumerate(img_b64s):
            p1 = prompt_txt[:10000] + (f"\n<<<PAGE:{lbls2[idx2]}>>>" if idx2 < len(lbls2) else "")
            ok1, t1, m1 = _call_groq_vision_single([{"type": "text", "text": p1}, {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}], max_tokens=min(4096, max_tokens))
            if not ok1:
                return False, t1, ""
            out2.append((f"<<<PAGE:{lbls2[idx2]}>>>\n" if idx2 < len(lbls2) and "<<<PAGE:" not in t1 else "") + t1)
            mod2 = m1
        return True, "\n\n".join(out2), mod2

    page_lbls = re.findall(r"<<<PAGE:([^>]+)>>>", prompt_txt)
    base_pr = re.sub(r"-\s*Bạn đang nhận\s+\d+\s+trang liên tiếp\.[\s\S]*?(?=\n-\s*Trang|\nChỉ trả về|$)", "", prompt_txt).strip()
    stitched: List[str] = []
    used_mod = ""
    for ci in range(0, len(img_b64s), 2):
        sub_imgs = img_b64s[ci : ci + 2]
        sub_lbls = page_lbls[ci : ci + len(sub_imgs)] if len(page_lbls) >= ci + len(sub_imgs) else []
        sub_pr = base_pr[:11000]
        if sub_lbls:
            markers = "\n".join(f"<<<PAGE:{l}>>>" for l in sub_lbls)
            sub_pr += f"\n- Bạn đang nhận {len(sub_imgs)} trang liên tiếp. BẮT BUỘC mở đầu mỗi trang bằng đúng thẻ:\n{markers}\nChỉ trả về nội dung đã số hóa."
        c_sub: List[Dict[str, Any]] = [{"type": "text", "text": sub_pr}]
        for mime, b64 in sub_imgs:
            c_sub.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
        ok_s, txt_s, mod_s = _call_groq_vision_single(c_sub, max_tokens=min(4096, max_tokens))
        if not ok_s:
            return False, txt_s, ""
        stitched.append(txt_s)
        used_mod = mod_s
    return True, "\n\n".join(stitched), used_mod


def call_gemini_smart(parts: List[Dict[str, Any]], kind: str = "DEEP", max_tokens: int = 8192, prefer_groq: bool = False, prefer_strong: bool = False) -> Tuple[bool, str, str]:
    if kind == "DEEP" and prefer_groq and LIVE_GROQ_KEYS:
        ok_g, txt_g, mod_g = call_groq_chat_pool(parts, max_tokens=min(6144, max_tokens))
        if ok_g:
            return True, txt_g, mod_g
    global RR_IDX
    models = list(LIVE_STT_MODELS if kind in ("STT", "YT_DIRECT") else LIVE_DEEP_MODELS) or ["gemini-2.5-flash", "gemini-2.5-flash-lite"]
    if kind == "YT_DIRECT":
        yt_pref = ["gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-3-flash-preview", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
        models = [m for m in yt_pref if m in models] + [m for m in models if m not in yt_pref]
    elif prefer_strong:
        strong_pref = ["gemini-2.5-flash", "gemini-3-flash-preview", "gemini-3.6-flash", "gemini-3.8-flash"]
        models = [m for m in strong_pref if m in models] + [m for m in models if m not in strong_pref]
    has_media = any(("inline_data" in p or "file_data" in p) for p in (parts or []) if isinstance(p, dict))
    if has_media:
        # Drop text-only gemma-* and ultra-low 20-RPD gemini-4-hydrogen from Vision; prioritize high-RPD Flash models!
        vis_pref = ["gemini-2.5-flash-lite", "gemini-2.5-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3-flash-preview"]
        med_cands = [m for m in models if not m.startswith("gemma-") and "hydrogen" not in m.lower()]
        models = [m for m in vis_pref if m in med_cands] + [m for m in med_cands if m not in vis_pref] or ["gemini-2.5-flash-lite", "gemini-2.5-flash"]
    pool = LIVE_KEYS
    n = len(pool)
    has_v1beta = any(e.get("mode") != "vertex" for e in pool)
    last_err = f"Chưa có Gemini Key sống nào (0/{len(GEMINI_KEYS)}) — hãy kiểm tra AI Key Hub!" if n == 0 else "Gemini tạm bận / chưa phản hồi"
    if n > 0:
        max_rounds = 2
        for rnd in range(max_rounds):
            soonest_cd = 9999999999.0
            tried_any = False
            saw_rate_limit = False
            yt_403_keys = set()
            book_vis_tries = 0
            book_vis_cap = 6 if (has_media and WORKER_LANE == "BOOK") else 999
            for mod in models:
                if book_vis_tries >= book_vis_cap:
                    break
                is_gemma = mod.startswith("gemma-")
                with AI_LOCK:
                    k_off = RR_IDX
                    RR_IDX = (RR_IDX + 1) % max(1, n)
                k_order, k_home_cnt = build_lane_key_order(n, WORKER_LANE, "GEMINI", k_off)
                for pos_k, ki in enumerate(k_order):
                    with AI_LOCK:
                        is_dead = ki in DEAD_KEY_IDXS
                        cd = KEY_COOLDOWN.get((ki, mod), 0)
                        yt_cd = KEY_COOLDOWN.get((ki, "__YT_DIRECT__"), 0) if kind == "YT_DIRECT" else 0
                    if is_dead:
                        continue
                    if yt_cd > time.time():
                        continue
                    if cd > time.time():
                        if cd < soonest_cd:
                            soonest_cd = cd
                        saw_rate_limit = True
                        continue
                    entry = pool[ki]
                    if is_gemma and entry.get("mode") == "vertex":
                        continue
                    if kind == "YT_DIRECT" and entry.get("mode") == "vertex" and has_v1beta:
                        continue
                    if book_vis_tries >= book_vis_cap:
                        break
                    tried_any = True
                    if has_media and WORKER_LANE == "BOOK":
                        book_vis_tries += 1
                    send_parts = parts
                    if is_gemma:
                        send_parts = [{"text": str(p["text"])[:17500]} if ("text" in p and len(str(p["text"])) > 17500) else p for p in parts]
                    body = {
                        "contents": [{"role": "user", "parts": send_parts}],
                        "generationConfig": {"temperature": 0.0 if kind == "STT" else 0.3, "maxOutputTokens": 4096 if is_gemma else max_tokens},
                    }
                    try:
                        if kind == "YT_DIRECT":
                            time.sleep(random.uniform(0.5, 1.2))
                        r = requests.post(gemini_endpoint_for_entry(entry, mod), json=body, timeout=(165 if kind == "YT_DIRECT" else (45 if (has_media and WORKER_LANE == "BOOK") else 95)))
                        if r.status_code == 200:
                            pts = (((r.json().get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
                            txt = "".join(str(p.get("text") or "") for p in pts if not p.get("thought")).strip()
                            if txt:
                                return True, txt, mod
                            last_err = f"{mod} HTTP 200 (trả nội dung rỗng)"
                        elif r.status_code == 429:
                            saw_rate_limit = True
                            is_daily = bool(re.search(r"daily|per_day|limit:\s*0", r.text, re.I))
                            cd_s = 900 if is_daily else 55
                            with AI_LOCK:
                                KEY_COOLDOWN[(ki, mod)] = time.time() + cd_s
                            if not is_daily and (time.time() + cd_s) < soonest_cd:
                                soonest_cd = time.time() + cd_s
                        elif r.status_code in (401, 403):
                            is_real_key_dead = bool(re.search(r"API_KEY_INVALID|API key not valid|API key expired|leaked|suspended|billing|has not been used|not enabled", r.text, re.I))
                            if is_real_key_dead:
                                with AI_LOCK:
                                    DEAD_KEY_IDXS.add(ki)
                            elif kind == "YT_DIRECT":
                                # KHONG BAO GIO khoa 1 gio toan bo dan Key (ke ca Vertex AQ.) khi 1 video YouTube tra 403!
                                # Thu toi da 2 Key -> fail-fast cho RIENG video nay de 16 Key con lai & video ke tiep chay 100%!
                                yt_403_keys.add(ki)
                                avail_pool_n = sum(1 for e2 in pool if e2.get("mode") != "vertex") if has_v1beta else len(pool)
                                if len(yt_403_keys) >= min(2, max(1, avail_pool_n)):
                                    return False, f"YouTube hạn chế truy cập Gemini YT-Direct (403 trên {mod} — dàn Key vẫn sống!)", ""
                            else:
                                with AI_LOCK:
                                    KEY_COOLDOWN[(ki, mod)] = time.time() + 1200
                        elif r.status_code == 404:
                            with AI_LOCK:
                                KEY_COOLDOWN[(ki, mod)] = time.time() + 1800
                        elif r.status_code in (500, 502, 503, 504):
                            saw_rate_limit = True
                            with AI_LOCK:
                                KEY_COOLDOWN[(ki, mod)] = time.time() + 18
                            if (time.time() + 18) < soonest_cd:
                                soonest_cd = time.time() + 18
                        err_snip = ""
                        try:
                            err_snip = str(((r.json().get("error") or {}).get("message")) or "")[:80]
                        except Exception:
                            pass
                        last_err = f"{mod} HTTP {r.status_code}" + (f" ({err_snip})" if err_snip else "")
                        if kind == "YT_DIRECT" and r.status_code == 400 and re.search(r"private|unavailable|not found|inaccessible|invalid.*uri|restricted", err_snip, re.I):
                            return False, f"Video bị riêng tư/hạn chế ({err_snip})", ""
                    except Exception as e:
                        last_err = f"{mod}: {str(e)[:60]}"
            if rnd == 0 and has_media and WORKER_LANE == "BOOK":
                break
            if rnd == 0 and saw_rate_limit and soonest_cd < 9999999999.0 and rem_sec() > 160:
                wait_s = max(5.0, min(68.0, soonest_cd - time.time() + 2.0))
                if wait_s <= 68.0:
                    log(f"[COOLDOWN WAIT] {kind}: tạm nghỉ {wait_s:.0f}s chờ giải tỏa RPM 429/503 rồi thử lại...")
                    time.sleep(wait_s)
                    continue
            if not tried_any and saw_rate_limit:
                last_err = f"Tất cả {n} Gemini Key đang chờ hồi Quota ngày (HTTP 429 / RPD)"
                break
            if not tried_any and not saw_rate_limit:
                alive_now = sum(1 for idx_k in range(n) if idx_k not in DEAD_KEY_IDXS)
                if alive_now == 0:
                    last_err = f"Tất cả {n} Gemini Key sống đều đã bị thu hồi/403 thực sự — kiểm tra KeyHub!"
                break
            break
    if kind == "DEEP" and has_media and LIVE_GROQ_KEYS and LIVE_GROQ_VISION_MODELS:
        ok_gv, txt_gv, mod_gv = call_groq_vision_pool(parts, max_tokens=min(4096, max_tokens))
        if ok_gv:
            return True, txt_gv, mod_gv
        last_err = f"{last_err} | {txt_gv}"
    if kind == "DEEP" and not has_media and LIVE_GROQ_KEYS and not prefer_groq:
        ok_g2, txt_g2, mod_g2 = call_groq_chat_pool(parts, max_tokens=min(6144, max_tokens))
        if ok_g2:
            return True, txt_g2, mod_g2
        last_err = f"{last_err} | {txt_g2}"
    return False, last_err, ""


def transcribe_groq(media_path: str, work_dir: str) -> str:
    global GROQ_RR
    if not LIVE_GROQ_KEYS:
        return ""
    sdir = os.path.join(work_dir, "gsegs")
    os.makedirs(sdir, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-i", media_path, "-vn", "-ac", "1", "-ar", "16000", "-b:a", "32k",
           "-f", "segment", "-segment_time", "1080", "-reset_timestamps", "1", os.path.join(sdir, "s_%03d.mp3")]
    if subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE).returncode != 0:
        return ""
    lines: List[str] = []
    gn = len(LIVE_GROQ_KEYS)
    for idx, sp in enumerate(sorted(glob.glob(os.path.join(sdir, "s_*.mp3")))):
        seg_ok = False
        for _ in range(gn):
            with AI_LOCK:
                gi = GROQ_RR % gn
                GROQ_RR = (GROQ_RR + 1) % gn
                g_dead = gi in DEAD_GROQ_IDXS
                g_cd = GROQ_KEY_CD.get((gi, "whisper"), 0)
            if g_dead or g_cd > time.time():
                continue
            try:
                with open(sp, "rb") as af:
                    r = requests.post(
                        "https://api.groq.com/openai/v1/audio/transcriptions",
                        headers={"Authorization": f"Bearer {LIVE_GROQ_KEYS[gi]}"},
                        files={"file": (os.path.basename(sp), af, "audio/mpeg")},
                        data={"model": LIVE_GROQ_WHISPER_MODEL, "response_format": "verbose_json", "temperature": "0"},
                        timeout=75,
                    )
                if r.status_code == 200:
                    d = r.json()
                    for sg in (d.get("segments") or []):
                        t = str(sg.get("text") or "").strip()
                        if t:
                            lines.append(f"[{format_ts(idx * 1080 + float(sg.get('start') or 0))}] {t}")
                    if not d.get("segments") and d.get("text"):
                        lines.append(f"[{format_ts(idx * 1080)}] {str(d['text']).strip()}")
                    seg_ok = True
                    break
                elif r.status_code == 429:
                    with AI_LOCK:
                        GROQ_KEY_CD[(gi, "whisper")] = time.time() + 75
                elif r.status_code == 401:
                    with AI_LOCK:
                        DEAD_GROQ_IDXS.add(gi)
            except Exception:
                continue
        if not seg_ok:
            return ""
    return "\n".join(lines).strip()


def transcribe_gemini_audio(media_path: str, work_dir: str) -> str:
    sdir = os.path.join(work_dir, "asegs")
    os.makedirs(sdir, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-i", media_path, "-vn", "-ac", "1", "-ar", "16000", "-b:a", "24k",
           "-f", "segment", "-segment_time", "600", "-reset_timestamps", "1", os.path.join(sdir, "a_%03d.mp3")]
    if subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE).returncode != 0:
        return ""
    parts_out: List[str] = []
    for idx, sp in enumerate(sorted(glob.glob(os.path.join(sdir, "a_*.mp3")))[:12]):
        raw_b = Path(sp).read_bytes()
        if len(raw_b) < 2000:
            continue
        ok, txt, _ = call_gemini_smart([
            {"text": "Chép chính xác, đầy đủ toàn bộ lời nói tiếng Việt/Anh trong đoạn âm thanh này (KHÔNG tóm tắt). Nếu hoàn toàn không có giọng nói, trả về: [NO_SPEECH]"},
            {"inlineData": {"mimeType": "audio/mp3", "data": base64.b64encode(raw_b).decode("ascii")}},
        ], kind="STT")
        if ok and txt and "[NO_SPEECH]" not in txt.upper():
            parts_out.append(f"[{format_ts(idx * 600)}] {txt}")
    return "\n\n".join(parts_out).strip()


def read_tiktok_slide_ocr(mp4_path: str, title: str) -> str:
    if not mp4_path or not os.path.isfile(mp4_path) or not mp4_path.lower().endswith(".mp4"):
        return ""
    if os.path.getsize(mp4_path) > 14 * 1024 * 1024:
        return ""
    b64 = base64.b64encode(Path(mp4_path).read_bytes()).decode("ascii")
    ok, txt, _ = call_gemini_smart([
        {"text": f'Đọc và chép ĐẦY ĐỦ 100% chữ trên màn hình/slide VÀ lời thoại của video TikTok "{title}" thành tiếng Việt mạch lạc. Nếu không có nội dung, trả về [NO_CONTENT].'},
        {"inlineData": {"mimeType": "video/mp4", "data": b64}},
    ], kind="STT")
    return txt if (ok and txt and "[NO_CONTENT]" not in txt.upper()) else ""


from vam_video_engine.yt_captions import (
    is_tiktok, normalize_probe_url, _parse_yt_probe_json, probe_entries,
    fetch_yt_transcript_fast, _download_yt_caption_tracks, fetch_yt_innertube_captions,
    fetch_yt_rich_meta_html, fetch_yt_duration_html, probe_yt_duration_fallback, fetch_yt_subs_fast_ytdlp,
)

def upload_drive_resumable(local_path: str, fname: str) -> str:
    if not local_path or not os.path.isfile(local_path):
        return ""
    fsize = os.path.getsize(local_path)
    mime = mimetypes.guess_type(local_path)[0] or "video/mp4"
    init = call_gas("createUploadSession", {"fileName": fname, "mimeType": mime})
    up_url = str(init.get("uploadUrl") or "")
    if init.get("status") != "ok" or not up_url:
        return ""
    chunk_sz, sent, fid = 16 * 1024 * 1024, 0, ""
    with open(local_path, "rb") as f:
        while sent < fsize:
            ch = f.read(chunk_sz)
            if not ch:
                break
            r = requests.put(up_url, data=ch, headers={"Content-Length": str(len(ch)), "Content-Range": f"bytes {sent}-{sent+len(ch)-1}/{fsize}", "Content-Type": mime}, timeout=150)
            if r.status_code in (200, 201):
                fid = str((r.json() or {}).get("id") or "")
            elif r.status_code != 308:
                return ""
            sent += len(ch)
    return f"https://drive.google.com/file/d/{fid}/view" if fid else str(init.get("folderUrl") or "")


def process_one_video(entry: Dict[str, Any], domain_code: str, save_mp4: bool, channel_id: str, on_stage, slot_id: int = 1, ep_idx: int = 0, pl_title: str = "", upgrade_rec_id: str = "", task_id: str = "") -> Tuple[str, str, str]:
    vurl, vid, vtitle, ch = entry["url"], entry["id"], entry["title"], entry.get("channel") or "Video"
    wdir = tempfile.mkdtemp(prefix="vam_v_")
    last_yt_err = ""
    try:
        on_stage("📥 Lấy phụ đề / tải audio")
        transcript = ""
        if upgrade_rec_id and not save_mp4:
            try:
                on_stage("📂 Đọc bản bóc băng gốc 5TB")
                tr_ld = call_gas("loadRecTranscript", {"recordId": upgrade_rec_id}, timeout=25)
                if tr_ld.get("status") == "ok" and tr_ld.get("hasTranscript") and len(str(tr_ld.get("transcript") or "").split()) >= 80:
                    transcript = str(tr_ld["transcript"])
                    log(f"[UPGRADE FAST-REUSE] {vtitle[:38]}: dùng sẵn {len(transcript.split())} từ transcript trên Drive 5TB (0 tải lại YT)!")
            except Exception as ex_tr:
                log(f"[UPGRADE TRANSCRIPT WARN] {ex_tr}")
        if not transcript and not is_tiktok(vurl) and len(vid) == 11:
            transcript = fetch_yt_transcript_fast(vid)
            if len(transcript.split()) < 30:
                transcript = fetch_yt_innertube_captions(vid) or transcript
            if len(transcript.split()) < 30 and not save_mp4:
                transcript = fetch_yt_subs_fast_ytdlp(vurl, wdir) or transcript

        media_file = ""
        need_dl = save_mp4 or is_tiktok(vurl) or len(transcript.split()) < 30
        if need_dl:
            out_t = os.path.join(wdir, "m.%(ext)s")
            if is_tiktok(vurl):
                for imp in (True, False):
                    cmd = get_ytdlp_cmd() + ["--no-warnings", "--no-check-certificates", "-f", "b[ext=mp4]/b/best", "-o", out_t]
                    if imp:
                        cmd += ["--impersonate", "chrome"]
                    cmd.append(vurl)
                    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=75)
                    if p.stderr:
                        last_yt_err = p.stderr.strip().splitlines()[-1][:100]
                    cands = [fp for fp in glob.glob(os.path.join(wdir, "m.*")) if not fp.endswith((".part", ".ytdl")) and os.path.getsize(fp) > 4096]
                    if cands:
                        media_file = cands[0]
                        break
                if not media_file and entry.get("tikwm_play"):
                    try:
                        r = requests.get(entry["tikwm_play"], timeout=55)
                        if r.status_code == 200 and len(r.content) > 4096:
                            media_file = os.path.join(wdir, "m.mp4")
                            Path(media_file).write_bytes(r.content)
                    except Exception:
                        pass
            else:
                fmt = "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080]/best" if save_mp4 else "ba[ext=m4a]/ba/best"
                if LOCAL_EDGE_MODE:
                    # Chuan MedFlow tren IP nha PC: android -> android_vr -> mac dinh sach -> ios -> Edge cookie cuoi cung!
                    profiles = [("android", False), ("android_vr", False), ("", False), ("ios,web_safari", False), ("web,mweb", True)]
                else:
                    # Chuan MedFlow tren GitHub Actions: thu android + android_vr + ios + PO Token KHONG COOKIE truoc
                    # (tranh Cookie cu het han lam YouTube tra 'Video unavailable'!), chi dung Cookie o tang cuoi!
                    time.sleep(random.uniform(0.5, 1.2))
                    if AZURE_BOT_BLOCKED:
                        # IP Azure dang bi bot-check -> uu tien Cookie & tv_embedded ngay lap tuc, bo qua 4 profile vo ich!
                        profiles = ([("web,mweb", True)] if (COOKIE_PATH and os.path.isfile(COOKIE_PATH)) else []) + [("tv_embedded,tv", False)]
                    else:
                        profiles = [("tv_embedded,tv", False), ("android_vr", False), ("ios,web_safari", False)]
                        if COOKIE_PATH and os.path.isfile(COOKIE_PATH):
                            profiles.append(("web,mweb", True))
                for prof, use_ck in profiles:
                    cmd = get_ytdlp_cmd() + ["--no-warnings", "--ignore-errors", "--write-subs", "--write-auto-subs", "--sub-langs", "vi,en,vi.*,en.*", "-f", fmt, "-o", out_t]
                    if prof:
                        cmd += ["--extractor-args", f"youtube:player_client={prof}"]
                    if HAS_DENO:
                        cmd += ["--js-runtimes", "deno", "--remote-components", "ejs:github"]
                    if POT_ALIVE and not LOCAL_EDGE_MODE:
                        cmd += ["--extractor-args", f"youtubepot-bgutilhttp:base_url={POT_URL}"]
                    if use_ck and LOCAL_EDGE_MODE:
                        cmd += ["--cookies-from-browser", "edge"]
                    elif use_ck and COOKIE_PATH and os.path.isfile(COOKIE_PATH):
                        cmd += ["--cookies", COOKIE_PATH]
                    cmd.append(vurl)
                    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=150)
                    if p.stderr:
                        for ln in reversed(p.stderr.strip().splitlines()):
                            if "ERROR:" in ln:
                                last_yt_err = ln.replace("ERROR:", "").strip()[:110]
                                if not LOCAL_EDGE_MODE and not use_ck and re.search(r"Sign in to confirm you.?re not a bot", last_yt_err, re.I):
                                    globals()["AZURE_BOT_BLOCKED"] = True
                                break
                    for sf in glob.glob(os.path.join(wdir, "*.vtt")) + glob.glob(os.path.join(wdir, "*.srt")):
                        t_sub = clean_vtt(Path(sf).read_text(encoding="utf-8", errors="ignore"))
                        if len(t_sub.split()) > len(transcript.split()):
                            transcript = t_sub
                    cands = [fp for fp in glob.glob(os.path.join(wdir, "m.*")) if not fp.endswith((".vtt", ".srt", ".part", ".ytdl")) and os.path.getsize(fp) > 4096]
                    if cands:
                        media_file = sorted(cands, key=os.path.getsize, reverse=True)[0]
                        break
                    if len(transcript.split()) >= 30 and not save_mp4:
                        break
                    if last_yt_err and PERM_LOCKED_RX.search(last_yt_err):
                        if use_ck or (not LOCAL_EDGE_MODE and not (COOKIE_PATH and os.path.isfile(COOKIE_PATH))):
                            break

        min_w = 10 if is_tiktok(vurl) else 25
        if len(transcript.split()) < min_w and media_file:
            on_stage("🎙️ Bóc băng Groq Whisper")
            transcript = transcribe_groq(media_file, wdir) or transcript
        if len(transcript.split()) < min_w and media_file:
            on_stage("🎙️ Bóc băng Gemini Audio")
            transcript = transcribe_gemini_audio(media_file, wdir) or transcript
        if len(transcript.split()) < min_w and is_tiktok(vurl) and media_file:
            on_stage("🖼️ Đọc chữ Slide TikTok OCR")
            transcript = read_tiktok_slide_ocr(media_file, vtitle) or transcript

        drive_mp4_url = ""
        if save_mp4 and media_file:
            on_stage("☁️ Đẩy MP4 lên Drive")
            safe_fn = re.sub(r"[^A-Za-z0-9._-]+", "_", vtitle)[:55] + os.path.splitext(media_file)[1]
            drive_mp4_url = upload_drive_resumable(media_file, safe_fn)

        dom = DOMAINS_CFG.get(domain_code) or {"lbl": "Tri Thức Tổng Hợp", "blocks": "5. Khung tư duy | 6. Cơ chế | 7. Ví dụ | 8. Phản biện & Giới hạn ẩn | 9. Checklist áp dụng | 10. Active Recall"}
        dom_lbl = str(dom.get("lbl") or "Tri Thức Tổng Hợp")
        yt_rich = fetch_yt_rich_meta_html(vid) if (not is_tiktok(vurl) and len(vid) == 11) else {"duration": 0, "description": "", "chapters": [], "links": []}
        dur_sec = int(entry.get("duration") or 0) or int(yt_rich.get("duration") or 0)
        if dur_sec <= 0 and transcript:
            dur_sec = estimate_transcript_duration(transcript)
        if dur_sec <= 0 and not is_tiktok(vurl) and len(vid) == 11:
            dur_sec = probe_yt_duration_fallback(vurl)
        transcript_ai = clean_transcript_for_ai(transcript) if transcript else ""
        desc_parts = []
        if yt_rich.get("chapters"):
            desc_parts.append("Chapters gốc: " + " | ".join(yt_rich["chapters"][:16]))
        if yt_rich.get("links"):
            desc_parts.append("Links tài nguyên thật từ Mô tả: " + " , ".join(yt_rich["links"][:12]))
        if yt_rich.get("description") and not desc_parts:
            desc_parts.append("Mô tả gốc: " + yt_rich["description"][:600].replace("\n", " "))
        desc_hint_str = "\n".join(desc_parts)

        windows, slice_min = build_adaptive_windows(dur_sec)
        progressive_mode = False
        if not windows:
            if not is_tiktok(vurl) and len(vid) == 11 and len(transcript.split()) < 8:
                # Lop 5 du phong: khong biet thoi luong -> tinh tien tung cua so 9 phut (dung khi [HET_VIDEO])!
                progressive_mode = True
                windows = [(i * 525, i * 525 + 540) for i in range(12)]
            else:
                windows = [(0, 0)]
        n_win = len(windows)
        chunk_store: Dict[str, str] = {}
        use_chunk_cp = bool(task_id and n_win >= 2)
        if use_chunk_cp:
            ld = call_gas("loadChunk", {"taskId": task_id, "vid": vid}, timeout=20)
            if ld.get("status") == "ok" and isinstance(ld.get("chunks"), dict):
                chunk_store = {str(k): str(v) for k, v in ld["chunks"].items() if v}
                if chunk_store:
                    log(f"[CHUNK RESUME] {vtitle[:32]}: khôi phục {len(chunk_store)}/{n_win} cửa sổ 15p từ Drive!")

        used_models: List[str] = []
        use_yt_direct = len(transcript.split()) < 8
        paused_mid_video = False

        # ===== PHA 1 (MAP): BOC CHI TIET TUNG ME 3 PHUT (CUA SO 15 PHUT, GOI DAU 20 GIAY + CHECKPOINT!) =====
        if use_yt_direct and not media_file and last_yt_err and PERM_LOCKED_RX.search(last_yt_err):
            log(f"[FAST-SKIP LOCKED] {vtitle[:42]} -> {last_yt_err[:75]}")
            return "ERR", "", f"🔒 Video Hội Viên / Riêng tư ({last_yt_err[:72]})"
        if use_yt_direct:
            if is_tiktok(vurl) or len(vid) != 11 or not LIVE_KEYS:
                if re.search(r"Sign in to confirm|bot|cookies|age|members-only", last_yt_err, re.I):
                    return "ERR", "", ("🔒 YouTube Cookie hết hạn/bị chặn" if COOKIE_PATH else "🔒 Không tải được video")
                return "ERR", "", f"Không lấy được phụ đề/audio ({last_yt_err or 'bị chặn'})"
            yt_canonical = f"https://www.youtube.com/watch?v={vid}"
            last_direct_err = ""
            for wi, (ws, we) in enumerate(windows):
                wkey = str(wi)
                if wkey in chunk_store:
                    continue
                if n_win >= 3 and rem_sec() < 340:
                    paused_mid_video = True
                    break
                on_stage(f"⚡ Map {slice_min}p ({wi+1}/{n_win} · {format_ts(ws)}-{format_ts(we) if we else 'hết'})")
                prev_t = chunk_store.get(str(wi - 1), "")[-360:] if wi > 0 else ""
                mp = build_map_3m_prompt(vtitle, ch, dom_lbl, ws, we, slice_min, wi, n_win, True, domain_code=domain_code, prev_tail=prev_t, desc_hint=desc_hint_str) + ("\nNếu mốc thời gian này đã vượt quá độ dài thật của video, CHỈ trả về đúng 1 từ: [HET_VIDEO]" if progressive_mode else "")
                part_vid: Dict[str, Any] = {"fileData": {"fileUri": yt_canonical, "mimeType": "video/mp4"}}
                if we > ws and n_win > 1:
                    part_vid["videoMetadata"] = {"startOffset": f"{ws}s", "endOffset": f"{we}s"}
                ok_m, txt_m, mod_m = call_gemini_smart([part_vid, {"text": mp}], kind="YT_DIRECT", max_tokens=6144, prefer_groq=False)
                if not ok_m and "videoMetadata" in part_vid and not re.search(r"403|429|hạn chế truy cập|exceeded your current quota|riêng tư|private|deleted", str(txt_m or ""), re.I):
                    part_vid2 = {"fileData": {"fileUri": yt_canonical, "mimeType": "video/mp4"}}
                    ok_m, txt_m, mod_m = call_gemini_smart([part_vid2, {"text": mp}], kind="YT_DIRECT", max_tokens=6144, prefer_groq=False)
                if ok_m and progressive_mode and ("[HET_VIDEO]" in txt_m.upper() or (wi > 0 and str(wi - 1) in chunk_store and txt_m.strip()[:120] == chunk_store[str(wi - 1)][:120])):
                    log(f"[PROGRESSIVE END] {vtitle[:30]} dung sach tai cua so {wi+1} ({format_ts(ws)})")
                    break
                if ok_m and is_map_window_shallow(txt_m, ws, we, slice_min):
                    on_stage(f"🔬 Đào sâu lại 3p ({wi+1}/{n_win})")
                    mp_deep = build_map_3m_prompt(vtitle, ch, dom_lbl, ws, we, slice_min, wi, n_win, True, reinforce=True, domain_code=domain_code, prev_tail=prev_t, desc_hint=desc_hint_str)
                    ok_m2, txt_m2, mod_m2 = call_gemini_smart([part_vid, {"text": mp_deep}], kind="YT_DIRECT", max_tokens=7168, prefer_groq=False, prefer_strong=True)
                    if ok_m2 and len(txt_m2.strip()) > len(txt_m.strip()):
                        txt_m, mod_m = txt_m2, mod_m2
                if ok_m and (len(txt_m.strip()) >= 35 or "[00:" in txt_m):
                    chunk_store[wkey] = txt_m.strip()
                    if mod_m and mod_m not in used_models:
                        used_models.append(mod_m)
                    if use_chunk_cp:
                        call_gas("saveChunk", {"taskId": task_id, "vid": vid, "chunks": chunk_store}, timeout=25)
                else:
                    last_direct_err = str(txt_m or mod_m or "thất bại")[:95]
                    log(f"[MAP WARN] {vtitle[:30]} win {wi+1}/{n_win}: {last_direct_err}")
                    if re.search(r"riêng tư|private video|deleted video|403|hạn chế truy cập|429|exceeded your current quota", last_direct_err, re.I):
                        break
            if paused_mid_video:
                return "PARTIAL", "", f"⏳ Đã lưu Checkpoint {len(chunk_store)}/{n_win} cửa sổ 9p — nối tiếp ở phiên sau!"
            if not chunk_store:
                if re.search(r"403|hạn chế truy cập", last_direct_err, re.I) and re.search(r"not a bot|Sign in|chặn IP", last_yt_err or "", re.I):
                    return "ERR", "", f"🔒 Chặn IP Cloud / Unlisted (cần Cookie mới hoặc chạy PC .bat) [{vid}]"
                return "ERR", "", f"Gemini YT-Direct: {last_direct_err or 'thất bại'} (yt-dlp: {(last_yt_err or 'chặn IP')[:60]})"
            transcript = f"(Đã bóc chi tiết từng {slice_min} phút qua {len(chunk_store)}/{n_win} cửa sổ Gemini Native Video Engine)"
        else:
            use_groq_map = len(LIVE_GROQ_KEYS) >= 1
            for wi, (ws, we) in enumerate(windows):
                wkey = str(wi)
                if wkey in chunk_store:
                    continue
                if n_win >= 3 and rem_sec() < 340:
                    paused_mid_video = True
                    break
                seg_txt = slice_transcript_window(transcript_ai or transcript, ws, we, wi, n_win)
                if len(seg_txt.split()) < 10:
                    continue
                prev_t2 = chunk_store.get(str(wi - 1), "")[-360:] if wi > 0 else ""
                on_stage(f"📝 Map {slice_min}p v3 ({wi+1}/{n_win})")
                mp = build_map_3m_prompt(vtitle, ch, dom_lbl, ws, we, slice_min, wi, n_win, False, domain_code=domain_code, prev_tail=prev_t2, desc_hint=(desc_hint_str if wi == 0 else "")) + "\n\n=== ĐOẠN BÓC BĂNG ===\n" + seg_txt
                ok_m, txt_m, mod_m = call_gemini_smart([{"text": mp}], kind="DEEP", max_tokens=6144, prefer_groq=use_groq_map)
                if ok_m and is_map_window_shallow(txt_m, ws, we, slice_min):
                    on_stage(f"🔬 Đào sâu lại 3p ({wi+1}/{n_win})")
                    mp_d2 = build_map_3m_prompt(vtitle, ch, dom_lbl, ws, we, slice_min, wi, n_win, False, reinforce=True, domain_code=domain_code, prev_tail=prev_t2, desc_hint=(desc_hint_str if wi == 0 else "")) + "\n\n=== ĐOẠN BÓC BĂNG ===\n" + seg_txt
                    ok_r2, txt_r2, mod_r2 = call_gemini_smart([{"text": mp_d2}], kind="DEEP", max_tokens=7168, prefer_groq=False, prefer_strong=True)
                    if ok_r2 and len(txt_r2.strip()) > len(txt_m.strip()):
                        txt_m, mod_m = txt_r2, mod_r2
                if ok_m and len(txt_m.strip()) > 60:
                    chunk_store[wkey] = txt_m.strip()
                    if mod_m and mod_m not in used_models:
                        used_models.append(mod_m)
                    if use_chunk_cp:
                        call_gas("saveChunk", {"taskId": task_id, "vid": vid, "chunks": chunk_store}, timeout=25)
            if paused_mid_video:
                return "PARTIAL", "", f"⏳ Đã lưu Checkpoint {len(chunk_store)}/{n_win} cửa sổ 15p — nối tiếp ở phiên sau!"

        map_chunks = [chunk_store[str(wi)] for wi in range(n_win) if str(wi) in chunk_store]
        deep_k2_md = "\n\n".join(map_chunks).strip()
        if len(deep_k2_md) < 80:
            return "ERR", "", "Bản bóc chi tiết từng 3 phút bị trống!"

        # ===== PHA 2 (SPLIT REDUCE 2-PASS v3.0): GEMINI 8192-TOKEN UU TIEN (FALLBACK GROQ) + PHAN BIEN 5 LANG KINH =====
        short_vid = bool(is_tiktok(vurl) or (0 < dur_sec <= 300 and len(deep_k2_md) < 3500))
        digest_md = build_hierarchical_digest(deep_k2_md, max_chars=52000)
        desc_block = f"TÀI NGUYÊN & CHAPTERS TỪ YOUTUBE DESCRIPTION:\n{desc_hint_str}" if desc_hint_str else ""
        # Dung 8 Key Groq xanh cho Reduce text-only de giam 45% tai Gemini & danh 100% Gemini cho YT_DIRECT Map!
        prefer_groq_red = bool(LIVE_GROQ_KEYS) or (len(LIVE_KEYS) == 0)
        p_a, p_b = build_reduce_prompts_v3(vtitle, ch, pl_title or "", dur_sec, dom_lbl, str(dom.get("blocks") or ""), digest_md, desc_block, short_vid)

        if short_vid:
            on_stage("🧠 Reduce v3 (1-Pass Gọn Sâu)")
            ok_r, raw_red, mod_r = call_gemini_smart([{"text": p_a}], kind="DEEP", max_tokens=8192, prefer_groq=prefer_groq_red, prefer_strong=True)
            if ok_r:
                clean_red, meta_ai = extract_meta_and_clean_md(raw_red)
                md_10 = merge_10_blocks_with_deep_k2(clean_red, deep_k2_md, slice_min)
                if mod_r and mod_r not in used_models:
                    used_models.append(mod_r)
            else:
                md_10 = f"## KHỐI 1: TÓM TẮT NHANH\n- Video: {vtitle} (Kênh: {ch})\n\n## KHỐI 2: BẢN ĐỒ PHÂN TÍCH CHI TIẾT TỪNG MẺ {slice_min} PHÚT\n\n{deep_k2_md}"
                meta_ai = {}
        else:
            on_stage("🧠 Reduce Pass A (Khối 1, 3, 4)")
            ok_a, raw_a, mod_a = call_gemini_smart([{"text": p_a}], kind="DEEP", max_tokens=8192, prefer_groq=prefer_groq_red, prefer_strong=True)
            on_stage("⚖️ Reduce Pass B (Khối 5–10 + Phản Biện)")
            ok_b, raw_b, mod_b = call_gemini_smart([{"text": p_b}], kind="DEEP", max_tokens=8192, prefer_groq=prefer_groq_red, prefer_strong=True)
            meta_ai = {}
            part_a_clean = ""
            if ok_a:
                part_a_clean, meta_ai = extract_meta_and_clean_md(raw_a)
                if mod_a and mod_a not in used_models:
                    used_models.append(mod_a)
            part_b_clean = ""
            if ok_b:
                part_b_clean, meta_b = extract_meta_and_clean_md(raw_b)
                if not meta_ai and meta_b:
                    meta_ai = meta_b
                if mod_b and mod_b not in used_models:
                    used_models.append(mod_b)
            combined_red = "\n\n".join([x for x in (part_a_clean, part_b_clean) if x]).strip()
            if combined_red:
                md_10 = merge_10_blocks_with_deep_k2(combined_red, deep_k2_md, slice_min)
            else:
                md_10 = f"## KHỐI 1: TÓM TẮT NHANH\n- Video: {vtitle} (Kênh: {ch})\n\n## KHỐI 2: BẢN ĐỒ PHÂN TÍCH CHI TIẾT TỪNG MẺ {slice_min} PHÚT\n\n{deep_k2_md}"

        # SURGICAL REPAIR GATE: Neu thieu bat ky Khoi nao (1, 3..10) -> bo sung dung cac Khoi thieu!
        missing_b = find_missing_blocks(md_10)
        if missing_b and len(missing_b) <= 6 and rem_sec() > 380:
            on_stage(f"🩹 Bổ sung Khối thiếu ({','.join(str(x) for x in missing_b)})")
            rep_prompt = "\n".join([
                f"Hồ sơ 10 Khối cho video '{vtitle}' ({dom_lbl}) đang thiếu đúng các khối sau: {', '.join('KHỐI ' + str(x) for x in missing_b)}.",
                f"Khung chuyên ngành: {dom.get('blocks')}",
                "CHỈ viết bổ sung thật SÂU SẮC đúng các khối bị thiếu (bắt đầu mỗi khối bằng `## KHỐI N:`), có mốc [MM:SS] & phản biện thực tế nếu thiếu Khối 8. 100% tiếng Việt, KHÔNG lời chào.",
                "\n=== DỮ LIỆU GỐC ===\n" + digest_md[:24000]
            ])
            ok_rep, txt_rep, _ = call_gemini_smart([{"text": rep_prompt}], kind="DEEP", max_tokens=6144, prefer_groq=prefer_groq_red)
            if ok_rep and len(txt_rep.strip()) > 120:
                clean_rep, _ = extract_meta_and_clean_md(txt_rep)
                md_10 = (md_10 + "\n\n" + clean_rep).strip()

        # #2 CONCRETE-ONLY EVIDENCE GATE: Auto-deepen Pass B once if too generic/thin!
        if not short_vid and not find_missing_blocks(md_10) and rem_sec() > 420:
            ev_ok, ev_why = check_video_evidence_gate(md_10)
            if not ev_ok:
                on_stage(f"🔬 Đào sâu kiểm định ({ev_why})")
                p_ev = p_b + f"\n\n[CẢNH BÁO KIỂM ĐỊNH]: Bản nháp trước bị {ev_why}. BẮT BUỘC bổ sung ví dụ cụ thể có số liệu/câu lệnh/câu thoại, bảng Markdown 2 cột & đủ 5 cặp Active Recall!"
                ok_ev, raw_ev, _ = call_gemini_smart([{"text": p_ev}], kind="DEEP", max_tokens=6144, prefer_groq=prefer_groq_red, prefer_strong=True)
                if ok_ev and len(raw_ev.strip()) > 300:
                    clean_ev, _ = extract_meta_and_clean_md(raw_ev)
                    m5 = re.search(r"(?m)^#{1,3}\s*KHỐI\s*5\b", md_10)
                    if m5:
                        md_10 = (md_10[:m5.start()].strip() + "\n\n" + clean_ev).strip()

        final_missing = find_missing_blocks(md_10)
        blocks_done = 10 - len(final_missing)
        word_cnt = len(md_10.split())
        mod_used = (" + ".join(used_models[:2]) if used_models else "AI") + f" (v3·{blocks_done}/10·{word_cnt}w)"

        on_stage("💾 Lưu hồ sơ vào Drive 5TB")
        sv = call_gas("push10Block", {
            "platform": "TIKTOK" if is_tiktok(vurl) else "YOUTUBE",
            "title": vtitle, "srcUrl": vurl, "channelName": (ch if ch and ch != "YouTube" and ch != "Video" else (yt_rich.get("channelName") or ch)), "channelUrl": str(entry.get("channel_url") or yt_rich.get("channelUrl") or ""), "domainCode": domain_code,
            "playlistTitle": pl_title or str(entry.get("playlist_title") or ""),
            "episodeIdx": ep_idx, "durationSec": dur_sec,
            "densityScore": meta_ai.get("densityScore") or 0,
            "oneLiner": str(meta_ai.get("oneLiner") or "")[:220],
            "techTags": meta_ai.get("tags") if isinstance(meta_ai.get("tags"), list) else [],
            "tagsVi": meta_ai.get("tagsVi") if isinstance(meta_ai.get("tagsVi"), list) else [],
            "tagsEn": meta_ai.get("tagsEn") if isinstance(meta_ai.get("tagsEn"), list) else [],
            "deep3m": True, "depthVer": "v3.1", "wordCount": word_cnt, "blocksComplete": blocks_done,
            "upgradeRecordId": upgrade_rec_id,
            "modelUsed": mod_used, "reportMd": md_10, "transcript": transcript[:110000],
            "driveMediaUrl": drive_mp4_url, "channelId": channel_id,
        }, timeout=75)
        if sv.get("status") == "ok":
            if use_chunk_cp:
                call_gas("clearChunk", {"taskId": task_id, "vid": vid}, timeout=15)
            return "OK", str(sv.get("recordId") or ""), f"OK ({mod_used})"
        return "ERR", "", str(sv.get("message") or "Lỗi lưu Drive")
    finally:
        shutil.rmtree(wdir, ignore_errors=True)




def run_task(task: Dict[str, Any]) -> bool:
    if str(task.get("platform") or "") == "PDF_BOOK":
        from vam_book_engine.book_pipeline import run_pdf_book_task
        return run_pdf_book_task(task, call_gas, set_hb, log, rem_sec, call_gemini_smart, DOMAINS_CFG)
    if str(task.get("platform") or "") == "PDF_BOOK_DIGEST":
        from vam_book_engine.book_pipeline import run_pdf_book_digest_only_task
        return run_pdf_book_digest_only_task(task, call_gas, set_hb, log, rem_sec, call_gemini_smart)
    if str(task.get("platform") or "") == "FORUM_THREAD" or is_forum_url(str(task.get("url") or "")):
        return run_forum_task(task)
    tid, url, dom, save_mp4, ch_id = task["id"], task["url"], task.get("domainCode") or "VIBE_AI", bool(task.get("saveMp4")), task.get("channelId") or ""
    cp = task.get("checkpoint") if isinstance(task.get("checkpoint"), dict) else {}
    done_ids = set(cp.get("doneIds") or [])
    items_map: Dict[str, Dict[str, Any]] = {str(x.get("id")): x for x in (cp.get("items") or []) if isinstance(x, dict) and x.get("id")}
    failed_map: Dict[str, Dict[str, Any]] = {str(x.get("id")): x for x in (cp.get("failedItems") or []) if isinstance(x, dict) and x.get("id") and str(x.get("id")) not in done_ids}

    up_list = cp.get("upgradeList") if isinstance(cp.get("upgradeList"), list) else []
    if up_list:
        pl_title = str(cp.get("courseTitle") or task.get("title") or "Bóc Sâu 3p Cả Khóa")
        pl_ch = str(up_list[0].get("channel") or "YouTube")
        entries = up_list
        set_hb(isBusy=True, activeTaskId=tid, phase=f"🔬 Bóc sâu 3p cả khóa ({len(entries)} tập)...", pct=5, activeSlots=[], pendingPreview=[], recentResults=[])
    else:
        set_hb(isBusy=True, activeTaskId=tid, phase=f"🔍 Đang quét danh sách: {url[:45]}...", pct=5, activeSlots=[], pendingPreview=[], recentResults=[])
        if re.search(r"youtube\.com/watch\?v=[A-Za-z0-9_-]{1,10}(?:&|$)", url, re.I) and "list=" not in url.lower():
            call_gas("updateTask", {"taskId": tid, "status": "ERROR", "stage": "🔒 Link YouTube bị cắt cụt (< 11 ký tự)", "errorMsg": "Link YouTube bị cắt cụt (< 11 ký tự — hãy xóa hoặc dán lại đủ link 11 ký tự)!", "pct": 0})
            return False
        is_pl_url = (str(task.get("platform") or "") == "YOUTUBE_PLAYLIST") or ("list=" in url.lower()) or ("/playlist" in url.lower())
        pl_title, pl_ch, entries = probe_entries(url, max_items=(500 if is_pl_url else 100))
    if not entries:
        call_gas("updateTask", {"taskId": tid, "status": "ERROR", "stage": "Không quét được video nào (timeout/bị chặn)", "errorMsg": "Link trống, playlist bị chặn hoặc quét quá 55s — bấm Sửa để kiểm tra link", "pct": 0})
        return False

    total = len(entries)
    todo: List[Tuple[int, Dict[str, Any]]] = []
    done_cnt = 0
    cp_dur_single = int(cp.get("durationSec") or 0)
    # CHONG TRUNG DA PLAYLIST (v7.3): Soi truoc toan bo videoId da co 10 Khoi trong Kho B3 -> lien ket 0s, 0 chay AI lai!
    existing_vault: Dict[str, Any] = {}
    if not up_list:
        cand_vids = [str(e.get("id") or "") for e in entries if e.get("id") and e["id"] not in done_ids and len(str(e.get("id") or "")) == 11]
        if cand_vids:
            try:
                chk_ex = call_gas("findExistingByVids", {"vids": cand_vids, "requireDeep3m": False}, timeout=25)
                if chk_ex.get("status") == "ok" and isinstance(chk_ex.get("found"), dict):
                    existing_vault = chk_ex["found"]
            except Exception as ex_chk:
                log(f"[DEDUPE WARN] {ex_chk}")

    def _is_perm_err_txt(s: str) -> bool:
        t = str(s or "")
        return bool(t.startswith("🔒") or PERM_LOCKED_RX.search(t))

    perm_locked_ids = {fid for fid, fv in failed_map.items() if _is_perm_err_txt(fv.get("err") or "")}
    to_link_batch: List[Dict[str, Any]] = []
    for idx, e in enumerate(entries, 1):
        if len(entries) == 1 and not e.get("duration") and cp_dur_single > 0:
            e["duration"] = cp_dur_single
        eid = str(e.get("id") or "")
        if eid in done_ids:
            done_cnt += 1
        elif eid in perm_locked_ids:
            # Khong bao gio chay lai video khoa hoi vien / rieng tu / da xoa qua cac phien noi tiep!
            continue
        elif eid in existing_vault and not save_mp4:
            hit = existing_vault[eid]
            rid_ex = str(hit.get("recId") or "")
            done_ids.add(eid)
            failed_map.pop(eid, None)
            items_map[eid] = {"idx": idx, "id": eid, "title": str(e.get("title") or hit.get("title") or "")[:95], "recId": rid_ex, "info": "♻️ Đã có sẵn — liên kết 0s"}
            done_cnt += 1
            to_link_batch.append({"vid": eid, "recId": rid_ex, "idx": idx})
        else:
            todo.append((idx, e))

    if to_link_batch:
        log(f"[CROSS-PLAYLIST DEDUPE] Bo qua {len(to_link_batch)}/{total} video da lam -> lien ket 0s vao '{pl_title[:45]}'!")
        if total > 1:
            try:
                call_gas("linkExistingBatch", {"playlistTitle": pl_title, "channelName": pl_ch, "domainCode": dom, "items": to_link_batch}, timeout=25)
            except Exception as ex_lk:
                log(f"[LINK BATCH WARN] {ex_lk}")

    if pl_ch and pl_ch != "YouTube" and not cp.get("channelName"):
        cp["channelName"] = pl_ch
    first_cu = str((entries[0] or {}).get("channel_url") or "")
    if first_cu and not cp.get("channelUrl"):
        cp["channelUrl"] = first_cu
    err_cnt = len(failed_map)
    locked_cnt = sum(1 for fv in failed_map.values() if _is_perm_err_txt(fv.get("err") or ""))
    quota_err_consec, last_rec_id, last_err_msg = 0, "", ""
    need_chain = False
    quota_break = False
    active_map: Dict[int, Dict[str, Any]] = {}
    recent_res: List[Dict[str, Any]] = [{"idx": it["idx"], "title": (items_map.get(it["vid"], {}).get("title") or it["vid"])[:55], "ok": True, "info": "♻️ Đã làm ở playlist khác — liên kết 0s!", "recId": it["recId"]} for it in to_link_batch[:6]]
    next_ptr = 0

    def sync_board(push_sheet: bool = False) -> None:
        nonlocal err_cnt, locked_cnt
        err_cnt = len(failed_map)
        locked_cnt = sum(1 for fv in failed_map.values() if _is_perm_err_txt(fv.get("err") or ""))
        pct = min(99, max(1 if done_cnt == 0 else 0, int((done_cnt / max(1, total)) * 100)))
        slots = [dict(v) for _, v in sorted(active_map.items())]
        pend = [{"idx": idx2, "title": e2["title"][:55]} for idx2, e2 in todo[next_ptr:next_ptr + 8]]
        real_err_now = max(0, err_cnt - locked_cnt)
        ph = f"⚡ Song song {len(slots)} luồng · Xong {done_cnt}/{total}" + (f" · 🔒 {locked_cnt} khóa" if locked_cnt else "") + (f" · ❌ {real_err_now} lỗi" if real_err_now else "")
        set_hb(isBusy=True, activeTaskId=tid, activeTaskTitle=pl_title[:120], phase=ph, pct=pct, doneItems=done_cnt, totalItems=total, errItems=err_cnt,
               activeSlots=slots, pendingPreview=pend, recentResults=recent_res[:12])
        if push_sheet:
            cp["doneIds"] = list(done_ids)[-600:]
            its_s = sorted(items_map.values(), key=lambda x: int(x.get("idx") or 9999))[:500]
            cp["items"] = ([{"idx": x.get("idx"), "id": x.get("id"), "title": str(x.get("title") or "")[:42], "recId": x.get("recId") or ""} for x in its_s] if len(its_s) > 120 else its_s)
            cp["failedItems"] = sorted(failed_map.values(), key=lambda x: int(x.get("idx") or 9999))[:120]
            if len(json.dumps(cp, ensure_ascii=False)) > 38000:
                cp["items"] = cp["items"][-120:]
            call_gas("updateTask", {
                "taskId": tid, "status": "PROCESSING", "title": pl_title, "stage": ph, "pct": pct,
                "doneItems": done_cnt, "totalItems": total, "checkpoint": cp,
                "resultRecId": last_rec_id, "errorMsg": last_err_msg if err_cnt else ""
            })

    def worker_fn(slot_id: int) -> None:
        nonlocal next_ptr, done_cnt, err_cnt, locked_cnt, quota_err_consec, last_rec_id, last_err_msg, need_chain, quota_break
        while True:
            with TASK_LOCK:
                if quota_break:
                    return
                if rem_sec() < 360:
                    need_chain = True
                    return
                if next_ptr >= len(todo):
                    return
                idx, entry = todo[next_ptr]
                next_ptr += 1
                active_map[slot_id] = {"slot": slot_id, "idx": idx, "total": total, "title": entry["title"][:58], "stage": "🚀 Khởi chạy", "startedAt": int(time.time())}
                sync_board(False)

            def on_stage(st_txt: str) -> None:
                with TASK_LOCK:
                    if slot_id in active_map:
                        active_map[slot_id]["stage"] = st_txt
                    sync_board(False)

            st_res, rec_id, info = process_one_video(entry, str(entry.get("domainCode") or dom), save_mp4, ch_id, on_stage, slot_id=slot_id, ep_idx=int(entry.get("episodeIdx") or idx), pl_title=(str(entry.get("playlistTitle") or "") if up_list else (pl_title if total > 1 else "")), upgrade_rec_id=str(entry.get("recId") or (cp.get("upgradeRecordId") if total == 1 else "") or ""), task_id=tid)
            with TASK_LOCK:
                active_map.pop(slot_id, None)
                if st_res == "OK":
                    quota_err_consec = 0
                    done_ids.add(entry["id"])
                    failed_map.pop(str(entry["id"]), None)
                    items_map[str(entry["id"])] = {"idx": idx, "id": str(entry["id"]), "title": entry["title"][:95], "recId": rec_id, "info": info[:45]}
                    done_cnt += 1
                    last_rec_id = rec_id or last_rec_id
                    recent_res.insert(0, {"idx": idx, "title": entry["title"][:55], "ok": True, "info": info, "recId": rec_id})
                    log(f"[OK {done_cnt}/{total}] #{idx} {entry['title'][:45]} -> {info}")
                elif st_res == "PARTIAL":
                    need_chain = True
                    log(f"[PARTIAL CHUNK] #{idx} {entry['title'][:45]} -> {info}")
                else:
                    # Tu dong xep lai vao cuoi hang 1 lan duy nhat neu la loi tam thoi (503/429/timeout)
                    if not entry.get("_retried") and re.search(r"503|429|timeout|HTTP 5|tạm|chạm hạn mức|thất bại", info, re.I) and rem_sec() > 360:
                        e_retry = dict(entry)
                        e_retry["_retried"] = True
                        todo.append((idx, e_retry))
                        log(f"[AUTO-RETRY QUEUED] #{idx} {entry['title'][:45]} ({info[:55]})")
                    else:
                        is_q429 = bool(re.search(r"HTTP 429|exceeded your current quota|resource_exhausted|hết hạn mức", info, re.I))
                        if is_q429:
                            quota_err_consec += 1
                            if quota_err_consec >= 3 or (total <= 3 and quota_err_consec >= 1):
                                quota_break = True
                                last_err_msg = info
                                log(f"[QUOTA BREAKTIME] Phat hien 429 lien tiep ({quota_err_consec}) -> tam nghi 50p bao ve hang doi!")
                                sync_board(False)
                                return
                        else:
                            quota_err_consec = 0
                        err_cnt += 1
                        if info.startswith("🔒") or PERM_LOCKED_RX.search(info):
                            locked_cnt += 1
                        last_err_msg = info
                        failed_map[str(entry["id"])] = {"idx": idx, "id": str(entry["id"]), "title": entry["title"][:95], "url": entry.get("url") or "", "err": info[:110]}
                        recent_res.insert(0, {"idx": idx, "title": entry["title"][:55], "ok": False, "info": info, "recId": ""})
                        log(f"[ERR #{idx}/{total}] {entry['title'][:45]} -> {info}")
                sync_board(True)

    with TASK_LOCK:
        sync_board(True)

    workers_n = min(PARALLEL_WORKERS, max(1, len(todo)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers_n) as ex:
        futs = [ex.submit(worker_fn, s) for s in range(1, workers_n + 1)]
        concurrent.futures.wait(futs)

    err_cnt = len(failed_map)
    locked_cnt = sum(1 for fv in failed_map.values() if _is_perm_err_txt(fv.get("err") or ""))
    if quota_break:
        resume_ts = int((time.time() + 50 * 60) * 1000)
        cp["resumeAfterMs"] = resume_ts
        t_vn = time.strftime("%H:%M", time.gmtime(time.time() + 50 * 60 + 7 * 3600))
        final_st = "PAUSED_QUOTA"
    else:
        cp.pop("resumeAfterMs", None)
        final_st = "PARTIAL" if need_chain else ("ERROR" if done_cnt == 0 and err_cnt > 0 else "DONE")
    cp["doneIds"] = list(done_ids)[-600:]
    its_f = sorted(items_map.values(), key=lambda x: int(x.get("idx") or 9999))[:500]
    cp["items"] = ([{"idx": x.get("idx"), "id": x.get("id"), "title": str(x.get("title") or "")[:42], "recId": x.get("recId") or ""} for x in its_f] if len(its_f) > 120 else its_f)
    cp["failedItems"] = sorted(failed_map.values(), key=lambda x: int(x.get("idx") or 9999))[:120]
    if len(json.dumps(cp, ensure_ascii=False)) > 38000:
        cp["items"] = cp["items"][-120:]
    real_pct = int((done_cnt / max(1, total)) * 100) if total > 0 else 100
    real_err_cnt = max(0, err_cnt - locked_cnt)
    if quota_break:
        final_pct = min(95, max(5, real_pct))
        final_stage = f"🌙 Nghỉ giải tỏa Quota 50p (tự chạy tiếp lúc {t_vn} · đã giữ {done_cnt}/{total} bài)"
    elif need_chain:
        final_pct = min(95, real_pct)
        final_stage = f"⏳ Bàn giao phiên kế tiếp ({done_cnt}/{total})"
    elif done_cnt == 0 and err_cnt > 0 and locked_cnt == err_cnt:
        final_pct = 0
        final_stage = f"🔒 Khóa hội viên / riêng tư ({locked_cnt}/{total} video — không cần chạy lại)"
    elif err_cnt > 0:
        final_pct = 0 if done_cnt == 0 else min(99, max(5, real_pct))
        final_stage = f"⚠️ Xong {done_cnt}/{total}" + (f" · 🔒 {locked_cnt} khóa" if locked_cnt else "") + (f" · ❌ {real_err_cnt} lỗi" if real_err_cnt else "")
    else:
        final_pct = 100
        final_stage = f"✅ Hoàn tất {done_cnt}/{total}"
    call_gas("updateTask", {
        "taskId": tid, "status": final_st, "title": pl_title,
        "stage": final_stage,
        "pct": final_pct,
        "doneItems": done_cnt, "totalItems": total, "checkpoint": cp,
        "resultRecId": last_rec_id, "errorMsg": last_err_msg if err_cnt else ""
    })
    set_hb(activeSlots=[], pendingPreview=[], recentResults=recent_res[:12])
    if quota_break:
        return "QUOTA_BREAK"
    return need_chain


def trigger_self_chain() -> None:
    """Tu dong noi phien xuyen dem 100% lien hoan (2 luot thu + du phong qua VAM Server)."""
    tok = (os.environ.get("GH_DISPATCH_TOKEN") or "").strip()
    repo = (os.environ.get("GITHUB_REPOSITORY") or "").strip()
    for att in range(3):
        if tok and repo:
            try:
                wf_name = LANE_WORKFLOW_MAP.get(WORKER_LANE, "vam-cloud-worker.yml")
                r = requests.post(
                    f"https://api.github.com/repos/{repo}/actions/workflows/{wf_name}/dispatches",
                    headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
                    json={"ref": "main", "inputs": {"trigger_reason": f"self_chain_{WORKER_LANE.lower()}_{att+1}"}},
                    timeout=20,
                )
                if r.status_code in (200, 201, 204):
                    log(f"[CHAIN] Da kich hoat Lan {WORKER_LANE} ({wf_name}, att={att+1})!")
                    return
            except Exception as e:
                log(f"[CHAIN GH WARN] {e}")
        try:
            res = call_gas("selfChain", {"lane": WORKER_LANE}, timeout=25)
            log(f"[CHAIN VIA VAM SERVER att={att+1}] {res.get('status')} - {res.get('message')}")
            if res.get("status") == "ok":
                return
        except Exception as e2:
            log(f"[CHAIN GAS WARN] {e2}")
        if att < 2:
            time.sleep(5)


def main() -> None:
    global GEMINI_KEYS, GROQ_API_KEY, GROQ_KEYS_RAW, DOMAINS_CFG, COOKIE_PATH, CF_PROXY_URL, CF_PROXY_POOL, POT_ALIVE, STOP_HB
    if not GAS_URL or not SYNC_SECRET:
        log("[ERROR] Thieu VAM_GAS_EXEC_URL hoac VAM_SYNC_SECRET trong GitHub Secrets!")
        sys.exit(1)
    POT_ALIVE = check_pot_alive()
    pool = call_gas("fetchPool")
    if pool.get("status") != "ok":
        em = str(pool.get("message") or "")
        log(f"[ERROR] Khong nap duoc key pool: {em}")
        if "NODE_SECRET" in em:
            log("[HINT] Ban dang dan nham Link /exec cua Gmail phu vao VAM_GAS_EXEC_URL! Hay doi sang Link /exec cua VAM CHINH!")
        sys.exit(1)
    GEMINI_KEYS = pool.get("geminiKeys") or []
    raw_g = list(pool.get("groqKeys") or [])
    for extra_g in (str(pool.get("groqKey") or "").strip(), GROQ_API_KEY):
        if extra_g and extra_g not in raw_g:
            raw_g.append(extra_g)
    GROQ_KEYS_RAW = [x for x in raw_g if x]
    GROQ_API_KEY = GROQ_KEYS_RAW[0] if GROQ_KEYS_RAW else "" 
    DOMAINS_CFG = pool.get("domains") or {}
    cf_p = str(pool.get("cfProxyUrl") or "").strip()
    if cf_p:
        CF_PROXY_URL = cf_p
        CF_PROXY_POOL = [x.strip() for x in re.split(r"[\r\n]+", cf_p) if len(x.strip()) > 8]
    yt_b64 = str(pool.get("ytCookieB64") or "").strip()
    if yt_b64:
        try:
            cp = os.path.join(tempfile.gettempdir(), "vam_yt_cookies.txt")
            Path(cp).write_text(base64.b64decode(yt_b64).decode("utf-8", errors="ignore"), encoding="utf-8")
            COOKIE_PATH = cp
        except Exception:
            pass
    probe_live_keys_and_models()
    log(f"=== VAM CLOUD WORKER v9.5.0 [LANE={WORKER_LANE}] ({PARALLEL_WORKERS} LUONG) | GeminiKeys={len(GEMINI_KEYS)} | Groq={'CO' if GROQ_API_KEY else 'KHONG'} | POT={'ON' if POT_ALIVE else 'OFF'} | Cookie={'CO' if COOKIE_PATH else 'KHONG'} ===")
    threading.Thread(target=hb_loop, daemon=True).start()
    need_chain = False
    quota_hits_run = 0
    try:
        while rem_sec() > 380:
            cl = call_gas("claimNext", {"lane": WORKER_LANE, "includeError": True} if LOCAL_EDGE_MODE else {"lane": WORKER_LANE})
            if cl.get("claimed") and cl.get("task"):
                set_hb(isWarmStandby=False)
                t_cur = cl["task"]
                try:
                    rt_res = run_task(t_cur)
                    if rt_res == "QUOTA_BREAK":
                        quota_hits_run += 1
                        if quota_hits_run >= 2:
                            log("[QUOTA BREAKTIME STOP] 2 tac vu lien tiep cham 429 -> bat Khoa Nghi Lan 50p (khong dot phut GitHub & khong khoa them playlist khac)!")
                            if not LOCAL_EDGE_MODE:
                                call_gas("setLaneQuotaCooldown", {"lane": WORKER_LANE, "minutes": 50, "reason": "18 Gemini Key chạm RPD — tự chạy lại sau 50p"}, timeout=20)
                            break
                        continue
                    quota_hits_run = 0
                    if rt_res:
                        need_chain = True
                        break
                except Exception as ex_t:
                    log(f"[TASK CRASH GUARD] {t_cur.get('id')}: {ex_t}")
                    try:
                        call_gas("updateTask", {"taskId": t_cur.get("id", ""), "status": "ERROR", "stage": "Lỗi ngoại lệ khi xử lý tác vụ", "errorMsg": str(ex_t)[:200], "pct": 0})
                    except Exception:
                        pass
                continue
            if WARM_STANDBY_SEC > 0 and rem_sec() > 400:
                until = time.time() + WARM_STANDBY_SEC
                got_new = False
                while time.time() < until and rem_sec() > 360:
                    set_hb(isBusy=False, isWarmStandby=True, activeTaskId="", phase=f"🔥 Trực nóng ({int(until - time.time())}s) — thêm link sẽ chạy ngay!", pct=100, activeSlots=[])
                    cl2 = call_gas("claimNext", {"lane": WORKER_LANE})
                    if cl2.get("claimed") and cl2.get("task"):
                        set_hb(isWarmStandby=False)
                        t_cur2 = cl2["task"]
                        try:
                            if run_task(t_cur2):
                                need_chain = True
                        except Exception as ex_t2:
                            log(f"[TASK CRASH GUARD] {t_cur2.get('id')}: {ex_t2}")
                            try:
                                call_gas("updateTask", {"taskId": t_cur2.get("id", ""), "status": "ERROR", "stage": "Lỗi ngoại lệ khi xử lý tác vụ", "errorMsg": str(ex_t2)[:200], "pct": 0})
                            except Exception:
                                pass
                        got_new = True
                        break
                    time.sleep(5)
                if not got_new or need_chain:
                    break
            else:
                break
    finally:
        # CHOT AN TOAN XUYEN DEM: Neu thoat vong lap do can gio (<=280s) nhung van con bai PENDING/PARTIAL -> BAT BUOC noi phien!
        if not need_chain and quota_hits_run < 2 and not LOCAL_EDGE_MODE:
            try:
                chk_p = call_gas("hasPending", {"lane": WORKER_LANE}, timeout=20)
                if chk_p.get("hasPending"):
                    need_chain = True
                    log(f"[CHAIN SAFETY] Con {chk_p.get('count', 1)} tac vu PENDING/PARTIAL -> kich hoat noi phien tu dong!")
            except Exception:
                pass
        set_hb(isBusy=False, isWarmStandby=False, activeTaskId="", phase=("⏳ Đang nối phiên xuyên đêm kế tiếp..." if need_chain else "Đã hoàn tất phiên Cloud!"), pct=(95 if need_chain else 100), activeSlots=[])
        STOP_HB = True
        try:
            call_gas("heartbeat", dict(HB_STATE), timeout=15)
        except Exception:
            pass
        if need_chain:
            trigger_self_chain()


if __name__ == "__main__":
    main()
