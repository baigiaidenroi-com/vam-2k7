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


def format_ts(sec: float) -> str:
    s = max(0, int(sec))
    h, m, r = s // 3600, (s % 3600) // 60, s % 60
    return f"{h:02d}:{m:02d}:{r:02d}" if h > 0 else f"{m:02d}:{r:02d}"


def clean_vtt(raw: str) -> str:
    out: List[str] = []
    last, cur_ts = "", ""
    ts_rx = re.compile(r"(\d{2}:\d{2}:\d{2})[.,]\d+\s*-->")
    for line in str(raw or "").splitlines():
        ln = line.strip()
        if not ln or re.match(r"^(WEBVTT|Kind:|Language:|Style:|NOTE)", ln, re.I):
            continue
        m = ts_rx.search(ln)
        if m:
            t = m.group(1)
            cur_ts = t[3:] if t.startswith("00:") else t
            continue
        cl = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", ln).replace("&nbsp;", " ")).strip()
        if not cl or cl.isdigit() or cl == last or (last and cl in last):
            continue
        out.append((f"[{cur_ts}] " if cur_ts else "") + cl)
        last = cl
    return "\n".join(out).strip()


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


def is_tiktok(u: str) -> bool:
    return bool(re.search(r"tiktok\.com", u or "", re.I))


def normalize_probe_url(u: str) -> Tuple[str, str, str]:
    """Chuan hoa link YouTube watch?v=...&list=... & tu va loi thieu dau ? (playlistlist= -> playlist?list=)."""
    raw = re.sub(r"youtube\.com/playlistlist=", "youtube.com/playlist?list=", str(u or "").strip(), flags=re.I)
    raw = re.sub(r"youtube\.com/watchv=", "youtube.com/watch?v=", raw, flags=re.I)
    if not re.search(r"youtube\.com|youtu\.be", raw, re.I):
        return raw, "", ""
    try:
        pu = urlparse(raw)
        qs = parse_qs(pu.query)
        vid = (qs.get("v") or [""])[0].strip()
        lid = (qs.get("list") or [""])[0].strip()
        if not vid and "youtu.be" in (pu.netloc or "").lower():
            vid = pu.path.strip("/").split("/")[0]
        if lid:
            if re.match(r"^(RD|LL|WL)", lid, re.I):
                if vid:
                    return f"https://www.youtube.com/watch?v={vid}", "", f"Mix/Radio ({lid[:8]}) -> video don"
            elif vid and ("/watch" in (pu.path or "").lower() or "youtu.be" in (pu.netloc or "").lower()):
                return f"https://www.youtube.com/playlist?list={lid}", f"https://www.youtube.com/watch?v={vid}", f"Chuan hoa Playlist ({lid[:10]})"
    except Exception:
        pass
    return raw, "", ""


def _parse_yt_probe_json(s: str, fallback_url: str, max_items: int) -> Optional[Tuple[str, str, List[Dict[str, Any]]]]:
    jp = s.find("{")
    if jp < 0:
        return None
    try:
        d = json.loads(s[jp:])
        pl_t = str(d.get("title") or fallback_url)[:140]
        pl_ch = str(d.get("uploader") or d.get("channel") or "YouTube")
        pl_ch_url = str(d.get("uploader_url") or d.get("channel_url") or "")
        if isinstance(d.get("entries"), list) and d["entries"]:
            arr = []
            for i, e in enumerate(d["entries"][:max_items]):
                if not isinstance(e, dict):
                    continue
                vid = str(e.get("id") or "")
                vurl = str(e.get("webpage_url") or e.get("url") or (f"https://www.youtube.com/watch?v={vid}" if vid else ""))
                if not vurl.startswith("http") and vid:
                    vurl = f"https://www.youtube.com/watch?v={vid}"
                vt = str(e.get("title") or f"Video #{i+1}")
                e_ch_url = str(e.get("uploader_url") or e.get("channel_url") or pl_ch_url)
                if not e_ch_url and e.get("channel_id"):
                    e_ch_url = f"https://www.youtube.com/channel/{e.get('channel_id')}"
                if vurl and vt not in ("[Private video]", "[Deleted video]"):
                    arr.append({"id": vid or hashlib.md5(vurl.encode()).hexdigest()[:11], "url": vurl, "title": vt[:150], "channel": str(e.get("uploader") or e.get("channel") or pl_ch), "channel_url": e_ch_url, "duration": int(e.get("duration") or 0), "playlist_title": pl_t})
            if arr:
                return pl_t, pl_ch, arr
        vid = str(d.get("id") or hashlib.md5(fallback_url.encode()).hexdigest()[:11])
        if not pl_ch_url and d.get("channel_id"):
            pl_ch_url = f"https://www.youtube.com/channel/{d.get('channel_id')}"
        return pl_t, pl_ch, [{"id": vid, "url": str(d.get("webpage_url") or fallback_url), "title": pl_t, "channel": pl_ch, "channel_url": pl_ch_url, "duration": int(d.get("duration") or 0), "playlist_title": ""}]
    except Exception:
        return None


def probe_entries(url: str, max_items: int = 40) -> Tuple[str, str, List[Dict[str, Any]]]:
    u = str(url or "").strip()
    if is_tiktok(u):
        is_single = bool(re.search(r"/(?:video|photo)/|vt\.tiktok|vm\.tiktok|/t/", u, re.I))
        mh = re.search(r"tiktok\.com/@([^/?#]+)", u, re.I)
        ch = f"@{mh.group(1)}" if mh else "TikTok"
        for imp in (True, False):
            try:
                cmd = get_ytdlp_cmd() + ["--no-warnings", "--ignore-errors", "--no-check-certificates", "--socket-timeout", "20"]
                if imp:
                    cmd += ["--impersonate", "chrome"]
                if not is_single:
                    cmd += ["--flat-playlist", "--playlist-end", str(max_items)]
                cmd += ["-J", u]
                p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=50)
                s = (p.stdout or "").strip()
                jp = s.find("{")
                if jp >= 0:
                    d = json.loads(s[jp:])
                    if isinstance(d.get("entries"), list) and d["entries"]:
                        arr = []
                        for i, e in enumerate(d["entries"][:max_items]):
                            vid = str(e.get("id") or hashlib.md5(f"{u}_{i}".encode()).hexdigest()[:12])
                            arr.append({"id": vid, "url": str(e.get("webpage_url") or e.get("url") or u), "title": str(e.get("title") or f"TikTok #{i+1}")[:150], "channel": str(e.get("uploader") or ch)})
                        return f"TikTok {ch}", ch, arr
                    vid = str(d.get("id") or hashlib.md5(u.encode()).hexdigest()[:12])
                    return str(d.get("title") or ch)[:150], ch, [{"id": vid, "url": str(d.get("webpage_url") or u), "title": str(d.get("title") or ch)[:150], "channel": ch}]
            except subprocess.TimeoutExpired:
                log(f"[PROBE TIMEOUT] TikTok imp={imp}: {u[:60]}")
            except Exception as ex_tk:
                log(f"[PROBE WARN] TikTok imp={imp}: {str(ex_tk)[:80]}")
        try:
            if is_single:
                r = requests.get("https://www.tikwm.com/api/", params={"url": u, "hd": "1"}, timeout=18)
                d = (r.json().get("data") or {}) if r.status_code == 200 else {}
                vid = str(d.get("id") or hashlib.md5(u.encode()).hexdigest()[:12])
                tit = str(d.get("title") or f"TikTok {ch}")[:150]
                return tit, ch, [{"id": vid, "url": u, "title": tit, "channel": ch, "tikwm_play": str(d.get("play") or "")}]
            elif mh:
                r = requests.get("https://www.tikwm.com/api/user/posts", params={"unique_id": mh.group(1), "count": str(min(33, max_items))}, timeout=20)
                vids = ((r.json().get("data") or {}).get("videos") or []) if r.status_code == 200 else []
                arr = [{"id": str(v.get("video_id") or v.get("id") or i), "url": f"https://www.tiktok.com/@{mh.group(1)}/video/{v.get('video_id') or v.get('id')}", "title": str(v.get("title") or f"TikTok #{i+1}")[:150], "channel": ch, "tikwm_play": str(v.get("play") or "")} for i, v in enumerate(vids[:max_items])]
                if arr:
                    return f"TikTok {ch}", ch, arr
        except Exception:
            pass
        return f"TikTok {ch}", ch, ([{"id": hashlib.md5(u.encode()).hexdigest()[:12], "url": u, "title": f"TikTok {ch}", "channel": ch}] if is_single else [])

    probe_u, fb_single, norm_note = normalize_probe_url(u)
    if norm_note:
        log(f"[PROBE NORM] {norm_note}: {probe_u[:75]}")

    yt_extra = []
    if HAS_DENO:
        yt_extra += ["--js-runtimes", "deno", "--remote-components", "ejs:github"]
    if POT_ALIVE and not LOCAL_EDGE_MODE:
        yt_extra += ["--extractor-args", f"youtubepot-bgutilhttp:base_url={POT_URL}"]
    try:
        cmd = get_ytdlp_cmd() + ["--no-warnings", "--ignore-errors", "--flat-playlist", "--playlist-end", str(max_items), "-J", "--socket-timeout", "20"] + yt_extra + [probe_u]
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=(95 if max_items > 60 else 55))
        parsed = _parse_yt_probe_json((p.stdout or "").strip(), probe_u, max_items)
        if parsed and parsed[2]:
            return parsed
    except subprocess.TimeoutExpired:
        log(f"[PROBE TIMEOUT 55s] Quet danh sach qua han: {probe_u[:75]}")
    except Exception as ex_yt:
        log(f"[PROBE ERR] {str(ex_yt)[:100]}")

    if fb_single:
        log(f"[PROBE FALLBACK] Chuyen sang quet video don: {fb_single}")
        try:
            cmd2 = get_ytdlp_cmd() + ["--no-warnings", "--ignore-errors", "--no-playlist", "-J", "--socket-timeout", "18"] + yt_extra + [fb_single]
            p2 = subprocess.run(cmd2, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=35)
            parsed2 = _parse_yt_probe_json((p2.stdout or "").strip(), fb_single, 1)
            if parsed2 and parsed2[2]:
                return parsed2
        except Exception as ex_fb:
            log(f"[PROBE FALLBACK WARN] {str(ex_fb)[:80]}")

    m_vid = re.search(r"(?:v=|youtu\.be/|/shorts/|/embed/)([A-Za-z0-9_\-]{11})", fb_single or u)
    if m_vid and ("list=" not in probe_u.lower() or bool(fb_single)):
        vid1 = m_vid.group(1)
        clean_single = f"https://www.youtube.com/watch?v={vid1}"
        o_tit, o_ch = f"YouTube ({vid1})", "YouTube"
        try:
            ro = requests.get("https://www.youtube.com/oembed", params={"url": clean_single, "format": "json"}, timeout=10)
            if ro.status_code == 200:
                od = ro.json() or {}
                o_tit = str(od.get("title") or o_tit)[:150]
                o_ch = str(od.get("author_name") or o_ch)[:80]
        except Exception:
            pass
        return o_tit, o_ch, [{"id": vid1, "url": clean_single, "title": o_tit, "channel": o_ch, "duration": 0, "playlist_title": ""}]

    return u[:80], "YouTube", []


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


def fetch_yt_transcript_fast(vid: str) -> str:
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
        api = YouTubeTranscriptApi()
        if hasattr(api, "list"):
            tl = api.list(vid)
            picked = None
            for lang in ("vi", "vi-VN", "en", "en-US"):
                try:
                    picked = tl.find_transcript([lang])
                    break
                except Exception:
                    pass
            if not picked:
                picked = next(iter(tl), None)
            if picked:
                segs = picked.fetch()
                return "\n".join(f"[{format_ts(float(getattr(s, 'start', 0)))}] {str(getattr(s, 'text', '')).strip()}" for s in segs if str(getattr(s, "text", "")).strip())
        elif hasattr(YouTubeTranscriptApi, "get_transcript"):
            segs = YouTubeTranscriptApi.get_transcript(vid, languages=["vi", "vi-VN", "en", "en-US"])
            return "\n".join(f"[{format_ts(float(s.get('start') or 0))}] {str(s.get('text') or '').strip()}" for s in segs if str(s.get("text") or "").strip())
    except Exception:
        pass
    return ""



def _download_yt_caption_tracks(tracks: List[Dict[str, Any]]) -> str:
    if not tracks:
        return ""
    def track_rank(tr):
        lc = str(tr.get("languageCode") or "").lower()
        is_asr = str(tr.get("kind") or "") == "asr"
        if lc.startswith("vi") and not is_asr: return 0
        if lc.startswith("vi"): return 1
        if lc.startswith("en") and not is_asr: return 2
        if lc.startswith("en"): return 3
        return 4
    tracks = sorted(tracks, key=track_rank)
    for tr in tracks[:2]:
        base_u = str(tr.get("baseUrl") or "").strip()
        if not base_u:
            continue
        sep = "&" if "?" in base_u else "?"
        for cand_u in (base_u + sep + "fmt=json3", base_u, base_u + sep + "fmt=srv3"):
            try:
                rc = requests.get(cand_u, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}, timeout=14)
                if rc.status_code != 200 or not rc.text.strip():
                    continue
                raw_c = rc.text.strip()
                lines: List[str] = []
                last_sec = -99
                def _add_seg(sec_v: int, txt_v: str) -> None:
                    nonlocal last_sec
                    t_c = html.unescape(re.sub(r"<[^>]+>", " ", txt_v)).replace("\n", " ")
                    t_c = re.sub(r"\s+", " ", t_c).strip()
                    if not t_c:
                        return
                    if sec_v - last_sec >= 20 or not lines:
                        lines.append(f"[{format_ts(sec_v)}] {t_c}")
                        last_sec = sec_v
                    else:
                        lines[-1] = lines[-1] + " " + t_c
                if raw_c.startswith("{"):
                    for ev in ((rc.json() or {}).get("events") or []):
                        segs = ev.get("segs") or []
                        _add_seg(int(int(ev.get("tStartMs") or 0) // 1000), "".join(str(s.get("utf8") or "") for s in segs))
                else:
                    for m_x in re.finditer(r'<text[^>]*start="([\d.]+)"[^>]*>([\s\S]*?)</text>', raw_c, re.I):
                        _add_seg(int(float(m_x.group(1) or 0)), m_x.group(2))
                    if not lines:
                        for m_p in re.finditer(r'<p[^>]*t="(\d+)"[^>]*>([\s\S]*?)</p>', raw_c, re.I):
                            _add_seg(int(int(m_p.group(1) or 0) // 1000), m_p.group(2))
                out = "\n".join(lines).strip()
                if len(out.split()) >= 25:
                    return out
            except Exception:
                continue
    return ""


def fetch_yt_innertube_captions(vid: str) -> str:
    """Tang phu de 0.5 da client (ANDROID_VR -> IOS -> ANDROID 20 -> TVHTML5_EMBED -> Watch HTML): diet bot-check IP Cloud!"""
    if not vid or len(vid) != 11:
        return ""
    clients = [
        ("ANDROID_VR", "1.60.19", {"androidSdkVersion": 32, "deviceMake": "Oculus", "deviceModel": "Quest 3", "osName": "Android", "osVersion": "12L"}, "com.google.android.apps.youtube.vr.oculus/1.60.19 (Linux; U; Android 12L; eureka-user Build/SQ3A.220605.009.A1) gzip"),
        ("IOS", "20.10.4", {"deviceMake": "Apple", "deviceModel": "iPhone16,2", "osName": "iPhone", "osVersion": "18.3.2.22D82"}, "com.google.ios.youtube/20.10.4 (iPhone16,2; U; CPU iOS 18_3_2 like Mac OS X;)"),
        ("ANDROID", "20.10.38", {"androidSdkVersion": 34}, "com.google.android.youtube/20.10.38 (Linux; U; Android 14) gzip"),
        ("TVHTML5_SIMPLY_EMBEDDED_PLAYER", "2.0", {}, "Mozilla/5.0 (SMART-TV; Linux; Tizen 6.5) AppleWebKit/537.36"),
    ]
    for cname, cver, extra_c, ua in clients:
        try:
            ctx_c = {"clientName": cname, "clientVersion": cver, "hl": "vi", "gl": "VN"}
            ctx_c.update(extra_c)
            payload: Dict[str, Any] = {"videoId": vid, "context": {"client": ctx_c}}
            if "EMBEDDED" in cname:
                payload["context"]["thirdParty"] = {"embedUrl": "https://www.youtube.com/"}
            r = requests.post(
                "https://www.youtube.com/youtubei/v1/player?prettyPrint=false",
                headers={"Content-Type": "application/json", "User-Agent": ua},
                json=payload,
                timeout=12,
            )
            if r.status_code != 200:
                continue
            data = r.json() or {}
            tracks = (((data.get("captions") or {}).get("playerCaptionsTracklistRenderer") or {}).get("captionTracks")) or []
            out = _download_yt_caption_tracks(tracks)
            if out:
                log(f"[INNERTUBE OK] {vid} via {cname} ({len(out.split())} words)")
                return out
        except Exception:
            continue
    # Du phong cuoi: boc truc tiep captionTracks tu HTML trang watch
    try:
        rw = requests.get(
            f"https://www.youtube.com/watch?v={vid}",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36", "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.8"},
            cookies={"CONSENT": "YES+cb.20240101-01-p0.en+FX+999"},
            timeout=12,
        )
        def _extract_tracks_bal(ht: str) -> List[Dict[str, Any]]:
            ix = ht.find('"captionTracks":[')
            if ix < 0:
                return []
            s0 = ht.find('[', ix)
            dep, in_s, esc = 0, False, False
            for pos in range(s0, min(len(ht), s0 + 45000)):
                ch = ht[pos]
                if esc:
                    esc = False; continue
                if ch == '\\':
                    esc = True; continue
                if ch == '"':
                    in_s = not in_s; continue
                if not in_s:
                    if ch == '[': dep += 1
                    elif ch == ']':
                        dep -= 1
                        if dep == 0:
                            try: return json.loads(ht[s0:pos + 1])
                            except Exception: return []
            return []
        if rw.status_code == 200 and '"captionTracks":[' in rw.text:
            tr_list = _extract_tracks_bal(rw.text)
            if tr_list:
                out_h = _download_yt_caption_tracks(tr_list)
                if out_h:
                    log(f"[HTML CAPTIONS OK] {vid} ({len(out_h.split())} words)")
                    return out_h
    except Exception:
        pass
    # Tang 2: Dung Cloudflare Worker Proxy (ne IP Azure GitHub Actions!)
    if CF_PROXY_POOL:
        for p_raw in CF_PROXY_POOL[:3]:
            try:
                sep_p = "&" if "?" in p_raw else "?"
                pw_u = f"{p_raw}{sep_p}url={urllib.parse.quote(f'https://www.youtube.com/watch?v={vid}', safe='')}"
                rcf = requests.get(pw_u, timeout=14)
                if rcf.status_code == 200 and '"captionTracks":[' in rcf.text:
                    tr_cf = _extract_tracks_bal(rcf.text)
                    if tr_cf:
                        out_cf = _download_yt_caption_tracks(tr_cf)
                        if out_cf:
                            log(f"[CF-PROXY CAPTIONS OK] {vid} ({len(out_cf.split())} words)")
                            return out_cf
            except Exception:
                continue
    # Tang 3: Google Apps Script Caption Relay (chay tren IP Google -> 0 bot-check, doc duoc ca video UNLISTED!)
    if GAS_URL and SYNC_SECRET and not LOCAL_EDGE_MODE:
        try:
            rg_cap = call_gas("fetchYtCaptions", {"vid": vid}, timeout=24)
            tr_g = str(rg_cap.get("transcript") or "").strip() if rg_cap.get("status") == "ok" and rg_cap.get("found") else ""
            if len(tr_g.split()) >= 25:
                log(f"[GAS-RELAY CAPTIONS OK] {vid} ({len(tr_g.split())} words, lang={rg_cap.get('lang', '')}) -> Groq 8-Key ready!")
                return tr_g
        except Exception:
            pass
    return ""


def fetch_yt_rich_meta_html(vid: str) -> Dict[str, Any]:
    """Doc truc tiep lengthSeconds, shortDescription, chapters & link tai nguyen sach tu YouTube Watch HTML (~0.4s)."""
    out: Dict[str, Any] = {"duration": 0, "description": "", "chapters": [], "links": [], "channelName": "", "channelUrl": ""}
    if not vid or len(vid) != 11:
        return out
    try:
        r = requests.get(
            f"https://www.youtube.com/watch?v={vid}",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36", "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.8"},
            cookies={"CONSENT": "YES+cb.20240101-01-p0.en+FX+999"},
            timeout=12,
        )
        if r.status_code != 200 or not r.text:
            return out
        html = r.text
        m_au = re.search(r'"ownerChannelName"\s*:\s*"([^"]{2,90})"', html) or re.search(r'"author"\s*:\s*"([^"]{2,90})"', html)
        if m_au: out["channelName"] = m_au.group(1).strip()
        m_cu = re.search(r'"ownerProfileUrl"\s*:\s*"(https?://[^"]+)"', html)
        if m_cu: out["channelUrl"] = m_cu.group(1).replace("\\/", "/").strip()
        else:
            m_cid = re.search(r'"channelId"\s*:\s*"(UC[a-zA-Z0-9_-]{18,30})"', html)
            if m_cid: out["channelUrl"] = f"https://www.youtube.com/channel/{m_cid.group(1)}"
        m1 = re.search(r'"lengthSeconds"\s*:\s*"(\d+)"', html)
        if m1 and int(m1.group(1)) > 0:
            out["duration"] = int(m1.group(1))
        else:
            m2 = re.search(r'"approxDurationMs"\s*:\s*"(\d+)"', html)
            if m2 and int(m2.group(1)) > 1000:
                out["duration"] = int(int(m2.group(1)) // 1000)
        m_desc = re.search(r'"shortDescription"\s*:\s*"((?:\\.|[^"\\])*)"', html)
        if m_desc:
            try:
                desc = json.loads('"' + m_desc.group(1) + '"')
            except Exception:
                desc = m_desc.group(1).replace("\\n", "\n")
            out["description"] = desc[:4500]
            chaps = []
            for ln in desc.splitlines():
                mc = re.match(r"^\s*(?:\[)?(\d{1,2}:\d{2}(?::\d{2})?)(?:\])?\s*[\-–—:|]?\s*(.{3,90})$", ln.strip())
                if mc:
                    chaps.append(f"[{mc.group(1)}] {mc.group(2).strip()}")
            out["chapters"] = chaps[:30]
            junk_rx = re.compile(r"facebook\.com/sharer|twitter\.com/intent|instagram\.com|tiktok\.com/@|youtube\.com/channel|youtube\.com/@|youtu\.be/|discord\.gg|t\.me/|zalo\.me|bit\.ly|amzn\.to|shopee\.|lazada\.|patreon\.com|buymeacoffee", re.I)
            seen_u = set()
            for u in re.findall(r"https?://[^\s\)\]\x22\x27<>]+", desc):
                cu = u.rstrip(".,;:!?)")
                if len(cu) > 12 and not junk_rx.search(cu) and cu.lower() not in seen_u:
                    seen_u.add(cu.lower())
                    out["links"].append(cu)
                    if len(out["links"]) >= 18:
                        break
    except Exception:
        pass
    return out


def fetch_yt_duration_html(vid: str) -> int:
    return int(fetch_yt_rich_meta_html(vid).get("duration") or 0)


def clean_transcript_for_ai(raw_tr: str) -> str:
    """Loc cau dem vo nghia & chuan hoa trang thai ngat dong de tang mat do tri thuc that +25%."""
    s = str(raw_tr or "").strip()
    if not s:
        return ""
    out_lines: List[str] = []
    for ln in s.splitlines():
        t = re.sub(r"\s+", " ", ln).strip()
        if not t:
            continue
        t = re.sub(r"\b(?:ừm|ờm|à thì|kiểu như là|thì gọi là|uh+|um+|you know|like,)\b", "", t, flags=re.I)
        t = re.sub(r"\s{2,}", " ", t).strip()
        if len(t) >= 3:
            out_lines.append(t)
    return "\n".join(out_lines)


def probe_yt_duration_fallback(vurl: str) -> int:
    try:
        cmd = get_ytdlp_cmd() + ["--no-warnings", "--print", "duration", "--skip-download", "--socket-timeout", "12", vurl]
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=18)
        s = (p.stdout or "").strip().splitlines()
        if s and re.match(r"^\d+(\.\d+)?$", s[-1].strip()):
            return int(float(s[-1].strip()))
    except Exception:
        pass
    return 0


def parse_ts_to_sec(ts_str: str) -> int:
    pts = [int(x) for x in str(ts_str or "").split(":") if x.isdigit()]
    if len(pts) == 3:
        return pts[0] * 3600 + pts[1] * 60 + pts[2]
    if len(pts) == 2:
        return pts[0] * 60 + pts[1]
    return 0


def estimate_transcript_duration(transcript: str) -> int:
    mx = 0
    for m in re.finditer(r"\[(\d{1,2}:\d{2}(?::\d{2})?)\]", transcript or ""):
        s = parse_ts_to_sec(m.group(1))
        if s > mx:
            mx = s
    return mx


def build_adaptive_windows(duration_sec: int) -> Tuple[List[Tuple[int, int]], int]:
    """Zero-Omission v2.5: <=9p -> 2p/lat; >9p -> cua so 9 phut (540s, overlap 15s) = dung 3 lat x 3 phut!"""
    d = max(0, int(duration_sec or 0))
    if d <= 0:
        return [], 3
    if d <= 540:
        return [(0, d)], 2
    win_len, overlap, max_wins = 540, 15, 20  # 9 phut/cua so = 3 lat x 3 phut, toi da 3 gio!
    wins: List[Tuple[int, int]] = []
    cur = 0
    while cur < d and len(wins) < max_wins:
        end_s = min(d, cur + win_len)
        wins.append((cur, end_s))
        if end_s >= d:
            break
        cur = end_s - overlap
    return wins, 3


def slice_transcript_window(transcript: str, start_s: int, end_s: int, win_idx: int, total_wins: int) -> str:
    if total_wins <= 1 or end_s <= 0:
        return transcript[:28000]
    lines = (transcript or "").splitlines()
    picked: List[str] = []
    has_ts = False
    cur_t = 0
    for ln in lines:
        m = re.search(r"\[(\d{1,2}:\d{2}(?::\d{2})?)\]", ln)
        if m:
            has_ts = True
            cur_t = parse_ts_to_sec(m.group(1))
        if has_ts and start_s <= cur_t <= end_s:
            picked.append(ln)
    if len(picked) >= 4:
        return "\n".join(picked)[:24000]
    step = max(1, len(transcript) // total_wins)
    lo = max(0, win_idx * step - 400)
    hi = len(transcript) if win_idx == total_wins - 1 else min(len(transcript), (win_idx + 1) * step + 400)
    return transcript[lo:hi][:24000]


MAP_DOMAIN_LENSES: Dict[str, str] = {
    "VIBE_AI": "Chú trọng: Kiến trúc hệ thống, Tech Stack (0đ vs trả phí), nguyên văn câu lệnh CLI/Terminal/Prompt/Code, endpoint API, giới hạn Quota/RPM/RAM & cách né lỗi.",
    "EDU_LANG": "Chú trọng: Quy tắc ngữ âm/IPA/trọng âm/ngữ pháp, bảng từ vựng & cấu trúc câu, ngoại lệ và lỗi học sinh Việt Nam hay sai, hoạt động/trò chơi lớp học & câu hỏi khảo bài.",
    "PARENTING": "Chú trọng: Độ tuổi/mốc phát triển, thao tác can thiệp/kích âm/dạy con từng bước cụ thể, NGUYÊN VĂN câu thoại mẫu (Nên nói vs Tránh nói), học liệu/đồ chơi cần dùng & dấu hiệu cảnh báo.",
    "MEDICAL": "Chú trọng: Tiêu chuẩn chẩn đoán, phân độ/thang điểm, cận lâm sàng đặc hiệu, phác đồ xử trí & liều ưu tiên, CỜ ĐỎ (Red Flags) và Chống chỉ định tuyệt đối.",
    "MARKETING": "Chú trọng: Tâm lý nỗi đau khách hàng, nguyên văn Hook 3 giây mở đầu, cấu trúc kịch bản giữ chân, phễu chuyển đổi/CTA & số liệu KPI đo lường thật.",
    "GENERAL": "Chú trọng: Mô hình tư duy/Framework gốc, cơ chế nhân quả sâu, case study định lượng có số liệu & góc nhìn phản biện thực tế."
}


def is_map_window_shallow(txt: str, start_s: int, end_s: int, slice_min: int = 3) -> bool:
    """Deep Quality Gate v3.0: kiem dinh do day & du so lat 3 phut (cho phep bo qua doan Intro/Quang cao hop le!)."""
    s = str(txt or "").strip()
    dur = max(0, end_s - start_s)
    has_filler_skip = bool(re.search(r"⏭️|intro|quảng cáo tài trợ|không có tri thức lõi", s, re.I))
    min_chars = (520 if has_filler_skip else 850) if dur >= 360 else (260 if has_filler_skip else 420)
    if len(s) < min_chars:
        return True
    if dur >= 300:
        expected_buckets = max(2, min(3, round(dur / max(120, slice_min * 60))))
        bucket_hits = len(re.findall(r"(?:###\s*\[?|\[\s*)\d{1,2}:\d{2}(?::\d{2})?\s*[\-–—]\s*\d{1,2}:\d{2}", s))
        if bucket_hits < expected_buckets:
            ts_lines = set(re.findall(r"\b\d{1,2}:\d{2}\b", s))
            if len(ts_lines) < expected_buckets + 1:
                return True
    return False


def build_map_3m_prompt(vtitle: str, ch: str, dom_lbl: str, start_s: int, end_s: int, slice_min: int, win_idx: int, total_wins: int, is_yt_direct: bool, reinforce: bool = False, domain_code: str = "VIBE_AI", prev_tail: str = "", desc_hint: str = "") -> str:
    rng = f"{format_ts(start_s)} đến {format_ts(end_s)}" if end_s > 0 else "toàn bộ video"
    step_s = slice_min * 60
    sample_slots = []
    if end_s > start_s:
        c = start_s
        while c < end_s and len(sample_slots) < 5:
            nx = min(end_s, c + step_s)
            sample_slots.append(f"[{format_ts(c)} - {format_ts(nx)}]")
            c = nx
    slot_hint = ", ".join(sample_slots) if sample_slots else f"[{format_ts(start_s)} - {format_ts(start_s + step_s)}]"
    lens = MAP_DOMAIN_LENSES.get(domain_code) or MAP_DOMAIN_LENSES["GENERAL"]
    extra_warn = "⚠️ LẦN TRƯỚC QUÁ SƠ SÀI! BẮT BUỘC đào sâu tối đa (150–250 từ cho mỗi lát 3 phút có nội dung thật), viết thành tài liệu thực chiến độc lập, KHÔNG tóm tắt kiểu cưỡi ngựa xem hoa!" if reinforce else ""
    handover_txt = f"NGỮ CẢNH BÀN GIAO TỪ ĐOẠN TRƯỚC (để giữ liền mạch, không lặp lại): {prev_tail}" if prev_tail else ""
    desc_txt = f"THÔNG TIN MÔ TẢ / CHAPTERS GỐC TỪ YOUTUBE (dùng để ghi chuẩn tên riêng/URL): {desc_hint[:900]}" if desc_hint else ""
    return "\n".join([x for x in [
        f"Bạn là Chuyên gia Bóc Tách Tri Thức Pháp Y (FORENSIC ZERO-OMISSION v3.0). Phân tích SIÊU SÂU TỪNG MẺ {slice_min} PHÚT của đoạn video từ {rng} (Cửa sổ {win_idx + 1}/{total_wins}).",
        f'TIÊU ĐỀ: "{vtitle}" | KÊNH: {ch} | LĨNH VỰC: {dom_lbl}',
        f"LĂNG KÍNH CHUYÊN NGÀNH BẮT BUỘC: {lens}",
        handover_txt,
        desc_txt,
        extra_warn,
        f"HỢP ĐỒNG CẤU TRÚC — CHIA ĐỦ CÁC MỐC LIÊN TIẾP: {slot_hint}",
        "LUẬT CẤM TUYỆT ĐỐI (ZERO META-NARRATION): Cấm viết câu tường thuật rỗng kiểu 'tác giả giải thích rất rõ / chia sẻ nhiều mẹo hay'. Hãy viết TRỰC TIẾP tri thức đó ra giấy để người đọc không cần xem lại video vẫn làm theo được ngay!",
        "Nếu 1 lát chỉ là Intro/Chào hỏi/Quảng cáo tài trợ không có tri thức -> ghi đúng 1 dòng: `### [MM:SS - MM:SS] ⏭️ Intro / Quảng cáo tài trợ — không có tri thức lõi mới` (TUYỆT ĐỐI không bịa chữ).",
        "Với MỖI lát có tri thức thật (tiêu đề dạng `### [MM:SS - MM:SS] Tiêu đề hành động cụ thể`), BẮT BUỘC ghi đủ 5 gạch đầu dòng sâu sắc:",
        "- **① Bản chất & Cơ chế (WHY & HOW):** Bài toán gốc, luồng vận hành Đầu vào -> Xử lý -> Đầu ra, và TẠI SAO chọn cách này thay vì cách khác.",
        "- **② Dữ liệu cứng & Nguyên văn:** Ghi nguyên văn tên công cụ, thư viện, lệnh CLI/Prompt/Code, thông số định lượng ($, %, RAM, độ tuổi, liều lượng), URL thật, hoặc nguyên văn câu thoại mẫu (Nên nói vs Tránh nói).",
        "- **③ Quy trình thao tác / Case thực chiến:** Các bước 1 -> 2 -> 3 hoặc ví dụ minh họa cụ thể kèm kết quả thực tế.",
        "- **④ 💡 Mẹo tối ưu & ⚠️ Bẫy tác giả cảnh báo:** Thủ thuật tiết kiệm thời gian/chi phí và lỗi sai tác giả lưu ý.",
        "- **⑤ 🔍 Dấu vết Phản biện tại chỗ:** 1 dòng chỉ thẳng điều kiện ẩn, chi phí ẩn, thiên kiến hoặc giới hạn thực tế (VD: cần gói Pro trả phí, chỉ hợp máy mạnh/môi trường Mỹ, thiếu đối chứng...).",
        "Ngôn ngữ: 100% tiếng Việt có dấu (giữ nguyên thuật ngữ/lệnh tiếng Anh), KHÔNG lời chào." + (" Chỉ đọc đúng đoạn video đính kèm." if is_yt_direct else "")
    ] if x])


def build_hierarchical_digest(deep_k2_md: str, max_chars: int = 52000) -> str:
    """Neu video 2-3 gio khien Map vuot max_chars -> nen deu moi lat thay vi chat cut phan cuoi video!"""
    s = str(deep_k2_md or "").strip()
    if len(s) <= max_chars:
        return s
    blocks = re.split(r"(?m)(?=^###\s*\[)", s)
    blocks = [b.strip() for b in blocks if b.strip()]
    if len(blocks) <= 1:
        return s[:max_chars]
    per_b = max(350, (max_chars - 500) // len(blocks))
    return "\n\n".join(b[:per_b] for b in blocks)[:max_chars]


def extract_meta_and_clean_md(raw_md: str) -> Tuple[str, Dict[str, Any]]:
    meta: Dict[str, Any] = {}
    txt = str(raw_md or "").strip()
    m = re.search(r"<VAM_META_JSON>\s*(\{[\s\S]*?\})\s*</VAM_META_JSON>", txt, re.I)
    if not m:
        m = re.search(r'```json\s*(\{\s*"densityScore"[\s\S]*?\})\s*```', txt, re.I)
    if m:
        try:
            meta = json.loads(m.group(1))
        except Exception:
            meta = {}
        txt = (txt[:m.start()] + txt[m.end():]).strip()
    return txt, meta


def merge_10_blocks_with_deep_k2(reduce_md: str, deep_k2: str, slice_min: int) -> str:
    """Ghep chuan xac: KHOI 1 + KHOI 2 SIEU CHI TIET TUNG 3 PHUT (Forensic v3.0) + KHOI 3..10."""
    k2_block = f"## KHỐI 2: BẢN ĐỒ PHÂN TÍCH PHÁP Y TỪNG MẺ {slice_min} PHÚT (ZERO-OMISSION v3.0)\n\n{deep_k2.strip()}"
    txt = str(reduce_md or "").strip()
    m3 = re.search(r"(?m)^#{1,3}\s*KHỐI\s*3\b", txt)
    if m3:
        part1 = re.sub(r"(?ms)^#{1,3}\s*KHỐI\s*2\b.*$", "", txt[:m3.start()].strip()).strip()
        part3 = txt[m3.start():].strip()
        return f"{part1}\n\n{k2_block}\n\n{part3}".strip()
    return f"{txt}\n\n{k2_block}".strip()


def find_missing_blocks(md_text: str) -> List[int]:
    present = set(int(m.group(1)) for m in re.finditer(r"(?m)^#{1,3}\s*KHỐI\s*(\d{1,2})\b", md_text or ""))
    return [n for n in (1, 3, 4, 5, 6, 7, 8, 9, 10) if n not in present]


def detect_video_adaptive_rule(vtitle: str, dom_lbl: str, digest_md: str) -> str:
    """#9 Adaptive Template for Videos: Match output style to true video genre."""
    blob = (vtitle + " " + dom_lbl + " " + digest_md[:1800]).lower()
    if re.search(r"ipa|tiếng anh|ngữ âm|phát âm|ielts|english|grammar|từ vựng", blob):
        return "KHUNG NGÔN NGỮ: Giữ 100% câu ví dụ tiếng Anh, phiên âm IPA (/.../) & bảng so sánh lỗi học sinh hay sai chuẩn dán MS Word."
    if re.search(r"nuôi con|song ngữ|giáo dục sớm|bật âm|mầm non|chậm nói|trẻ", blob):
        return "KHUNG NUÔI DẠY CON: Bắt buộc nêu rõ độ tuổi áp dụng, lịch thực hành từng ngày & kịch bản câu thoại mẫu ('Nên nói' vs 'Tránh nói')."
    if re.search(r"claude|gemini|vibe|code|github|cursor|prompt|n8n|api|app|automation|ai agent", blob):
        return "KHUNG CÔNG NGHỆ/VIBE CODE: Trích nguyên văn câu lệnh, prompt, tech stack (0đ vs trả phí), kiến trúc luồng dữ liệu & điểm gãy rate limit."
    return "KHUNG THỰC HÀNH CHUYÊN SÂU: Chú trọng số liệu thật, quy trình Nếu–Thì, case study cụ thể & phản biện sắc bén cho bối cảnh Việt Nam."


def check_video_evidence_gate(md_text: str) -> Tuple[bool, str]:
    """#2 Concrete-Only Evidence Gate for 10-Block Videos."""
    txt = str(md_text or "").strip()
    if len(txt.split()) < 650:
        return False, "mong_duoi_650_tu"
    if not re.search(r"\|.+\|.+\||Nếu.{3,80}thì|```|Nên nói", txt, re.I):
        return False, "thieu_bang_hoac_SOP_cu_the"
    if len(re.findall(r"(?:Câu\s*\d+|Hỏi\s*:|Bẫy|Đáp\s*:|\*\*Hỏi)", txt, re.I)) < 3:
        return False, "thieu_Active_Recall_Khoi_10"
    return True, "ok"


def build_reduce_prompts_v3(vtitle: str, ch: str, pl_title: str, dur_sec: int, dom_lbl: str, dom_blocks: str, digest_md: str, desc_block: str, short_mode: bool) -> Tuple[str, str]:
    hdr = f'TIÊU ĐỀ: "{vtitle}" | KÊNH: {ch} | KHÓA/PLAYLIST: {pl_title or "Video lẻ"} | THỜI LƯỢNG: {format_ts(dur_sec) if dur_sec else "N/A"} | LĨNH VỰC: {dom_lbl}'
    adapt_rule = detect_video_adaptive_rule(vtitle, dom_lbl, digest_md)
    fmt_strict = (
        "LUẬT ĐỊNH DẠNG BẮT BUỘC (KHÔNG ĐƯỢC VI PHẠM): "
        "(a) Mỗi hàng bảng Markdown BẮT BUỘC xuống dòng riêng (`\n`), tuyệt đối KHÔNG viết bảng trên 1 dòng; "
        "(b) CẤM TUYỆT ĐỐI tự bịa URL giả/placeholder (như example.com, trello.com/b/xxxxxx, your-link) — chỉ ghi URL thật từ nguồn, không có link thì chỉ ghi tên công cụ; "
        "(c) Khối code/prompt nhiều dòng đặt trong fenced block ```ngon_ngu ... ``` xuống dòng đàng hoàng."
    )
    critique_5_lenses = (
        "RIÊNG PHẦN PHẢN BIỆN & GIỚI HẠN ẨN (tích hợp sâu vào Khối 8 hoặc mục Phản Biện chuyên sâu): "
        "BẮT BUỘC phân tích sắc bén qua ĐÚNG 5 LĂNG KÍNH (gắn nhãn rõ `[Nguồn @MM:SS]` vs `[Phản biện chuyên gia]`): "
        "(1) Chi phí ẩn & Điều kiện tiên quyết bị lờ đi (free tier vs trả phí, thẻ quốc tế, cấu hình RAM/máy); "
        "(2) Điểm gãy khi Scale-Up & Lệ thuộc nền tảng (rate limit, khóa IP, đổi API); "
        "(3) Thiên kiến, xung đột lợi ích (affiliate/PR) & lỗ hổng chứng cứ; "
        "(4) Rủi ro lỗi thời (3–6 tháng) & Độ vênh khi áp dụng tại Việt Nam / ngân sách 0đ; "
        "(5) Khi nào KHÔNG NÊN làm theo + Bảng Markdown 2 cột `Cách tác giả đề xuất` vs `Phương án thực dụng / 0đ hơn`."
    )
    if short_mode:
        p_one = "\n".join([
            "Bạn là Kiến Trúc Sư Tri Thức & Chuyên Gia Phản Biện Thực Chiến. Dựa trên BẢN PHÂN TÍCH PHÁP Y bên dưới (KHÔNG viết lại Khối 2 vì hệ thống tự ghép vào giữa), hãy viết SÂU SẮC, CÔ ĐỌNG, 0 BỊA ĐẶT, 100% tiếng Việt có dấu (KHÔNG lời chào):",
            hdr,
            desc_block,
            "BẮT BUỘC ĐỦ CÁC TIÊU ĐỀ:",
            "## KHỐI 1: TÓM TẮT 30 GIÂY & MA TRẬN CHẤM ĐIỂM 4 TIÊU CHÍ (Thực chiến / Mật độ mới / Độ sâu / Áp dụng 0đ — tổng /10)",
            "## KHỐI 3: TÀI NGUYÊN, CÔNG CỤ, CODE, LỆNH & LINK THẬT (kèm mốc [MM:SS], giữ nguyên URL thật từ nguồn/mô tả)",
            "## KHỐI 4: KẾ HOẠCH HÀNH ĐỘNG 3 BƯỚC ÁP DỤNG NGAY (cụ thể từng thao tác)",
            f"VÀ ĐỦ 6 KHỐI CHUYÊN NGÀNH TỪ `## KHỐI 5:` ĐẾN `## KHỐI 10:` THEO KHUNG: {dom_blocks}",
            fmt_strict,
            critique_5_lenses,
            "CUỐI CÙNG, chèn đúng 1 khối JSON chuẩn:",
            '<VAM_META_JSON>{"densityScore": 8.5, "oneLiner": "1 câu kết luận sắc bén (<=160 ký tự, không có chữ KHỐI 1)", "tagsVi": ["Tag1", "Tag2", "Tag3", "Tag4"], "tagsEn": ["Tag1", "Tag2", "Tag3", "Tag4"]}</VAM_META_JSON>',
            "\n=== BẢN PHÂN TÍCH PHÁP Y TỪNG MẺ ===\n" + digest_md
        ])
        return p_one, ""

    pass_a = "\n".join([
        "Bạn là Kiến Trúc Sư Tri Thức Thực Chiến (REDUCE PASS A — NỀN TẢNG, TÀI NGUYÊN & THỰC THI). Dựa trên BẢN PHÂN TÍCH PHÁP Y bên dưới, CHỈ viết 3 khối sau cực kỳ SÂU SẮC, ĐẦY ĐỦ, 100% tiếng Việt có dấu (KHÔNG lời chào, KHÔNG viết Khối 2 và Khối 5–10):",
        hdr,
        desc_block,
        "BẮT BUỘC ĐỦ ĐÚNG 3 TIÊU ĐỀ SAU (mỗi khối viết sâu 250–500 từ, dẫn mốc giờ [MM:SS]):",
        "## KHỐI 1: TÓM TẮT 30 GIÂY & MA TRẬN CHẤM ĐIỂM 4 TIÊU CHÍ — Chấm bảng 4 tiêu chí /10 (Độ thực chiến · Mật độ kiến thức mới · Độ sâu chuyên môn · Khả năng áp dụng 0đ/ngay) + Điểm tổng + Nêu rõ bài toán gốc, đối tượng nên xem & giá trị cốt lõi nhất.",
        fmt_strict,
        f"LƯU Ý CHUYÊN BIỆT: {adapt_rule}",
        "## KHỐI 3: KHO TÀI SẢN DÙNG NGAY (COPY-READY ASSETS) — Gom ĐẦY ĐỦ 100% công cụ, thư viện, URL thật (từ Mô tả & Map), đoạn Code/Prompt/Câu lệnh/Câu thoại mẫu ('Nên nói' vs 'Tránh nói')/Ví dụ IPA dùng được ngay kèm mốc [MM:SS] (dùng bảng Markdown khi >= 3 công cụ).",
        "## KHỐI 4: QUY TRÌNH THỰC THI TỪNG BƯỚC (SOP NẾU–THÌ) — Viết 5–7 bước hành động chi tiết dạng: `Bước N -> Thao tác/Lệnh cụ thể -> Kết quả kiểm chứng -> Nếu gặp lỗi/tình huống X thì xử lý Y`, kèm mốc [MM:SS].",
        "CUỐI CÙNG, chèn đúng 1 khối JSON chuẩn ở dòng cuối:",
        '<VAM_META_JSON>{"densityScore": 8.5, "oneLiner": "1 câu kết luận sắc bén nhất (<=160 ký tự, không có chữ KHỐI 1)", "tagsVi": ["TagTiengViet1", "TagTiengViet2", "TagTiengViet3", "TagTiengViet4"], "tagsEn": ["EnglishTag1", "EnglishTag2", "EnglishTag3", "EnglishTag4"]}</VAM_META_JSON>',
        "\n=== BẢN PHÂN TÍCH PHÁP Y TỪNG MẺ 3 PHÚT ===\n" + digest_md
    ])

    pass_b = "\n".join([
        "Bạn là Chuyên Gia Đầu Ngành & Nhà Phản Biện Độc Lập (REDUCE PASS B — 6 KHỐI CHUYÊN SÂU & PHẢN BIỆN 5 LĂNG KÍNH). Dựa trên BẢN PHÂN TÍCH PHÁP Y bên dưới, CHỈ viết đúng 6 khối chuyên ngành từ `## KHỐI 5:` đến `## KHỐI 10:` cực kỳ SÂU SẮC, KHÔNG SƠ SÀI, 100% tiếng Việt có dấu (KHÔNG lời chào, KHÔNG lặp lại Khối 1–4):",
        hdr,
        f"KHUNG 6 KHỐI CHUYÊN NGÀNH BẮT BUỘC ({dom_lbl}): {dom_blocks}",
        "YÊU CẦU ĐỘ SÂU TUYỆT ĐỐI:",
        "- Mỗi khối từ KHỐI 5 đến KHỐI 10 viết sâu 250–450 từ, bám sát chứng cứ từ video (gắn mốc giờ [MM:SS]), trích nguyên văn Code/Prompt/Câu thoại/Bảng so sánh dùng được ngay (Copy-Ready), KHÔNG nói lý thuyết sáo rỗng.",
        "- " + fmt_strict,
        "- " + critique_5_lenses,
        f"- {adapt_rule}",
        "- KHỐI 10 phải trình bày thực chiến, bắt buộc ĐÚNG 5 cặp Active Recall theo khuôn: `**Câu N:** [Tình huống thực tế] => **Đáp án chuẩn:** [...] | **⚠️ Bẫy 90% hay sai:** [...]`.",
        "\n=== BẢN PHÂN TÍCH PHÁP Y TỪNG MẺ 3 PHÚT (CHÚ Ý CÁC MỤC ⑤ DẤU VẾT PHẢN BIỆN) ===\n" + digest_md
    ])
    return pass_a, pass_b



def fetch_yt_subs_fast_ytdlp(vurl: str, wdir: str) -> str:
    """Fast subtitle-only pass (--skip-download) with tv_embedded + Cookie support to unlock Groq 8-Key text pipeline!"""
    out_t = os.path.join(wdir, "sub_fast.%(ext)s")
    sub_runs: List[Tuple[str, bool]] = []
    if COOKIE_PATH and os.path.isfile(COOKIE_PATH) and AZURE_BOT_BLOCKED:
        sub_runs.append(("web,mweb", True))
    sub_runs.append(("tv_embedded,tv", False))
    if not AZURE_BOT_BLOCKED:
        sub_runs.append(("android_vr,ios", False))
    if COOKIE_PATH and os.path.isfile(COOKIE_PATH) and not AZURE_BOT_BLOCKED:
        sub_runs.append(("web,mweb", True))
    for prof, use_ck in sub_runs:
        try:
            cmd = get_ytdlp_cmd() + [
                "--no-warnings", "--ignore-errors", "--skip-download",
                "--write-subs", "--write-auto-subs", "--sub-langs", "vi,en,vi.*,en.*",
                "--extractor-args", f"youtube:player_client={prof}", "-o", out_t
            ]
            if POT_ALIVE and not LOCAL_EDGE_MODE:
                cmd += ["--extractor-args", f"youtubepot-bgutilhttp:base_url={POT_URL}"]
            if use_ck and COOKIE_PATH and os.path.isfile(COOKIE_PATH):
                cmd += ["--cookies", COOKIE_PATH]
            cmd.append(vurl)
            subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=35)
            for sf in glob.glob(os.path.join(wdir, "sub_fast*.vtt")) + glob.glob(os.path.join(wdir, "sub_fast*.srt")):
                t_sub = clean_vtt(Path(sf).read_text(encoding="utf-8", errors="ignore"))
                if len(t_sub.split()) >= 30:
                    log(f"[FAST-SUB OK] {prof} -> {len(t_sub.split())} words (Groq 8-Key ready!)")
                    return t_sub
        except Exception:
            continue
    return ""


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



def is_forum_url(u: str) -> bool:
    return bool(re.search(r"voz\.vn/t/|tinhte\.vn/thread/|reddit\.com/r/[^/]+/comments/|xamvn\.", u or "", re.I))


def fetch_forum_page_auto(page_url: str) -> Tuple[str, str]:
    """Multi-Layer Forum Fetcher: 1) curl_cffi Chrome -> 2) CF Proxy / ScraperAPI (xuyen dem 0 PC!) -> 3) Jina Reader."""
    try:
        from curl_cffi import requests as cf_req
        r = cf_req.get(page_url, impersonate="chrome", timeout=20, headers={"Accept-Language": "vi-VN,vi;q=0.9,en;q=0.8"})
        if r.status_code == 200 and len(r.text) > 1500 and "Just a moment..." not in r.text and "cf-browser-verification" not in r.text:
            return "html", r.text
    except Exception:
        pass
    global CF_PROXY_RR
    if CF_PROXY_POOL:
        from urllib.parse import quote as url_quote
        n_p = len(CF_PROXY_POOL)
        for _ in range(n_p):
            pi = CF_PROXY_RR % n_p
            CF_PROXY_RR = (CF_PROXY_RR + 1) % n_p
            if pi in CF_PROXY_DEAD:
                continue
            p_raw = CF_PROXY_POOL[pi]
            try:
                if "{url}" in p_raw or "url=" in p_raw.lower():
                    target_u = p_raw.replace("{url}", url_quote(page_url, safe="")) if "{url}" in p_raw else (p_raw + url_quote(page_url, safe=""))
                    rp = requests.get(target_u, timeout=50, headers={"Accept-Language": "vi-VN,vi;q=0.9,en;q=0.8"})
                else:
                    rp = requests.get(page_url, proxies={"http": p_raw, "https": p_raw}, timeout=35, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36", "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.8"})
                if rp.status_code == 200 and len(rp.text) > 1500 and "Just a moment..." not in rp.text:
                    log(f"[CF PROXY #{pi+1}/{n_p} OK] Vuot Cloudflare thanh cong: {page_url[:60]}")
                    return "html", rp.text
                if rp.status_code in (401, 402, 403, 429):
                    CF_PROXY_DEAD.add(pi)
                    log(f"[CF PROXY #{pi+1} HET QUOTA] HTTP {rp.status_code} -> tu dong xoay sang Key ke tiep!")
            except Exception as ex_p:
                log(f"[CF PROXY #{pi+1} WARN] {str(ex_p)[:85]}")
    try:
        r2 = requests.get(page_url, timeout=18, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36", "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.8"})
        if r2.status_code == 200 and len(r2.text) > 1500 and "Just a moment..." not in r2.text:
            return "html", r2.text
    except Exception:
        pass
    try:
        rj = requests.get("https://r.jina.ai/" + page_url, timeout=35, headers={"Accept": "text/plain", "User-Agent": "VAM-Cloud-v8.3"})
        if rj.status_code == 200 and len(rj.text) > 600 and "Just a moment" not in rj.text[:400]:
            return "md", rj.text
    except Exception:
        pass
    return "", ""


def _strip_tags_clean(h: str) -> str:
    s = re.sub(r"<blockquote[^>]*>[\s\S]*?</blockquote>", " ", h, flags=re.I)
    s = re.sub(r"<script[^>]*>[\s\S]*?</script>|<style[^>]*>[\s\S]*?</style>", " ", s, flags=re.I)
    s = re.sub(r"<br\s*/?>|</p>|</div>|</li>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = s.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&#39;", "'")
    return re.sub(r"[ \t]+", " ", re.sub(r"\n{3,}", "\n\n", s)).strip()


def parse_forum_page_content(mode: str, raw: str, page_num: int, op_name_ref: List[str]) -> Tuple[str, str, int, List[Dict[str, Any]]]:
    title, box, max_pg = "", "", page_num
    posts: List[Dict[str, Any]] = []
    if mode == "html":
        mt = re.search(r'<h1[^>]*class="[^"]*p-title-value[^"]*"[^>]*>([\s\S]*?)</h1>|<title>([\s\S]*?)</title>', raw, re.I)
        if mt:
            title = _strip_tags_clean(mt.group(1) or mt.group(2) or "").replace("| theNEXTvoz", "").strip()[:160]
        bcs = re.findall(r'itemprop="name">([^<]{2,50})<', raw, re.I)
        if bcs:
            box = bcs[-1].strip()
        for mp in re.finditer(r'/page-(\d+)', raw):
            n = int(mp.group(1))
            if n > max_pg and n <= 500:
                max_pg = n
        arts = re.findall(r'<article[^>]*class="[^"]*message--post[^"]*"[\s\S]*?</article>', raw, re.I)
        for idx, art in enumerate(arts):
            mpid = re.search(r'data-content="post-(\d+)"|id="js-post-(\d+)"', art, re.I)
            pid = (mpid.group(1) or mpid.group(2)) if mpid else f"p{page_num}_{idx}"
            mau = re.search(r'data-author="([^"]+)"', art, re.I)
            author = (mau.group(1).strip() if mau else "Anon")
            if not op_name_ref[0] and page_num == 1 and idx == 0:
                op_name_ref[0] = author
            is_op = bool(op_name_ref[0] and author.lower() == op_name_ref[0].lower())
            mtm = re.search(r'datetime="([^"]+)"', art, re.I)
            tm = mtm.group(1) if mtm else ""
            mb = re.search(r'<div[^>]*class="[^"]*bbWrapper[^"]*"[^>]*>([\s\S]*?)</div>\s*<div[^>]*class="js-selectToQuote', art, re.I) or re.search(r'<div[^>]*class="[^"]*bbWrapper[^"]*"[^>]*>([\s\S]*?)</div>', art, re.I)
            b_html = mb.group(1) if mb else art
            links = [u.rstrip(".,;)") for u in re.findall(r'https?://[^\s\x22\x27<>]+', b_html) if not re.search(r'voz\.vn/(?:members|attachments|goto|styles|data)', u, re.I)][:6]
            txt = _strip_tags_clean(b_html)[:2200]
            if len(txt) < 6:
                continue
            wcnt = len(txt.split())
            has_num = bool(re.search(r'\d+\s*(%|k|tr|triệu|usd|\$|vnd|gb|tb|token|tháng)', txt, re.I))
            has_deb = bool(re.search(r'\b(nhưng|tuy nhiên|sai|cẩn thận|bị bóp|đắt|rẻ|phí tiền|không nên|khuyên|so sánh|test thực tế|lỗi|giới hạn|chặn)\b', txt, re.I))
            tier, score = "JUNK", 0
            if is_op:
                tier, score = "S", 100 + (50 if page_num == 1 else 0)
            elif links or (wcnt >= 40 and has_num) or wcnt >= 65:
                tier, score = "A", 45 + len(links) * 8 + min(30, wcnt // 4)
            elif wcnt >= 22 and (has_deb or has_num):
                tier, score = "B", 26 + min(20, wcnt // 5)
            posts.append({"postId": pid, "page": page_num, "author": author, "isOP": is_op, "time": tm, "reacts": 0, "text": txt, "links": links, "codes": [], "tier": tier, "score": score})
    else:
        mt = re.search(r'^Title:\s*(.+)$', raw, re.M)
        if mt:
            title = mt.group(1).replace("| theNEXTvoz", "").strip()[:160]
        for mp in re.finditer(r'/page-(\d+)', raw):
            n = int(mp.group(1))
            if n > max_pg and n <= 500:
                max_pg = n
        chunks = re.split(r'(?m)(?=^#{1,4}\s+\[|^\*{2}[A-Za-z0-9_.\-]{2,30}\*{2}|\n\s*#\d+\s*\n)', raw)
        for idx, ch in enumerate(chunks):
            txt = re.sub(r'!\[[^\]]*\]\([^)]+\)', '', ch).strip()
            txt = re.sub(r'\n{3,}', '\n\n', txt)[:2000]
            if len(txt.split()) < 18:
                continue
            is_op = (page_num == 1 and idx <= 1)
            links = [u.rstrip(".,;)") for u in re.findall(r'https?://[^\s\)\]\x22\x27<>]+', txt) if not re.search(r'voz\.vn/(?:members|attachments|goto|styles|data)', u, re.I)][:5]
            posts.append({"postId": f"m{page_num}_{idx}", "page": page_num, "author": "OP" if is_op else f"Member#{idx+1}", "isOP": is_op, "time": "", "reacts": 0, "text": txt, "links": links, "codes": [], "tier": "S" if is_op else "A", "score": 100 if is_op else 40})
    return title, box, max_pg, posts


def run_forum_task(task: Dict[str, Any]) -> bool:
    """Zero-Loss 100% ALL Comment Forum Harvester + 4-Tier S/A/B/C + Link Radar -> Drive 5TB."""
    from vam_forum_engine import run_forum_zero_loss_task

    def _call_ai_forum(prompt_txt: str, max_tok: int, prefer_groq: bool) -> Tuple[bool, str]:
        ok, txt, _ = call_gemini_smart(
            [{"text": prompt_txt}],
            kind="DEEP",
            max_tokens=max_tok,
            prefer_groq=(prefer_groq and bool(LIVE_GROQ_KEYS)) or (len(LIVE_KEYS) == 0),
        )
        return ok, txt

    return run_forum_zero_loss_task(
        task=task,
        fetch_page_fn=fetch_forum_page_auto,
        call_gas=call_gas,
        call_ai=_call_ai_forum,
        set_hb=set_hb,
        log=log,
        rem_sec=rem_sec,
        cap_pages=200,
    )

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
