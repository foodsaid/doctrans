"""Word 里的 WMF/EMF 矢量图转 PNG（metafile-render 渲染）。

MinerU 4.4.0 解析 Word 时自己也转这类图，但有两处毛病，结果整张空白或缺截图，导出时又因为是 SVG 而报
「cannot identify image file」：
- WMF 用 MM_ANISOTROPIC 映射、文件里只写了窗口范围（SetWindowExt）没写视口范围时，视口按 1×1 算，
  整幅图被缩到左上角一个像素里（PowerPoint 导出的幻灯片图多是这样）；
- 带位图的 DIBStretchBlt / DIBBitBlt 记录不支持，截图都丢了。
这里先在字节层把 WMF 改成它能正确渲染的样子，再交给它渲染：
- 没有视口记录时，在开头补一组视口 = placeable 头里的外框（Word 播放这类图就是这样把窗口映射到外框）；
- 带位图的 DIBStretchBlt / DIBBitBlt 改写成等价的 StretchDIB（参数相同，只多一个「颜色用法」字段）；
- Symbol / Wingdings 字体画的「©」「®」「•」等改成 Arial 里的同一个字（否则按西文编码显示成「ã」「l」之类）。
文档是使用者给的不可信文件：记录越界、长度不对就原样交给渲染器（它有自己的检查和资源上限），渲染失败返回 None。
"""
import heapq
import struct

PLACEABLE_KEY = 0x9AC6CDD7
PLACEABLE_SIZE = 22
HEADER_WORDS = 9  # 标准 WMF 头 18 字节

SETMAPMODE = 0x0103
SETWINDOWORG, SETWINDOWEXT = 0x020B, 0x020C
SETVIEWPORTORG, SETVIEWPORTEXT = 0x020D, 0x020E
OFFSETVIEWPORTORG, SCALEVIEWPORTEXT = 0x0211, 0x0412
DIBBITBLT, DIBSTRETCHBLT, STRETCHDIB = 0x0940, 0x0B41, 0x0F43
SELECTOBJECT, DELETEOBJECT = 0x012D, 0x01F0
CREATEFONTINDIRECT = 0x02FB
# 这些记录各在对象表里占一个位置（取最小的空位），DeleteObject 释放
CREATES = {0x00F7, 0x01F9, 0x02FA, 0x02FB, 0x02FC, 0x0142, 0x06FF}
TEXTOUT, EXTTEXTOUT = 0x0521, 0x0A32
ETO_OPAQUE, ETO_CLIPPED = 0x0002, 0x0004
DIB_RGB_COLORS = 0
LOGFONT_FACE = 18  # LOGFONT 里字体名的偏移（前面是 5 个 int16 + 8 个字节）
ANSI_CHARSET = 0

# 符号字体的字符 → Windows-1252 里同一个（或最接近的）字。只收 Arial 里有的；
# 一个字体画过对照表以外的字（希腊字母、箭头等）就整个不动
SYMBOL_TO_ANSI = {c: c for c in b" !#%&()+,-./0123456789:;<=>?[]_{|}"}
SYMBOL_TO_ANSI.update({0x09: 0x09, 0xB0: 0xB0, 0xB1: 0xB1, 0xB4: 0xD7, 0xB7: 0x95, 0xB8: 0xF7, 0xBC: 0x85,
                       0xD2: 0xAE, 0xD3: 0xA9, 0xD4: 0x99, 0xE2: 0xAE, 0xE3: 0xA9, 0xE4: 0x99})
WINGDINGS_TO_ANSI = {0x09: 0x09, 0x20: 0x20, 0x6C: 0x95, 0x6E: 0x95, 0x9F: 0x95, 0xA7: 0x95}  # 圆点、方块 → •
SYMBOL_FONTS = {b"symbol": SYMBOL_TO_ANSI, b"wingdings": WINGDINGS_TO_ANSI}


def _records(data):
    """WMF 的 (偏移, 字数, 函数号) 列表和记录区起点。不是合法的 WMF 时返回 None。"""
    if len(data) < HEADER_WORDS * 2:
        return None
    off = PLACEABLE_SIZE if struct.unpack_from("<I", data, 0)[0] == PLACEABLE_KEY else 0
    if len(data) < off + HEADER_WORDS * 2:
        return None
    start = off + struct.unpack_from("<H", data, off + 2)[0] * 2
    records, p = [], start
    while p + 6 <= len(data):
        size, function = struct.unpack_from("<IH", data, p)
        if size < 3 or p + size * 2 > len(data):
            return None
        records.append((p, size, function))
        p += size * 2
        if function == 0:
            break
    return off, start, records


def _text_span(data, p, size, function):
    """文字记录里字符串的 (起点, 长度)。"""
    end = p + size * 2
    if function == TEXTOUT and p + 8 <= end:
        n = struct.unpack_from("<H", data, p + 6)[0]
        return p + 8, n if p + 8 + n <= end else 0
    if function == EXTTEXTOUT and p + 14 <= end:
        n, options = struct.unpack_from("<hH", data, p + 10)
        at = p + 14 + (8 if options & (ETO_OPAQUE | ETO_CLIPPED) else 0)
        return at, n if 0 <= n and at + n <= end else 0
    return p, 0


def _selected_fonts(data, records):
    """每条记录播放时选中的字体：CreateFontIndirect 记录的序号，没有时为 None。
    对象表按 WMF 规则：新建对象占最小的空位，DeleteObject 释放。"""
    slots, free, top, font = {}, [], 0, None
    for i, (p, size, function) in enumerate(records):
        if function in CREATES:
            if free:
                slot = heapq.heappop(free)
            else:
                slot, top = top, top + 1
            slots[slot] = i
        elif function in (SELECTOBJECT, DELETEOBJECT) and size >= 4:
            handle = struct.unpack_from("<H", data, p + 6)[0]
            if function == DELETEOBJECT and slots.pop(handle, None) is not None:
                heapq.heappush(free, handle)
            elif function == SELECTOBJECT and handle in slots and records[slots[handle]][2] == CREATEFONTINDIRECT:
                font = slots[handle]
        yield font


def _symbol_fonts(data, records):
    """可以换成 Arial 的符号字体：{CreateFontIndirect 记录的序号: 对照表}。用它画的每个字都在对照表里才算。"""
    tables, texts = {}, {}
    for i, (p, size, function) in enumerate(records):
        if function == CREATEFONTINDIRECT and size * 2 >= 6 + LOGFONT_FACE + 6:
            face = data[p + 6 + LOGFONT_FACE:p + size * 2].split(b"\0")[0].lower()
            if face in SYMBOL_FONTS:
                tables[i], texts[i] = SYMBOL_FONTS[face], bytearray()
    for (p, size, function), font in zip(records, _selected_fonts(data, records)):
        if function in (TEXTOUT, EXTTEXTOUT) and font in texts:
            at, n = _text_span(data, p, size, function)
            texts[font] += data[at:at + n]
    return {i: table for i, table in tables.items() if all(c in table for c in texts[i])}


def fix_wmf(data):
    """把 WMF 改成 metafile-render 能正确渲染的样子（见模块说明）。不是 WMF 或不用改时原样返回。"""
    parsed = _records(data)
    if parsed is None:
        return data
    off, start, records = parsed
    if not records:
        return data
    functions = {function for _, _, function in records}
    out = []
    if (off and functions & {SETWINDOWEXT} and functions & {SETMAPMODE}
            and not functions & {SETVIEWPORTEXT, SETVIEWPORTORG, OFFSETVIEWPORTORG, SCALEVIEWPORTEXT}):
        left, top, right, bottom = struct.unpack_from("<4h", data, 6)
        # 参数按 y、x 的顺序存
        out.append(struct.pack("<IHhh", 5, SETVIEWPORTORG, top, left))
        out.append(struct.pack("<IHhh", 5, SETVIEWPORTEXT, bottom - top, right - left))
    symbol = _symbol_fonts(data, records)
    for i, ((p, size, function), font) in enumerate(zip(records, _selected_fonts(data, records))):
        record = data[p:p + size * 2]
        bitmap = size != (function >> 8) + 3  # 不带位图的 DIB 记录长度固定（只用画刷填充）
        if function == DIBSTRETCHBLT and bitmap and size >= 13:
            record = struct.pack("<IHIH", size + 1, STRETCHDIB, struct.unpack_from("<I", record, 6)[0],
                                 DIB_RGB_COLORS) + record[10:]
        elif function == DIBBITBLT and bitmap and size >= 11:
            rop = struct.unpack_from("<I", record, 6)[0]
            y_src, x_src, height, width, y_dst, x_dst = struct.unpack_from("<6h", record, 10)
            record = struct.pack("<IHIH8h", size + 3, STRETCHDIB, rop, DIB_RGB_COLORS,
                                 height, width, y_src, x_src, height, width, y_dst, x_dst) + record[22:]
        elif function == CREATEFONTINDIRECT and i in symbol:
            face = 6 + LOGFONT_FACE
            record = bytearray(record)
            record[face - 5] = ANSI_CHARSET  # lfCharSet 在字体名前 5 个字节
            record[face:] = b"Arial".ljust(len(record) - face, b"\0")
            record = bytes(record)
        elif function in (TEXTOUT, EXTTEXTOUT) and font in symbol:
            at, n = _text_span(data, p, size, function)
            record = bytearray(record)
            record[at - p:at - p + n] = bytes(symbol[font][c] for c in data[at:at + n])
            record = bytes(record)
        out.append(record)
    if len(out) == len(records) and all(r == data[p:p + s * 2] for r, (p, s, _) in zip(out, records)):
        return data
    body = b"".join(out)
    header = bytearray(data[off:start])
    struct.pack_into("<I", header, 6, (len(header) + len(body)) // 2)  # 文件总字数
    struct.pack_into("<I", header, 12, max(len(r) // 2 for r in out))  # 最长记录的字数
    return data[:off] + bytes(header) + body + data[records[-1][0] + records[-1][1] * 2:]


def available():
    try:
        import metafile_render  # noqa: F401
    except ImportError:
        return False
    return True


def to_png(data, suffix):
    """WMF/EMF → PNG 字节（200 DPI）。没装 metafile-render 或渲染失败返回 None。
    固定用它自己的回放渲染：Windows 上它默认改用系统 GDI，上面的字节修正在 GDI 下没验证过，三个平台结果也会不一样。"""
    try:
        from metafile_render import render_metafile
    except ImportError:
        return None
    if suffix.lower() == ".wmf":
        data = fix_wmf(data)
    try:
        return render_metafile(data, output_format="png", backend="replay").data
    except Exception:  # 不可信文件：任何解析/渲染错误都只算这张图转不了
        return None
