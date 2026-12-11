import math

import pytest

from wordplotter import svg_import
from wordplotter.model import Page, VectorShape
from wordplotter.svg_import import SvgImportResult, import_svg


def _svg(tmp_path, body, root='width="100mm" height="100mm" viewBox="0 0 100 100"'):
    path = tmp_path / "drawing.svg"
    path.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" {root}>{body}</svg>', encoding="utf-8")
    return import_svg(path)


def _assert_stroke(actual, expected):
    assert len(actual) == len(expected)
    for point, target in zip(actual, expected):
        assert point == pytest.approx(target)


def _assert_bounds(shape):
    assert isinstance(shape, VectorShape)
    assert shape.strokes and all(len(stroke) >= 2 for stroke in shape.strokes)
    points = [point for stroke in shape.strokes for point in stroke]
    assert all(math.isfinite(x) and math.isfinite(y) for x, y in points)
    assert min(x for x, y in points) == 0
    assert min(y for x, y in points) == 0
    assert max(x for x, y in points) == shape.width_mm
    assert max(y for x, y in points) == shape.height_mm


def _distance_to_stroke(point, stroke):
    distances = []
    for (x1, y1), (x2, y2) in zip(stroke, stroke[1:]):
        dx, dy = x2 - x1, y2 - y1
        projection = ((point[0] - x1) * dx + (point[1] - y1) * dy) / (dx * dx + dy * dy)
        fraction = min(1, max(0, projection))
        distances.append(math.dist(point, (x1 + fraction * dx, y1 + fraction * dy)))
    return min(distances)


def test_basic_shapes_use_separate_strokes_and_a_tight_y_down_bounds(tmp_path):
    result = _svg(tmp_path, """
        <line x1="10" y1="20" x2="20" y2="20"/>
        <rect x="20" y="25" width="4" height="6"/>
        <rect x="20" y="34" width="4" height="6" rx="6"/>
        <circle cx="31" cy="38" r="3"/>
        <ellipse cx="44" cy="40" rx="6" ry="4"/>
        <polyline points="10,43 11,44 12,43"/>
        <polygon points="12,44 14,45 16,43"/>
    """)
    assert isinstance(result, SvgImportResult)
    assert result.warnings == ()
    shape = result.shape
    _assert_bounds(shape)
    assert (shape.width_mm, shape.height_mm) == pytest.approx((40, 25))
    line, rectangle, rounded, circle, ellipse, polyline, polygon = shape.strokes
    _assert_stroke(line, [(0, 0), (10, 0)])
    _assert_stroke(rectangle, [(10, 5), (14, 5), (14, 11), (10, 11), (10, 5)])
    assert len(rounded) > 5
    assert rounded[0] == rounded[-1] == pytest.approx((12, 14))
    for stroke, cx, cy, rx, ry in ((circle, 21, 18, 3, 3), (ellipse, 34, 20, 6, 4)):
        assert stroke[0] == stroke[-1]
        for x, y in stroke:
            assert ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2 == pytest.approx(1)
    _assert_stroke(polyline, [(0, 23), (1, 24), (2, 23)])
    _assert_stroke(polygon, [(2, 24), (4, 25), (6, 23), (2, 24)])


@pytest.mark.parametrize("aspect,expected", [
    ("", (50.8, 25.4)),
    ('preserveAspectRatio="none"', (50.8, 50.8)),
    ('preserveAspectRatio="xMaxYMin slice"', (101.6, 50.8)),
])
def test_viewbox_preserves_or_stretches_aspect_ratio(tmp_path, aspect, expected):
    result = _svg(tmp_path, '<path d="M -100 30 L 100 130"/>',
                  f'width="2in" height="144pt" viewBox="-100 30 200 100" {aspect}')
    _assert_stroke(result.shape.strokes[0], [(0, 0), expected])
    assert (result.shape.width_mm, result.shape.height_mm) == pytest.approx(expected)


@pytest.mark.parametrize("attrs,expected", [
    ("", (50.8, 25.4)),
    ('viewBox="10 2 100 100"', (50.8, 25.4)),
    ('height="40mm" viewBox="10 2 100 100"', (76.8, 38.4)),
    ('width="80mm" viewBox="10 2 100 50"', (153.6, 76.8)),
])
def test_physical_lengths_and_missing_viewport_dimensions(tmp_path, attrs, expected):
    result = _svg(tmp_path, '<line x1="-25.4mm" x2="96px" y1="-36pt" y2=".5in"/>', attrs)
    assert (result.shape.width_mm, result.shape.height_mm) == pytest.approx(expected)
    _assert_bounds(result.shape)


def test_nested_transform_order_and_rotation_about_a_point(tmp_path):
    result = _svg(tmp_path, """
        <line x2="1"/>
        <g transform="translate(20 10), scale(2,3)">
            <g transform="rotate(90 1 2)">
                <line transform="matrix(1 0 1 1 5 -1)" x1="2" y1="2" x2="4" y2="3"/>
            </g>
        </g>
    """)
    assert result.warnings == ()
    origin, rotated = result.shape.strokes
    _assert_stroke(origin, [(0, 0), (1, 0)])
    _assert_stroke(rotated, [(24, 40), (22, 49)])


def test_moveto_repeats_compact_numbers_close_and_pen_lifts(tmp_path):
    result = _svg(tmp_path, '<path d="m -2-3 4 0 h2v3 H-2 V-2 z l 2 1 M10,5 11,6 M9999 9999"/>')
    first, after_close, last = result.shape.strokes
    _assert_stroke(first, [(0, 0), (4, 0), (6, 0), (6, 3), (0, 3), (0, 1), (0, 0)])
    _assert_stroke(after_close, [(0, 0), (2, 1)])
    _assert_stroke(last, [(12, 8), (13, 9)])
    assert (result.shape.width_mm, result.shape.height_mm) == pytest.approx((13, 9))


def test_smooth_and_relative_beziers_match_explicit_controls(tmp_path):
    smooth = _svg(tmp_path, '<path d="M0 10 c2 0 2-7 4-7 s2 7 4 7 q2 4 4 0 t4 0 h1 t2 0 s2 2 4 0"/>')
    explicit = _svg(tmp_path, '<path d="M0 10 C2 10 2 3 4 3 C6 3 6 10 8 10 Q10 14 12 10 '
                    'Q14 6 16 10 L17 10 Q17 10 19 10 C19 10 21 12 23 10"/>')
    assert smooth.shape == explicit.shape
    _assert_bounds(smooth.shape)
    assert len(smooth.shape.strokes[0]) > 16


def test_curve_tolerance_is_in_transformed_mm_and_keeps_collinear_turns(tmp_path):
    result = _svg(tmp_path, '<g transform="scale(10,100)"><path d="M0 0 C1 2 2 2 3 0"/></g>'
                  '<path d="M0 0 C10 0 10 0 1 0"/>')
    curve, turn = result.shape.strokes
    for index in range(101):
        t = index / 100
        assert _distance_to_stroke((30 * t, 600 * t * (1 - t)), curve) <= 0.05
    assert max(x for x, y in turn) > 7
    assert turn[-1] == pytest.approx((1, 0))


def test_elliptical_arcs_handle_rotation_flags_radius_correction_and_relative_endpoints(tmp_path):
    rotated_endpoint = (30 - 5, 40 + 5 * math.sqrt(3))
    rotated_start = (30 + 10 * math.sqrt(3), 40 + 10)
    result = _svg(tmp_path, f'<path d="M0 0H1 M{rotated_start[0]} {rotated_start[1]} '
                  f'A20 10 30 01{rotated_endpoint[0]} {rotated_endpoint[1]} '
                  'M10 20 a1 1 0 0 1 20 0 a0 1 0 0 1 3 4 a5 5 0 1 0 0 0"/>')
    _, rotated, corrected = result.shape.strokes
    _assert_stroke((rotated[0], rotated[-1]), (rotated_start, rotated_endpoint))
    for index in range(101):
        angle = index * math.pi / 200
        cosine, sine = math.cos(angle), math.sin(angle)
        point = (30 + 10 * math.sqrt(3) * cosine - 5 * sine,
                 40 + 10 * cosine + 5 * math.sqrt(3) * sine)
        assert _distance_to_stroke(point, rotated) <= 0.05
    assert min(y for x, y in corrected) == pytest.approx(10, abs=0.05)
    assert corrected[-2] == pytest.approx((30, 20))
    assert corrected[-1] == pytest.approx((33, 24))


def test_large_and_reverse_arc_flags(tmp_path):
    result = _svg(tmp_path, '<path d="M0 0H1 M20 10 A10 10 0 0 1 30 20 '
                  'M20 10 A10 10 0 1 1 30 20 M30 20 A10 10 0 1 0 20 10"/>')
    _, small, large, reverse = result.shape.strokes
    assert len(large) > len(small)
    _assert_stroke(reverse, large[::-1])


def test_ignored_features_warn_and_never_create_strokes(tmp_path):
    path = tmp_path / "external.svg"
    path.write_text('<svg xmlns="http://www.w3.org/2000/svg"><script/></svg>', encoding="utf-8")
    result = _svg(tmp_path, """
        <defs><path id="other" d="M0 0 L1000 1000"/></defs>
        <use href="#other"/>
        <use xlink:href="external.svg#other"/>
        <image href="https://example.invalid/bitmap.png"/>
        <image href="data:image/png;base64,AAAA"/>
        <text x="1" y="2">Letters</text>
        <foreignObject><rect width="100" height="100"/></foreignObject>
        <other:path d="M0 0L1000 1000"/>
        <path style="fill:url(https://example.invalid/style.svg)" clip-path="url(#other)" d="M10 10h5"/>
        <rect width="50%" height="100"/>
        <g transform="unknown(2)"><path d="M0 0 L1000 1000"/></g>
    """, 'width="100%" viewBox="0 0 100 100" xmlns:xlink="http://www.w3.org/1999/xlink" '
          'xmlns:other="urn:example"')
    _assert_stroke(result.shape.strokes[0], [(0, 0), (5 * 25.4 / 96, 0)])
    assert len(result.shape.strokes) == 1
    assert len(set(result.warnings)) == len(result.warnings)
    for feature in ("definitions", "use", "references", "image", "text", "elements", "attributes",
                    "length unit", "viewport length"):
        assert any(feature in warning for warning in result.warnings), result.warnings


def test_plain_presentation_is_quiet_and_explicitly_hidden_subtrees_are_skipped(tmp_path):
    result = _svg(tmp_path, """
        <g fill="none" stroke="#183d35" stroke-width="0.22" stroke-linecap="round" stroke-linejoin="round">
            <path d="M5 6l4 3"/>
            <path display="none" d="M0 0L900 900"/>
            <g display="none"><path d="M0 0L900 900"/></g>
            <g visibility="hidden"><rect width="100" height="100"/></g>
            <path visibility=" hidden " d="M0 0L100 100"/>
            <path visibility="visible" display="inline" stroke="rgb(10, 20, 30)" d="M7 10h2"/>
        </g>
    """)
    assert result.warnings == ()
    first, second = result.shape.strokes
    _assert_stroke(first, [(0, 0), (4, 3)])
    _assert_stroke(second, [(2, 4), (4, 4)])


@pytest.mark.parametrize("presentation", [
    'fill="black"', 'stroke="url(#paint)"', 'stroke-dasharray="1 2"', 'stroke-dashoffset="2"',
    'style="display:none"', 'class="outline"', 'filter="url(#filter)"',
])
def test_unsupported_presentation_warns_but_keeps_centerline(tmp_path, presentation):
    result = _svg(tmp_path, f'<path {presentation} d="M10 10l2 1"/>')
    assert len(result.warnings) == 1
    assert "Unsupported SVG attributes" in result.warnings[0]
    _assert_stroke(result.shape.strokes[0], [(0, 0), (2, 1)])


@pytest.mark.parametrize("xml,reason", [
    ('<!DOCTYPE svg [<!ENTITY label "word">]><svg/>', "DTD"),
    ('<!DOCTYPE svg SYSTEM "https://example.invalid/svg.dtd"><svg/>', "DTD"),
    ('<?xml-stylesheet href="style.css"?><svg/>', "processing instructions"),
    ('<svg><defs><script/></defs></svg>', "scripts"),
    ('<svg><g display="none"><script/></g></svg>', "scripts"),
    ('<svg><g visibility="hidden"><path onclick="callback()"/></g></svg>', "event handlers"),
    ('<svg xmlns:foreign="urn:example"><foreign:script/></svg>', "scripts"),
    ('<svg><image onload="callback()"/></svg>', "event handlers"),
    ('<svg xmlns:foreign="urn:example" foreign:ONCLICK="callback()"/>', "event handlers"),
    ('<wrapper><svg/></wrapper>', "root element"),
    ('<svg><g></svg>', "Invalid SVG XML"),
])
@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_rejects_prohibited_xml_even_in_skipped_content(tmp_path, xml, reason, encoding):
    path = tmp_path / "input.svg"
    path.write_bytes(xml.encode(encoding))
    with pytest.raises(ValueError, match=reason):
        import_svg(str(path))


@pytest.mark.parametrize("body,reason", [
    ('<path d="L0 0"/>', "start with a move"),
    ('<path d="M0 0 L2"/>', "Expected an SVG number"),
    ('<path d="M0 0 A5 5 0 2 1 10 10"/>', "arc flag"),
    ('<path d="M0 0 L1e999 0"/>', "out of range"),
    ('<path d="M0 0 L1 0" transform="scale(1e9) scale(1e9)"/>', "out of range"),
    ('<polyline points="0 0, 10"/>', "Expected an SVG number"),
    ('<rect width="-1" height="10"/>', "nonnegative"),
    ('<path d="M0 0 L0 0 M1 1"/>', "no plottable geometry"),
])
def test_rejects_malformed_or_empty_geometry(tmp_path, body, reason):
    with pytest.raises(ValueError, match=reason):
        _svg(tmp_path, body)


@pytest.mark.parametrize("limit,value,body,reason", [
    ("_MAX_BYTES", 8, '<path d="M0 0L1 1"/>', "size limit"),
    ("_MAX_ELEMENTS", 3, "<defs><g/><g/></defs>", "element count"),
    ("_MAX_DEPTH", 3, "<defs><g><g/></g></defs>", "nesting depth"),
    ("_MAX_POINTS", 3, '<path d="M0 0L1 0 2 0 3 0"/>', "point limit"),
    ("_MAX_POINTS", 8, '<circle r="50"/>', "point limit"),
    ("_MAX_POINTS", 8, '<path d="M0 0 C50 50 70 50 90 0"/>', "point limit"),
])
def test_resource_limits(tmp_path, monkeypatch, limit, value, body, reason):
    monkeypatch.setattr(svg_import, limit, value)
    with pytest.raises(ValueError, match=reason):
        _svg(tmp_path, body)


def test_plotter_export_round_trip_uses_strokes_but_no_page_border(tmp_path):
    from wordplotter.widgets import export_svg

    path = tmp_path / "export.svg"
    export_svg(Page(150, 210, (((10, 20), (20, 20)), ((15, 30), (25, 40)))), path)
    result = import_svg(path)
    assert result.warnings == ()
    shape = result.shape
    _assert_bounds(shape)
    assert (shape.width_mm, shape.height_mm) == pytest.approx((15, 20))
    first, second = shape.strokes
    _assert_stroke(first, [(0, 0), (10, 0)])
    _assert_stroke(second, [(5, 10), (15, 20)])
