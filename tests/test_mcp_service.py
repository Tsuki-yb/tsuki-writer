"""End-to-end checks over a real SDK stdio session and an isolated workspace."""

import asyncio
from datetime import timedelta
from dataclasses import replace
from io import BytesIO
from pathlib import Path
import sys
from time import monotonic

from docx import Document
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from wordplotter.font import glyph
from wordplotter.grbl import GrblConfig, build_gcode
from wordplotter.layout import Block, DocumentInput, LayoutSettings, layout_document, parse_text
from wordplotter.model import VectorShape, move_page_items
from wordplotter.project import PageMove, ProjectState, load_project, page_layout_key, save_project
from wordplotter.stroke_fonts import FontLibrary, compose_legacy_ink_font, import_font, learn_personal_font, make_font, save_font
from wordplotter.widgets import export_svg


def svg_text(page):
    stream = BytesIO()
    export_svg(page, stream)
    return stream.getvalue().decode()


def test_real_stdio_tools(tmp_path, monkeypatch):
    work = tmp_path / "文稿"
    work.mkdir()
    library = tmp_path / "本机月书字库"
    source = make_font("墨", {"木": glyph("木")})
    save_font(work / "来源.twfont", source)
    save_font(work / "无效参考.twfont", make_font("点", {"木": (((.5, .5),),)}))
    custom = compose_legacy_ink_font(source, name="我的笔", characters="林")
    model = learn_personal_font(source, name="我的笔", characters="林")
    ref = FontLibrary(library).add(custom)
    settings = LayoutSettings(width_mm=100, height_mm=120, rotation=90, start_corner="bottom_right")
    shape = VectorShape(14, 3, (((0, 0), (14, 3)),))
    doc = parse_text("木林")
    combined = DocumentInput(doc.blocks + (Block(drawing=shape),))
    base, = layout_document(combined, settings, custom.layout_glyph).pages
    move = PageMove(0, page_layout_key(base), 1, (3, -4))
    state = ProjectState("木林", None, (shape,), ("线",), settings, font_ref=ref,
                         feed_mm_min=1234, pen_lift_mm=1.3, layout_moves=(move,))
    save_project(work / "原稿.paperplot", state)
    expected = move_page_items(base, {1: (3, -4)})
    word = Document()
    word.add_paragraph("木林")
    word.add_table(rows=1, cols=1).cell(0, 0).text = "木雪"
    word.save(work / "表格.docx")

    async def run():
        params = StdioServerParameters(command=sys.executable, args=[
            "-m", "wordplotter.mcp_server", "--workspace", str(work), "--font-library", str(library)],
            cwd=Path(__file__).resolve().parents[1])
        async with stdio_client(params) as streams, ClientSession(*streams, read_timeout_seconds=timedelta(seconds=30)) as session:
            await session.initialize()
            schemas = {tool.name: tool.inputSchema for tool in (await session.list_tools()).tools}
            assert set(schemas) == {"list_fonts", "inspect_font", "preview_page", "export_gcode",
                                    "prepare_project", "create_personal_font"}
            assert schemas["preview_page"]["$defs"]["LayoutOverrides"]["additionalProperties"] is False

            async def call(tool, **args):
                response = await session.call_tool(tool, args)
                assert not response.isError, response.content
                return response.structuredContent

            async def rejected(tool, **args):
                response = await session.call_tool(tool, args)
                assert response.isError
                return response.content[0].text

            fonts = (await call("list_fonts"))["fonts"]
            installed = next(f for f in fonts if f["id"] == ref.key)
            assert installed["version"] == 5 and installed["glyph_count"] == 2
            error = await rejected("create_personal_font", source_font="无效参考.twfont", output_path="无模型.twfont")
            assert "参考字" in error and "估计风格" in error
            assert not (work / "无模型.twfont").exists()
            made = await call("create_personal_font", source_font="来源.twfont", output_path="fonts/亲笔.twfont",
                              name="我的笔", characters="林")
            assert made["version"] == 6 and import_font(Path(made["output_path"])).ref == model.ref != ref
            assert made["on_demand"] and made["reference_count"] == made["preview_count"] == 1
            assert "glyph_count" not in made and "original_count" not in made and "composed_count" not in made
            assert any(f.get("id") == "fonts/亲笔.twfont" and f["key"] == model.ref.key
                       for f in (await call("list_fonts"))["fonts"])
            learned = await call("inspect_font", font=model.ref.key, text="木 林 雪雪\U0010fffd")
            assert learned["coverage"] == {"unique": 4, "covered": 3, "occurrences": 5,
                                           "by_source": {"styled": 3, "missing": 1},
                                           "missing": [{"char": "\U0010fffd", "count": 1}]}
            assert learned["font"]["preview_count"] == 1 and set(model.glyphs) == {"林"}
            info = await call("inspect_font", font=ref.key, source_path="表格.docx")
            assert info["coverage"] == {"unique": 3, "covered": 2, "occurrences": 4,
                                        "by_source": {"sample": 1, "generated": 1, "missing": 1},
                                        "missing": [{"char": "雪", "count": 1}]}
            original = {"source_path": "原稿.paperplot"}
            preview = await call("preview_page", **original, output_path="排版/第一页.svg")
            assert preview["svg"] == svg_text(expected) == Path(preview["output_path"]).read_text(encoding="utf8")
            compact = await call("preview_page", **original, include_svg=False, output_path="排版/精简.svg")
            assert "svg" not in compact and compact["page_count"] == 1
            assert Path(compact["output_path"]).read_bytes() == Path(preview["output_path"]).read_bytes()
            assert "output_path" in await rejected("preview_page", **original, include_svg=False)
            exported = await call("export_gcode", **original, output_path="成品.gcode")
            config = GrblConfig(feed_mm_min=1234, pen_lift_mm=1.3)
            assert Path(exported["files"][0]).read_text().splitlines() == list(build_gcode(expected, config))
            same = await call("prepare_project", **original, output_path="副本.paperplot")
            assert load_project(Path(same["output_path"])) == state
            assert ref.key in same["installation"]

            layout = {"width_mm": 110.0, "height_mm": 130.0, "lines_per_page": 15, "body_size_mm": 5.2,
                      "margin_left_mm": 10, "start_corner": "top_right"}
            resized, = layout_document(combined, replace(settings, **layout), custom.layout_glyph).pages
            changed = await call("preview_page", **original, layout=layout)
            assert changed["warnings"] and changed["svg"] == svg_text(resized)
            changed_gcode = await call("export_gcode", **original, layout=layout, output_path="新.gcode")
            assert Path(changed_gcode["files"][0]).read_text().splitlines() == list(build_gcode(resized, config))
            project = await call("prepare_project", **original, layout=layout, output_path="新版.paperplot")
            changed_state = load_project(Path(project["output_path"]))
            assert changed_state == replace(state, settings=replace(settings, **layout))
            reset = await call("prepare_project", source_path="新版.paperplot", layout={"margin_left_mm": None},
                               output_path="沿用.paperplot")
            assert load_project(Path(reset["output_path"])).settings.margin_left_mm is None

            imported = await call("prepare_project", source_path="表格.docx", font="fonts/亲笔.twfont",
                                  output_path="表格.paperplot")
            saved = load_project(Path(imported["output_path"]))
            assert saved.document.blocks[1].table and saved.font_ref == model.ref
            assert (await call("preview_page", source_path="表格.paperplot"))["svg"] == (
                await call("preview_page", source_path="表格.docx", font=model.ref.key))["svg"]
            expected_model_page, = layout_document(saved.document, saved.settings, model.layout_glyph).pages
            assert (await call("preview_page", source_path="表格.paperplot"))["svg"] == svg_text(expected_model_page)
            args = {"text": "One\fTwo", "output_path": "多页.gcode"}
            paths = (await call("export_gcode", **args))["files"]
            assert [Path(p).name for p in paths] == ["多页-001.gcode", "多页-002.gcode"]
            second = await call("export_gcode", **args, page=2)
            assert Path(second["files"][0]).read_bytes() == Path(paths[1]).read_bytes()
            assert "已存在" in await rejected("export_gcode", **args)
            for overrides in ({"body_size_mm": 0}, {"height_mm": 2}, {"lines_per_page": 201},
                              {"font_size_mm": 3}, {"start_corner": "wrong"}, {"body_size_mm": True}):
                await rejected("prepare_project", text="A", layout=overrides, output_path="失败.paperplot")
            assert not (work / "失败.paperplot").exists()
            await rejected("preview_page", text="A", page=2)
            await rejected("preview_page", text="A", source_path="表格.docx")
            await rejected("inspect_font", source_path=str(tmp_path / "outside.txt"))
            await rejected("prepare_project", text="A", output_path="../outside.paperplot")
            await rejected("export_gcode", text="A", output_path="file.exe")
            assert (await call("inspect_font", text="[]"))["coverage"]["unique"] == 2
            absent = replace(state, font_ref=replace(state.font_ref, key="f" * 64))
            save_project(work / "待恢复.paperplot", absent)
            assert "导入成品字库" in await rejected("preview_page", source_path="待恢复.paperplot")

    asyncio.run(run())

    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QFileDialog
    from wordplotter import app

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(app, "list_ports", lambda: [])
    project = work / "副本.paperplot"
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(project), ""))
    application = QApplication.instance() or QApplication([])
    window = app.Workbench(fonts_path=library)
    try:
        window.open_project_action.trigger()
        deadline = monotonic() + 10
        while window.result is None or window.preview_dirty:
            assert monotonic() < deadline
            QTest.qWait(10)
        assert window.project_path == project and window._font_reference() == ref
        assert window.result.pages == (expected,)
        FontLibrary(library).add(import_font(work / "fonts/亲笔.twfont"))
        project = work / "表格.paperplot"
        window.open_project_action.trigger()
        deadline = monotonic() + 10
        while window._font_reference() != model.ref or window.preview_dirty:
            assert monotonic() < deadline
            QTest.qWait(10)
        state = load_project(project)
        assert window.result.pages == layout_document(state.document, state.settings, model.layout_glyph).pages
        assert "v6" in window.font_preset.currentText()
    finally:
        window.pool.waitForDone(5000)
        application.processEvents()
        window._mark_saved()
        window.close()
