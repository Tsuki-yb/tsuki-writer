from wordplotter.font import glyph
from wordplotter.grbl import GrblConfig, build_gcode
from wordplotter.layout import LayoutSettings, layout_document, parse_text
from wordplotter.stroke_fonts import compose_legacy_ink_font, import_font, make_font, save_font


def _horizontal(y):
    return ((.13, y), (.28, y + .015), (.45, y + .065), (.64, y + .04), (.83, y - .015))


def test_imported_ink_is_the_only_source_even_with_preset_lookup_disabled(monkeypatch):
    raw = (_horizontal(.5), ((.43, .2), (.48, .71), (.39, .66)))
    source = make_font("手写原字", {"木": raw})
    def forbidden(*args, **kwargs):
        raise AssertionError("The source-only font accessed a built-in preset.")
    for module in ("wordplotter.font", "wordplotter.stroke_fonts", "wordplotter.handwriting_generation"):
        monkeypatch.setattr(f"{module}.glyph", forbidden)
    generated = compose_legacy_ink_font(source, characters="林呃")
    assert generated.sample_glyphs == source.glyphs
    assert generated.donor_chars == {"林": "木"}
    strokes, origin = generated.resolve("林")
    assert origin == "generated" and len(strokes) == 2 * len(raw)
    assert generated.layout_glyph("林") and generated.resolve("呃") == (None, "missing")


def test_materializes_joined_ink_and_reopens_without_synthesizing(tmp_path, monkeypatch):
    loop_and_crossbar = (((.18, .22), (.72, .21), (.74, .75), (.19, .75), (.18, .22), (.19, .46), (.71, .46)),)
    source = make_font("连写样本", {
        "日": loop_and_crossbar,
        "月": glyph("月"),
        "木": glyph("木"),
    }, personal=True)
    generated = compose_legacy_ink_font(source, characters="明林日")
    assert generated.resolve("日") == (loop_and_crossbar, "sample")
    strokes, origin = generated.resolve("明")
    assert origin == "generated"
    assert 1 < len(strokes) < len(glyph("明"))
    assert all(0 <= x <= 1 and 0 <= y <= 1 for stroke in strokes for x, y in stroke)
    assert compose_legacy_ink_font(source, characters="明林日").ref == generated.ref

    target = tmp_path / "独立笔迹.twfont"
    save_font(target, generated)
    monkeypatch.setattr("wordplotter.handwriting_generation.glyph", lambda _char: None)
    reopened = import_font(target)
    assert reopened.ref == generated.ref
    assert reopened.resolve("明") == (strokes, "generated")
    assert reopened.sample_glyphs == source.sample_glyphs
    result = layout_document(parse_text("明林日"), LayoutSettings(naturalness=0), reopened.layout_glyph)
    assert not result.warnings and result.pages[0].strokes
    assert any(line.startswith("G1") for line in build_gcode(result.pages[0], GrblConfig()))


def test_rebuilding_materialized_font_only_uses_original_samples():
    source = make_font("补字", {char: glyph(char) for char in "日月木"}, personal=True)
    initial = compose_legacy_ink_font(source, characters="林")
    new = compose_legacy_ink_font(initial, characters="明")
    assert new.sample_glyphs == source.glyphs
    assert "林" not in new.glyphs
    assert new.resolve("明")[1] == "generated"


def test_v4_upgrade_discards_assisted_generated_and_fallback(tmp_path):
    legacy = make_font("旧字库", {c: glyph(c) for c in "日月木明休"}, personal=True,
                       style_revision=4, original_chars="日月木", assisted_chars="休")
    path = tmp_path / "原字库.twfont"
    save_font(path, legacy)
    loaded = import_font(path)
    assert loaded.ref == legacy.ref
    assert [loaded.resolve(c)[1] for c in "明休诗"] == ["generated", "assisted", "fallback"]

    rebuilt = compose_legacy_ink_font(loaded, characters="明休诗")
    assert rebuilt.sample_glyphs == {c: legacy.glyphs[c] for c in "日月木"}
    assert rebuilt.donor_chars == {"明": "日月"}
    assert all(rebuilt.resolve(c) == (None, "missing") for c in "休诗")
    assert import_font(path).ref == legacy.ref


def test_unknown_character_is_flagged_and_leaves_no_pen_paths(tmp_path):
    source = make_font("横画练习", {
        "一": (_horizontal(.5),),
        "二": (_horizontal(.27), _horizontal(.65)),
        "三": (_horizontal(.22), _horizontal(.45), _horizontal(.72)),
    }, personal=True)
    generated = compose_legacy_ink_font(source, characters="十Q")
    assert generated.resolve("十") == (None, "missing")
    assert generated.resolve("Q") == (None, "missing")
    assert "Q" not in generated.glyphs
    saved = tmp_path / "coverage.twfont"
    save_font(saved, generated)
    reopened = import_font(saved)
    assert reopened.style_revision == 5
    assert reopened.assisted_chars == ""
    assert reopened.ref == generated.ref
    assert reopened.resolve("十") == generated.resolve("十")
    result = layout_document(parse_text("一Q"), LayoutSettings(naturalness=0), reopened.layout_glyph)
    assert any("Q" in warning for warning in result.warnings)
    assert len(result.pages[0].strokes) == len(source.glyphs["一"])


def test_personal_ink_uses_page_size_without_changing_original_samples():
    samples = {char: tuple(tuple((.25 + x * .48, .18 + y * .48) for x, y in stroke) for stroke in glyph(char))
               for char in "日月木山田"}
    source = make_font("字高校准", samples, personal=True)
    font = compose_legacy_ink_font(source, characters="")
    raw = font.strokes("月")
    rendered = font.layout_glyph("月")
    raw_height = max(y for stroke in raw for _, y in stroke) - min(y for stroke in raw for _, y in stroke)
    shown_height = max(y for stroke in rendered for _, y in stroke) - min(y for stroke in rendered for _, y in stroke)
    assert font.sample_glyphs == source.sample_glyphs
    assert len(rendered) == len(raw) and shown_height > 1.6 * raw_height
    assert all(0 <= x <= 1 and 0 <= y <= 1 for stroke in rendered for x, y in stroke)
    assert not font.layout_glyph("明").strokes
