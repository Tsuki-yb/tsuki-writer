# 通过 MCP 调用月书

月书提供本机 stdio 服务。MCP 客户端启动服务进程，用标准输入和输出交换请求。安装版自带运行环境。 [MCP stdio 协议](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) · [官方 Python SDK](https://github.com/modelcontextprotocol/python-sdk)

## 连接安装版

在月书中选择「文件 → 复制 MCP 连接配置…」，选好书稿目录。把剪贴板里的 `tsuki-writer` 条目合并到客户端的 `mcpServers` 配置中。这会使用你实际安装的程序路径。

以下例子使用 `D:\月书稿件`。手工配置时替换程序路径中的用户名及工作目录，程序默认装在当前用户的 `%LOCALAPPDATA%\Programs\Tsuki Writer`。

```json
{
  "mcpServers": {
    "tsuki-writer": {
      "command": "C:/Users/你的用户名/AppData/Local/Programs/Tsuki Writer/TsukiWriter-MCP.exe",
      "args": ["--workspace", "D:/月书稿件"]
    }
  }
}
```

在采用其他配置格式的客户端中，将同一可执行文件和参数分别填入命令与参数项。重新连接后，通过工具列表查看完整参数表。书稿、工作字库和输出文件都放在该工作目录内，输出使用新文件名。可选的 `--font-library` 用于读取已安装的月书字体。

从源码运行时，在仓库根目录安装 `requirements-mcp.txt`，用同一解释器执行 `python -m wordplotter.mcp_server --workspace "D:/月书稿件"`。客户端使用 Python 的绝对路径作为命令，并将工作目录设为仓库根目录。

## 工具

| 工具 | 输入和结果 |
| --- | --- |
| `list_fonts` | 列出预设字体和工作目录 `fonts/` 下的笔画字库，还可读取启动时指定的字库目录。 |
| `create_personal_font` | 以 `source_font` 指定原笔画文件，`output_path` 指定新 `.twfont`。返回风格模型的参考字数、预览字数和字库指纹。模型可在排版时生成其他有内容骨架的字。 |
| `inspect_font` | 传入 `font` 与文稿，统计正文和表格用字覆盖、每个缺字及出现次数。 |
| `prepare_project` | 将文稿、字体选择、排版参数保存为可在月书中继续编辑的 `.paperplot`。 |
| `preview_page` | 页码 `page` 从 1 开始。返回实际笔迹 SVG、页面尺寸和起笔原点。长文稿可指定 `.svg` 输出路径，并传 `include_svg: false`，让客户端只接收路径和页信息。 |
| `export_gcode` | 导出一页或全文的 `.gcode`，多页全文按页编号。 |

文稿传 `text` 或 `source_path` 其中一项，支持 Word、月书工程、UTF-8 文本和 Markdown。自定义字体可以传文件路径，重开工程时会校验字库指纹。为了让服务自动找到关联字库，可将相应的 `.twfont` 放入工作目录的 `fonts/`。在桌面端打开带个人字库的工程时，先通过「管理字库 → 导入成品字库（保留版本）」安装同一份字库。

## 从 Word 生成左页书稿

将 `随笔.docx` 和 `fonts/我的笔迹.twfont` 放入工作目录。可直接向客户端提出以下请求。

> 用我的笔迹检查随笔.docx 全文缺字，再做成宽 150 毫米、高 183 毫米、每页 25 行的左页工程。正文用 4.4 毫米，旋转 180 度，从右下角起笔。给我首页预览，并导出首页 G-code。

例如，客户端调用 `prepare_project` 时可提交以下参数。

```json
{
  "source_path": "随笔.docx",
  "font": "fonts/我的笔迹.twfont",
  "layout": {
    "width_mm": 150,
    "height_mm": 183,
    "lines_per_page": 25,
    "body_size_mm": 4.4,
    "rotation": 180,
    "start_corner": "bottom_right"
  },
  "output_path": "随笔左页.paperplot"
}
```

随后对 `随笔左页.paperplot` 调用 `preview_page` 或 `export_gcode`。这两项会沿用工程里的字体、页旋转、手动调整及起笔原点。实际装纸、对准原点和发送到写字机可在桌面端完成。
