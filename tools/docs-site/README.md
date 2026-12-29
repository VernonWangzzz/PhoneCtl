# tools/docs-site — 静态文档站生成器（M23）

```bash
.venv/bin/python tools/docs-site/build.py --out dist/docs-site
python3 -m http.server 8890 --directory dist/docs-site   # 本地预览
```

- 零依赖：内置最小 Markdown 渲染（标题/代码块/行内代码/粗体/斜体/链接/表格/列表/引用/分隔线；HTML 转义防注入）
- 输入：`docs/*.md` 与 `docs/protocol/*.md`（21 篇）；输出：`index.html`（中文首页）、`en/index.html`（English overview）、`docs/*.html`、`docs/protocol/*.html`、`style.css`
- 页面：左侧分组导航 + 标题搜索框（客户端过滤）+ 语言切换入口；相对链接 `*.md` 改写为 `.html`（顶部/协议子目录按深度处理），全部生成页面链接经测试校验无死链
- 实测：生成 23 页（21 文档 + 2 首页），headless Chrome 截图检查首页布局正常

## 测试

`tests/test_docs_site.py` 3 passed：Markdown 子集渲染（含 HTML 转义、相对链接改写、depth 前缀）、构建产物页面/导航/搜索/首页/英文页/全部相对链接可解析、CLI 输出。

## 限制（如实）

- **英文仅有入口概览页**，详细文档正文仍是中文（未逐篇翻译）
- 无全文搜索索引/静态搜索（仅标题过滤）；无版本切换/暗色切换（默认暗色）
- 仅生成 `docs/*.md` 与 `docs/protocol/*.md`；`sdk/*/README.md` 未纳入站点
