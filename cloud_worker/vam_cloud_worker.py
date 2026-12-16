#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
===========================================================================
VAM CLOUD PRO v4.4 — OVERNIGHT CLOUD WORKER (YouTube + TikTok + 10-Block AI)
- Chay 100% tren GitHub Actions khi ban tat may di ngu (0d)
- Xac thuc chat bang VAM_SYNC_SECRET (0 lo cong, 0 hardcode URL/Key)
- YouTube: youtube-transcript-api -> yt-dlp + Deno + PO Token + 4-tier Anti-403
- TikTok : 3 tang (yt-dlp impersonate -> yt-dlp std -> TikWM) + Slide OCR <= 14MB
- STT 3 tang: Phu de -> Groq Whisper (Fail-Fast 429) -> Multi-Key Gemini Audio STT
- AI 10 Khoi Da Nganh (5 bo linh vuc) + Drive v3 Resumable Upload (16MB/chunk)
- Self-Chaining (tu noi phien khi con task) + Live Heartbeat 5s + Warm Standby 90s
===========================================================================
"""
import base64
import glob
import hashlib
import json
import mimetypes
import os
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
START_TS = time.time()

GEMINI_KEYS: List[str] = []
DOMAINS_CFG: Dict[str, Dict[str, str]] = {}
COOKIE_PATH: Optional[str] = None
GROQ_COOLDOWN_UNTIL = 0.0
KEY_COOLDOWN: Dict[Tuple[int, str], float] = {}
RR_IDX = 0
HB_LOCK = threading.Lock()
STOP_HB = False
HB_STATE: Dict[str, Any] = {
    "workerName": "VAM Cloud Worker v4.4 (GitHub Actions)",
    "isBusy": False, "isWarmStandby": False, "activeTaskId": "",
    "phase": "Khởi động...", "pct": 0, "doneItems": 0, "totalItems": 0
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
            r = requests.post(GAS_URL, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                              headers={"Content-Type": "text/plain;charset=utf-8"}, timeout=timeout, allow_redirects=True)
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


def call_gemini_smart(parts: List[Dict[str, Any]], kind: str = "DEEP", max_tokens: int = 8192) -> Tuple[bool, str, str]:
    global RR_IDX
    if not GEMINI_KEYS:
        return False, "Chưa có Gemini Key", ""
    models = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3-flash-preview"] if kind == "STT" else [
        "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3-flash-preview",
        "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemma-4-31b-it"
    ]
    n, last_err = len(GEMINI_KEYS), "Hết lượt Key"
    for mod in models:
        is_gemma = mod.startswith("gemma-")
        for off in range(min(n, 4)):
            ki = (RR_IDX + off) % n
            if KEY_COOLDOWN.get((ki, mod), 0) > time.time():
                continue
            send_parts = parts
            if is_gemma:
                send_parts = [{"text": str(p["text"])[:17500]} if ("text" in p and len(str(p["text"])) > 17500) else p for p in parts]
            body = {"contents": [{"role": "user", "parts": send_parts}],
                    "generationConfig": {"temperature": 0.0 if kind == "STT" else 0.3, "maxOutputTokens": 4096 if is_gemma else max_tokens}}
            try:
                r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{mod}:generateContent?key={GEMINI_KEYS[ki]}", json=body, timeout=95)
                if r.status_code == 200:
                    RR_IDX = (ki + 1) % n
                    pts = (((r.json().get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
                    txt = "".join(str(p.get("text") or "") for p in pts if not p.get("thought")).strip()
                    if txt:
                        return True, txt, mod
                elif r.status_code == 429:
                    KEY_COOLDOWN[(ki, mod)] = time.time() + (900 if re.search(r"daily|per_day|limit:\s*0", r.text, re.I) else 65)
                last_err = f"{mod} HTTP {r.status_code}"
            except Exception as e:
                last_err = f"{mod}: {str(e)[:70]}"
    # Groq emergency fallback for text synthesis
    if kind == "DEEP" and GROQ_API_KEY:
        txt_p = "\n\n".join(str(p.get("text") or "") for p in parts if "text" in p).strip()
        try:
            rg = requests.post("https://api.groq.com/openai/v1/chat/completions",
                               headers={"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"},
                               json={"model": "llama-3.3-70b-versatile", "messages": [{"role": "user", "content": txt_p[:24000]}], "temperature": 0.3, "max_tokens": 6144}, timeout=80)
            if rg.status_code == 200:
                gtxt = str((((rg.json().get("choices") or [{}])[0].get("message") or {}).get("content")) or "").strip()
                if gtxt:
                    return True, gtxt, "groq/llama-3.3-70b"
        except Exception:
            pass
    return False, last_err, ""


def transcribe_groq(media_path: str, work_dir: str) -> str:
    global GROQ_COOLDOWN_UNTIL
    if not GROQ_API_KEY or time.time() < GROQ_COOLDOWN_UNTIL:
        return ""
    sdir = os.path.join(work_dir, "gsegs")
    os.makedirs(sdir, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-i", media_path, "-vn", "-ac", "1", "-ar", "16000", "-b:a", "32k",
           "-f", "segment", "-segment_time", "1080", "-reset_timestamps", "1", os.path.join(sdir, "s_%03d.mp3")]
    if subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE).returncode != 0:
        return ""
    lines: List[str] = []
    for idx, sp in enumerate(sorted(glob.glob(os.path.join(sdir, "s_*.mp3")))):
        try:
            with open(sp, "rb") as af:
                r = requests.post("https://api.groq.com/openai/v1/audio/transcriptions",
                                  headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
                                  files={"file": (os.path.basename(sp), af, "audio/mpeg")},
                                  data={"model": "whisper-large-v3-turbo", "response_format": "verbose_json", "temperature": "0"}, timeout=75)
            if r.status_code == 200:
                d = r.json()
                for sg in (d.get("segments") or []):
                    t = str(sg.get("text") or "").strip()
                    if t:
                        lines.append(f"[{format_ts(idx * 1080 + float(sg.get('start') or 0))}] {t}")
                if not d.get("segments") and d.get("text"):
                    lines.append(f"[{format_ts(idx * 1080)}] {str(d['text']).strip()}")
            elif r.status_code == 429:
                GROQ_COOLDOWN_UNTIL = time.time() + 120
                log("[WHISPER FAIL-FAST] Groq 429 -> nhay ngay sang Gemini Audio STT!")
                return ""
        except Exception:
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
            {"inlineData": {"mimeType": "audio/mp3", "data": base64.b64encode(raw_b).decode("ascii")}}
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
        {"text": f'Đọc và chép ĐẦY ĐỦ 100% chữ trên màn hình/slide VÀ lời thoại (nếu có) của video TikTok "{title}" thành tiếng Việt mạch lạc. Nếu không có nội dung, trả về [NO_CONTENT].'},
        {"inlineData": {"mimeType": "video/mp4", "data": b64}}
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
        # TikWM fallback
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

    # YouTube probe
    cmd = get_ytdlp_cmd() + ["--no-warnings", "--ignore-errors", "--flat-playlist", "--playlist-end", str(max_items), "-J", "--socket-timeout", "25"]
    if COOKIE_PATH and os.path.isfile(COOKIE_PATH):
        cmd += ["--cookies", COOKIE_PATH]
    cmd.append(u)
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


def process_one_video(entry: Dict[str, Any], domain_code: str, save_mp4: bool, channel_id: str) -> Tuple[bool, str, str]:
    vurl, vid, vtitle, ch = entry["url"], entry["id"], entry["title"], entry.get("channel") or "Video"
    wdir = tempfile.mkdtemp(prefix="vam_v_")
    try:
        transcript = ""
        # 1. Fast YouTube transcript API (~2s)
        if not is_tiktok(vurl) and len(vid) == 11:
            try:
                from youtube_transcript_api import YouTubeTranscriptApi
                segs = YouTubeTranscriptApi.get_transcript(vid, languages=["vi", "vi-VN", "en", "en-US"]) if hasattr(YouTubeTranscriptApi, "get_transcript") else [{"start": getattr(x, "start", 0), "text": getattr(x, "text", "")} for x in YouTubeTranscriptApi().fetch(vid, languages=["vi", "en"])]
                transcript = "\n".join(f"[{format_ts(float(s.get('start') or 0))}] {str(s.get('text') or '').strip()}" for s in segs if str(s.get("text") or "").strip())
            except Exception:
                pass

        # 2. Download media if needed (subtitles missing, TikTok, or Save MP4)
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
                    subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=75)
                    cands = [p for p in glob.glob(os.path.join(wdir, "m.*")) if not p.endswith((".part", ".ytdl")) and os.path.getsize(p) > 4096]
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
                profiles = [("android_vr", False), ("ios,web_safari", False), ("mweb,web,tv", True)]
                for prof, use_ck in profiles:
                    cmd = get_ytdlp_cmd() + ["--no-warnings", "--ignore-errors", "--write-subs", "--write-auto-subs", "--sub-langs", "vi,en", "-f", fmt, "-o", out_t, "--extractor-args", f"youtube:player_client={prof}"]
                    if HAS_DENO:
                        cmd += ["--js-runtimes", "deno", "--remote-components", "ejs:github"]
                    if POT_ALIVE:
                        cmd += ["--extractor-args", f"youtubepot-bgutilhttp:base_url={POT_URL}"]
                    if use_ck and COOKIE_PATH and os.path.isfile(COOKIE_PATH):
                        cmd += ["--cookies", COOKIE_PATH]
                    cmd.append(vurl)
                    subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=150)
                    for sf in glob.glob(os.path.join(wdir, "*.vtt")) + glob.glob(os.path.join(wdir, "*.srt")):
                        t_sub = clean_vtt(Path(sf).read_text(encoding="utf-8", errors="ignore"))
                        if len(t_sub.split()) > len(transcript.split()):
                            transcript = t_sub
                    cands = [p for p in glob.glob(os.path.join(wdir, "m.*")) if not p.endswith((".vtt", ".srt", ".part", ".ytdl")) and os.path.getsize(p) > 4096]
                    if cands:
                        media_file = sorted(cands, key=os.path.getsize, reverse=True)[0]
                        break

        # 3. 3-Tier STT: Groq Whisper (fail-fast 429) -> Gemini Audio -> TikTok Slide OCR
        min_w = 10 if is_tiktok(vurl) else 25
        if len(transcript.split()) < min_w and media_file:
            transcript = transcribe_groq(media_file, wdir) or transcript
        if len(transcript.split()) < min_w and media_file:
            transcript = transcribe_gemini_audio(media_file, wdir) or transcript
        if len(transcript.split()) < min_w and is_tiktok(vurl) and media_file:
            transcript = read_tiktok_slide_ocr(media_file, vtitle) or transcript

        drive_mp4_url = ""
        if save_mp4 and media_file:
            safe_fn = re.sub(r"[^A-Za-z0-9._-]+", "_", vtitle)[:55] + os.path.splitext(media_file)[1]
            drive_mp4_url = upload_drive_resumable(media_file, safe_fn)

        if len(transcript.split()) < 8:
            return False, "", "Không lấy được phụ đề/lời thoại/chữ slide"

        # 4. Build 10-Block Multi-Domain Knowledge Markdown
        dom = DOMAINS_CFG.get(domain_code) or {"lbl": "Tri Thức Tổng Hợp", "blocks": "5. Khung tư duy | 6. Cơ chế | 7. Ví dụ | 8. Phản biện | 9. Checklist | 10. Active Recall"}
        prompt = "\n".join([
            "Bạn là Chuyên gia Tổng hợp Tri Thức Thực Chiến. Chuyển bản bóc băng sau thành trọn bộ HỒ SƠ 10 KHỐI TRI THỨC SÂU SẮC 100% tiếng Việt có dấu (KHÔNG lời chào, bắt đầu bằng `## KHỐI 1:`).",
            f'TIÊU ĐỀ: "{vtitle}" | KÊNH: {ch} | LĨNH VỰC: {dom.get("lbl")}',
            "4 KHỐI NỀN: 1. Tóm tắt 30 giây & Điểm Mật Độ (/100) | 2. Bản đồ Ý chính theo mốc | 3. Tài nguyên, Công cụ & Link | 4. Kế hoạch Hành động 3 bước.",
            f'6 KHỐI CHUYÊN NGÀNH: {dom.get("blocks")}',
            "\n=== BẢN BÓC BĂNG GỐC ===\n" + transcript[:30000]
        ])
        ok_ai, md_10, mod_used = call_gemini_smart([{"text": prompt}], kind="DEEP", max_tokens=8192)
        if not ok_ai:
            return False, "", f"Lỗi AI 10 Khối: {md_10}"

        sv = call_gas("push10Block", {
            "platform": "TIKTOK" if is_tiktok(vurl) else "YOUTUBE",
            "title": vtitle, "srcUrl": vurl, "channelName": ch, "domainCode": domain_code,
            "modelUsed": mod_used, "reportMd": md_10, "transcript": transcript[:25000],
            "driveMediaUrl": drive_mp4_url, "channelId": channel_id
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

    set_hb(isBusy=True, activeTaskId=tid, phase=f"🔍 Đang quét danh sách: {url[:45]}...", pct=8)
    pl_title, pl_ch, entries = probe_entries(url, max_items=40)
    if not entries:
        call_gas("updateTask", {"taskId": tid, "status": "ERROR", "stage": "Không quét được video nào", "errorMsg": "Link trống hoặc bị chặn", "pct": 100})
        return False

    total, done_cnt, err_cnt, last_rec_id = len(entries), 0, 0, ""
    need_chain = False
    for idx, e in enumerate(entries, 1):
        if e["id"] in done_ids:
            done_cnt += 1
            continue
        if rem_sec() < 260:
            need_chain = True
            break
        pct = min(96, int(10 + ((idx - 1) / max(1, total)) * 86))
        stage = f"🎬 ({idx}/{total}) {e['title'][:42]}..."
        set_hb(isBusy=True, activeTaskId=tid, phase=stage, pct=pct, doneItems=done_cnt, totalItems=total)
        call_gas("updateTask", {"taskId": tid, "title": pl_title, "stage": stage, "pct": pct, "doneItems": done_cnt, "totalItems": total})
        ok, rec_id, info = process_one_video(e, dom, save_mp4, ch_id)
        if ok:
            done_ids.add(e["id"])
            done_cnt += 1
            last_rec_id = rec_id or last_rec_id
            log(f"[OK {done_cnt}/{total}] {e['title'][:45]} -> {info}")
        else:
            err_cnt += 1
            log(f"[ERR {idx}/{total}] {e['title'][:45]} -> {info}")
        cp["doneIds"] = list(done_ids)[-400:]
        call_gas("updateTask", {"taskId": tid, "stage": f"Xong {done_cnt}/{total} (lỗi {err_cnt})", "pct": min(98, int((done_cnt / max(1, total)) * 100)), "doneItems": done_cnt, "totalItems": total, "checkpoint": cp, "resultRecId": last_rec_id})

    final_st = "PARTIAL" if need_chain else ("ERROR" if done_cnt == 0 and err_cnt > 0 else "DONE")
    call_gas("updateTask", {
        "taskId": tid, "status": final_st, "title": pl_title,
        "stage": (f"⏳ Bàn giao phiên kế tiếp ({done_cnt}/{total})" if need_chain else f"✅ Hoàn tất {done_cnt}/{total}" + (f" (lỗi {err_cnt})" if err_cnt else "")),
        "pct": min(95, int((done_cnt / max(1, total)) * 100)) if need_chain else 100,
        "doneItems": done_cnt, "totalItems": total, "checkpoint": cp, "resultRecId": last_rec_id
    })
    return need_chain


def trigger_self_chain() -> None:
    tok = (os.environ.get("GH_DISPATCH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()
    repo = (os.environ.get("GITHUB_REPOSITORY") or "").strip()
    if tok and repo:
        try:
            requests.post(f"https://api.github.com/repos/{repo}/actions/workflows/vam-cloud-worker.yml/dispatches",
                          headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
                          json={"ref": "main", "inputs": {"trigger_reason": "self_chain"}}, timeout=20)
            log("[CHAIN] Da goi phien Cloud ke tiep!")
        except Exception as e:
            log(f"[CHAIN WARN] {e}")


def main() -> None:
    global GEMINI_KEYS, GROQ_API_KEY, DOMAINS_CFG, COOKIE_PATH, POT_ALIVE, STOP_HB
    if not GAS_URL or not SYNC_SECRET:
        log("[ERROR] Thieu VAM_GAS_EXEC_URL hoac VAM_SYNC_SECRET trong GitHub Secrets!")
        sys.exit(1)
    POT_ALIVE = check_pot_alive()
    pool = call_gas("fetchPool")
    if pool.get("status") != "ok":
        em = str(pool.get("message") or "")
        log(f"[ERROR] Khong nap duoc key pool: {em}")
        if "NODE_SECRET" in em:
            log("[HINT] Ban dang dan nham Link /exec cua Gmail phu (VAM_DRIVE_NODE_WORKER) vao GitHub Secret VAM_GAS_EXEC_URL! Hay doi sang Link /exec cua VAM CHINH!")
        sys.exit(1)
    GEMINI_KEYS = pool.get("geminiKeys") or []
    GROQ_API_KEY = GROQ_API_KEY or str(pool.get("groqKey") or "")
    DOMAINS_CFG = pool.get("domains") or {}
    yt_b64 = str(pool.get("ytCookieB64") or "").strip()
    if yt_b64:
        try:
            cp = os.path.join(tempfile.gettempdir(), "vam_yt_cookies.txt")
            Path(cp).write_text(base64.b64decode(yt_b64).decode("utf-8", errors="ignore"), encoding="utf-8")
            COOKIE_PATH = cp
        except Exception:
            pass
    log(f"=== VAM CLOUD WORKER v4.4 ONLINE | GeminiKeys={len(GEMINI_KEYS)} | Groq={'CO' if GROQ_API_KEY else 'KHONG'} | POT={'ON' if POT_ALIVE else 'OFF'} ===")
    threading.Thread(target=hb_loop, daemon=True).start()
    need_chain = False
    try:
        while rem_sec() > 280:
            cl = call_gas("claimNext")
            if cl.get("claimed") and cl.get("task"):
                set_hb(isWarmStandby=False)
                if run_task(cl["task"]):
                    need_chain = True
                    break
                continue
            # Warm standby 90s de don link moi trong 3s
            if WARM_STANDBY_SEC > 0 and rem_sec() > 300:
                until = time.time() + WARM_STANDBY_SEC
                got_new = False
                while time.time() < until and rem_sec() > 260:
                    set_hb(isBusy=False, isWarmStandby=True, activeTaskId="", phase=f"🔥 Trực nóng ({int(until - time.time())}s) — thêm link sẽ chạy ngay!", pct=100)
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
        set_hb(isBusy=False, isWarmStandby=False, activeTaskId="", phase="Đã hoàn tất phiên Cloud!", pct=100)
        STOP_HB = True
        try:
            call_gas("heartbeat", dict(HB_STATE), timeout=15)
        except Exception:
            pass
        if need_chain:
            trigger_self_chain()


if __name__ == "__main__":
    main()
