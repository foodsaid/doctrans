"""Word 里的 WMF/EMF 矢量图：字节层修正、渲染成 PNG、换进 Word 包后交给 MinerU。用手工拼的 WMF，不依赖真实文档或 MinerU。"""
import io
import struct
import zipfile

import pytest
from PIL import Image

from doctrans import metafile, office, parse

from .test_docx import make_docx

needs_renderer = pytest.mark.skipif(not metafile.available(), reason="没装 metafile-render（macOS Intel）")


def record(function, payload=b""):
    if len(payload) % 2:
        payload += b"\0"
    return struct.pack("<IH", 3 + len(payload) // 2, function) + payload


def dib(width, height, rgb):
    """自底向上的 24 位 DIB（BITMAPINFOHEADER + 像素，每行补齐到 4 字节）。"""
    row = bytes(rgb[::-1]) * width
    row += b"\0" * (-len(row) % 4)
    return struct.pack("<IiiHHIIiiII", 40, width, height, 1, 24, 0, len(row) * height, 0, 0, 0, 0) + row * height


def font(face, charset=0, height=-120):
    return struct.pack("<5h8B", height, 0, 0, 0, 400, 0, 0, 0, charset, 0, 0, 0, 0) + face.encode().ljust(32, b"\0")


def ext_text_out(x, y, text):
    return struct.pack("<hhhH", y, x, len(text), 0) + text + (b"\0" if len(text) % 2 else b"")


def make_wmf(body_records, bounds=(0, 0, 1500, 1000), inch=300):
    """placeable 头 + 标准头 + 记录 + EOF。PowerPoint 导出的幻灯片图就是这个结构：MM_ANISOTROPIC、只设窗口范围。"""
    records = b"".join(body_records) + record(0)
    max_record = max(struct.unpack_from("<I", records, p)[0] for p in _offsets(records))
    header = struct.pack("<HHHIHIH", 1, 9, 0x300, 9 + len(records) // 2, 8, max_record, 0)
    placeable = struct.pack("<IH4hHI", metafile.PLACEABLE_KEY, 0, *bounds, inch, 0)
    checksum = 0
    for (word,) in struct.iter_unpack("<H", placeable[:20]):
        checksum ^= word
    return placeable + struct.pack("<H", checksum) + header + records


def _offsets(records):
    p = 0
    while p < len(records):
        yield p
        p += struct.unpack_from("<I", records, p)[0] * 2


def slide(symbol=b"\xe3", arial=b" Example Inc."):
    """左半边是 DIBStretchBlt 拉伸的一块红色位图，底下一行 Symbol 字体的「©」加 Arial 的字。"""
    return make_wmf([
        record(metafile.SETMAPMODE, struct.pack("<h", 8)),
        record(metafile.SETWINDOWORG, struct.pack("<hh", 0, 0)),
        record(metafile.SETWINDOWEXT, struct.pack("<hh", 1000, 1500)),
        record(metafile.DIBSTRETCHBLT, struct.pack("<I8h", 0x00CC0020, 2, 2, 0, 0, 800, 700, 100, 0) + dib(2, 2, (255, 0, 0))),
        record(metafile.CREATEFONTINDIRECT, font("Symbol", charset=2)),            # 对象 0
        record(metafile.CREATEFONTINDIRECT, font("Arial")),                        # 对象 1
        record(metafile.SELECTOBJECT, struct.pack("<H", 0)),
        record(metafile.EXTTEXTOUT, ext_text_out(100, 950, symbol)),
        record(metafile.SELECTOBJECT, struct.pack("<H", 1)),
        record(metafile.EXTTEXTOUT, ext_text_out(160, 950, arial)),
    ])


def functions(data):
    return [f for _, _, f in metafile._records(data)[2]]


def test_fix_wmf_adds_viewport_rewrites_dib_records_and_symbol_text():
    data = slide()
    fixed = metafile.fix_wmf(data)
    funcs = functions(fixed)
    assert funcs[:2] == [metafile.SETVIEWPORTORG, metafile.SETVIEWPORTEXT]       # 视口 = placeable 外框
    assert metafile.DIBSTRETCHBLT not in funcs and metafile.STRETCHDIB in funcs
    records = {f: (p, s) for p, s, f in metafile._records(fixed)[2]}
    p, _ = records[metafile.SETVIEWPORTEXT]
    assert struct.unpack_from("<hh", fixed, p + 6) == (1000, 1500)              # 参数按 y、x 存
    assert b"Symbol" not in fixed and fixed.count(b"Arial") == 2
    assert b"\xa9" in fixed and b"\xe3" not in fixed                             # Symbol 的 0xE3 是「©」
    words = struct.unpack_from("<I", fixed, metafile.PLACEABLE_SIZE + 6)[0]
    assert words * 2 == len(fixed) - metafile.PLACEABLE_SIZE                     # 头里的总长跟着改
    assert metafile.fix_wmf(fixed) == fixed                                      # 已经能正确渲染的不再改


def test_fix_wmf_keeps_symbol_fonts_with_greek_and_files_it_cannot_read():
    fixed = metafile.fix_wmf(slide(symbol=b"\xe3a"))                                     # 同一个 Symbol 字体：「©」后画了「α」
    assert b"Symbol" in fixed and b"\xe3" in fixed
    assert metafile.fix_wmf(b"not a metafile") == b"not a metafile"
    truncated = slide()[:-20]
    assert metafile.fix_wmf(truncated) == truncated


def test_wingdings_bullets_become_arial_bullets():
    """幻灯片的列表符号多是 Wingdings 的「l」（●），按西文编码会显示成字母 l。"""
    data = make_wmf([
        record(metafile.CREATEFONTINDIRECT, font("Wingdings", charset=2)),
        record(metafile.SELECTOBJECT, struct.pack("<H", 0)),
        record(metafile.EXTTEXTOUT, ext_text_out(100, 100, b"l")),
        record(metafile.DELETEOBJECT, struct.pack("<H", 0)),
        record(metafile.CREATEFONTINDIRECT, font("Wingdings", charset=2)),     # 复用空出来的 0 号位置
        record(metafile.SELECTOBJECT, struct.pack("<H", 0)),
        record(metafile.EXTTEXTOUT, ext_text_out(100, 200, b"\xe0")),           # 箭头：对照表里没有，这个字体不动
    ])
    fixed = metafile.fix_wmf(data)
    assert fixed.count(b"Wingdings") == 1 and fixed.count(b"Arial") == 1
    assert b"\x95" in fixed and b"\xe0" in fixed


def test_dib_bitblt_becomes_stretchdib_with_the_same_rectangle():
    data = make_wmf([
        record(metafile.SETMAPMODE, struct.pack("<h", 8)),
        record(metafile.SETWINDOWEXT, struct.pack("<hh", 1000, 1500)),
        record(metafile.DIBBITBLT, struct.pack("<I6h", 0x00CC0020, 0, 0, 2, 2, 10, 20) + dib(2, 2, (0, 0, 255))),
        record(metafile.DIBBITBLT, struct.pack("<I7h", 0x00F00021, 0, 0, 0, 5, 5, 0, 0)),   # 不带位图：画刷填充，不动
    ])
    fixed = metafile.fix_wmf(data)
    recs = metafile._records(fixed)[2]
    assert [f for _, _, f in recs].count(metafile.DIBBITBLT) == 1
    p = next(p for p, _, f in recs if f == metafile.STRETCHDIB)
    assert struct.unpack_from("<IH8h", fixed, p + 6) == (0x00CC0020, 0, 2, 2, 0, 0, 2, 2, 10, 20)


@needs_renderer
def test_to_png_renders_the_whole_slide():
    """修正前 MinerU（metafile-render）把整幅图缩进左上角一个像素，位图也画不出来。"""
    from metafile_render import render_metafile
    broken = Image.open(io.BytesIO(render_metafile(slide(), output_format="png", backend="replay").data)).convert("RGBA")
    assert broken.getpixel((200, 300))[3] == 0                                   # 透明：什么都没画上
    image = Image.open(io.BytesIO(metafile.to_png(slide(), ".wmf"))).convert("RGBA")
    assert image.size == (1000, 667)                                             # 1500×1000 单位、300 单位/英寸、200 DPI
    r, g, b, a = image.getpixel((200, 300))
    assert r > 200 and g < 50 and b < 50 and a == 255                            # 左半边红色位图
    assert image.getpixel((900, 300))[3] == 0
    assert metafile.to_png(b"garbage", ".wmf") is None


def test_to_png_without_renderer(monkeypatch):
    monkeypatch.setitem(__import__("sys").modules, "metafile_render", None)
    assert metafile.to_png(slide(), ".wmf") is None and not metafile.available()


def make_word_with_images(path, broken=False):
    make_docx(path)
    with zipfile.ZipFile(path, "a") as z:
        z.writestr("word/media/image1.wmf", b"garbage" if broken else slide())
        z.writestr("word/media/image2.png", b"\x89PNG")
        z.writestr("word/media/image3.emf", b"garbage")
        z.writestr("word/_rels/document.xml.rels",
                   '<Relationships><Relationship Id="rId1" Type="image" Target="media/image1.wmf"/>'
                   '<Relationship Id="rId2" Type="image" Target="media/image2.png"/>'
                   '<Relationship Id="rId3" Type="image" Target="media/image3.emf"/>'
                   '<Relationship Id="rId4" Type="hyperlink" Target="http://example.com/media/image1.wmf" '
                   'TargetMode="External"/></Relationships>')
        z.writestr("word/_rels/header1.xml.rels",
                   '<Relationships><Relationship Id="rId1" Target="/word/media/image1.wmf"/></Relationships>')
    return path


@needs_renderer
def test_rasterize_metafiles_swaps_images_and_references(tmp_path):
    src = make_word_with_images(tmp_path / "a.docx")
    before = src.read_bytes()
    assert office.rasterize_metafiles(src, tmp_path / "b.docx") == (1, 1)        # EMF 是坏的：留着，解析后照旧略过
    assert src.read_bytes() == before
    with zipfile.ZipFile(tmp_path / "b.docx") as z:
        names = z.namelist()
        assert "word/media/image1.png" in names and "word/media/image1.wmf" not in names
        assert "word/media/image3.emf" in names
        assert z.read("word/media/image1.png").startswith(b"\x89PNG")
        rels = z.read("word/_rels/document.xml.rels").decode()
        assert 'Target="media/image1.png"' in rels and 'Target="media/image2.png"' in rels
        assert 'Target="media/image3.emf"' in rels and "http://example.com/media/image1.wmf" in rels
        assert 'Target="/word/media/image1.png"' in z.read("word/_rels/header1.xml.rels").decode()
        types = z.read("[Content_Types].xml").decode()
        assert types.count('Extension="png"') == 1
        assert z.read("word/document.xml") == zipfile.ZipFile(src).read("word/document.xml")
    office.Document(tmp_path / "b.docx")                                         # 仍是有效的 Word 文档

    assert office.rasterize_metafiles(make_word_with_images(tmp_path / "c.docx", broken=True),
                                      tmp_path / "d.docx") == (0, 2)
    assert not (tmp_path / "d.docx").exists()
    assert office._content_types('<Types a="1"/>', {}) == f'<Types a="1">{office.PNG_DEFAULT}</Types>'


@needs_renderer
def test_parse_docx_parses_the_copy_with_png_images_and_deletes_it(tmp_path, monkeypatch):
    parsed, logs = [], []

    def run(cmd, timeout, **kw):
        source = cmd[cmd.index("parse") + 1]
        with zipfile.ZipFile(source) as z:
            parsed.append((source.name, sorted(n for n in z.namelist() if n.startswith("word/media/"))))
        cmd[cmd.index("-o") + 1].write_text("# x\n", encoding="utf-8")
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(parse, "check_local_only", lambda mineru: None)
    monkeypatch.setattr(parse, "_run", run)
    cfg = type("Cfg", (), {"output": tmp_path, "input": make_word_with_images(tmp_path / "a.docx"),
                           "mineru": "mineru", "name": "a"})()
    assert parse.parse_docx(cfg, logs.append) == "# x\n"
    assert parsed == [("source_images.docx", ["word/media/image1.png", "word/media/image2.png",
                                              "word/media/image3.emf"])]
    assert not (tmp_path / "source_images.docx").exists()
    assert logs == ["[a] Word 里的矢量图（WMF/EMF）转成 PNG：1 张，1 张转不了（解析后略过）"]
    assert parse.parse_docx(cfg, logs.append) == "# x\n" and len(parsed) == 1   # 有缓存：不再转换、不再解析
