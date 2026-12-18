#!/usr/bin/env python3
"""VAM Forum Master Engine v9.5.0 (GD 2) — Zero-Loss 100% ALL Comments + 4-Tier S/A/B/C + Link & Product Radar.

Key Guarantees:
  1. ZERO-LOSS: Keeps 100% ALL comments (Pages 1 -> N), NEVER drops short/C-tier posts, NEVER truncates links at 6.
  2. CLEAN CONTEXT: Extracts reply-to author + 1-line quote snippet before stripping nested blockquotes.
  3. 4-TIER SCORING:
       - S (SIÊU QUAN TRỌNG): OP posts, real product/case-study with numbers, rich links/code, reacts >= 10, high-impact critique.
       - A (Ý TƯỞNG HAY / TÀI NGUYÊN): Practical methods, tools, prompts, warnings, >= 45w reasoned posts, reacts >= 3.
       - B (THẢO LUẬN THƯỜNG): Normal Q&A / discussion (12..44 words).
       - C (HÓNG / CHẤM / RÁC): Short reactions ("hóng", ".", "+1", "xin link") — STILL KEPT 100%, collapsible in UI!
  4. 100% LINK & PRODUCT RADAR: Deduplicates & classifies every link into GITHUB | APP | DRIVE | YOUTUBE | TOOL with author/page/context.
  5. 5TB TWO-TIER STORAGE: Saves full FORUM_ALL_POSTS.json + FORUM_RADAR.json to 96_VAM_FORUM_VAULT/<slug>_<tid>/ (0 Sheet bloat, 0 RAM lag).
"""
from __future__ import annotations

import html as _html
import json
import random
import re
import time
from collections import Counter
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

_FORUM_INTERNAL_RX = re.compile(
    r"^https?://(?:www\.|m\.)?(?:voz\.vn|tinhte\.vn|xamvn\.[a-z]+)(?:/|$|\?|#)|"
    r"^https?://(?:[\w-]+\.)?(?:pik\.vn|imgur\.com|ibb\.co|postimg\.cc|prnt\.sc|upanh\.tv)(?:/|$|\?|#)|"
    r"\.(?:png|jpg|jpeg|gif|webp|svg|ico|css|js|woff2?)(?:\?|$)",
    re.IGNORECASE,
)
_NUM_DATA_RX = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(%|k\b|tr\b|triệu|tỷ|usd|\$|vnd|đ\b|gb|tb|token|users?|người dùng|khách|doanh thu|mrr|arr|lượt|tháng|ngày|giờ)",
    re.IGNORECASE,
)
_DEBATE_RX = re.compile(
    r"\b(nhưng|tuy nhiên|sai|cẩn thận|bị bóp|đắt|rẻ|phí tiền|không nên|khuyên|so sánh|test thực tế|lỗi|giới hạn|chặn|lừa|scam|rủi ro|nhược điểm|bất cập|thực tế là)\b",
    re.IGNORECASE,
)
_IDEA_TOOL_RX = re.compile(
    r"\b(cách làm|kinh nghiệm|quy trình|workflow|prompt|stack|cursor|claude|gemini|groq|supabase|vercel|nextjs|react|python|extension|app|tool|saas|seo|keyword|ngách|miễn phí|open[- ]?source|github|hướng dẫn|tips?|mẹo|chia sẻ)\b",
    re.IGNORECASE,
)
_JUNK_ONLY_RX = re.compile(
    r"^(?:hóng|chấm|dot|\.+|\+1|up|ủn|ké|xin\s*(?:link|slot|info|in4|ib)|ib|check\s*ib|cảm ơn(?:\s+bác|\s+thớt|\s+ad)?|tks|thanks|hay\s+quá|đỉnh|ngon|xịn|ok|đánh dấu|lưu lại|note)[!.,\s?~]*$",
    re.IGNORECASE,
)


def slugify_forum(title: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "_", str(title or "Forum")).strip("_")[:42]
    return s or "Forum"


def clean_html_keep_newlines(h: str) -> str:
    s = re.sub(r"<script[^>]*>[\s\S]*?</script>|<style[^>]*>[\s\S]*?</style>", " ", h, flags=re.I)
    s = re.sub(r"<br\s*/?>|</p>|</div>|</li>|</tr>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = _html.unescape(s).replace("\xa0", " ")
    s = re.sub(r"[ \t]+", " ", s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def extract_reply_context_and_body(b_html: str) -> Tuple[Optional[Dict[str, str]], str]:
    """Extract first quoted reply context (author, postId, 1-line snippet) then strip nested blockquotes cleanly."""
    reply_to: Optional[Dict[str, str]] = None
    m_bq = re.search(r"<blockquote[^>]*>([\s\S]*?)</blockquote>", b_html, flags=re.I)
    if m_bq:
        full_bq = m_bq.group(0)
        m_au = re.search(r'data-quote="([^"]+)"', full_bq, flags=re.I)
        m_src = re.search(r'data-source="post:\s*(\d+)"', full_bq, flags=re.I)
        inner_bq = re.sub(r"<blockquote[^>]*>[\s\S]*?</blockquote>", " ", m_bq.group(1), flags=re.I)
        snip = clean_html_keep_newlines(inner_bq).replace("\n", " ")[:180].strip()
        au = _html.unescape(m_au.group(1)).strip() if m_au else ""
        pid = m_src.group(1).strip() if m_src else ""
        if au or pid or snip:
            reply_to = {"author": au, "postId": pid, "snippet": snip}

    # Iteratively strip nested blockquotes from main post body
    no_bq = b_html
    for _ in range(5):
        nxt = re.sub(r"<blockquote[^>]*>[\s\S]*?</blockquote>", " ", no_bq, flags=re.I)
        if nxt == no_bq:
            break
        no_bq = nxt
    return reply_to, clean_html_keep_newlines(no_bq)


def extract_all_clean_links(html_or_text: str) -> List[str]:
    """Extract 100% ALL external links (ZERO cap!) with deduplication & noise filtering."""
    raw_urls = re.findall(r"https?://[^\s\"'<>\]\)]+", str(html_or_text or ""))
    out: List[str] = []
    seen = set()
    for u in raw_urls:
        c = _html.unescape(u).rstrip(".,;:!?)")
        if len(c) < 10 or _FORUM_INTERNAL_RX.search(c):
            continue
        norm = c.lower().rstrip("/")
        if norm in seen:
            continue
        seen.add(norm)
        out.append(c)
    return out


def classify_link_category(url: str) -> str:
    lo = str(url or "").lower()
    if "github.com/" in lo or "gitlab.com/" in lo:
        return "GITHUB"
    if "drive.google.com" in lo or "docs.google.com" in lo or "mega.nz" in lo or "fshare.vn" in lo:
        return "DRIVE"
    if "youtube.com" in lo or "youtu.be" in lo or "tiktok.com" in lo:
        return "YOUTUBE"
    if re.search(
        r"(?:vercel\.app|netlify\.app|pages\.dev|web\.app|firebaseapp\.com|herokuapp\.com|railway\.app|render\.com|"
        r"chromewebstore\.google\.com|chrome\.google\.com/webstore|apps\.apple\.com|play\.google\.com|"
        r"\.(?:app|ai|io|dev|tools|so|co|sh)(?:/|$))",
        lo,
    ):
        return "APP"
    return "TOOL"


def score_and_classify_post(post: Dict[str, Any]) -> Dict[str, Any]:
    """Assign 4-Tier (S | A | B | C), numeric score, and semantic tags — NEVER drops any post!"""
    txt = str(post.get("text") or "").strip()
    is_op = bool(post.get("isOP"))
    page = int(post.get("page") or 1)
    reacts = int(post.get("reacts") or 0)
    links = list(post.get("links") or [])
    codes = list(post.get("codes") or [])
    wcnt = len(txt.split())

    has_num = bool(_NUM_DATA_RX.search(txt))
    has_deb = bool(_DEBATE_RX.search(txt))
    has_idea = bool(_IDEA_TOOL_RX.search(txt))
    is_junk_phrase = (wcnt <= 8 and not links and not codes and reacts < 2 and bool(_JUNK_ONLY_RX.match(txt)))

    tags: List[str] = []
    if is_op:
        tags.append("OP")
    if links:
        tags.append("LINK")
    if codes:
        tags.append("CODE")
    if has_num:
        tags.append("DATA")
    if has_idea:
        tags.append("IDEA")
    if has_deb:
        tags.append("DEBATE")
    if reacts >= 10:
        tags.append("HOT")

    # 4-Tier Classification: S (Super Important) | A (Great Idea/Resource) | B (Normal) | C (Short/Junk — kept!)
    if is_op and (page == 1 or wcnt >= 20 or links):
        tier = "S"
        score = 130 + (40 if page == 1 else 0) + min(40, reacts * 3) + len(links) * 8
    elif (links and (wcnt >= 18 or has_num or has_idea)) or reacts >= 10 or (wcnt >= 55 and has_num and (has_idea or has_deb)) or (codes and wcnt >= 30):
        tier = "S"
        score = 88 + min(45, reacts * 4) + len(links) * 10 + len(codes) * 12 + (12 if has_num else 0)
    elif links or codes or reacts >= 3 or (wcnt >= 45 and (has_idea or has_deb or has_num)) or wcnt >= 80:
        tier = "A"
        score = 45 + min(30, reacts * 4) + len(links) * 8 + len(codes) * 10 + min(25, wcnt // 5)
    elif is_junk_phrase or (wcnt < 12 and not links and not codes and reacts < 2):
        tier = "C"
        score = max(1, reacts * 2)
    else:
        tier = "B"
        score = 18 + min(20, wcnt // 3) + reacts * 3 + (6 if has_deb else 0)

    post["tier"] = tier
    post["score"] = int(score)
    post["tags"] = tags
    post["wordCount"] = wcnt
    return post


def parse_forum_page_zero_loss(
    mode: str,
    raw: str,
    page_num: int,
    op_name_ref: List[str],
) -> Tuple[str, str, int, List[Dict[str, Any]]]:
    """Parse XenForo/VOZ/TinhTe/Markdown forum page keeping 100% ALL comments & 100% ALL links."""
    title, box, max_pg = "", "", page_num
    posts: List[Dict[str, Any]] = []

    if mode == "html":
        mt = re.search(r'<h1[^>]*class="[^"]*p-title-value[^"]*"[^>]*>([\s\S]*?)</h1>|<title>([\s\S]*?)</title>', raw, re.I)
        if mt:
            title = clean_html_keep_newlines(mt.group(1) or mt.group(2) or "").replace("| theNEXTvoz", "").strip()[:160]
        bcs = re.findall(r'itemprop="name">([^<]{2,50})<', raw, re.I)
        if bcs:
            box = _html.unescape(bcs[-1]).strip()
        for mp in re.finditer(r"/page-(\d+)", raw):
            n = int(mp.group(1))
            if n > max_pg and n <= 500:
                max_pg = n

        arts = re.findall(r'<article[^>]*class="[^"]*message--post[^"]*"[\s\S]*?</article>', raw, re.I)
        for idx, art in enumerate(arts):
            mpid = re.search(r'data-content="post-(\d+)"|id="js-post-(\d+)"', art, re.I)
            pid = (mpid.group(1) or mpid.group(2)) if mpid else f"p{page_num}_{idx}"
            mau = re.search(r'data-author="([^"]+)"', art, re.I)
            author = _html.unescape(mau.group(1)).strip() if mau else "Anon"
            if not op_name_ref[0] and page_num == 1 and idx == 0:
                op_name_ref[0] = author
            is_op = bool(op_name_ref[0] and author.lower() == op_name_ref[0].lower())
            mtm = re.search(r'datetime="([^"]+)"', art, re.I)
            tm = mtm.group(1) if mtm else ""

            # Parse reacts count from XenForo reactionsBar
            reacts = 0
            m_rb = re.search(r'class="[^"]*reactionsBar-link[^"]*"[^>]*>([\s\S]*?)</a>', art, re.I)
            if m_rb:
                rb_txt = clean_html_keep_newlines(m_rb.group(1))
                m_oth = re.search(r"(\d+)\s*(?:others|người khác)", rb_txt, re.I)
                if m_oth:
                    reacts = int(m_oth.group(1)) + 3
                else:
                    reacts = max(1, rb_txt.count(",") + (2 if re.search(r"\b(?:and|và)\b", rb_txt, re.I) else 1))

            mb = (
                re.search(r'<div[^>]*class="[^"]*bbWrapper[^"]*"[^>]*>([\s\S]*?)</div>\s*<div[^>]*class="js-selectToQuote', art, re.I)
                or re.search(r'<div[^>]*class="[^"]*bbWrapper[^"]*"[^>]*>([\s\S]*?)</div>', art, re.I)
            )
            b_html = mb.group(1) if mb else art
            reply_to, txt = extract_reply_context_and_body(b_html)
            # Extract links ONLY from non-quoted body so quoted links aren't misattributed!
            no_bq_html = b_html
            for _ in range(5):
                nxt_h = re.sub(r"<blockquote[^>]*>[\s\S]*?</blockquote>", " ", no_bq_html, flags=re.I)
                if nxt_h == no_bq_html:
                    break
                no_bq_html = nxt_h
            links = extract_all_clean_links(no_bq_html)
            codes = [clean_html_keep_newlines(c)[:600] for c in re.findall(r"<(?:pre|code)[^>]*>([\s\S]*?)</(?:pre|code)>", no_bq_html, re.I) if len(clean_html_keep_newlines(c)) > 15][:4]

            txt = txt[:5500]
            if not txt and not links and not codes:
                continue
            p_obj: Dict[str, Any] = {
                "postId": str(pid),
                "page": page_num,
                "author": author,
                "isOP": is_op,
                "time": tm,
                "reacts": reacts,
                "replyTo": reply_to,
                "text": txt,
                "links": links,
                "codes": codes,
            }
            posts.append(score_and_classify_post(p_obj))
    else:
        mt = re.search(r"^Title:\s*(.+)$", raw, re.M)
        if mt:
            title = mt.group(1).replace("| theNEXTvoz", "").strip()[:160]
        for mp in re.finditer(r"/page-(\d+)", raw):
            n = int(mp.group(1))
            if n > max_pg and n <= 500:
                max_pg = n
        chunks = re.split(r"(?m)(?=^#{1,4}\s+\[|^\*{2}[A-Za-z0-9_.\-]{2,30}\*{2}|\n\s*#\d+\s*\n)", raw)
        for idx, ch in enumerate(chunks):
            m_au_j = re.search(r"\[([A-Za-z0-9_.\-]{2,32})\]\(https?://(?:www\.)?(?:voz\.vn|tinhte\.vn)/(?:u|members)/[^)]+\)", ch, re.I)
            real_au_j = m_au_j.group(1).strip() if m_au_j else ""
            txt = re.sub(r"!\[[^\]]*\]\([^)]+\)|\[\s*\]\([^)]*\)|\[[^\]]*\]\(\s*javascript:[^)]*\)", "", ch, flags=re.I)
            txt = re.sub(r"\[([^\]]{1,140})\]\((https?://(?:www\.|m\.)?(?:voz\.vn|tinhte\.vn)[^)]*)\)", lambda m: "" if (re.search(r"/(?:u|members|p|reactions|feeds|search|forums|whats-new)/", m.group(2), re.I) or re.match(r"^(?:diễn đàn|bảng tin|bài viết mới|tìm kiếm diễn đàn|tìm kiếm|nóng|thịnh hành|mới|dành cho bạn|đăng nhập|đăng ký|#\d+|\d{1,2}/\d{1,2}/\d{2,4})$", m.group(1).strip(), re.I)) else m.group(1).strip(), txt, flags=re.I)
            txt = re.sub(r"https?://(?:www\.|m\.)?(?:voz\.vn|tinhte\.vn)[^\s<>\]\)]*|https?://(?:[\w-]+\.)?pik\.vn[^\s<>\]\)]*", "", txt, flags=re.I)
            cl_lines = []
            for ln0 in txt.splitlines():
                ln = re.sub(r"^\s*(?:>\s*)+", "", ln0).strip()
                ln = re.sub(r"^#{1,6}\s*", "", ln).strip()
                ln_nb = re.sub(r"^[\-\*•▪►]\s*", "", ln).strip()
                if not ln_nb or re.match(r"^(?:Title|URL Source|Final URL|Published Time|Markdown Content|Image\s+\d+|Video\s+\d+|\[?Post\s+\d+\]?|Senior Member|Junior Member|New Member|Active Member|Well-Known Member|Member|Moderator|#\d+|\d{1,2}/\d{1,2}/\d{2,4}|Diễn đàn|Bảng tin|Bài viết mới|Tìm kiếm|x\s*Chỉ tìm kiếm|Bởi\s*:|Nóng|Thịnh hành|Dành cho bạn|Có gì mới|Nội dung nổi bật|Trình đơn|Cài đặt|Cách cài đặt ứng dụng|Xem video dưới đây|Ghi chú\s*:\s*Tính năng này|App chính chủ của VOZ|Cảm xúc\s*:?|AD\s*[·•:\-]\s*\d+|pik\.vn$)", ln_nb, re.I):
                    continue
                if re.fullmatch(r"[\-\*•#.,;:!?…()\[\]\s]+", ln_nb):
                    continue
                if not cl_lines and real_au_j and ln_nb.lower() == real_au_j.lower():
                    continue
                cl_lines.append(ln)
            txt = "\n".join(cl_lines)[:5000]
            if len(txt) < 3:
                continue
            is_op = (page_num == 1 and idx <= 1)
            links = extract_all_clean_links(txt)
            p_obj = {
                "postId": f"m{page_num}_{idx}",
                "page": page_num,
                "author": real_au_j or ("OP" if is_op else f"Member#{idx+1}"),
                "isOP": is_op,
                "time": "",
                "reacts": 0,
                "replyTo": None,
                "text": txt,
                "links": links,
                "codes": [],
            }
            posts.append(score_and_classify_post(p_obj))

    return title, box, max_pg, posts


def build_forum_radar_and_stats(all_posts: List[Dict[str, Any]], thread_url: str = "") -> Dict[str, Any]:
    """Build 100% Link & Product Radar, Tier Counts, Top Authors & Page Heat Index."""
    tier_counts = {"S": 0, "A": 0, "B": 0, "C": 0, "ALL": len(all_posts)}
    author_stats: Dict[str, Dict[str, Any]] = {}
    page_map: Dict[int, Dict[str, int]] = {}
    link_map: Dict[str, Dict[str, Any]] = {}

    for p in all_posts:
        # Ensure every post has v9.5 scoring even if resumed from older CP
        if p.get("tier") not in ("S", "A", "B", "C"):
            score_and_classify_post(p)
        t = str(p.get("tier") or "B")
        tier_counts[t] = tier_counts.get(t, 0) + 1

        pg = int(p.get("page") or 1)
        if pg not in page_map:
            page_map[pg] = {"page": pg, "total": 0, "s": 0, "a": 0, "links": 0}
        page_map[pg]["total"] += 1
        if t == "S":
            page_map[pg]["s"] += 1
        elif t == "A":
            page_map[pg]["a"] += 1
        page_map[pg]["links"] += len(p.get("links") or [])

        au = str(p.get("author") or "Anon")
        if au not in author_stats:
            author_stats[au] = {"author": au, "isOP": bool(p.get("isOP")), "total": 0, "s": 0, "a": 0, "links": 0, "score": 0}
        author_stats[au]["total"] += 1
        author_stats[au]["score"] += int(p.get("score") or 0)
        author_stats[au]["links"] += len(p.get("links") or [])
        if t == "S":
            author_stats[au]["s"] += 1
        elif t == "A":
            author_stats[au]["a"] += 1

        # Collect 100% ALL Links into deduped Radar
        ctx_clean = re.sub(r"\s+", " ", str(p.get("text") or "")).strip()[:280]
        for u in (p.get("links") or []):
            norm_u = str(u).strip().lower().rstrip("/")
            if not norm_u:
                continue
            if norm_u in link_map:
                link_map[norm_u]["mentionCount"] += 1
                if int(p.get("score") or 0) > link_map[norm_u]["score"]:
                    link_map[norm_u]["context"] = ctx_clean
                    link_map[norm_u]["score"] = int(p.get("score") or 0)
                continue
            dom = urlparse(u).netloc.replace("www.", "")
            cat = classify_link_category(u)
            link_map[norm_u] = {
                "url": u,
                "category": cat,
                "domain": dom,
                "context": ctx_clean,
                "author": au,
                "isOP": bool(p.get("isOP")),
                "page": pg,
                "postId": str(p.get("postId") or ""),
                "reacts": int(p.get("reacts") or 0),
                "tier": t,
                "score": int(p.get("score") or 0),
                "mentionCount": 1,
            }

    cat_rank = {"APP": 0, "GITHUB": 1, "DRIVE": 2, "YOUTUBE": 3, "TOOL": 4}
    links_radar = sorted(
        link_map.values(),
        key=lambda x: (cat_rank.get(x["category"], 9), -x["mentionCount"], -x["score"], x["page"]),
    )
    top_authors = sorted(
        author_stats.values(),
        key=lambda x: (-x["s"], -x["a"], -x["links"], -x["score"]),
    )[:20]
    page_index = [page_map[k] for k in sorted(page_map.keys())]

    return {
        "tierCounts": tier_counts,
        "linksRadar": links_radar,
        "linkCount": len(links_radar),
        "topAuthors": top_authors,
        "pageIndex": page_index,
    }


def _extract_json_safe(raw: str) -> Optional[Dict[str, Any]]:
    s = str(raw or "").strip()
    s = re.sub(r"^```(?:json)?\s*\n?", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\n?```\s*$", "", s).strip()
    m = re.search(r"\{[\s\S]*\}", s)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def run_forum_ai_map_reduce(
    title: str,
    all_posts: List[Dict[str, Any]],
    radar_stats: Dict[str, Any],
    call_ai: Callable[[str, int, bool], Tuple[bool, str]],
    on_phase: Callable[[str, int], None],
    log: Callable[[str], None],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Map-Reduce over ALL S & A tier posts to produce Top Ranked Ideas, Debate 2 Sides, Timeline & 10 Blocks."""
    # Pick ALL S-tier + top A-tier (up to 600 high-signal posts across entire thread!)
    s_posts = [p for p in all_posts if p.get("tier") == "S"]
    a_posts = sorted([p for p in all_posts if p.get("tier") == "A"], key=lambda x: -int(x.get("score") or 0))
    selected = s_posts + a_posts[: max(0, 600 - len(s_posts))]
    if not selected:
        selected = all_posts[:120]
    selected.sort(key=lambda x: (int(x.get("page") or 1), -int(x.get("score") or 0)))

    buckets: List[Tuple[str, List[Dict[str, Any]]]] = []
    cur_b: List[Dict[str, Any]] = []
    ps0 = pe0 = 1
    for p in selected:
        pno = int(p.get("page") or 1)
        if not cur_b:
            ps0 = pe0 = pno
        if (pno - ps0 >= 12 or len(cur_b) >= 32) and len(cur_b) >= 6:
            buckets.append((f"Trang {ps0}–{pe0}", cur_b))
            cur_b, ps0, pe0 = [p], pno, pno
        else:
            cur_b.append(p)
            pe0 = max(pe0, pno)
    if cur_b:
        buckets.append((f"Trang {ps0}–{pe0}", cur_b))

    chunks_out: List[Dict[str, Any]] = []
    all_map_ideas: List[Dict[str, Any]] = []
    for bi, (rlbl, bposts) in enumerate(buckets, 1):
        on_phase(f"🔬 AI bóc ý tưởng chặng {bi}/{len(buckets)} ({rlbl})...", 72 + int((bi / max(1, len(buckets))) * 16))
        blob = "\n".join(
            f"[Trang {p.get('page')} · #{p.get('postId')} @{p.get('author')}{' (OP)' if p.get('isOP') else ''} · Tầng {p.get('tier')}{' · 👍'+str(p.get('reacts')) if p.get('reacts') else ''}]: "
            + str(p.get("text") or "")[:550]
            + ((" | LINKS: " + ", ".join((p.get("links") or [])[:4])) if p.get("links") else "")
            for p in bposts
        )
        pr_c = (
            f'Bạn là Chuyên gia Khai Thác Tri Thức Cộng Đồng. Đọc chặng {rlbl} của thớt Forum "{title}". '
            f'Trả về DUY NHẤT 1 JSON hợp lệ (KHÔNG giải thích ngoài JSON):\n'
            f'{{"pages":"{rlbl}","summary":"2-3 câu diễn biến chính","keyShift":"Chuyển biến quan điểm/cập nhật đáng chú ý",'
            f'"topIdeas":[{{"title":"Tên sản phẩm / ý tưởng / mẹo ngắn gọn","level":"SIÊU QUAN TRỌNG hoặc RẤT HAY","detail":"2 câu cụ thể (giữ số liệu, tech stack, kết quả thật)","quote":"1 câu nguyên văn đắt giá nhất (nếu có)","cite":"Trang X · #postId @Author","link":"URL thật từ bài (nếu có, cấm bịa)"}}],'
            f'"pros":[{{"point":"Luận điểm ủng hộ cụ thể","cite":"Trang X · #id @Author"}}],'
            f'"cons":[{{"point":"Phản biện / cảnh báo / điểm gãy thực tế","cite":"Trang X · #id @Author"}}],'
            f'"resources":["Công cụ / Link thật kèm Trang X · #id"]}}\n\n'
            + blob[:21000]
        )
        ok_c, txt_c = call_ai(pr_c, 4096, True)
        if ok_c:
            obj_c = _extract_json_safe(txt_c) or {"pages": rlbl, "summary": txt_c[:400], "topIdeas": [], "pros": [], "cons": [], "resources": []}
            chunks_out.append(obj_c)
            for id_it in (obj_c.get("topIdeas") or []):
                if isinstance(id_it, dict) and id_it.get("title"):
                    all_map_ideas.append(id_it)

    on_phase("⚖️ AI tổng hợp Radar Siêu Ý Tưởng, Tranh Luận 2 Chiều & 10 Khối...", 90)
    op_post = next((p for p in all_posts if p.get("isOP") and int(p.get("page") or 1) == 1), all_posts[0] if all_posts else None)
    tc = radar_stats.get("tierCounts") or {}
    top_links_ctx = "\n".join(
        f"- [{lk['category']}] {lk['url']} (@{lk['author']}, Tr.{lk['page']} #{lk['postId']}): {lk['context'][:130]}"
        for lk in (radar_stats.get("linksRadar") or [])[:45]
    )
    pr_syn = (
        f'Bạn là Kiến Trúc Sư Tri Thức & Nhà Phản Biện Sắc Sảo. Tổng hợp toàn bộ thớt Forum "{title}" '
        f'({len(all_posts)} bình luận toàn thớt · Tầng S: {tc.get("S", 0)} · Tầng A: {tc.get("A", 0)} · {radar_stats.get("linkCount", 0)} link thật) '
        f'thành DUY NHẤT 1 JSON tiếng Việt có dấu (bảng Markdown phải xuống dòng mỗi hàng, CẤM bịa URL giả):\n'
        f'{{"consensus":{{"verdict":"Kết luận 1 câu sắc bén","proPct":65,"conPct":35,"score":8.5,"summary":"3-4 câu tổng hợp toàn cục","actionNow":"Lời khuyên hành động thực dụng ngay lúc này"}},'
        f'"topIdeas":[{{"title":"Tên ý tưởng / sản phẩm / bài học nổi bật","level":"SIÊU QUAN TRỌNG hoặc RẤT HAY","detail":"2-3 câu rõ cơ chế, số liệu, kết quả thật","quote":"Câu trích dẫn đắt giá (nếu có)","cite":"Trang X · #id @Author","link":"URL thật nếu có"}}],'
        f'"debate":{{"pros":[{{"point":"...","cite":"Trang X · #id"}}],"cons":[{{"point":"...","cite":"Trang X · #id"}}],"hiddenLimits":["Chi phí ẩn / Rủi ro 1","Giới hạn ẩn 2","Khi nào KHÔNG nên làm theo"]}},'
        f'"timeline":[{{"pages":"Trang 1–12","summary":"...","keyShift":"..."}}],'
        f'"tags":["Tag1","Tag2","Tag3","Tag4"],'
        f'"blocks10Md":"Bài Markdown đầy đủ ## KHỐI 1 đến ## KHỐI 10 (mỗi hàng bảng Markdown 1 dòng riêng, giữ dẫn chứng Trang X · #id)"}}\n\n'
        f'=== BÀI MỞ THỚT (OP) ===\n{str((op_post or {}).get("text") or "")[:3000]}\n\n'
        f'=== KHO LINK THẬT TRONG THỚT ===\n{top_links_ctx[:5000]}\n\n'
        f'=== CÁC CHẶNG & Ý TƯỞNG ĐÃ BÓC ===\n{json.dumps(chunks_out, ensure_ascii=False)[:22000]}'
    )
    ok_s, txt_s = call_ai(pr_syn, 8192, False)
    syn_obj: Dict[str, Any] = {}
    if ok_s:
        syn_obj = _extract_json_safe(txt_s) or {"consensus": {"verdict": title, "proPct": 50, "conPct": 50, "score": 8, "summary": txt_s[:350]}, "blocks10Md": txt_s}
    # Merge map ideas if synthesis returned too few
    if len(syn_obj.get("topIdeas") or []) < 4 and all_map_ideas:
        seen_t = set()
        merged_id = []
        for it in (syn_obj.get("topIdeas") or []) + all_map_ideas:
            k = str((it or {}).get("title") or "").strip().lower()[:60]
            if k and k not in seen_t:
                seen_t.add(k)
                merged_id.append(it)
        syn_obj["topIdeas"] = merged_id[:25]
    return chunks_out, syn_obj


def run_forum_zero_loss_task(
    task: Dict[str, Any],
    fetch_page_fn: Callable[[str], Tuple[str, str]],
    call_gas: Callable[..., Dict[str, Any]],
    call_ai: Callable[[str, int, bool], Tuple[bool, str]],
    set_hb: Callable[..., None],
    log: Callable[[str], None],
    rem_sec: Callable[[], float],
    cap_pages: int = 200,
) -> bool:
    """Full Zero-Loss Forum Harvester (100% ALL Comments + 5TB Vault + 4-Tier + Link Radar + Self-Chain)."""
    tid, url, dom = str(task["id"]), str(task["url"]), str(task.get("domainCode") or "VIBE_AI")
    clean_u = re.sub(r"/page-\d+/?$", "", re.sub(r"[#?].*$", "", url.strip())).rstrip("/")
    cp = task.get("checkpoint") if isinstance(task.get("checkpoint"), dict) else {}
    last_done = int(cp.get("lastPageDone") or 0)
    max_pages = int(cp.get("totalPages") or 0)
    title = str(cp.get("title") or task.get("title") or clean_u)[:150]
    box_name = str(cp.get("box") or "")
    op_ref = [str(cp.get("opAuthor") or "")]
    vault_rel = str(cp.get("vaultRelPath") or f"96_VAM_FORUM_VAULT/{slugify_forum(title)}_{tid}")
    cp_file_id = str(cp.get("cpPostsFileId") or "")

    all_posts: List[Dict[str, Any]] = []
    if cp_file_id and last_done > 0:
        try:
            rd = call_gas("forumReadVault", {"fileId": cp_file_id}, timeout=45)
            if rd.get("status") == "ok" and rd.get("content"):
                loaded = json.loads(rd["content"])
                if isinstance(loaded, list):
                    all_posts = loaded
                    log(f"[FORUM CP RESTORE] Restored {len(all_posts)} ALL comments up to page {last_done}!")
        except Exception as e_r:
            log(f"[FORUM CP WARN] {e_r}")
    if not all_posts and last_done > 0:
        last_done = 0

    seen_ids = {str(p.get("postId")) for p in all_posts if isinstance(p, dict)}
    need_chain = False
    pg = last_done + 1

    while True:
        if max_pages > 0 and pg > min(max_pages, cap_pages):
            break
        if rem_sec() < 420 and pg > 1:
            need_chain = True
            break
        p_url = clean_u if pg == 1 else f"{clean_u}/page-{pg}"
        pct_now = min(70, int(5 + ((pg - 1) / max(1, min(max_pages or 10, cap_pages))) * 65))
        set_hb(
            isBusy=True, activeTaskId=tid, activeTaskTitle=title[:110],
            phase=f"💬 Cào ALL Forum trang {pg}/{max_pages or '?'} ({len(all_posts)} cmt)...",
            pct=pct_now, doneItems=pg - 1, totalItems=max_pages or pg,
        )
        mode, raw = fetch_page_fn(p_url)
        if not raw:
            if pg == 1:
                call_gas("updateTask", {
                    "taskId": tid, "status": "ERROR",
                    "stage": "🔒 Forum bị Cloudflare chặn IP Cloud",
                    "errorMsg": "Cloudflare chặn IP máy ảo — bật PC Edge Worker 1-Click (CHAY_FB_CMT_VA_VOZ_EDGE_1_CLICK.bat) để cào bằng IP nhà!",
                    "pct": 0,
                })
                return False
            break

        t_pg, b_pg, mp_pg, ps = parse_forum_page_zero_loss(mode, raw, pg, op_ref)
        if t_pg and (pg == 1 or title.startswith("http")):
            title = t_pg
            if not cp.get("vaultRelPath"):
                vault_rel = f"96_VAM_FORUM_VAULT/{slugify_forum(title)}_{tid}"
        if b_pg and not box_name:
            box_name = b_pg
        if mp_pg > max_pages:
            max_pages = mp_pg

        for p in ps:
            pid_s = str(p.get("postId") or "")
            if pid_s and pid_s not in seen_ids:
                seen_ids.add(pid_s)
                all_posts.append(p)
        last_done = pg

        if pg % 5 == 0 or pg == 1:
            sv_cp = call_gas("forumSaveVault", {
                "vaultRelPath": f"{vault_rel}/checkpoints",
                "fileName": "FORUM_CP_POSTS.json",
                "content": json.dumps(all_posts, ensure_ascii=False),
                "existingFileId": cp_file_id,
            }, timeout=65)
            if sv_cp.get("status") == "ok" and sv_cp.get("fileId"):
                cp_file_id = str(sv_cp["fileId"])
            cp.update({
                "title": title, "box": box_name, "opAuthor": op_ref[0],
                "totalPages": max_pages, "lastPageDone": last_done,
                "totalPosts": len(all_posts), "vaultRelPath": vault_rel,
                "cpPostsFileId": cp_file_id,
            })
            call_gas("updateTask", {
                "taskId": tid, "status": "PROCESSING", "title": title,
                "stage": f"💬 Đã cào {last_done}/{max_pages} trang ({len(all_posts)} ALL cmt · đã lưu CP 5TB)",
                "pct": pct_now, "doneItems": last_done, "totalItems": max_pages, "checkpoint": cp,
            })
        if max_pages == 0 or pg >= min(max_pages, cap_pages):
            break
        pg += 1
        time.sleep(random.uniform(0.9, 1.5))

    if need_chain:
        sv_cp = call_gas("forumSaveVault", {
            "vaultRelPath": f"{vault_rel}/checkpoints",
            "fileName": "FORUM_CP_POSTS.json",
            "content": json.dumps(all_posts, ensure_ascii=False),
            "existingFileId": cp_file_id,
        }, timeout=65)
        if sv_cp.get("status") == "ok" and sv_cp.get("fileId"):
            cp_file_id = str(sv_cp["fileId"])
        cp.update({
            "title": title, "box": box_name, "opAuthor": op_ref[0],
            "totalPages": max_pages, "lastPageDone": last_done,
            "totalPosts": len(all_posts), "vaultRelPath": vault_rel,
            "cpPostsFileId": cp_file_id,
        })
        call_gas("updateTask", {
            "taskId": tid, "status": "PARTIAL", "title": title,
            "stage": f"⏳ Lưu Checkpoint Forum trang {last_done}/{max_pages} ({len(all_posts)} ALL cmt) — tự nối ca...",
            "pct": min(70, int((last_done / max(1, max_pages)) * 70)),
            "doneItems": last_done, "totalItems": max_pages, "checkpoint": cp,
        })
        return True

    # Build 100% Link Radar + Tier Counts + Top Authors + Page Heat Index
    radar_stats = build_forum_radar_and_stats(all_posts, clean_u)
    chunks_out, syn_obj = run_forum_ai_map_reduce(
        title, all_posts, radar_stats, call_ai,
        lambda ph, pc: set_hb(isBusy=True, activeTaskId=tid, activeTaskTitle=title[:110], phase=ph, pct=pc),
        log,
    )

    # Save 100% ALL Comments + Full Radar to Drive 5TB (ZERO-LOSS!)
    set_hb(isBusy=True, activeTaskId=tid, activeTaskTitle=title[:110], phase=f"☁️ Đang lưu 100% {len(all_posts)} bình luận & {radar_stats['linkCount']} link lên Drive 5TB...", pct=95)
    site_lbl = "VOZ" if "voz.vn" in clean_u.lower() else ("TinhTe" if "tinhte.vn" in clean_u.lower() else urlparse(clean_u).netloc)
    all_posts_payload = {
        "schemaVer": 2, "site": site_lbl, "box": box_name, "title": title, "threadUrl": clean_u,
        "totalPages": max_pages or 1, "lastPageDone": last_done, "totalPosts": len(all_posts),
        "opAuthor": op_ref[0], "tierCounts": radar_stats["tierCounts"],
        "pageIndex": radar_stats["pageIndex"], "posts": all_posts,
    }
    radar_payload = {
        "schemaVer": 2, "title": title, "threadUrl": clean_u,
        "tierCounts": radar_stats["tierCounts"],
        "linksRadar": radar_stats["linksRadar"],
        "topAuthors": radar_stats["topAuthors"],
        "topIdeas": syn_obj.get("topIdeas") or [],
        "pageIndex": radar_stats["pageIndex"],
    }
    sv_all = call_gas("forumSaveVault", {"vaultRelPath": vault_rel, "fileName": "FORUM_ALL_POSTS.json", "content": json.dumps(all_posts_payload, ensure_ascii=False)}, timeout=75)
    sv_rad = call_gas("forumSaveVault", {"vaultRelPath": vault_rel, "fileName": "FORUM_RADAR.json", "content": json.dumps(radar_payload, ensure_ascii=False)}, timeout=65)

    op_post = next((p for p in all_posts if p.get("isOP") and int(p.get("page") or 1) == 1), all_posts[0] if all_posts else None)
    # Keep top 120 S/A posts as instant preview inside B3 record; 100% ALL posts live in allPostsFileId on 5TB!
    top_preview = sorted([p for p in all_posts if p.get("tier") in ("S", "A")], key=lambda x: (-int(x.get("score") or 0), int(x.get("page") or 1)))[:120]
    slim_preview = [dict(p, text=str(p.get("text") or "")[:1100]) for p in top_preview]

    forum_payload = {
        "schemaVer": 2, "site": site_lbl, "box": box_name, "title": title, "threadUrl": clean_u,
        "totalPages": max_pages or 1, "lastPageDone": last_done, "totalPosts": len(all_posts),
        "opAuthor": op_ref[0], "opPost": op_post,
        "allPostsFileId": str(sv_all.get("fileId") or ""),
        "radarFileId": str(sv_rad.get("fileId") or ""),
        "vaultFolderUrl": str(sv_all.get("folderUrl") or sv_rad.get("folderUrl") or ""),
        "tierCounts": radar_stats["tierCounts"],
        "linkCount": radar_stats["linkCount"],
        "topAuthors": radar_stats["topAuthors"][:15],
        "pageIndex": radar_stats["pageIndex"],
        "linksRadar": radar_stats["linksRadar"][:80],
        "topIdeas": (syn_obj.get("topIdeas") or [])[:25],
        "goldPosts": slim_preview,
        "chunks": chunks_out,
        "synthesis": syn_obj or None,
    }
    sv = call_gas("pushForum", {"forumData": forum_payload, "domainCode": dom}, timeout=110)
    rid = str(sv.get("recordId") or "")
    tc = radar_stats["tierCounts"]
    cp.update({
        "title": title, "box": box_name, "opAuthor": op_ref[0],
        "totalPages": max_pages or 1, "lastPageDone": last_done,
        "totalPosts": len(all_posts), "tierCounts": tc,
        "linkCount": radar_stats["linkCount"], "allPostsFileId": forum_payload["allPostsFileId"],
    })
    call_gas("updateTask", {
        "taskId": tid, "status": "DONE" if rid else "ERROR", "title": title,
        "stage": (f"✅ Forum 100%: {len(all_posts)} ALL cmt (🔴S:{tc['S']} 🟡A:{tc['A']} 🔗{radar_stats['linkCount']} link)" if rid else "Lỗi lưu hồ sơ Forum"),
        "pct": 100 if rid else 0, "doneItems": last_done, "totalItems": max_pages or 1,
        "checkpoint": cp, "resultRecId": rid, "errorMsg": "" if rid else str(sv.get("message") or "pushForum failed"),
    })
    return False
