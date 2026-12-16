#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
===========================================================================
VAM CLOUD PRO v4.9.2 — PARALLEL 3-WORKER OVERNIGHT ENGINE (YT + TikTok + 10-Block AI)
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
from typing import Any, Dict, List, Optional, Tuple
import requests

GAS_URL = (os.environ.get("VAM_GAS_EXEC_URL") or "").strip()
SYNC_SECRET = (os.environ.get("VAM_SYNC_SECRET") or "").strip()
GROQ_API_KEY = (os.environ.get("GROQ_API_KEY") or "").strip()
POT_URL = (os.environ.get("POT_SERVER_URL") or "http://127.0.0.1:4416").strip()
MAX_RUNTIME_SEC = int(os.environ.get("VAM_MAX_RUNTIME_SEC") or "2500")
WARM_STANDBY_SEC = int(os.environ.get("VAM_WARM_STANDBY_SEC") or "90")
PARALLEL_WORKERS = max(1, min(3, int(os.environ.get("VAM_PARALLEL_WORKERS") or "3")))
LOCAL_EDGE_MODE = str(os.environ.get("VAM_LOCAL_EDGE_MODE") or "").strip().lower() in ("1", "true", "yes")
START_TS = time.time()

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
LIVE_GROQ_WHISPER_MODEL = "whisper-large-v3-turbo"
DOMAINS_CFG: Dict[str, Dict[str, str]] = {}
COOKIE_PATH: Optional[str] = None
GROQ_COOLDOWN_UNTIL = 0.0
KEY_COOLDOWN: Dict[Tuple[int, str], float] = {}
RR_IDX = 0

AI_LOCK = threading.Lock()
HB_LOCK = threading.Lock()
TASK_LOCK = threading.Lock()
STOP_HB = False

HB_STATE: Dict[str, Any] = {
    "workerName": ("VAM PC Edge Worker v4.9.2 (3 Luồng IP Nhà)" if LOCAL_EDGE_MODE else "VAM Cloud Worker v4.9.2 (3 Luồng Song Song)"),
    "isBusy": False, "isWarmStandby": False, "activeTaskId": "",
    "phase": "Khởi động...", "pct": 0, "doneItems": 0, "totalItems": 0, "errItems": 0,
    "activeSlots": [], "pendingPreview": [], "recentResults": []
}


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def rem_sec() -> float:
    return MAX_RUNTIME_SEC - (time.time() - START_TS)


def call_gas(cmd: str, extra: Optional[Dict[str, Any]] = None, timeout: int = 65) -> Dict[str, Any]:
    body: Dict[str, Any] = {"mode": "nightWorker", "cmd": cmd, "syncSecret": SYNC_SECRET}
    if extra:
        body.update(extra)
    for att in range(1, 4):
        try:
            r = requests.post(
                GAS_URL,
                data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "text/plain;charset=utf-8"},
                timeout=timeout,
                allow_redirects=True,
            )
            if r.status_code == 200:
                return r.json()
        except Exception as e:
            if att == 3:
                return {"status": "error", "message": str(e)}
        time.sleep(2 * att)
    return {"status": "error", "message": "GAS timeout"}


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
        for _ in range(5):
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
    # Xep Key 200 OK (rank 0) LEN DAU, tach han 14 Key dang RPM (rank 2) xuong cuoi!
    LIVE_KEYS.sort(key=lambda x: int(x.get("rank", 2)))
    # Neu da co it nhat 2 Key 200 OK -> giu Key rank <= 1 len dau, tranh mat thoi gian go vao 14 Key RPM 0/7
    ready_cnt = sum(1 for x in LIVE_KEYS if int(x.get("rank", 2)) == 0)
    if ready_cnt >= 2:
        LIVE_KEYS = [x for x in LIVE_KEYS if int(x.get("rank", 2)) <= 1]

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
    global LIVE_GROQ_KEYS, LIVE_GROQ_CHAT_MODELS, LIVE_GROQ_WHISPER_MODEL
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


def call_groq_chat_pool(parts: List[Dict[str, Any]], max_tokens: int = 6144) -> Tuple[bool, str, str]:
    """Xoay vong chuan MedFlow tren TOAN BO 8+ Key Groq song x cac Model Groq song (per key+model cooldown)."""
    global GROQ_RR
    if not LIVE_GROQ_KEYS:
        return False, "Chưa có Groq Key sống", ""
    txt_p = "\n\n".join(str(p.get("text") or "") for p in parts if "text" in p).strip()
    gn, last_g = len(LIVE_GROQ_KEYS), "Groq chạm hạn mức"
    for gmod in LIVE_GROQ_CHAT_MODELS[:5]:
        # Gioi han prompt vua khop TPM free tier Groq (12K TPM -> ~18.000 ky tu an toan!)
        cap_chars = 16000 if "70b" in gmod or "120b" in gmod else 22000
        for _ in range(gn):
            with AI_LOCK:
                gi = GROQ_RR % gn
                GROQ_RR = (GROQ_RR + 1) % gn
                g_dead = gi in DEAD_GROQ_IDXS
                g_cd = GROQ_KEY_CD.get((gi, gmod), 0)
            if g_dead or g_cd > time.time():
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
                    with AI_LOCK:
                        GROQ_KEY_CD[(gi, gmod)] = time.time() + wait_s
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
    return False, last_g, ""


def call_gemini_smart(parts: List[Dict[str, Any]], kind: str = "DEEP", max_tokens: int = 8192, prefer_groq: bool = False) -> Tuple[bool, str, str]:
    if kind == "DEEP" and prefer_groq and LIVE_GROQ_KEYS:
        ok_g, txt_g, mod_g = call_groq_chat_pool(parts, max_tokens=min(6144, max_tokens))
        if ok_g:
            return True, txt_g, mod_g
    global RR_IDX
    models = LIVE_STT_MODELS if kind in ("STT", "YT_DIRECT") else LIVE_DEEP_MODELS
    if not models:
        models = ["gemini-2.5-flash", "gemini-2.5-flash-lite"]
    pool = LIVE_KEYS
    n = len(pool)
    last_err = f"Tất cả {len(GEMINI_KEYS)} Gemini Key đều chết/403 — hãy nạp Key mới ở ⚙️→🔑 AI Key Hub hoặc dán Groq Key vào 🌙 Cloud Worker!"
    if n > 0:
        for mod in models:
            is_gemma = mod.startswith("gemma-")
            for _ in range(n):
                with AI_LOCK:
                    ki = RR_IDX % n
                    RR_IDX = (RR_IDX + 1) % n
                    is_dead = ki in DEAD_KEY_IDXS
                    cd = KEY_COOLDOWN.get((ki, mod), 0)
                if is_dead or cd > time.time():
                    continue
                entry = pool[ki]
                if is_gemma and entry.get("mode") == "vertex":
                    continue
                send_parts = parts
                if is_gemma:
                    send_parts = [{"text": str(p["text"])[:17500]} if ("text" in p and len(str(p["text"])) > 17500) else p for p in parts]
                body = {
                    "contents": [{"role": "user", "parts": send_parts}],
                    "generationConfig": {"temperature": 0.0 if kind == "STT" else 0.3, "maxOutputTokens": 4096 if is_gemma else max_tokens},
                }
                try:
                    r = requests.post(gemini_endpoint_for_entry(entry, mod), json=body, timeout=(165 if kind == "YT_DIRECT" else 95))
                    if r.status_code == 200:
                        pts = (((r.json().get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
                        txt = "".join(str(p.get("text") or "") for p in pts if not p.get("thought")).strip()
                        if txt:
                            return True, txt, mod
                    elif r.status_code == 429:
                        with AI_LOCK:
                            KEY_COOLDOWN[(ki, mod)] = time.time() + (900 if re.search(r"daily|per_day|limit:\s*0", r.text, re.I) else 65)
                    elif r.status_code in (401, 403):
                        if re.search(r"leaked|invalid|expired|suspended|permission|denied|not enabled|disabled", r.text, re.I):
                            with AI_LOCK:
                                DEAD_KEY_IDXS.add(ki)
                        else:
                            with AI_LOCK:
                                KEY_COOLDOWN[(ki, mod)] = time.time() + 1800
                    elif r.status_code == 404:
                        with AI_LOCK:
                            KEY_COOLDOWN[(ki, mod)] = time.time() + 1800
                    err_snip = ""
                    try:
                        err_snip = str(((r.json().get("error") or {}).get("message")) or "")[:75]
                    except Exception:
                        pass
                    last_err = f"{mod} HTTP {r.status_code}" + (f" ({err_snip})" if err_snip else "")
                except Exception as e:
                    last_err = f"{mod}: {str(e)[:60]}"
    if kind == "DEEP" and LIVE_GROQ_KEYS and not prefer_groq:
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


def probe_entries(url: str, max_items: int = 40) -> Tuple[str, str, List[Dict[str, Any]]]:
    u = str(url or "").strip()
    if is_tiktok(u):
        is_single = bool(re.search(r"/(?:video|photo)/|vt\.tiktok|vm\.tiktok|/t/", u, re.I))
        mh = re.search(r"tiktok\.com/@([^/?#]+)", u, re.I)
        ch = f"@{mh.group(1)}" if mh else "TikTok"
        for imp in (True, False):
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
                try:
                    d = json.loads(s[jp:])
                    if isinstance(d.get("entries"), list) and d["entries"]:
                        arr = []
                        for i, e in enumerate(d["entries"][:max_items]):
                            vid = str(e.get("id") or hashlib.md5(f"{u}_{i}".encode()).hexdigest()[:12])
                            arr.append({"id": vid, "url": str(e.get("webpage_url") or e.get("url") or u), "title": str(e.get("title") or f"TikTok #{i+1}")[:150], "channel": str(e.get("uploader") or ch)})
                        return f"TikTok {ch}", ch, arr
                    vid = str(d.get("id") or hashlib.md5(u.encode()).hexdigest()[:12])
                    return str(d.get("title") or ch)[:150], ch, [{"id": vid, "url": str(d.get("webpage_url") or u), "title": str(d.get("title") or ch)[:150], "channel": ch}]
                except Exception:
                    pass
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

    cmd = get_ytdlp_cmd() + ["--no-warnings", "--ignore-errors", "--flat-playlist", "--playlist-end", str(max_items), "-J", "--socket-timeout", "25", u]
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=65)
    s = (p.stdout or "").strip()
    jp = s.find("{")
    if jp >= 0:
        try:
            d = json.loads(s[jp:])
            pl_t = str(d.get("title") or u)[:140]
            pl_ch = str(d.get("uploader") or d.get("channel") or "YouTube")
            if isinstance(d.get("entries"), list) and d["entries"]:
                arr = []
                for i, e in enumerate(d["entries"][:max_items]):
                    vid = str(e.get("id") or "")
                    vurl = str(e.get("webpage_url") or e.get("url") or (f"https://www.youtube.com/watch?v={vid}" if vid else ""))
                    if not vurl.startswith("http") and vid:
                        vurl = f"https://www.youtube.com/watch?v={vid}"
                    vt = str(e.get("title") or f"Video #{i+1}")
                    if vurl and vt not in ("[Private video]", "[Deleted video]"):
                        arr.append({"id": vid or hashlib.md5(vurl.encode()).hexdigest()[:11], "url": vurl, "title": vt[:150], "channel": str(e.get("uploader") or pl_ch)})
                if arr:
                    return pl_t, pl_ch, arr
            vid = str(d.get("id") or hashlib.md5(u.encode()).hexdigest()[:11])
            return pl_t, pl_ch, [{"id": vid, "url": str(d.get("webpage_url") or u), "title": pl_t, "channel": pl_ch}]
        except Exception:
            pass
    m_v = re.search(r"(?:v=|youtu\.be/|/shorts/)([A-Za-z0-9_-]{11})", u)
    return u[:80], "YouTube", ([{"id": m_v.group(1), "url": u, "title": u[:90], "channel": "YouTube"}] if m_v else [])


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


def process_one_video(entry: Dict[str, Any], domain_code: str, save_mp4: bool, channel_id: str, on_stage, slot_id: int = 1) -> Tuple[bool, str, str]:
    vurl, vid, vtitle, ch = entry["url"], entry["id"], entry["title"], entry.get("channel") or "Video"
    wdir = tempfile.mkdtemp(prefix="vam_v_")
    last_yt_err = ""
    try:
        on_stage("📥 Lấy phụ đề / tải audio")
        transcript = ""
        if not is_tiktok(vurl) and len(vid) == 11:
            transcript = fetch_yt_transcript_fast(vid)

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
                    time.sleep(random.uniform(0.7, 1.8))
                    profiles = [("android", False), ("android_vr", False), ("ios,web_safari", False), ("mweb,web", False)]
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

        dom = DOMAINS_CFG.get(domain_code) or {"lbl": "Tri Thức Tổng Hợp", "blocks": "5. Khung tư duy | 6. Cơ chế | 7. Ví dụ | 8. Phản biện | 9. Checklist | 10. Active Recall"}
        md_10, mod_used = "", ""

        if len(transcript.split()) < 8:
            # TANG 3 (ZERO-BLOCK): Gui THANG link YouTube cho Gemini doc truc tiep tren may chu Google (0 can Cookie, 0 bi chan IP Cloud!)
            if not is_tiktok(vurl) and len(vid) == 11 and LIVE_KEYS:
                on_stage("⚡ Gemini đọc thẳng YouTube")
                yt_canonical = f"https://www.youtube.com/watch?v={vid}"
                direct_prompt = "\n".join([
                    "Bạn là Chuyên gia Tổng hợp Tri Thức Thực Chiến. Hãy XEM & NGHE trực tiếp video YouTube đính kèm và xuất trọn bộ HỒ SƠ 10 KHỐI TRI THỨC SÂU SẮC 100% tiếng Việt có dấu (KHÔNG lời chào, bắt đầu bằng `## KHỐI 1:`).",
                    f'TIÊU ĐỀ: "{vtitle}" | KÊNH: {ch} | LĨNH VỰC: {dom.get("lbl")}',
                    "4 KHỐI NỀN: 1. Tóm tắt 30 giây & Điểm Mật Độ (/100) | 2. Bản đồ Ý chính theo mốc thời gian | 3. Tài nguyên, Công cụ, Code & Link nhắc trong video | 4. Kế hoạch Hành động 3 bước.",
                    f'6 KHỐI CHUYÊN NGÀNH: {dom.get("blocks")}',
                    "Lưu ý: Bám sát nội dung thực tế trong video, ghi rõ câu lệnh / kiến trúc / tên công cụ chính xác."
                ])
                ok_d, md_d, mod_d = call_gemini_smart(
                    [{"fileData": {"fileUri": yt_canonical, "mimeType": "video/mp4"}}, {"text": direct_prompt}],
                    kind="YT_DIRECT", max_tokens=8192, prefer_groq=False
                )
                if ok_d and len(md_d.strip()) > 220:
                    md_10, mod_used = md_d, f"{mod_d} (YT-Direct)"
                    transcript = "(Đã phân tích trực tiếp từ YouTube qua Gemini Native Video Engine — không cần tải audio)"
                else:
                    return False, "", f"Không tải được YT ({last_yt_err or 'IP/Cookie'}) · Gemini YT-Direct: {mod_d or md_d[:90]}"
            else:
                if re.search(r"Sign in to confirm|bot|cookies|age|members-only", last_yt_err, re.I):
                    return False, "", ("🔒 YouTube Cookie hết hạn/bị chặn — dùng PC Edge 1-Click hoặc thay Cookie mới" if COOKIE_PATH else "🔒 Chưa có YouTube Cookie Base64")
                return False, "", f"Không lấy được phụ đề/audio ({last_yt_err or 'bị chặn'})"
        else:
            use_groq_first = len(LIVE_GROQ_KEYS) >= 1
            on_stage("🧠 AI 10 Khối (Groq 8-Key)" if use_groq_first else "🧠 AI 10 Khối (Gemini)")
            prompt = "\n".join([
                "Bạn là Chuyên gia Tổng hợp Tri Thức Thực Chiến. Chuyển bản bóc băng sau thành trọn bộ HỒ SƠ 10 KHỐI TRI THỨC SÂU SẮC 100% tiếng Việt có dấu (KHÔNG lời chào, bắt đầu bằng `## KHỐI 1:`).",
                f'TIÊU ĐỀ: "{vtitle}" | KÊNH: {ch} | LĨNH VỰC: {dom.get("lbl")}',
                "4 KHỐI NỀN: 1. Tóm tắt 30 giây & Điểm Mật Độ (/100) | 2. Bản đồ Ý chính theo mốc | 3. Tài nguyên, Công cụ & Link | 4. Kế hoạch Hành động 3 bước.",
                f'6 KHỐI CHUYÊN NGÀNH: {dom.get("blocks")}',
                "\n=== BẢN BÓC BĂNG GỐC ===\n" + transcript[:30000],
            ])
            ok_ai, md_10, mod_used = call_gemini_smart([{"text": prompt}], kind="DEEP", max_tokens=8192, prefer_groq=use_groq_first)
            if not ok_ai:
                return False, "", f"Lỗi AI 10 Khối: {md_10}"

        on_stage("💾 Lưu hồ sơ vào Drive")
        sv = call_gas("push10Block", {
            "platform": "TIKTOK" if is_tiktok(vurl) else "YOUTUBE",
            "title": vtitle, "srcUrl": vurl, "channelName": ch, "domainCode": domain_code,
            "modelUsed": mod_used, "reportMd": md_10, "transcript": transcript[:25000],
            "driveMediaUrl": drive_mp4_url, "channelId": channel_id,
        }, timeout=75)
        if sv.get("status") == "ok":
            return True, str(sv.get("recordId") or ""), f"OK ({mod_used})"
        return False, "", str(sv.get("message") or "Lỗi lưu Drive")
    finally:
        shutil.rmtree(wdir, ignore_errors=True)


def run_task(task: Dict[str, Any]) -> bool:
    tid, url, dom, save_mp4, ch_id = task["id"], task["url"], task.get("domainCode") or "VIBE_AI", bool(task.get("saveMp4")), task.get("channelId") or ""
    cp = task.get("checkpoint") if isinstance(task.get("checkpoint"), dict) else {}
    done_ids = set(cp.get("doneIds") or [])
    items_map: Dict[str, Dict[str, Any]] = {str(x.get("id")): x for x in (cp.get("items") or []) if isinstance(x, dict) and x.get("id")}

    set_hb(isBusy=True, activeTaskId=tid, phase=f"🔍 Đang quét danh sách: {url[:45]}...", pct=5, activeSlots=[], pendingPreview=[], recentResults=[])
    pl_title, pl_ch, entries = probe_entries(url, max_items=40)
    if not entries:
        call_gas("updateTask", {"taskId": tid, "status": "ERROR", "stage": "Không quét được video nào", "errorMsg": "Link trống hoặc bị chặn", "pct": 100})
        return False

    total = len(entries)
    todo: List[Tuple[int, Dict[str, Any]]] = []
    done_cnt = 0
    for idx, e in enumerate(entries, 1):
        if e["id"] in done_ids:
            done_cnt += 1
        else:
            todo.append((idx, e))

    err_cnt, last_rec_id, last_err_msg = 0, "", ""
    need_chain = False
    active_map: Dict[int, Dict[str, Any]] = {}
    recent_res: List[Dict[str, Any]] = []
    next_ptr = 0

    def sync_board(push_sheet: bool = False) -> None:
        finished = done_cnt + err_cnt
        pct = min(98, int(5 + (finished / max(1, total)) * 93))
        slots = [dict(v) for _, v in sorted(active_map.items())]
        pend = [{"idx": idx2, "title": e2["title"][:55]} for idx2, e2 in todo[next_ptr:next_ptr + 8]]
        ph = f"⚡ Song song {len(slots)} luồng · Xong {done_cnt}/{total}" + (f" (lỗi {err_cnt})" if err_cnt else "")
        set_hb(isBusy=True, activeTaskId=tid, phase=ph, pct=pct, doneItems=done_cnt, totalItems=total, errItems=err_cnt,
               activeSlots=slots, pendingPreview=pend, recentResults=recent_res[:12])
        if push_sheet:
            cp["doneIds"] = list(done_ids)[-400:]
            cp["items"] = sorted(items_map.values(), key=lambda x: int(x.get("idx") or 9999))[:200]
            call_gas("updateTask", {
                "taskId": tid, "title": pl_title, "stage": ph, "pct": pct,
                "doneItems": done_cnt, "totalItems": total, "checkpoint": cp,
                "resultRecId": last_rec_id, "errorMsg": last_err_msg if err_cnt else ""
            })

    def worker_fn(slot_id: int) -> None:
        nonlocal next_ptr, done_cnt, err_cnt, last_rec_id, last_err_msg, need_chain
        while True:
            with TASK_LOCK:
                if rem_sec() < 260:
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

            ok, rec_id, info = process_one_video(entry, dom, save_mp4, ch_id, on_stage, slot_id=slot_id)
            with TASK_LOCK:
                active_map.pop(slot_id, None)
                if ok:
                    done_ids.add(entry["id"])
                    items_map[str(entry["id"])] = {"idx": idx, "id": str(entry["id"]), "title": entry["title"][:95], "recId": rec_id, "info": info[:45]}
                    done_cnt += 1
                    last_rec_id = rec_id or last_rec_id
                    recent_res.insert(0, {"idx": idx, "title": entry["title"][:55], "ok": True, "info": info, "recId": rec_id})
                    log(f"[OK {done_cnt}/{total}] #{idx} {entry['title'][:45]} -> {info}")
                else:
                    err_cnt += 1
                    last_err_msg = info
                    recent_res.insert(0, {"idx": idx, "title": entry["title"][:55], "ok": False, "info": info, "recId": ""})
                    log(f"[ERR #{idx}/{total}] {entry['title'][:45]} -> {info}")
                sync_board(True)

    with TASK_LOCK:
        sync_board(True)

    workers_n = min(PARALLEL_WORKERS, max(1, len(todo)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers_n) as ex:
        futs = [ex.submit(worker_fn, s) for s in range(1, workers_n + 1)]
        concurrent.futures.wait(futs)

    final_st = "PARTIAL" if need_chain else ("ERROR" if done_cnt == 0 and err_cnt > 0 else "DONE")
    cp["doneIds"] = list(done_ids)[-400:]
    cp["items"] = sorted(items_map.values(), key=lambda x: int(x.get("idx") or 9999))[:200]
    call_gas("updateTask", {
        "taskId": tid, "status": final_st, "title": pl_title,
        "stage": (f"⏳ Bàn giao phiên kế tiếp ({done_cnt}/{total})" if need_chain else f"✅ Hoàn tất {done_cnt}/{total}" + (f" (lỗi {err_cnt})" if err_cnt else "")),
        "pct": min(95, int((done_cnt / max(1, total)) * 100)) if need_chain else 100,
        "doneItems": done_cnt, "totalItems": total, "checkpoint": cp,
        "resultRecId": last_rec_id, "errorMsg": last_err_msg if err_cnt else ""
    })
    set_hb(activeSlots=[], pendingPreview=[], recentResults=recent_res[:12])
    return need_chain


def trigger_self_chain() -> None:
    tok = (os.environ.get("GH_DISPATCH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()
    repo = (os.environ.get("GITHUB_REPOSITORY") or "").strip()
    if tok and repo:
        try:
            requests.post(
                f"https://api.github.com/repos/{repo}/actions/workflows/vam-cloud-worker.yml/dispatches",
                headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
                json={"ref": "main", "inputs": {"trigger_reason": "self_chain"}},
                timeout=20,
            )
            log("[CHAIN] Da goi phien Cloud ke tiep!")
        except Exception as e:
            log(f"[CHAIN WARN] {e}")


def main() -> None:
    global GEMINI_KEYS, GROQ_API_KEY, GROQ_KEYS_RAW, DOMAINS_CFG, COOKIE_PATH, POT_ALIVE, STOP_HB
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
    yt_b64 = str(pool.get("ytCookieB64") or "").strip()
    if yt_b64:
        try:
            cp = os.path.join(tempfile.gettempdir(), "vam_yt_cookies.txt")
            Path(cp).write_text(base64.b64decode(yt_b64).decode("utf-8", errors="ignore"), encoding="utf-8")
            COOKIE_PATH = cp
        except Exception:
            pass
    probe_live_keys_and_models()
    log(f"=== VAM CLOUD WORKER v4.9.2 ({PARALLEL_WORKERS} LUONG SONG SONG) | GeminiKeys={len(GEMINI_KEYS)} | Groq={'CO' if GROQ_API_KEY else 'KHONG'} | POT={'ON' if POT_ALIVE else 'OFF'} | Cookie={'CO' if COOKIE_PATH else 'KHONG'} ===")
    threading.Thread(target=hb_loop, daemon=True).start()
    need_chain = False
    try:
        while rem_sec() > 280:
            cl = call_gas("claimNext", {"includeError": True} if LOCAL_EDGE_MODE else None)
            if cl.get("claimed") and cl.get("task"):
                set_hb(isWarmStandby=False)
                if run_task(cl["task"]):
                    need_chain = True
                    break
                continue
            if WARM_STANDBY_SEC > 0 and rem_sec() > 300:
                until = time.time() + WARM_STANDBY_SEC
                got_new = False
                while time.time() < until and rem_sec() > 260:
                    set_hb(isBusy=False, isWarmStandby=True, activeTaskId="", phase=f"🔥 Trực nóng ({int(until - time.time())}s) — thêm link sẽ chạy ngay!", pct=100, activeSlots=[])
                    cl2 = call_gas("claimNext")
                    if cl2.get("claimed") and cl2.get("task"):
                        set_hb(isWarmStandby=False)
                        if run_task(cl2["task"]):
                            need_chain = True
                        got_new = True
                        break
                    time.sleep(5)
                if not got_new or need_chain:
                    break
            else:
                break
    finally:
        set_hb(isBusy=False, isWarmStandby=False, activeTaskId="", phase="Đã hoàn tất phiên Cloud!", pct=100, activeSlots=[])
        STOP_HB = True
        try:
            call_gas("heartbeat", dict(HB_STATE), timeout=15)
        except Exception:
            pass
        if need_chain:
            trigger_self_chain()


if __name__ == "__main__":
    main()
