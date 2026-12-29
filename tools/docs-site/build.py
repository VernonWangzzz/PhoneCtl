#!/usr/bin/env python3
"""phone-ctl 文档站静态生成器（M23 商业化：中文文档 + 英文入口）。

- 零第三方依赖：内置最小 Markdown 渲染（标题/代码块/行内代码/粗体/链接/表格/列表/引用/分隔线）
- 读取 docs/*.md 与 docs/protocol/*.md，生成静态 HTML + 侧边栏导航 + 客户端搜索过滤 + 语言切换
- 输出 out/index.html（中文首页）、out/en/index.html（英文概览）、out/docs/...、out/style.css

用法：
  .venv/bin/python tools/docs-site/build.py --out dist/docs-site
  # 浏览：python3 -m http.server 8890 --directory dist/docs-site
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import re
import shutil
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]


# ---------- 最小 Markdown ----------
def _inline(text: str, depth: int = 0) -> str:
    s = html.escape(text, quote=False)
    # 行内代码先占位，避免内部内容被后续正则改写
    code_slots: list[str] = []

    def keep_code(m: re.Match[str]) -> str:
        code_slots.append(f"<code>{m.group(1)}</code>")
        return f"\x00CODE{len(code_slots) - 1}\x00"

    s = re.sub(r"`([^`]+)`", keep_code, s)

    def link(m: re.Match[str]) -> str:
        label, url = m.group(1), m.group(2)
        u = url.strip()
        # 相对 .md 链接改写为 .html
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", u) and u.split("#")[0].endswith(".md"):
            base, _, frag = u.partition("#")
            rel = base[:-3] + ".html"
            while rel.startswith("./"):
                rel = rel[2:]
            while rel.startswith("../"):
                rel = rel[3:]
            if rel.startswith("docs/"):
                rel = rel[5:]
            if depth > 0:
                rel = "../" * depth + rel
            u = rel + (("#" + frag) if frag else "")
        elif re.match(r"^https?://", u):
            return f'<a href="{html.escape(u)}" target="_blank" rel="noopener">{label}</a>'
        return f'<a href="{html.escape(u)}">{label}</a>'

    s = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", link, s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])", r"<em>\1</em>", s)
    for i, c in enumerate(code_slots):
        s = s.replace(f"\x00CODE{i}\x00", c)
    return s


def _is_table_sep(line: str) -> bool:
    t = line.strip()
    if not (t.startswith("|") and "|" in t[1:]):
        return False
    cells = [c.strip() for c in t.strip("|").split("|")]
    return bool(cells) and all(re.match(r"^:?-{2,}:?$", c) for c in cells)


def _slug(s: str) -> str:
    x = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", s.strip().lower()).strip("-")
    return x[:60] or "sec"


def render_md(text: str, depth: int = 0) -> tuple[str, str]:
    """返回 (html_body, title)。支持常见 GFM 子集。"""
    def _in(x: str) -> str:
        return _inline(x, depth)
    lines = text.replace("\r\n", "\n").split("\n")
    out: list[str] = []
    title = ""
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        # 代码块
        if line.strip().startswith("```"):
            lang = line.strip()[3:].strip()
            buf = []
            i += 1
            while i < n and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            i += 1
            cls = f' class="language-{html.escape(lang)}"' if lang else ""
            out.append(f"<pre><code{cls}>{html.escape(chr(10).join(buf))}</code></pre>")
            continue
        # 标题
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            lvl = len(m.group(1))
            raw = m.group(2).strip()
            if lvl == 1 and not title:
                title = re.sub(r"[`*]", "", raw)
            out.append(f'<h{lvl} id="{_slug(raw)}">{_in(raw)}</h{lvl}>')
            i += 1
            continue
        # 表格
        if "|" in line and i + 1 < n and _is_table_sep(lines[i + 1]):
            header = [c.strip() for c in line.strip().strip("|").split("|")]
            i += 2
            rows = []
            while i < n and "|" in lines[i] and lines[i].strip():
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            th = "".join(f"<th>{_in(c)}</th>" for c in header)
            trs = []
            for r in rows:
                cells = (r + [""] * len(header))[: len(header)]
                trs.append("<tr>" + "".join(f"<td>{_in(c)}</td>" for c in cells) + "</tr>")
            out.append(f"<table><thead><tr>{th}</tr></thead><tbody>{''.join(trs)}</tbody></table>")
            continue
        # 分隔线
        if re.match(r"^\s*(-{3,}|\*{3,})\s*$", line):
            out.append("<hr>")
            i += 1
            continue
        # 引用
        if line.strip().startswith(">"):
            buf = []
            while i < n and lines[i].strip().startswith(">"):
                buf.append(lines[i].strip()[1:].strip())
                i += 1
            out.append(f"<blockquote>{_in(' '.join(buf))}</blockquote>")
            continue
        # 无序列表
        if re.match(r"^\s*[-*]\s+", line):
            items = []
            while i < n and re.match(r"^\s*[-*]\s+", lines[i]):
                items.append(re.sub(r"^\s*[-*]\s+", "", lines[i]))
                i += 1
            out.append("<ul>" + "".join(f"<li>{_in(x)}</li>" for x in items) + "</ul>")
            continue
        # 有序列表
        if re.match(r"^\s*\d+\.\s+", line):
            items = []
            while i < n and re.match(r"^\s*\d+\.\s+", lines[i]):
                items.append(re.sub(r"^\s*\d+\.\s+", "", lines[i]))
                i += 1
            out.append("<ol>" + "".join(f"<li>{_in(x)}</li>" for x in items) + "</ol>")
            continue
        # 空行
        if not line.strip():
            i += 1
            continue
        # 段落
        buf = []
        while i < n and lines[i].strip() and not re.match(r"^(#{1,6}\s|```|>|\s*[-*]\s+|\s*\d+\.\s+)", lines[i]):
            if "|" in lines[i] and i + 1 < n and _is_table_sep(lines[i + 1]):
                break
            buf.append(lines[i].strip())
            i += 1
        if buf:
            out.append(f"<p>{_in(' '.join(buf))}</p>")
    return "\n".join(out), title or "phone-ctl docs"


# ---------- 样式 ----------
CSS = """
:root{color-scheme:dark;--bg:#0d1117;--panel:#161b22;--border:#30363d;--text:#e6edf3;--muted:#8b949e;--accent:#58a6ff;--ok:#3fb950}
*{box-sizing:border-box}body{margin:0;font:15px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif;background:var(--bg);color:var(--text)}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
.layout{display:grid;grid-template-columns:260px minmax(0,1fr);min-height:100vh}
aside{background:var(--panel);border-right:1px solid var(--border);padding:16px 12px;position:sticky;top:0;height:100vh;overflow:auto}
.brand{font-weight:700;font-size:17px;color:var(--text);display:block;margin:0 6px 10px}
.search{width:100%;background:#0d1117;border:1px solid var(--border);border-radius:6px;color:var(--text);padding:6px 9px;margin-bottom:10px}
.nav-group{color:var(--muted);font-size:11px;text-transform:uppercase;letter-spacing:.06em;margin:14px 6px 4px}
aside a.nav{display:block;padding:4px 8px;border-radius:6px;color:#c9d1d9;font-size:13px}
aside a.nav:hover{background:#21262d;text-decoration:none}aside a.nav.active{background:#1f6feb33;color:#fff}
main{padding:28px 40px 60px;max-width:1020px}
.topbar{display:flex;justify-content:space-between;align-items:center;margin-bottom:18px;color:var(--muted);font-size:12px}
.content h1{font-size:28px;border-bottom:1px solid var(--border);padding-bottom:10px}
.content h2{font-size:21px;margin-top:30px;border-bottom:1px solid #21262d;padding-bottom:6px}
.content h3{font-size:17px;margin-top:22px}
code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.9em;background:#161b22;border:1px solid #30363d;border-radius:4px;padding:1px 5px}
pre{background:#161b22;border:1px solid var(--border);border-radius:8px;padding:12px 14px;overflow:auto}pre code{border:0;background:none;padding:0}
table{border-collapse:collapse;width:100%;margin:12px 0;font-size:13px}th,td{border:1px solid var(--border);padding:6px 9px;text-align:left;vertical-align:top}th{background:#161b22;color:#c9d1d9}
blockquote{border-left:3px solid var(--accent);margin:10px 0;padding:4px 12px;color:var(--muted);background:#161b22}
hr{border:0;border-top:1px solid var(--border);margin:22px 0}
.hero{padding:48px 20px 20px;max-width:1000px;margin:0 auto}
.hero h1{font-size:40px;margin:0 0 8px}.hero p.lead{font-size:18px;color:#c9d1d9}
.hero .brand{display:flex;align-items:center;gap:14px}.hero .brand img{width:56px;height:56px}.hero .brand h1{margin:0}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:14px;margin:24px 0}
.card{background:var(--panel);border:1px solid var(--border);border-radius:10px;padding:14px}.card h3{margin:0 0 6px;font-size:16px}.card p{margin:0;color:var(--muted);font-size:13px}
.docs-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px;margin-top:12px}
.docs-grid a{background:var(--panel);border:1px solid var(--border);border-radius:8px;padding:10px 12px;color:var(--text)}
.docs-grid a:hover{border-color:var(--accent);text-decoration:none}
footer{color:var(--muted);font-size:12px;margin-top:40px;border-top:1px solid var(--border);padding-top:12px}
@media (max-width:820px){.layout{grid-template-columns:1fr}aside{position:static;height:auto}}
"""

SEARCH_JS = """
document.addEventListener('input', function(e){
  if(!e.target || e.target.id !== 'docSearch') return;
  const q = e.target.value.trim().toLowerCase();
  document.querySelectorAll('aside a.nav').forEach(function(a){
    const match = !q || a.textContent.toLowerCase().includes(q);
    a.style.display = match ? '' : 'none';
  });
});
"""


# ---------- 分组/页面 ----------
GROUPS: list[tuple[str, list[tuple[str, str]]]] = [
    ("开始", [("guide", "guide.html"), ("release", "release.html"), ("deploy", "deploy.html"),
              ("desktop", "desktop.html"), ("agent-chat", "agent-chat.html"),
              ("oss-choices", "oss-choices.html")]),
    ("开发", [("developer", "developer.html")]),
    ("平台驱动", [("android", "android.html"), ("ios", "ios.html"), ("web-driver", "web-driver.html"),
                 ("pc-driver", "pc-driver.html")]),
    ("脚本与感知", [("flows", "flows.html"), ("perceive", "perceive.html"), ("vision", "vision.html"),
                   ("ai", "ai.html"), ("web", "web.html"), ("mcp", "mcp.html"),
                   ("remote", "remote.html")]),
    ("稳定性", [("soak", "soak.html"), ("protocol/agent-v1", "protocol/agent-v1.html")]),
]


def _nav_html(depth: int, active: str, lang: str) -> str:
    prefix = "../" * depth
    links = []
    links.append(f'<a class="nav{" active" if active == "" else ""}" href="{prefix}index.html">首页 Home</a>')
    have = set()
    for group, items in GROUPS:
        rows = []
        for key, href in items:
            have.add(href)
            cls = "nav active" if active == href else "nav"
            rows.append(f'<a class="{cls}" href="{prefix}docs/{href}">{html.escape(key)}</a>')
        links.append(f'<div class="nav-group">{html.escape(group)}</div>' + "".join(rows))
    links.append(f'<div class="nav-group">English</div><a class="nav" href="{prefix}en/index.html">Overview (EN)</a>')
    return f'<aside><a class="brand" href="{prefix}index.html">phone-ctl</a>' \
           f'<input id="docSearch" class="search" placeholder="搜索文档标题…">' + "".join(links) + "</aside>"


FEATURES = [
    ("多设备控制面", "Android (adb + Agent) / iOS (WDA) / Web (CDP) / macOS PC，统一 Driver 接口与流程引擎"),
    ("感知与视觉", "节点树 → macOS Vision / RapidOCR → 模板找图 → YOLOX 检测；OCR 热态 P95 < 300ms"),
    ("中控与群控", "设备墙 MJPEG 投屏、分组/别名、批量脚本、AI 对话与多设备 dry-run"),
    ("云控与商业化", "多租户/配额租约、计费卡密、离线 License、审计、脚本市场、Web 管理台"),
    ("打包与部署", "Android 变体签名/加密、macOS .app/.dmg、Docker Compose 6+1 服务"),
    ("稳定性", "虚拟多设备 soak 压测 + 真机只读巡检工具（tools/soak-real.py）"),
]

QUICKSTART = """git clone <repo> phone-ctl && cd phone-ctl
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m phonectl setup --non-interactive   # 初始化数据目录/token
.venv/bin/python -m phonectl serve                     # http://127.0.0.1:8840
# 另一终端：跑一条流程 / 列设备
.venv/bin/python -m phonectl devices
.venv/bin/python -m phonectl run --flow demo-observe --flows examples/flows/demo.json --device <id>"""


def _landing(lang: str, docs_meta: list[dict[str, Any]], built_at: str) -> str:
    title = "phone-ctl 文档" if lang == "zh" else "phone-ctl Documentation"
    lead = ("手机自动化工具链：多设备驱动 · 多通道感知 · 流程引擎与证据 · AI 群控 · 云控多租户 · 私有化部署"
            if lang == "zh" else
            "Phone automation toolkit: multi-device drivers, perception chain, flow engine with evidence, "
            "AI control, multi-tenant cloud and self-hosted deployment.")
    cards = "".join(f"<div class='card'><h3>{html.escape(t)}</h3><p>{html.escape(d)}</p></div>" for t, d in FEATURES)
    grid = "".join(
        f'<a href="{m["href"]}"><b>{html.escape(m["title"])}</b><br>'
        f'<span style="color:var(--muted);font-size:12px">docs/{html.escape(m["rel"])}</span></a>'
        for m in docs_meta if m.get("top"))
    if lang == "zh":
        nav = (f'<div class="topbar"><span>中文 · <a href="en/index.html">English overview</a></span>'
               f'<span>生成于 {built_at}</span></div>')
        extra = ("<h2>文档</h2><p class='muted'>完整中文文档（HTML 由 <code>tools/docs-site/build.py</code> 生成，"
                 "与仓库 <code>docs/*.md</code> 同步）。</p>")
    else:
        nav = (f'<div class="topbar"><span><a href="../index.html">中文首页</a> · English</span>'
               f'<span>Generated {built_at}</span></div>')
        extra = ("<h2>Detailed docs</h2><p class='muted'>Detailed pages are currently written in Chinese; "
                 "commands, API names and code are language-neutral.</p>")
    icon = "../favicon.svg" if lang == "en" else "favicon.svg"
    return f"""<!doctype html><html lang="{lang}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title>
<link rel="icon" type="image/svg+xml" href="{icon}">
<link rel="stylesheet" href="{'../' if lang == 'en' else ''}style.css"></head><body>
<div class="hero">{nav}
<div class="brand"><img src="{icon}" alt=""><h1>phone-ctl</h1></div><p class="lead">{lead}</p>
<h2>快速开始 Quick start</h2><pre><code>{html.escape(QUICKSTART)}</code></pre>
<div class="cards">{cards}</div>
{extra}
<div class="docs-grid">{grid}</div>
<footer>phone-ctl · docs generated at {built_at} · 静态站点，无外部依赖</footer>
</div>
<script>{SEARCH_JS}</script></body></html>"""


def build_site(out_dir: str | Path, docs_dir: str | Path | None = None) -> dict[str, Any]:
    out = Path(out_dir)
    docs = Path(docs_dir) if docs_dir else ROOT / "docs"
    if out.exists():
        shutil.rmtree(out)
    (out / "docs" / "protocol").mkdir(parents=True, exist_ok=True)
    (out / "en").mkdir(parents=True, exist_ok=True)
    (out / "style.css").write_text(CSS, encoding="utf-8")
    shutil.copyfile(ROOT / "web" / "favicon.svg", out / "favicon.svg")
    built_at = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    metas: list[dict[str, Any]] = []
    # 顶层 docs/*.md
    for md in sorted(docs.glob("*.md")):
        rel = md.name
        dest_rel = md.stem + ".html"
        text = md.read_text(encoding="utf-8")
        body, title = render_md(text)
        depth = 1
        page = f"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{html.escape(title)} · phone-ctl</title>
<link rel="icon" type="image/svg+xml" href="../favicon.svg">
<link rel="stylesheet" href="../style.css"></head><body><div class="layout">
{_nav_html(depth, dest_rel, "zh")}
<main><div class="topbar"><span>docs/{html.escape(rel)}</span><span>生成于 {built_at}</span></div>
<article class="content">{body}</article>
<footer>phone-ctl docs · <a href="../index.html">首页</a> · <a href="../en/index.html">English</a></footer>
</main></div><script>{SEARCH_JS}</script></body></html>"""
        (out / "docs" / dest_rel).write_text(page, encoding="utf-8")
        metas.append({"top": True, "title": title, "href": dest_rel, "rel": rel})
    # docs/protocol/*.md 与其它子目录
    for md in sorted(docs.glob("*/*.md")):
        if md.parent.name == "protocol":
            rel = md.relative_to(docs).as_posix()
            dest_rel = f"protocol/{md.stem}.html"
            body, title = render_md(md.read_text(encoding="utf-8"), depth=1)
            nav = _nav_html(2, dest_rel, "zh")
            link_prefix = "../../"
            page = f"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{html.escape(title)} · phone-ctl</title>
<link rel="icon" type="image/svg+xml" href="../../favicon.svg">
<link rel="stylesheet" href="../../style.css"></head><body><div class="layout">
{nav}
<main><div class="topbar"><span>docs/{html.escape(rel)}</span><span>生成于 {built_at}</span></div>
<article class="content">{body}</article>
<footer>phone-ctl docs · <a href="../../index.html">首页</a></footer></main></div>
<script>{SEARCH_JS}</script></body></html>"""
            (out / "docs" / dest_rel).write_text(page, encoding="utf-8")
            metas.append({"top": False, "title": title, "href": dest_rel, "rel": rel})
    # 首页与英文概览（相对 docs 页面：index 在 out 根）
    docs_for_landing = []
    for m in metas:
        docs_for_landing.append({**m, "href": "docs/" + m["href"]})
    # en 页面里链接需要 ../docs/...；生成两份 landing 再修正 en
    (out / "index.html").write_text(_landing("zh", docs_for_landing, built_at), encoding="utf-8")
    en_html = _landing("en", docs_for_landing, built_at).replace('href="docs/', 'href="../docs/')
    (out / "en" / "index.html").write_text(en_html, encoding="utf-8")
    return {"out": str(out), "pages": len(metas) + 2, "docs": [m["rel"] for m in metas], "built_at": built_at}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="生成 phone-ctl 静态文档站")
    ap.add_argument("--out", default=str(ROOT / "dist" / "docs-site"))
    ap.add_argument("--docs", default=str(ROOT / "docs"))
    args = ap.parse_args(argv)
    res = build_site(args.out, args.docs)
    print(f"docs-site ok: {res['out']} pages={res['pages']} docs={len(res['docs'])} built_at={res['built_at']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
