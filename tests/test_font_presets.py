from functools import partial
from io import BytesIO
from math import isfinite
from struct import pack
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from wordplotter.font import FONT_PRESETS, glyph, load_gfont
from wordplotter.layout import LayoutSettings, layout_document, parse_text


PRESET_IDS = tuple(preset for preset, _ in FONT_PRESETS)


def test_preset_ids_and_labels():
    assert PRESET_IDS == ("standard", "compact", "relaxed", "slanted")
    assert all(label.endswith("（派生）") for _, label in FONT_PRESETS[1:])
    with pytest.raises(ValueError, match="Unknown font preset"):
        glyph("永", "unknown")


@pytest.mark.parametrize(
    ("char", "expected"),
    [
        ("一", (((121 / 1024, 507 / 1024), (193 / 1024, 528 / 1024), (417 / 1024, 498 / 1024),
                 (827 / 1024, 466 / 1024), (920 / 1024, 499 / 1024)),)),
        ("A", (((1 / 12, 9 / 12), (4 / 12, 1 / 12), (7 / 12, 9 / 12)),
               ((2 / 12, 6 / 12), (6 / 12, 6 / 12)))),
        ("，", (((.195, .806), (.239, .854), (.215, .923), (.156, .972)),)),
    ],
)
def test_standard_reproduces_existing_geometry(char, expected):
    assert glyph(char) == glyph(char, "standard") == expected


@pytest.mark.parametrize("preset", PRESET_IDS)
def test_punctuation_aliases_space_and_missing_glyphs(preset):
    for fullwidth, latin in zip("！？［］＋＝％", "!?[]+=%"):
        assert glyph(fullwidth, preset) == glyph(latin, preset)
        assert glyph(fullwidth, preset)
    assert len(glyph("…", preset)) == 3
    assert glyph(" ", preset) == glyph("\u00a0", preset) == ()
    assert glyph("齉", preset) is None
    assert glyph("\U00020000", preset) is None
    assert glyph("ab", preset) is None


@pytest.mark.parametrize("char", tuple("一永體鱻Ag?。，「《…"))
def test_derived_strokes_keep_point_order_and_pen_lifts(char):
    standard = glyph(char)
    assert standard
    for preset in PRESET_IDS[1:]:
        styled = glyph(char, preset)
        assert styled == glyph(char, preset=preset)
        assert tuple(tuple(y for _, y in stroke) for stroke in styled) == tuple(
            tuple(y for _, y in stroke) for stroke in standard
        )
        assert all(isfinite(x) and 0 <= x <= 1 for stroke in styled for x, _ in stroke)


@pytest.mark.parametrize("char", ["永", "A"])
def test_compact_and_relaxed_change_ink_width(char):
    widths = {}
    for preset in PRESET_IDS:
        xs = [x for stroke in glyph(char, preset) for x, _ in stroke]
        widths[preset] = max(xs) - min(xs)
    assert widths["compact"] < widths["standard"] * 0.85
    assert widths["relaxed"] > widths["standard"] * 1.10


def test_slant_leans_right_and_keeps_the_latin_baseline():
    stem = glyph("H", "slanted")[0]
    assert stem[0][0] - stem[-1][0] > 0.1
    assert stem[-1] == glyph("H")[0][-1]


def test_overwide_glyph_is_fitted_without_clamping_points():
    original = [x for stroke in glyph("永") for x, _ in stroke]
    left, right = min(original), max(original)
    assert (right - left) * 1.22 > 1
    fitted = [x for stroke in glyph("永", "relaxed") for x, _ in stroke]
    assert fitted == pytest.approx([(x - left) / (right - left) for x in original])


def test_layout_accepts_each_preset_provider():
    sample = "写字機 A1，测试！？"
    document = parse_text(sample)
    settings = LayoutSettings(naturalness=0)
    pages = [layout_document(document, settings, partial(glyph, preset=preset)) for preset in PRESET_IDS]
    expected_strokes = sum(len(glyph(char)) for char in sample)
    assert all(not result.warnings and len(result.pages[0].strokes) == expected_strokes for result in pages)
    assert len({result.pages[0].strokes for result in pages}) == len(PRESET_IDS)


def _plain_gfont(records, *, reference=100):
    archive_data = BytesIO()
    with ZipFile(archive_data, "w", compression=ZIP_DEFLATED) as archive:
        for codepoint, record in records.items():
            archive.writestr(str(codepoint), record)
    preview = pack(">HI4fI2B", ord("A"), 4, -25, -75, 25, -25, 2, 0, 1)
    return (pack(">II", 3, 0x00076B76) + b"enjoy" + pack(">I4H", 4, 0, 0, 0, 0)
            + pack(">4HI", reference, 0, len(records), 0, 1) + preview + archive_data.getvalue())


def test_load_plain_gfont_preserves_axis_scale_and_pen_lifts(tmp_path):
    path = tmp_path / "test.gfont"
    path.write_bytes(_plain_gfont({
        65: pack(">3H8fI4B", 65, 0, 8, -25, -75, 25, -25, -40, -50, 40, -50, 4, 0, 1, 0, 1),
        32: pack(">3HI", 32, 0, 0, 0),
    }))
    assert load_gfont(path) == {
        "A": (((.25, .25), (.75, .75)), ((.10, .50), (.90, .50))),
        " ": (),
    }


def test_plain_gfont_fits_all_glyphs_with_the_same_transform(tmp_path):
    path = tmp_path / "wide.gfont"
    path.write_bytes(_plain_gfont({
        65: pack(">3H4fI2B", 65, 0, 4, -100, -100, 100, 0, 2, 0, 1),
        66: pack(">3H4fI2B", 66, 0, 4, -50, -75, 50, -25, 2, 0, 1),
    }))
    assert load_gfont(str(path)) == {
        "A": (((0., 0.), (1., .50)),),
        "B": (((.25, .125), (.75, .375)),),
    }


@pytest.mark.parametrize(
    ("codepoint", "coords", "flags", "message"),
    [
        (66, (-25, -75, 25, -25), (0, 1), "glyph record"),
        (65, (-25, -75, 25, -25), (1, 1), "glyph record"),
        (65, (-25, -75, 25, -25), (0, 2), "point"),
        (65, (-25, -75, 25, -25), (0, 0), "Incomplete"),
        (65, (float("nan"), -75, 25, -25), (0, 1), "point"),
    ],
)
def test_malformed_plain_gfont_records_raise_value_error(tmp_path, codepoint, coords, flags, message):
    path = tmp_path / "invalid.gfont"
    path.write_bytes(_plain_gfont({65: pack(">3H4fI2B", codepoint, 0, 4, *coords, 2, *flags)}))
    with pytest.raises(ValueError, match=message):
        load_gfont(path)


def test_unsupported_gfont_header_is_rejected(tmp_path):
    path = tmp_path / "unknown.gfont"
    path.write_bytes(b"unsupported header")
    with pytest.raises(ValueError, match="plain v3 .gfont header"):
        load_gfont(path)


def test_truncated_gfont_archive_is_rejected(tmp_path):
    path = tmp_path / "truncated.gfont"
    path.write_bytes(_plain_gfont({65: pack(">3HI", 65, 0, 0, 0)})[:-12])
    with pytest.raises(ValueError, match="Malformed plain v3 .gfont"):
        load_gfont(path)
