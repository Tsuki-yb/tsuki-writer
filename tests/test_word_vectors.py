from io import BytesIO

import pytest
from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.oxml import parse_xml
from lxml import etree

from wordplotter import word_vectors
from wordplotter.model import VectorShape
from wordplotter.word_vectors import extract_word_drawing


NAMESPACES = """
    xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
    xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
    xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"
    xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"
    xmlns:wpg="http://schemas.microsoft.com/office/word/2010/wordprocessingGroup"
    xmlns:asvg="http://schemas.microsoft.com/office/drawing/2016/SVG/main"
    xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"
    xmlns:dgm="http://schemas.openxmlformats.org/drawingml/2006/diagram"
    xmlns:v="urn:schemas-microsoft-com:vml"
"""


def _drawing(content, *, tag="drawing", wp="inline", extent=(30, 20)):
    width, height = (int(size * 36_000) for size in extent)
    if wp:
        content = f"""<wp:{wp}>
            <wp:extent cx="{width}" cy="{height}"/>
            <a:graphic><a:graphicData>{content}</a:graphicData></a:graphic>
        </wp:{wp}>"""
    return parse_xml(f"<w:{tag} {NAMESPACES}>{content}</w:{tag}>")


def _xfrm(x, y, width, height, attrs="", *, children=""):
    x, y, width, height = (int(value * 36_000) for value in (x, y, width, height))
    return f"""<a:xfrm {attrs}>
        <a:off x="{x}" y="{y}"/><a:ext cx="{width}" cy="{height}"/>{children}
    </a:xfrm>"""


def _shape(preset, transform="", adjustment=""):
    return f"""<wps:wsp><wps:spPr>{transform}
        <a:prstGeom prst="{preset}"><a:avLst>{adjustment}</a:avLst></a:prstGeom>
    </wps:spPr></wps:wsp>"""


def _group(content, transform, tag="wgp"):
    return f"""<wpg:{tag}><wpg:grpSpPr>{transform}</wpg:grpSpPr>{content}</wpg:{tag}>"""


def _image(part, suffix, mime, blob):
    image = Part(PackURI(f"/word/media/image.{suffix}"), mime, blob, part.package)
    return part.relate_to(image, RT.IMAGE)


def _picture(blip_attrs="", svg_attrs=None, transform="", crop=""):
    extension = (f"<a:extLst><a:ext><asvg:svgBlip {svg_attrs}/></a:ext></a:extLst>"
                 if svg_attrs is not None else "")
    return f"""<pic:pic><pic:blipFill>
        <a:blip {blip_attrs}>{extension}</a:blip>{crop}<a:stretch><a:fillRect/></a:stretch>
        </pic:blipFill><pic:spPr>{transform}<a:prstGeom prst="rect"/></pic:spPr></pic:pic>"""


def _assert_stroke(actual, expected):
    assert len(actual) == len(expected)
    for point, target in zip(actual, expected):
        assert point == pytest.approx(target)


@pytest.mark.parametrize(("preset", "expected"), [
    ("rect", [(0, 0), (30, 0), (30, 20), (0, 20), (0, 0)]),
    ("line", [(0, 0), (30, 20)]),
    ("triangle", [(15, 0), (30, 20), (0, 20), (15, 0)]),
])
def test_native_presets_use_word_extent_as_fallback(preset, expected):
    shape, warnings = extract_word_drawing(_drawing(_shape(preset)), Document().part)
    assert warnings == ()
    assert isinstance(shape, VectorShape)
    assert (shape.width_mm, shape.height_mm) == pytest.approx((30, 20))
    _assert_stroke(shape.strokes[0], expected)


def test_native_ellipse_rotates_and_uses_its_own_frame():
    node = _drawing(_shape("ellipse", _xfrm(13, 22, 12, 6, 'rot="5400000"')), wp="anchor")
    shape, warnings = extract_word_drawing(node, Document().part)
    assert warnings == ()
    assert (shape.width_mm, shape.height_mm) == pytest.approx((6, 12))
    stroke, = shape.strokes
    assert stroke[0] == stroke[-1] == pytest.approx((3, 12))
    for x, y in stroke:
        assert ((x - 3) / 3) ** 2 + ((y - 6) / 6) ** 2 == pytest.approx(1)


def test_native_horizontal_line_preserves_zero_height():
    node = _drawing(_shape("line", _xfrm(5, 7, 12, 0, 'flipH="true"')))
    shape, warnings = extract_word_drawing(node, Document().part)
    assert warnings == ()
    assert shape == VectorShape(12, 0, (((12, 0), (0, 0)),))


def test_custom_paths_preserve_subpaths_and_flatten_curves_in_mm():
    custom = """<wps:wsp><a:spPr><a:custGeom><a:pathLst>
        <a:path w="100" h="100">
            <a:moveTo><a:pt x="0" y="0"/></a:moveTo>
            <a:lnTo><a:pt x="50" y="0"/></a:lnTo>
            <a:quadBezTo><a:pt x="100" y="0"/><a:pt x="100" y="100"/></a:quadBezTo>
            <a:cubicBezTo><a:pt x="100" y="0"/><a:pt x="0" y="0"/>
                <a:pt x="0" y="100"/></a:cubicBezTo>
            <a:close/>
            <a:moveTo><a:pt x="20" y="30"/></a:moveTo>
            <a:lnTo><a:pt x="30" y="40"/></a:lnTo>
        </a:path>
        <a:path>
            <a:moveTo><a:pt x="0" y="36000"/></a:moveTo>
            <a:lnTo><a:pt x="36000" y="72000"/></a:lnTo>
        </a:path>
    </a:pathLst></a:custGeom></a:spPr></wps:wsp>"""
    shape, warnings = extract_word_drawing(_drawing(custom, extent=(20, 10)), Document().part)
    assert warnings == ()
    assert (shape.width_mm, shape.height_mm) == pytest.approx((20, 10))
    curved, second, emu_path = shape.strokes
    assert curved[0] == curved[-1] == (0, 0)
    assert curved[1] == pytest.approx((10, 0))
    assert (17.5, 2.5) in curved  # Quadratic midpoint.
    assert (10, 2.5) in curved  # Cubic midpoint.
    _assert_stroke(second, [(4, 3), (6, 4)])
    _assert_stroke(emu_path, [(0, 1), (1, 2)])


def test_unsupported_custom_path_rolls_back_every_subpath_and_keeps_siblings():
    custom = """<wps:wsp><wps:spPr><a:custGeom><a:pathLst>
        <a:path w="100" h="100">
            <a:moveTo><a:pt x="0" y="0"/></a:moveTo>
            <a:lnTo><a:pt x="100" y="100"/></a:lnTo>
            <a:moveTo><a:pt x="10" y="10"/></a:moveTo>
            <a:arcTo wR="10" hR="10" stAng="0" swAng="5400000"/>
        </a:path>
        <a:path w="100" h="100">
            <a:moveTo><a:pt x="l" y="t"/></a:moveTo>
            <a:lnTo><a:pt x="r" y="b"/></a:lnTo>
        </a:path>
        <a:path w="100" h="100">
            <a:moveTo><a:pt x="25" y="50"/></a:moveTo>
            <a:lnTo><a:pt x="75" y="50"/></a:lnTo>
        </a:path>
    </a:pathLst></a:custGeom></wps:spPr></wps:wsp>"""
    shape, warnings = extract_word_drawing(_drawing(custom), Document().part)
    assert shape == VectorShape(15, 0, (((0, 0), (15, 0)),))
    assert len(warnings) == 2
    assert "arcTo" in warnings[0]
    assert "guide reference" in warnings[1]


def test_nested_group_combines_offsets_resizing_flips_and_rotation_in_order():
    outer = _xfrm(10, 15, 40, 20, 'rot="5400000" flipH="1"', children=(
        '<a:chOff x="360000" y="720000"/><a:chExt cx="720000" cy="720000"/>'))
    inner = _xfrm(20, 30, 10, 10, children='<a:chExt cx="360000" cy="360000"/>')
    line = _shape("line", _xfrm(10, 20, 5, 5))
    rectangle = _shape("rect", _xfrm(0, 0, 5, 10))
    chart = """<wpg:graphicFrame><a:graphic>
        <a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart"><c:chart/></a:graphicData>
    </a:graphic></wpg:graphicFrame>"""
    node = _drawing(_group(line + chart + _group(rectangle, inner, "grpSp"), outer))
    shape, warnings = extract_word_drawing(node, Document().part)
    assert len(warnings) == 1 and "charts" in warnings[0]
    assert (shape.width_mm, shape.height_mm) == pytest.approx((20, 30))
    _assert_stroke(shape.strokes[0], [(20, 30), (15, 20)])
    _assert_stroke(shape.strokes[1], [(10, 10), (10, 0), (0, 0), (0, 10), (10, 10)])


def test_embedded_svg_takes_precedence_over_raster_in_saved_docx():
    document = Document()
    raster = _image(document.part, "png", "image/png", b"unused raster fallback")
    vector = _image(document.part, "svg", "image/svg+xml", b"""
        <svg xmlns="http://www.w3.org/2000/svg" width="200" height="100" viewBox="0 0 100 100">
            <path d="M 0 0 L 100 0 L 100 100"/>
        </svg>""")
    picture = _picture(f'r:embed="{raster}"', f'r:embed="{vector}"')
    document.add_paragraph().add_run()._r.append(_drawing(picture, extent=(40, 20)))
    package = BytesIO()
    document.save(package)
    package.seek(0)
    reopened = Document(package)
    element, = reopened.element.xpath(".//w:drawing")
    shape, warnings = extract_word_drawing(element, reopened.part)
    assert warnings == ()
    assert (shape.width_mm, shape.height_mm) == pytest.approx((20, 20))
    _assert_stroke(shape.strokes[0], [(0, 0), (20, 0), (20, 20)])


def test_embedded_svg_uses_picture_rotation_and_group_coordinates():
    part = Document().part
    vector = _image(part, "svg", "image/svg+xml", b'<svg viewBox="0 0 1 1"><path d="M0 0 V1"/></svg>')
    picture = _picture(svg_attrs=f'r:embed="{vector}"', transform=_xfrm(15, 0, 10, 8, 'rot="5400000"'))
    rectangle = _shape("rect", _xfrm(0, 0, 2, 2))
    shape, warnings = extract_word_drawing(_drawing(_group(rectangle + picture, "")), part)
    assert warnings == ()
    _assert_stroke(shape.strokes[0], [(0, 1), (2, 1), (2, 3), (0, 3), (0, 1)])
    _assert_stroke(shape.strokes[1], [(24, 0), (16, 0)])


def test_embedded_svg_can_use_intrinsic_physical_size():
    part = Document().part
    vector = _image(part, "svg", "image/svg+xml", b'<svg width="1in" viewBox="0 0 2 1"><path d="M0 0 L2 1"/></svg>')
    node = _drawing(_picture(svg_attrs=f'r:embed="{vector}"'), wp=None)
    shape, warnings = extract_word_drawing(node, part)
    assert warnings == ()
    assert (shape.width_mm, shape.height_mm) == pytest.approx((25.4, 12.7))


@pytest.mark.parametrize(("content", "warning"), [
    (b'<!DOCTYPE svg SYSTEM "file:///forbidden"><svg/>', "DTDs"),
    (b'<svg><script>alert(1)</script></svg>', "scripts"),
    (b'<svg><path d="M0 0 L10 10"/><', "Invalid SVG XML"),
    (b'<svg width="5e-324" height="1"><path d="M0 0 L1 1"/></svg>', "viewport is out of range"),
    (b'fake png bytes', "Invalid SVG XML"),
])
def test_invalid_or_prohibited_svg_cannot_leave_geometry_or_use_raster(content, warning):
    part = Document().part
    svg = _image(part, "svg", "image/svg+xml", content)
    png = _image(part, "png", "image/png", b"unused raster fallback")
    picture = _picture(f'r:embed="{png}"', f'r:embed="{svg}"')
    shape, warnings = extract_word_drawing(_drawing(picture), part)
    assert shape is None
    assert len(warnings) == 1 and warning in warnings[0]


def test_external_relationships_and_svg_references_are_skipped():
    part = Document().part
    external = part.relate_to("https://example.invalid/vector.svg", RT.IMAGE, is_external=True)
    for attr in ("embed", "link"):
        shape, warnings = extract_word_drawing(_drawing(_picture(svg_attrs=f'r:{attr}="{external}"')), part)
        assert shape is None and "External Word SVG" in warnings[0]

    svg = _image(part, "svg", "image/svg+xml", b"""
        <svg viewBox="0 0 10 10">
            <image href="file:///forbidden"/><path d="M0 0 L10 10"/>
        </svg>""")
    shape, warnings = extract_word_drawing(_drawing(_picture(svg_attrs=f'r:embed="{svg}"')), part)
    _assert_stroke(shape.strokes[0], [(0, 0), (30, 20)])
    assert any("reference" in warning for warning in warnings)
    assert any("image elements" in warning for warning in warnings)


def test_missing_svg_relationship_and_cropped_picture_have_explicit_warnings():
    part = Document().part
    missing = _drawing(_picture(svg_attrs='r:embed="rId404"'))
    cropped = _drawing(_picture(svg_attrs='r:embed="rId404"', crop='<a:srcRect l="20000"/>'))
    for node, expected in ((missing, "missing from the package"), (cropped, "Cropped Word SVG")):
        shape, warnings = extract_word_drawing(node, part)
        assert shape is None
        assert len(warnings) == 1 and expected in warnings[0]


@pytest.mark.parametrize(("markup", "tag", "expected"), [
    ("<c:chart/>", "drawing", "charts"),
    ("<dgm:relIds/>", "drawing", "SmartArt"),
    ("<v:shape/>", "pict", "VML"),
])
def test_unsupported_word_formats_are_named(markup, tag, expected):
    shape, warnings = extract_word_drawing(_drawing(markup, tag=tag, wp=None), Document().part)
    assert shape is None and len(warnings) == 1 and expected in warnings[0]


@pytest.mark.parametrize(("extension", "mime", "expected"), [
    ("emf", "image/x-emf", "EMF/WMF"),
    ("wmf", "application/octet-stream", "EMF/WMF"),
    ("png", "image/png", "raster"),
])
def test_picture_classification_skips_metafiles_and_raster(extension, mime, expected):
    part = Document().part
    image = _image(part, extension, mime, b"unused bytes")
    shape, warnings = extract_word_drawing(_drawing(_picture(f'r:embed="{image}"')), part)
    assert shape is None and len(warnings) == 1 and expected in warnings[0]
    if expected == "EMF/WMF":
        node = _drawing(f'<v:shape><v:imagedata r:id="{image}"/></v:shape>', tag="pict", wp=None)
        shape, warnings = extract_word_drawing(node, part)
        assert shape is None and any(expected in warning for warning in warnings)


def test_xml_and_point_limits_abort_the_drawing(monkeypatch):
    part = Document().part
    node = _drawing(_shape("rect"))
    etree.SubElement(node, "extra").text = "oversized" * 100
    with monkeypatch.context() as limits:
        limits.setattr(word_vectors, "_MAX_XML_CHARS", 100)
        shape, warnings = extract_word_drawing(node, part)
        assert shape is None and "XML size" in warnings[0]
    with monkeypatch.context() as limits:
        limits.setattr(word_vectors, "_MAX_DEPTH", 2)
        shape, warnings = extract_word_drawing(node, part)
        assert shape is None and "nesting depth" in warnings[0]
    monkeypatch.setattr(word_vectors, "_MAX_POINTS", 3)
    shape, warnings = extract_word_drawing(_drawing(_shape("line") + _shape("rect")), part)
    assert shape is None and "point geometry limit" in warnings[0]


def test_repeated_svg_parts_share_a_byte_budget(monkeypatch):
    part = Document().part
    blob = b'<svg viewBox="0 0 1 1"><path d="M0 0 L1 1"/></svg>'
    image = _image(part, "svg", "image/svg+xml", blob)
    picture = _picture(svg_attrs=f'r:embed="{image}"', transform=_xfrm(0, 0, 5, 5))
    monkeypatch.setattr(word_vectors.svg, "_MAX_BYTES", len(blob) * 2 - 1)
    shape, warnings = extract_word_drawing(_drawing(_group(picture * 2, "")), part)
    assert shape is None and "size limit" in warnings[0]


def test_physical_extent_limit_is_enforced():
    node = _drawing(_shape("rect", _xfrm(0, 0, 10_001, 10)))
    shape, warnings = extract_word_drawing(node, Document().part)
    assert shape is None and "mm extent limit" in warnings[0]
