#!/usr/bin/env python3
"""VAM Book Engine GD3 — Self-Contained Mobile HTML Reader Packager + Auto-QA."""
from __future__ import annotations

import html
import re
from typing import Any, Dict, List, Tuple

_CSS_READER = """
:root{--bg:#f8fafc;--card:#ffffff;--ink:#0f172a;--muted:#475569;--bdr:#cbd5e1;--acc:#ea580c;}
@media(prefers-color-scheme:dark){:root{--bg:#0f172a;--card:#1e293b;--ink:#f1f5f9;--muted:#94a3b8;--bdr:#334155;--acc:#fb923c;}}
*{box-sizing:border-box;}
body{margin:0;background:var(--bg);color:var(--ink);font-family:system-ui,-apple-system,'Segoe UI',Roboto,sans-serif;line-height:1.72;font-size:17px;}
.wrap{max-width:860px;margin:0 auto;padding:16px 14px 48px;}
.hdr{background:var(--card);border:2px solid var(--bdr);border-left:6px solid var(--acc);border-radius:12px;padding:14px 16px;margin-bottom:16px;}
.hdr h1{margin:0 0 6px;font-size:1.35rem;line-height:1.3;}
.meta{font-size:0.85rem;color:var(--muted);}
.toc{background:var(--card);border:1.5px solid var(--bdr);border-radius:12px;padding:12px 16px;margin-bottom:18px;}
.toc a{display:block;padding:5px 0;color:var(--acc);text-decoration:none;font-weight:700;border-bottom:1px dashed var(--bdr);}
.ch{background:var(--card);border:1.5px solid var(--bdr);border-radius:12px;padding:16px 18px;margin-bottom:18px;}
.ch h2{margin:0 0 12px;font-size:1.2rem;color:var(--acc);border-bottom:2px solid var(--bdr);padding-bottom:6px;}
.ch h3{margin:14px 0 8px;font-size:1.05rem;}
p{margin:8px 0;}
ul,ol{padding-left:22px;margin:8px 0;}
table{width:100%;border-collapse:collapse;margin:12px 0;font-size:0.93rem;display:block;overflow-x:auto;}
th,td{border:1px solid var(--bdr);padding:7px 9px;text-align:left;}
th{background:rgba(234,88,12,0.1);font-weight:800;}
figure{margin:14px 0;text-align:center;}
figure img{max-width:100%;height:auto;border-radius:8px;border:1px solid var(--bdr);}
figcaption{font-size:0.8rem;color:var(--muted);margin-top:4px;}
.pg-mark{font-size:0.75rem;color:var(--muted);border-top:1px dashed var(--bdr);margin:14px 0 6px;padding-top:4px;}
"""


def _inline_md_to_html(text: str) -> str:
    s = html.escape(text)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    return s


def markdown_to_safe_html(md_text: str, fig_url_map: Dict[str, str]) -> str:
    lines = str(md_text or "").splitlines()
    out: List[str] = []
    in_ul = False
    in_tbl = False
    tbl_rows: List[List[str]] = []

    def _close_lists_tbl() -> None:
        nonlocal in_ul, in_tbl, tbl_rows
        if in_ul:
            out.append("</ul>")
            in_ul = False
        if in_tbl and tbl_rows:
            out.append("<table>")
            for r_i, cells in enumerate(tbl_rows):
                tag = "th" if r_i == 0 else "td"
                out.append("<tr>" + "".join(f"<{tag}>{_inline_md_to_html(c)}</{tag}>" for c in cells) + "</tr>")
            out.append("</table>")
            in_tbl = False
            tbl_rows = []

    for ln in lines:
        s = ln.strip()
        if not s:
            _close_lists_tbl()
            continue
        m_pg = re.fullmatch(r"<!--\s*(Trang\s+[^>-]+?)\s*-->", s)
        if m_pg:
            _close_lists_tbl()
            out.append(f'<div class="pg-mark">{html.escape(m_pg.group(1))}</div>')
            continue
        m_fig = re.fullmatch(r"\[\[FIG:([^\]]+)\]\]", s)
        if m_fig:
            _close_lists_tbl()
            fid = m_fig.group(1).strip()
            src = fig_url_map.get(fid, "")
            if src:
                out.append(f'<figure><img loading="lazy" src="{html.escape(src)}" alt="{html.escape(fid)}"><figcaption>Hình minh họa ({html.escape(fid)})</figcaption></figure>')
            else:
                out.append(f'<div class="pg-mark">[Hình minh họa: {html.escape(fid)}]</div>')
            continue
        if s.startswith("|") and s.endswith("|"):
            if in_ul:
                out.append("</ul>")
                in_ul = False
            if re.fullmatch(r"\|[\s:\-\|]+\|", s) and "-" in s:
                continue
            in_tbl = True
            tbl_rows.append([c.strip() for c in s.strip("|").split("|")])
            continue
        if in_tbl:
            _close_lists_tbl()

        if s.startswith("### "):
            _close_lists_tbl()
            out.append(f"<h3>{_inline_md_to_html(s[4:])}</h3>")
        elif s.startswith("## "):
            _close_lists_tbl()
            out.append(f"<h3>{_inline_md_to_html(s[3:])}</h3>")
        elif s.startswith("# "):
            _close_lists_tbl()
            out.append(f"<h2>{_inline_md_to_html(s[2:])}</h2>")
        elif re.match(r"^[-*•]\s+", s):
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            li_txt = re.sub(r'^[-*•]\s+', '', s)
            out.append(f"<li>{_inline_md_to_html(li_txt)}</li>")
        else:
            _close_lists_tbl()
            out.append(f"<p>{_inline_md_to_html(s)}</p>")

    _close_lists_tbl()
    return "\n".join(out)


def _wrap_doc(title: str, body_html: str) -> str:
    csp = "default-src 'none'; style-src 'unsafe-inline'; img-src https://drive.google.com https://lh3.googleusercontent.com data:;"
    return (
        "<!doctype html>\n<html lang=\"vi\">\n<head>\n<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">\n"
        f"<meta http-equiv=\"Content-Security-Policy\" content=\"{csp}\">\n"
        f"<title>{html.escape(title)}</title>\n<style>{_CSS_READER}</style>\n</head>\n"
        f"<body><div class=\"wrap\">{body_html}</div></body>\n</html>\n"
    )


def run_book_html_qa(html_text: str, expected_words: int) -> Dict[str, Any]:
    has_script = bool(re.search(r"<script\b|javascript:|onerror\s*=|onload\s*=", html_text, re.IGNORECASE))
    plain = re.sub(r"<style[\s\S]*?</style>", " ", html_text, flags=re.IGNORECASE)
    plain = re.sub(r"<[^>]+>", " ", plain)
    html_words = len(plain.split())
    ratio = round(html_words / max(1, expected_words), 2) if expected_words > 40 else 1.0
    ok = (not has_script) and (ratio >= 0.45)
    return {"ok": ok, "hasScript": has_script, "htmlWords": html_words, "expectedWords": expected_words, "ratio": ratio}


def build_book_html_bundle(
    book_title: str,
    book_mode: str,
    total_pages: int,
    chapters: List[Dict[str, Any]],
    fig_url_map: Dict[str, str],
) -> Tuple[List[Dict[str, str]], Dict[str, Any]]:
    files: List[Dict[str, str]] = []
    total_expected_words = sum(int(c.get("wordCount") or 0) for c in chapters)

    if total_pages <= 120 or len(chapters) <= 1:
        toc_links = "".join(
            f'<a href="#ch-{c["idx"]}">Chương {c["idx"]}: {html.escape(c["title"])} (Tr.{c["startPage"]}–{c["endPage"]})</a>'
            for c in chapters
        )
        ch_sections = []
        for c in chapters:
            ch_html = markdown_to_safe_html(c.get("markdown", ""), fig_url_map)
            ch_sections.append(
                f'<section class="ch" id="ch-{c["idx"]}"><h2>Chương {c["idx"]}: {html.escape(c["title"])} '
                f'<span class="meta">(Trang {c["startPage"]}–{c["endPage"]})</span></h2>{ch_html}</section>'
            )
        body = (
            f'<div class="hdr"><h1>{html.escape(book_title)}</h1>'
            f'<div class="meta">VAM Cloud Book Reader · {total_pages} trang · {len(chapters)} chương · Chế độ: {html.escape(book_mode)}</div></div>'
            f'<div class="toc"><b>MỤC LỤC NHANH</b>{toc_links}</div>'
            + "\n".join(ch_sections)
        )
        full_html = _wrap_doc(book_title, body)
        qa = run_book_html_qa(full_html, total_expected_words)
        files.append({"fileName": "book_reader.html", "content": full_html})
        return files, {"splitMode": "SINGLE", "fileCount": 1, "qa": qa}

    toc_links = []
    sum_html_words = 0
    any_script = False
    for c in chapters:
        fn = f"chapter_{c['idx']:02d}.html"
        toc_links.append(f'<a href="{fn}">Chương {c["idx"]}: {html.escape(c["title"])} (Tr.{c["startPage"]}–{c["endPage"]} · ~{c["wordCount"]} từ)</a>')
        nav = '<div class="meta" style="margin-bottom:10px;"><a href="book_index.html">← Về Mục Lục Sách</a></div>'
        ch_html = markdown_to_safe_html(c.get("markdown", ""), fig_url_map)
        doc_c = _wrap_doc(f"{book_title} — Chương {c['idx']}", nav + f'<section class="ch"><h2>Chương {c["idx"]}: {html.escape(c["title"])}</h2>{ch_html}</section>')
        qa_c = run_book_html_qa(doc_c, int(c.get("wordCount") or 0))
        sum_html_words += qa_c["htmlWords"]
        if qa_c["hasScript"]:
            any_script = True
        files.append({"fileName": fn, "content": doc_c})

    idx_body = (
        f'<div class="hdr"><h1>{html.escape(book_title)}</h1>'
        f'<div class="meta">Sách dày {total_pages} trang — Tự tách {len(chapters)} tệp chương nhẹ chống giật lag Mobile</div></div>'
        f'<div class="toc"><b>CHỌN CHƯƠNG ĐỂ ĐỌC</b>{"".join(toc_links)}</div>'
    )
    files.insert(0, {"fileName": "book_index.html", "content": _wrap_doc(book_title, idx_body)})
    ratio = round(sum_html_words / max(1, total_expected_words), 2) if total_expected_words > 40 else 1.0
    return files, {"splitMode": "MULTI_CHAPTER", "fileCount": len(files), "qa": {"ok": (not any_script and ratio >= 0.45), "ratio": ratio}}
