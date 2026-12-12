"""Local Tsuki Writer stdio service. Start with --workspace PATH."""

import argparse
from functools import wraps
from io import BytesIO
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from .grbl import GrblConfig, GrblError, build_gcode
from .mcp_documents import Fonts, LayoutOverrides, SelectedFont, apply_layout, arrange, coverage, read_state, with_font
from .mcp_workspace import RequestError, Workspace
from .project import save_project
from .stroke_fonts import learn_personal_font, save_font


def _page(result, number):
    if not 1 <= number <= len(result.pages):
        raise RequestError(f"页码超出范围，文档共 {len(result.pages)} 页。")
    return result.pages[number - 1]


def create_server(workspace: Path, font_library: Path | None = None) -> FastMCP:
    work = Workspace(workspace)
    fonts = Fonts(work, Workspace(font_library) if font_library else None)
    server = FastMCP("月书 · Tsuki Writer", instructions=(
        "本地文档排版与文件导出。文件均相对启动时的 workspace，输出须用新文件名。"
        "文稿使用 text 或 source_path（.docx/.paperplot/UTF-8 .txt/.md）。"
        "font 可指定内置预设 ID、字库指纹或工作根内字库文件，省略时沿用工程选择。"))

    def tool(function):
        @wraps(function)
        def checked(*args, **kwargs):
            try:
                return function(*args, **kwargs)
            except RequestError:
                raise
            except FileExistsError:
                raise RequestError("输出文件已存在，请使用新文件名。") from None
            except FileNotFoundError:
                raise RequestError("指定文件或目录不存在。") from None
            except GrblError as error:
                raise RequestError(str(error)) from None
            except OSError:
                raise RequestError("文件访问失败，请检查工作根、路径、链接或文件占用。") from None
            except Exception:
                # Parsers may include file contents, ZIP member names and local
                # filesystem paths in exception messages. Keep those off the wire.
                raise RequestError("处理失败，请检查文档或字库的格式、大小及排版参数。") from None
        return server.tool()(checked)

    def load(text, source_path, font, layout=None):
        state = apply_layout(read_state(work, text, source_path), layout)
        chosen = fonts.select(font, state, source_path)
        return with_font(state, chosen, preserve_reference=font is None), chosen

    @tool
    def list_fonts() -> dict[str, Any]:
        """列出内置字体、工作区 fonts/ 和启动时指定的月书字库。id 可传给 font。"""
        return {"fonts": fonts.list()}

    # FastMCP 1.28 pre-parses JSON-looking strings on union-typed inputs.
    # A plain str annotation keeps literal document text like "[]" intact.
    # Omitting the argument supplies None, so file input remains unambiguous.
    @tool
    def inspect_font(font: str | None = None, text: str = None, source_path: str | None = None) -> dict[str, Any]:
        """逐字检查正文和表格。by_source 按不同字符统计，v6 的 styled 包含训练字与未训练字。
        missing 列出无字形的字符及出现次数。v6 的 preview_count 仅指预生成字形数。
        """
        if text is None and source_path is None:
            text = ""
        state, chosen = load(text, source_path, font)
        return {"font": chosen.describe(), "coverage": coverage(state, chosen)}

    @tool
    def preview_page(text: str = None, source_path: str | None = None, font: str | None = None,
                     page: int = 1, output_path: str | None = None, layout: LayoutOverrides | None = None,
                     include_svg: bool = True) -> dict[str, Any]:
        """预览第 page 页的实际笔画（页码从 1 开始）。传 output_path 和 include_svg=false 可只回传文件路径与页信息。"""
        from .widgets import export_svg

        path = work.file(output_path, {".svg"}) if output_path is not None else None
        if not include_svg and path is None:
            raise RequestError("include_svg=false 时请用 output_path 指定 .svg 保存路径。")
        state, chosen = load(text, source_path, font, layout)
        result = arrange(state, chosen)
        sheet = _page(result, page)
        response = {"page": page, "page_count": len(result.pages), "width_mm": sheet.width_mm,
                    "height_mm": sheet.height_mm, "origin_mm": sheet.origin_mm, "warnings": result.warnings,
                    "output_path": str(work.root / path) if path else None}
        if path:
            with work.outputs([path]) as staging:
                with (staging / path.name).open("x+b") as stream:
                    export_svg(sheet, stream)
                    if include_svg:
                        stream.seek(0)
                        response["svg"] = stream.read().decode("utf-8")
        else:
            buffer = BytesIO()
            export_svg(sheet, buffer)
            response["svg"] = buffer.getvalue().decode("utf-8")
        return response

    @tool
    def export_gcode(output_path: str, text: str = None, source_path: str | None = None,
                     font: str | None = None, page: int | None = None, layout: LayoutOverrides | None = None) -> dict[str, Any]:
        """生成 GRBL .gcode 文件。指定页使用原文件名，省略 page 导出全文，多页追加 -001 等页号。"""
        target = work.file(output_path, {".gcode"})
        state, chosen = load(text, source_path, font, layout)
        result = arrange(state, chosen)
        sheets = (_page(result, page),) if page is not None else result.pages
        if not sheets:
            raise RequestError("文档没有可导出的页面。")
        paths = [target] if len(sheets) == 1 else [
            target.with_name(f"{target.stem}-{i:03d}{target.suffix}") for i in range(1, len(sheets) + 1)]
        config = GrblConfig(feed_mm_min=state.feed_mm_min, pen_lift_mm=state.pen_lift_mm)
        with work.outputs(paths) as staging:
            for path, sheet in zip(paths, sheets, strict=True):
                program = build_gcode(sheet, config)
                with (staging / path.name).open("x", encoding="ascii", newline="\n") as stream:
                    stream.write("\n".join(program) + "\n")
        return {"files": [str(work.root / p) for p in paths], "page_count": len(result.pages),
                "warnings": result.warnings}

    @tool
    def prepare_project(output_path: str, text: str = None, source_path: str | None = None,
                        font: str | None = None, layout: LayoutOverrides | None = None) -> dict[str, Any]:
        """保存可由月书打开的 .paperplot 工程，返回实际字体指纹与桌面恢复方法。"""
        path = work.file(output_path, {".paperplot"})
        state, chosen = load(text, source_path, font, layout)
        with work.outputs([path]) as staging:
            save_project(staging / path.name, state)
        installation = (f"在月书「管理字库 → 导入成品字库（保留版本）…」导入 {chosen.source}，再打开工程。"
                        f"请保留指纹 {state.font_ref.key} 对应的原字库。"
                        if state.font_ref else "此工程使用月书内置字体，可直接打开。")
        return {"output_path": str(work.root / path), "font": chosen.describe(), "installation": installation}

    @tool
    def create_personal_font(source_font: str, output_path: str, name: str | None = None,
                             characters: str = None) -> dict[str, Any]:
        """从 .twfont/.gfont/.psf/中轴 .jsonl 或 .txt 的参考字学习 v6 书写风格。
        一个可用参考字即可学习。characters 可指定预生成预览；排版时所有用字均按内容骨架和风格模型生成。
        """
        path = work.file(output_path, {".twfont"})
        source = fonts.from_file(source_font)
        with work.outputs([path]) as staging:
            try:
                font = learn_personal_font(source.custom, name=name, characters=characters)
            except ValueError:
                raise RequestError("无法从参考字估计风格或生成字库。请提供有可识别骨架的完整字样，并检查名称。") from None
            save_font(staging / path.name, font)
        return {**SelectedFont(custom=font, source=path.as_posix()).describe(),
                "output_path": str(work.root / path),
                "installation": "在月书「管理字库 → 导入成品字库（保留版本）…」选择此 .twfont 文件。"}

    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description="月书本地 stdio MCP 服务")
    parser.add_argument("--workspace", type=Path, required=True, help="允许读写文档的本地工作根")
    parser.add_argument("--font-library", type=Path, help="可选的只读月书字体库（按指纹检索）")
    args = parser.parse_args(argv)
    try:
        server = create_server(args.workspace, args.font_library)
    except (ValueError, OSError):
        parser.error("工作根与可选字库目录必须是可访问的本地目录。")
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
