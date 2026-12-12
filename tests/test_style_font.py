import json

import pytest

from wordplotter.font import glyph
from wordplotter.layout import LayoutSettings, layout_document, parse_text
from wordplotter.stroke_fonts import FontLibrary, import_font, learn_personal_font, make_font, save_font


def reference():
    ink = {c: tuple(tuple((.13 + .71*x + .05*y, .08 + .78*y) for x, y in pen) for pen in glyph(c))
           for c in "日月木人水大"}
    return make_font("训练字样", ink)


def test_all_words_use_the_model_including_training_labels_and_new_words(tmp_path):
    source = reference()
    font = learn_personal_font(source, characters="晴林")
    assert font.sample_glyphs == source.glyphs
    assert set(font.glyphs) == set("晴林")
    for c in "日晴林湖森∶℃～":
        strokes, provenance = font.resolve(c)
        assert strokes and provenance == "styled"
        if c in source.glyphs:
            assert strokes != source.glyphs[c]
    assert font.resolve(" ") == ((), "space")
    assert font.resolve("\U0010FFFF") == (None, "missing")
    library = FontLibrary(tmp_path / "fonts")
    loaded = library.load(library.add(font))
    assert loaded.ref == font.ref
    assert all(loaded.resolve(c) == font.resolve(c) for c in "日晴湖森")
    pages = layout_document(parse_text("日月湖森"), LayoutSettings(naturalness=0), loaded.layout_glyph)
    assert pages.pages[0].strokes and not pages.warnings


def test_training_ink_cannot_replace_rendered_output_after_serialization(tmp_path):
    font = learn_personal_font(reference(), characters="木")
    path = tmp_path / "风格.twfont"
    save_font(path, font)
    payload = json.loads(path.read_bytes())
    assert "glyphs" not in payload and "references" in payload
    # Preserve the same fitted model but change a training example drastically.
    # Even its own label must be drawn exclusively from the fitted parameters.
    payload["references"]["木"] = [[[.22, .33], [.91, .82], [.03, .76]]]
    path.write_text(json.dumps(payload), encoding="utf-8")
    changed = import_font(path)
    assert changed.sample_glyphs["木"] != font.sample_glyphs["木"]
    assert changed.resolve("木") == font.resolve("木") and changed.ref != font.ref
    payload["glyphs"] = payload["references"]
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError):
        import_font(path)


def test_refitting_uses_reference_examples_and_ignores_old_previews():
    source = reference()
    first = learn_personal_font(source, characters="森湖")
    second = learn_personal_font(first, characters="晴")
    assert first.sample_glyphs == second.sample_glyphs == source.glyphs
    assert first.writer_model.to_dict() == second.writer_model.to_dict()
    assert first.ref == second.ref
    assert second.resolve("森") == first.resolve("森")


def test_page_size_is_independent_of_how_much_of_the_sample_cell_was_filled():
    from statistics import median

    labels = "日月木水中人"
    small = {c: tuple(tuple((.3+.4*x, .27+.4*y) for x, y in pen) for pen in glyph(c)) for c in labels}
    font = learn_personal_font(make_font("小字参考", small))
    def extent(paths):
        xs, ys = zip(*(pt for pen in paths for pt in pen))
        return max(max(xs)-min(xs), max(ys)-min(ys))
    raw_size = median(extent(font.strokes(c)) for c in labels)
    page_size = median(extent(font.layout_glyph(c)) for c in labels)
    assert page_size > raw_size * 1.5
    assert .72 < page_size / median(extent(glyph(c)) for c in labels) < 1.22
