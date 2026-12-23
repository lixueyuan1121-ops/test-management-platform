"""Run the installed merger/cleaner on uploaded, self-contained HTML documents."""
from html import escape
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

# Imported modules are the reviewed server installation, selected by the caller.
STATIC_TAGS = set(("html body title main article section div span p h1 h2 h3 h4 h5 h6 "
                   "a img figure figcaption ol ul li dl dt dd table caption thead tbody tfoot "
                   "tr th td br hr blockquote pre code strong b em i u s small sup sub "
                   "details summary kbd mark time").split())


# 浏览器「网页，全部」导出的同级资源目录。只识别引用，不解析或打开其路径。
LOCAL_SIDECAR = re.compile(r"(?:\./)?[^/\\:?#]+_files/[^/\\:?#]+\.(?:png|jpe?g|webp|gif)", re.I)


def chapter_images(root, merger):
    """按合并器选章规则找正文截图。模板外壳、按钮和预览层不一定进入手册。"""
    chapters = list(root.walk("article"))
    if not chapters:
        chapters = [next(root.walk("main"), None) or next(root.walk("body"), None) or root]

    def images(node):
        for child in node.children:
            if not isinstance(child, merger.Element) or child.tag in merger.DISCARD or child.tag == "iframe":
                continue
            if child.tag == "img":
                yield node, child
            else:
                yield from images(child)

    sources = {}
    for chapter in chapters:
        missing = []
        has_embedded = False
        for parent, image in images(chapter):
            src = embedded_image(image.attrs)
            if src:
                sources[image] = src
                has_embedded = True
            else:
                missing.append((parent, image))
        for parent, image in missing:
            # 仅在本章仍有内嵌截图且缺图有文字说明时，去掉随网页另存的失效引用。
            # 不删除 figure 或 figcaption；原始附件不参与改写。
            src = (image.attrs.get("src") or "").strip()
            if (has_embedded and parent.tag == "figure" and LOCAL_SIDECAR.fullmatch(src)
                    and any(c.text().strip() for c in parent.walk("figcaption"))):
                parent.children.remove(image)
            else:
                raise ValueError("截图须内嵌在 HTML 文件中，请重新导出单文件 HTML")
    return sources


def embedded_image(attrs):
    # 懒加载模板有时把内嵌原图放在 data-src。仍由合并器校验 Base64 和图片文件头。
    for key in ("src", "data-src", "data-original"):
        value = (attrs.get(key) or "").strip()
        if value.startswith("data:image/"):
            return value
    return None


def prepare_source(path, merger):
    parser = merger.Parser()
    parser.feed(path.read_text(encoding="utf-8-sig"))
    title = next(parser.root.walk("title"), None)
    if title is not None and "草稿" in title.text():
        return False
    for node in parser.root.walk():
        classes = (node.attrs.get("class") or "").split()
        if "draft-banner" in classes:
            label = node.attrs.get("aria-label") or node.attrs.get("title") or ""
            if node.text().strip() or label.strip() or node.tag == "img" or next(node.walk("img"), None) is not None:
                return False
            # Some final reports retain an empty template slot. The upstream merger
            # treats the class name alone as a draft, even when the slot is empty.
            node.attrs["class"] = " ".join(c for c in classes if c != "draft-banner")
    screenshots = chapter_images(parser.root, merger)
    for node in parser.root.walk():
        if node.tag not in STATIC_TAGS | merger.DISCARD | {"iframe"}:
            node.tag = "div"
        attrs = node.attrs
        node.attrs = {k: v for k, v in attrs.items() if k in ("id", "class", "alt", "title", "colspan", "rowspan")}
        if node.tag == "a":
            url = (attrs.get("href") or "").strip()
            if url.startswith("#") or urlsplit(url).scheme.lower() in ("https", "http"):
                node.attrs["href"] = url
        # 始终清除非正文图片的原始地址，不能让下游尝试联网或读取服务器文件。
        if node in screenshots:
            node.attrs["src"] = screenshots[node]
        if node.tag == "iframe" and (attrs.get("src") or "").startswith("https://"):
            node.attrs["src"] = attrs["src"]
    if not any(next(parser.root.walk(tag), None) for tag in ("article", "main", "body")):
        parser.root.children = [merger.Element("body", children=parser.root.children)]
    path.write_text("".join(n.render() for n in parser.root.children if isinstance(n, merger.Element)), encoding="utf-8")
    return True


def main(skill_dir, manifest):
    sys.path.insert(0, str(Path(skill_dir) / "scripts"))
    import merge_reports
    import clean_merged_html

    sources = [Path(p) for p in json.loads(Path(manifest).read_text(encoding="utf-8"))]
    ready, drafts = [], []
    for path in sources:
        try:
            if prepare_source(path, merge_reports):
                ready.append(path)
            else:
                drafts.append(path.name)
        except ValueError as exc:
            raise ValueError(f"{path.name}：{exc}") from None
    output = Path(manifest).parent / "manual.html"
    if not ready:
        raise ValueError("所选功能附件全部标有草稿，请在任务中替换为定稿后重试：" + "、".join(drafts))
    merge_reports.merge(ready, output)
    html, _ = clean_merged_html.clean(output.read_text(encoding="utf-8"))
    if drafts:
        names = "、".join(escape(name) for name in drafts)
        html = html.replace("</header>", f"<p>以下附件为草稿，待确认后收录：{names}</p></header>", 1)
    if clean_merged_html.verify(html):
        raise ValueError("合并后的 HTML 结构校验失败")
    output.write_text(html, encoding="utf-8")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except ValueError as error:
        # The web process maps these to bounded user-facing messages.
        print(str(error)[:240], file=sys.stderr)
        sys.exit(2)
