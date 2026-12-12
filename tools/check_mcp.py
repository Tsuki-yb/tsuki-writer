"""Exercise the source or installed MCP service over stdio in a private workspace."""

import argparse
import asyncio
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

from docx import Document
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from wordplotter.font import glyph
from wordplotter.project import load_project
from wordplotter.stroke_fonts import import_font, make_font, save_font


async def check(work, server_path=None):
    doc = Document()
    doc.add_paragraph("明月")
    doc.add_table(rows=1, cols=1).cell(0, 0).text = "木"
    doc.save(work / "含表格.docx")
    ink = (((.1, .1), (.2, .9), (.7, .8)), ((.3, .4), (.6, .36)))
    raw = make_font("接口测试", {"日": ink, "月": ink, "国": glyph("国"), "人": glyph("人")})
    save_font(work / "字样.twfont", raw)
    options = ["--workspace", str(work)]
    if server_path is None:
        command, args, cwd = sys.executable, ["-B", "-m", "wordplotter.mcp_server", *options], ROOT
    elif server_path.suffix.lower() == ".py":
        command, args, cwd = sys.executable, ["-B", str(server_path), *options], work
    else:
        command, args, cwd = str(server_path), options, work
    params = StdioServerParameters(command=command, args=args, cwd=cwd, env={"QT_QPA_PLATFORM": "offscreen"})
    async with stdio_client(params) as (receive, send), ClientSession(receive, send) as session:
        init = await session.initialize()
        names = {t.name for t in (await session.list_tools()).tools}
        needed = {"list_fonts", "inspect_font", "prepare_project", "preview_page",
                  "export_gcode", "create_personal_font"}
        assert needed <= names, names

        async def call(name, **kwargs):
            reply = await session.call_tool(name, kwargs)
            if reply.isError:
                raise AssertionError((name, reply.content))
            return reply.structuredContent or json.loads(reply.content[0].text)

        output = "fonts/生成字库.twfont"
        generated = await call("create_personal_font", source_font="字样.twfont", output_path=output, characters="明囚")
        personal = import_font(work / output)
        assert generated["key"] == personal.ref.key and personal.style_revision == 6
        assert personal.sample_glyphs == raw.glyphs
        assert all(personal.resolve(c)[1] == "styled" for c in "日月明囚木")
        assert personal.strokes("月") != ink
        assert any(f.get("key") == personal.ref.key for f in (await call("list_fonts"))["fonts"])
        coverage = (await call("inspect_font", font=output, source_path="含表格.docx"))["coverage"]
        assert coverage["covered"] == 3 and coverage["missing"] == []
        await call("prepare_project", source_path="含表格.docx", font=output, output_path="稿件.paperplot",
                   layout={"width_mm": 150, "height_mm": 183, "lines_per_page": 25, "start_corner": "bottom_right"})
        saved = load_project(work / "稿件.paperplot")
        assert saved.font_ref == personal.ref and saved.document and saved.settings.lines_per_page == 25
        assert saved.settings.start_corner == "bottom_right"
        preview = await call("preview_page", source_path="稿件.paperplot", output_path="预览.svg")
        svg = (work / "预览.svg").read_bytes()
        assert ElementTree.fromstring(svg).tag.endswith("svg") and svg.decode("utf-8") == preview["svg"]
        assert preview["page_count"] and preview["origin_mm"] == [150., 183.]
        assert b"<path" in svg or b"<polyline" in svg
        compact = await call("preview_page", source_path="稿件.paperplot", output_path="精简预览.svg", include_svg=False)
        assert not compact.get("svg") and (work / "精简预览.svg").read_bytes() == svg
        result = await call("export_gcode", source_path="稿件.paperplot", page=1, output_path="试写.gcode")
        path = work / "试写.gcode"
        program = path.read_bytes()
        assert result["page_count"] == preview["page_count"] and b"G1 " in program
        repeat = await session.call_tool("export_gcode", {"text": "测试", "output_path": "试写.gcode"})
        assert repeat.isError and path.read_bytes() == program
        return {"service": init.serverInfo.name, "protocol": init.protocolVersion, "tools": sorted(names),
                "pages": preview["page_count"], "gcode_bytes": len(program), "coverage": coverage}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", type=Path, help="installed console executable or local Python launcher")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="tsuki-mcp-") as temp:
        result = asyncio.run(asyncio.wait_for(check(Path(temp), args.server.resolve() if args.server else None), 90))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
