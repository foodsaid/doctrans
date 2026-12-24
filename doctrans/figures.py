"""图片尽量用原 PDF 里的嵌入图：MinerU 导出的是 200dpi 重渲染的大 PNG（约 5 倍体积），
而且会把界面截图误识别成 HTML 表格（宽表右侧数据被裁掉）。"""
import re
from pathlib import Path

import pymupdf as fitz

MINERU_DPI = 200
NUMBER = r"\d+(?:\.\d+)+"  # 图号：「6.44」，按小节编号的书是「2.2.1」


def fig_tag(path, width):
    return f'<div class="fig"><img src="images/{path.name}" style="width:{width:.0f}pt"></div>'


def save_original(doc, xref, stem):
    """原样存出嵌入图（PNG/JPEG 直接写字节，其它格式或带透明蒙版的转成 RGB PNG）。"""
    img = doc.extract_image(xref)
    ext = img["ext"] if img["ext"] in ("png", "jpeg") and not img.get("smask") else "png"
    dst = stem.with_suffix(f".{ext}")
    if not dst.exists():
        if ext == img["ext"]:
            dst.write_bytes(img["image"])
        else:
            p = fitz.Pixmap(doc, xref)
            if p.n - p.alpha > 3:
                p = fitz.Pixmap(fitz.csRGB, p)
            p.save(dst)
    return dst


def figure_html(doc, md, out_dir):
    """为每个 MinerU 图片行找原书同页、宽高比相近的嵌入图，按原尺寸显示。返回 {Markdown 图片行: HTML}。"""
    used, figures = set(), {}
    for m in re.finditer(r"^!\[\]\(images/(page_(\d+)_block_\d+)\.png\)$", md, re.M):
        name, page = m.group(1), int(m.group(2))
        src = out_dir / "images" / f"{name}.png"
        pix = fitz.Pixmap(str(src))
        aspect, best = pix.width / pix.height, None
        for info in doc[page - 1].get_image_info(xrefs=True):
            x0, y0, x1, y1 = info["bbox"]
            if not info["xref"] or (page, info["xref"]) in used or x1 - x0 < 40 or y1 <= y0:
                continue
            diff = abs((x1 - x0) / (y1 - y0) / aspect - 1)
            if diff < 0.15 and (best is None or diff < best[0]):
                best = (diff, info["xref"], x1 - x0)
        if best:
            _, xref, width = best
            used.add((page, xref))
            dst = save_original(doc, xref, src.with_name(f"{name}_orig"))
        else:
            dst, width = src, pix.width * 72 / MINERU_DPI
        figures[m.group(0)] = fig_tag(dst, width)
    return figures


def compact(src, width_pt, dpi=MINERU_DPI, jpeg_ratio=0.5):
    """排进 PDF 用的图：比版心宽度 × dpi 还大的缩小；照片类（存成 JPEG 不到 PNG 一半大）另存 JPEG。
    带透明通道的、线条图照旧用 PNG。原图不动（中文 EPUB 还用它）。返回要嵌入的文件。"""
    pix = fitz.Pixmap(str(src))
    if pix.alpha or pix.n not in (1, 3):
        return src
    limit = round(width_pt * dpi / 72)
    shrunk = pix.width > limit
    if shrunk:
        pix = fitz.Pixmap(pix, limit, round(pix.height * limit / pix.width))
    jpeg = pix.tobytes("jpeg", jpg_quality=85)
    png = pix.tobytes("png") if shrunk else None
    if len(jpeg) < (len(png) if shrunk else src.stat().st_size) * jpeg_ratio:
        dst = src.with_suffix(".jpg")
        dst.write_bytes(jpeg)
    elif shrunk:
        dst = src.with_name(f"{src.stem}_page.png")
        dst.write_bytes(png)
    else:
        return src
    return dst


def scaled_html(md, out_dir, max_width):
    """EPUB、Word 的图本来就是原图（MinerU 只转成 PNG）：按 96dpi 换算成 pt，宽度不超过版心；
    嵌入前按版心缩小、照片改存 JPEG（见 compact）。返回 {Markdown 图片行: HTML}。"""
    figures = {}
    for m in re.finditer(r"^!\[\]\(images/(page_\d+_block_\d+)\.png\)$", md, re.M):
        src = out_dir / "images" / f"{m.group(1)}.png"
        width = min(fitz.Pixmap(str(src)).width * 0.75, max_width)
        figures[m.group(0)] = fig_tag(compact(src, width), width)
    return figures


def caption_lines(page, figure_word):
    """页上的图注行 [(图号, 行框)]：「Abbildung 6.44:」或「Figure 8.21␣␣标题」「Figure 6.2.1–标题」
    （图号后是冒号、破折号或两个以上空格；单个空格的是正文引用，破折号后是数字的是「Figure 2.1–2.3」这样的范围）。"""
    pattern = re.compile(rf"^{re.escape(figure_word)} ({NUMBER})(?::|\s*[–—](?!\s*\d)|\s{{2,}}|\s*$)")
    found = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            m = pattern.match("".join(s["text"] for s in line["spans"]))
            if m:
                found.append((m.group(1), fitz.Rect(line["bbox"])))
    return found


def caption_pages(doc, figure_word):
    """{图号: 页索引}，按原文图注行定位。"""
    pages = {}
    for i, page in enumerate(doc):
        for num, _ in caption_lines(page, figure_word):
            pages.setdefault(num, i)
    return pages


def screenshot_for_caption(doc, captions, figure_word, num, out_dir):
    """取图注上方最近的嵌入图。找不到返回 None（保留表格）。"""
    if num not in captions:
        return None
    page = doc[captions[num]]
    hits = [rect for n, rect in caption_lines(page, figure_word) if n == num]
    if not hits:
        return None
    best = None
    for info in page.get_image_info(xrefs=True):
        x0, y0, x1, y1 = info["bbox"]
        if info["xref"] and x1 - x0 >= 40 and y1 <= hits[0].y0 + 5 and (best is None or y1 > best[1]):
            best = (info["xref"], y1, x1 - x0)
    if not best:
        return None
    dst = save_original(doc, best[0], out_dir / "images" / f"fig_{num.replace('.', '_')}_orig")
    return fig_tag(dst, best[2])


def cover(doc, pages, out_dir):
    """第 1 页没有文字层时当封面：直接渲染原页（交给 MinerU 会把封面上的截图解析成乱表格）。
    返回 (封面 HTML 或 "", 去掉第 1 页后的页码范围)。"""
    first = doc[0]
    if not re.match(r"1(\D|$)", pages) or first.get_text().strip():
        return "", pages
    (out_dir / "images").mkdir(parents=True, exist_ok=True)
    first.get_pixmap(dpi=150).save(out_dir / "images" / "cover.jpg", jpg_quality=85)
    html = f'<div class="fig"><img src="images/cover.jpg" style="width:{first.rect.width - 68:.0f}pt"></div>'
    if pages.startswith("1-"):
        return html, "2-" + pages[2:]
    return html, pages.split(",", 1)[1] if "," in pages else ""


def epub_cover(book, out_dir, page_size, log):
    """将 OPF 声明的 JPEG/PNG 封面原样放入输出目录，并限制在单页版心内。"""
    if not book.cover_path:
        return ""
    if book.cover_in_spine:
        return ""
    if book.cover_in_spine is None:
        log(f"[{book.title or 'EPUB'}] 未单独插入封面：无法确认它是否已在主阅读流中")
        return ""
    if book.cover_media_type not in ("image/jpeg", "image/png"):
        log(f"[{book.title or 'EPUB'}] 未嵌入封面：暂不支持 {book.cover_media_type}")
        return ""
    data = book.read_cover()
    pix = fitz.Pixmap(data)
    out_dir = Path(out_dir)
    images = out_dir / "images"
    images.mkdir(parents=True, exist_ok=True)
    dst = images / ("epub_cover.jpg" if book.cover_media_type == "image/jpeg" else "epub_cover.png")
    dst.write_bytes(data)
    width = min(page_size[0] - 68, (page_size[1] - 68) * pix.width / pix.height)
    return f'<div class="cover">{fig_tag(dst, width)}</div>'
