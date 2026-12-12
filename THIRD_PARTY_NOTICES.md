# 第三方声明 / Third-party notices

月书的第一方代码和程序适用 PolyForm Noncommercial License 1.0.0，许可全文见源码根目录的 `LICENSE` 或安装目录的 `LICENSE.txt`。本文件列出的组件各自适用上游许可。

## 字库

`wordplotter/data/hanzi.json.gz` 从 [Hanzi Writer Data 2.0.1](https://github.com/chanind/hanzi-writer-data) 提取单线中轴数据。上游为 [Make Me a Hanzi](https://github.com/skishore/makemeahanzi) 和 Arphic 字体，适用 [Arphic Public License](wordplotter/data/ARPHICPL.TXT)。安装包随附原始许可文本。

`wordplotter/data/hanzi_components/` 包含派生自 Make Me a Hanzi 字典的部件笔画索引和汉字结构表。该数据按 LGPL-3.0-or-later 提供，可独立替换。项目附上游版本、生成脚本、许可证和 Unicode 声明。 [部件数据来源](wordplotter/data/hanzi_components/SOURCES.md)

## Windows 安装版

月书的 MCP 服务使用 Model Context Protocol 的官方 Python SDK，随安装包附 SDK 及运行依赖的许可文件。 [MCP Python SDK 与许可](https://github.com/modelcontextprotocol/python-sdk)

该安装版使用 Qt 6.11.2、PySide6 6.11.2 与 Shiboken 6.11.2。相关动态库按 GNU LGPL v3 提供。`licenses/` 内含 GNU LGPL v3 与 GNU GPL v3 文本。兼容的修改版 DLL 和插件可在安装目录的 `_internal/PySide6/` 与 `_internal/shiboken6/` 中试用，相关许可允许为调试这些修改而对组合软件进行逆向工程。替换前请退出月书并保存库文件备份。

对应版本的上游源码可从以下位置获取。

| 组件 | 源码 |
| --- | --- |
| Qt Base 6.11.2 | [Qt 官方源码归档](https://download.qt.io/archive/qt/6.11/6.11.2/submodules/qtbase-everywhere-src-6.11.2.tar.xz) |
| Qt SVG 6.11.2 | [Qt 官方源码归档](https://download.qt.io/archive/qt/6.11/6.11.2/submodules/qtsvg-everywhere-src-6.11.2.tar.xz) |
| Qt Image Formats 6.11.2 | [Qt 官方源码归档](https://download.qt.io/archive/qt/6.11/6.11.2/submodules/qtimageformats-everywhere-src-6.11.2.tar.xz) |
| PySide6 与 Shiboken 6.11.2 | [Qt for Python 官方源码归档](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.11.2-src/pyside-setup-everywhere-src-6.11.2.tar.xz) |

安装包还包含 Python 运行环境、PyInstaller 引导程序、pySerial、python-docx、lxml、typing-extensions、RDKit、NumPy、Pillow，以及这些组件使用的原生库。`licenses/` 收录随构建环境提供的版权和许可文件，以及 pySerial 3.5 的上游许可。构建工具和固定依赖版本见 `packaging/` 与 `requirements-win-build.txt`。

在公开发布二进制时，按 [Qt 的 LGPL 指引](https://www.qt.io/development/open-source-lgpl-obligations) 提供相应的 Qt、PySide6、Shiboken 源码和许可。发布者也需核对锁定版本的 RDKit、NumPy、Pillow 等二进制轮子附带的原生库声明及再分发要求。
