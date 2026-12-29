from __future__ import annotations

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("docs_site_build", ROOT / "tools" / "docs-site" / "build.py")
assert _spec and _spec.loader
site = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(site)


def test_markdown_renderer_subset():
    md = """# 标题 Title

段落 **粗体** 与 `inline <code>`，链接 [外部](https://example.com) 和 [流程](docs/flows.md#x)。

## 小节

- 项目 A
- 项目 B

1. 第一
2. 第二

| 列1 | 列2 |
|---|---|
| a | b |

```python
print("hi")
```

> 引用文本

---
"""
    html, title = site.render_md(md)
    assert title == "标题 Title"
    assert "<h1 " in html and "标题 Title" in html
    assert "<strong>粗体</strong>" in html and "<code>inline &lt;code&gt;</code>" in html
    assert 'href="https://example.com"' in html and 'target="_blank"' in html
    assert 'href="flows.html#x"' in html
    assert "<ul><li>项目 A</li><li>项目 B</li></ul>" in html
    assert "<ol><li>第一</li><li>第二</li></ol>" in html
    assert "<table><thead><tr><th>列1</th><th>列2</th></tr></thead><tbody><tr><td>a</td><td>b</td></tr></tbody></table>" in html
    assert '<pre><code class="language-python">print(&quot;hi&quot;)</code></pre>' in html
    assert "<blockquote>引用文本</blockquote>" in html and "<hr>" in html
    # depth>0 时相对 md 链接加前缀
    html2, _ = site.render_md("[流程](docs/flows.md)", depth=1)
    assert 'href="../flows.html"' in html2
    # 原始 HTML 被转义
    html3, _ = site.render_md("hello <script>alert(1)</script>")
    assert "&lt;script&gt;" in html3 and "<script>alert" not in html3


def test_build_site_pages_links_and_assets(tmp_path: Path):
    res = site.build_site(tmp_path / "site")
    root = Path(res["out"])
    assert (root / "index.html").is_file() and (root / "en" / "index.html").is_file()
    assert (root / "style.css").is_file()
    docs_src = sorted((ROOT / "docs").glob("*.md"))
    assert len(docs_src) >= 18
    for md in docs_src:
        p = root / "docs" / (md.stem + ".html")
        assert p.is_file(), md.name
        html = p.read_text(encoding="utf-8")
        assert "phone-ctl" in html and 'id="docSearch"' in html and "style.css" in html
        assert "<article class=\"content\">" in html
    proto = root / "docs" / "protocol" / "agent-v1.html"
    assert proto.is_file()
    ph = proto.read_text(encoding="utf-8")
    assert "../../style.css" in ph and "../../index.html" in ph
    # 首页与英文页
    idx = (root / "index.html").read_text(encoding="utf-8")
    assert "phone-ctl" in idx and "快速开始" in idx and "docs/guide.html" in idx
    en = (root / "en" / "index.html").read_text(encoding="utf-8")
    assert "Phone automation toolkit" in en and "../docs/guide.html" in en and "../style.css" in en
    # 所有相对链接都能解析到实际文件
    broken = []
    for h in root.rglob("*.html"):
        txt = h.read_text(encoding="utf-8")
        for m in re.finditer(r'href="([^"]+)"', txt):
            u = m.group(1)
            if u.startswith(("http", "#", "mailto:", "javascript:")):
                continue
            base = u.split("#")[0]
            if not base:
                continue
            if not (h.parent / base).resolve().exists():
                broken.append((str(h.relative_to(root)), u))
    assert not broken, broken[:10]
    assert res["pages"] == len(docs_src) + 3  # 顶层 docs + protocol + index + en/index（res 含 2 个 landing）


def test_docs_site_cli(tmp_path: Path, capsys):
    out = tmp_path / "cli-site"
    rc = site.main(["--out", str(out)])
    assert rc == 0
    assert "docs-site ok:" in capsys.readouterr().out
    assert (out / "index.html").exists() and (out / "docs" / "flows.html").exists()
