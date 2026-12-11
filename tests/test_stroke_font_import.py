import pytest

from wordplotter import stroke_fonts
from wordplotter.stroke_fonts import FontLibrary, import_font


@pytest.mark.parametrize("filename", ["graphics.txt", "graphicsZhHans.JSONL"])
def test_import_medians_keeps_stroke_order_and_ignores_outlines(tmp_path, filename):
    path = tmp_path / filename
    path.write_bytes((
        '\r\n{"character":"月","strokes":["M0,900L1024,-124Z"],'
        '"medians":[[[128,772],[384,644]],[[256,516],[512,260]]]}\r\n'
        '{"character":"\u3000","strokes":[],"medians":[]}\r\n'
        '{"character":"𠀀","medians":[[[1023,900],[1025,-124]]]}'
    ).encode("utf-8-sig"))

    font = import_font(path)
    assert font.glyphs == {
        "月": (((.125, .125), (.375, .25)), ((.25, .375), (.5, .625))),
        "𠀀": (((.998047, 0), (1, 1)),),
    }
    library = FontLibrary(tmp_path / "library")
    restored = library.load(library.add(font))
    assert restored.ref == font.ref
    assert restored.glyphs == font.glyphs
    assert "Arphic Public License" in restored.notice


@pytest.mark.parametrize(("bad_line", "message"), [
    ('{"character":"日","strokes":["M0,0L1,1Z"]}', "medians"),
    ('<svg><path d="M0,0L1,1Z"/></svg>', "JSON"),
    ('{"character":"日","medians":[[[true,500]]]}', "有限数值对"),
    ('{"character":"日","medians":[[[0,NaN]]]}', "有限数值对"),
    ('{"character":"日","medians":[[[1,2]]],"medians":[[[3,4]]]}', "重复的字段"),
    ('{"character":"月","medians":[[[1,2]]]}', "重复定义字形"),
])
def test_invalid_medians_reports_physical_line(tmp_path, bad_line, message):
    path = tmp_path / "graphics.jsonl"
    path.write_text('{"character":"月","medians":[[[128,772],[384,644]]]}\n\n' + bad_line, encoding="utf-8")
    with pytest.raises(ValueError, match=f"第 3 行.*{message}"):
        import_font(path)


@pytest.mark.parametrize(("limit", "amount", "message"), [
    ("_MAX_MEDIAN_LINE_BYTES", 100, "第 2 行超过"),
    ("_MAX_BYTES", 150, "字库超过"),
    ("_MAX_GLYPHS", 1, "第 2 行.*字形数量"),
    ("_MAX_POINTS", 3, "第 2 行.*笔迹点数"),
    ("_MAX_GLYPH_POINTS", 1, "第 1 行.*一个字的笔迹点数"),
])
def test_median_import_bounds_input_and_accumulated_records(tmp_path, monkeypatch, limit, amount, message):
    path = tmp_path / "graphics.txt"
    path.write_text(
        '{"character":"月","medians":[[[128,772],[384,644]]]}\n'
        '{"character":"日","medians":[[[256,516],[512,260]]]}' + " " * 100,
        encoding="utf-8",
    )
    monkeypatch.setattr(stroke_fonts, limit, amount)
    with pytest.raises(ValueError, match=message):
        import_font(path)


def test_psf_import_accepts_inline_comments_and_upstream_command_case(tmp_path):
    path = tmp_path / "commented.psf"
    path.write_text("""#psf 1
name 测试字体 # display name
size 100 # reference height
GLYPH 0x0041 A ADV=70 # preferred advance
M 3 -4 # moveTo
L 28 -87 # lineTo
glyph 0x0023 adv=40 #
m 10 -20
l 30 -20
""", encoding="utf-8")
    font = import_font(path)
    assert font.name == "测试字体"
    assert font.glyphs["A"] == (((.03, .96), (.28, .13)),)
    assert font.advances == {"A": .7, "#": .4}


def test_twfont_v1_keeps_the_existing_fingerprint(tmp_path):
    path = tmp_path / "existing.twfont"
    path.write_text(
        '{"format":"tsuki-strokes","version":1,"name":"compat","glyphs":{"月":[[[0.1,0.2],[0.2,0.8]]]},'
        '"advances":{"月":0.7}}', encoding="utf-8",
    )
    assert import_font(path).ref.key == "882e855b470a9891af7d389688d76b416bf81b95d833baabdb529baf056b597e"
