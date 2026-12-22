# 月书 · TW（Tsuki Writer）

月书是一款第三方写字机上位机，通过 **GRBL 1.1 串口协议**控制写字机。导入、排版和预览都在本机完成。

![月书工作台预览，展示 Word 表格、化学反应图、25 行纸面和右下起笔](docs/workbench.png)

## 月书能做什么

- **把文稿写到纸上。** 导入 Word、纯文本或 Markdown，保留受支持的 Word 表格、字号、公式和矢量形状，转换为写字机可执行的笔画。
- **把长文稿排进本子。** 按纸张尺寸、边距和固定行数自动换行分页，可用 15 × 18.3 cm、每页 25 行的预设。预览中能拖动文字行、公式、图形和表格。
- **画公式、化学结构和矢量图。** 支持常用 LaTeX 公式、SMILES 分子与反应式、`.mol` 文件、SVG 导入、基础图形和手绘。
- **控制写字机逐页书写。** 支持抬笔点动对位、纸面旋转、独立选择起笔纸角、调整抬笔高度，以及暂停、继续、停止和复写。
- **保存项目和导出笔画。** 用 `.paperplot` 保留版面、插图和拖动位置，也能批量生成 SVG 或 G-code，供其他工具处理或书写。

## 安装

安装包适用于 Windows 10 1809 或更新版本及 Windows 11 x64，按当前用户安装，自带运行环境。安装完毕后，在开始菜单搜索 **Tsuki Writer**。可在 Windows 的「已安装的应用」中卸载。 [下载 Windows x64 安装包](https://github.com/Tsuki-yb/tsuki-writer/releases/latest)

安装后，双击 `.paperplot` 项目即可打开月书。也可以把项目、Word、TXT、Markdown、SVG、MOL 或笔画字库拖到月书的桌面快捷方式或程序图标上。每个拖入的文件会在独立的文稿窗口打开。

月书启动后会在后台检查 GitHub 正式版，此后每 30 分钟检查一次。有新版本时，任务结束后窗口底部会显示更新提示。点击提示或通过「帮助 → 检查更新…」查看版本，并选择「下载更新」。安装包通过 SHA-256 校验后，选择「退出月书并安装」，按提示保存当前项目，再按安装向导完成升级。已安装的月书会沿用原安装目录。

从源码启动需要 64 位 Python，发布构建使用 Python 3.13。以下命令在仓库根目录运行。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m wordplotter
```

已有依赖的环境也可双击 `启动月书.cmd`。

### 通过 MCP 使用月书

安装版自带 **TsukiWriter-MCP.exe**。支持 MCP 的客户端可以调用它检查 Word 全文缺字、生成个人字库、预览某页笔迹、保存可编辑的月书工程，以及按页导出 G-code。工具使用同一套排版引擎，支持页面尺寸、字号、每页行数、旋转和起笔角。实际走笔仍由月书桌面端控制。 [连接配置与调用示例](docs/MCP接口.md)

## 从文稿到纸面

1. **导入文稿。** 打开 `.docx`、`.txt`、`.md`，或直接编辑左侧文本。首次启动会加载 [示例文稿](examples/示例.md)。用「文件 → 打开项目」可以体验 [左页示例](examples/左页_表格与矢量图.paperplot)，其中有合并表头、嵌入式 SVG 和 Word 原生图形。
2. **设置纸张。** 选择 150 × 183 mm（25 行）、A5、A4，或手动输入尺寸。可分别调整四边边距、正文字高、标题字高和表格内行距。固定行数按可写高度计算格距，较高的标题、公式和图形可占多格。
3. **检查排版。** 预览可缩放、翻页、显示格线和抬笔轨迹。开启「拖动排版」可移动文字行、图形和表格片段，移动会应用于保存、导出和实际走笔。用「自然笔迹」设置轻微字形变化，同一种子可以重现。
4. **保存或输出。** 保存 `.paperplot` 项目可保留文稿、图形、排版和本页拖动。可导出当前页 SVG，也可多页批量导出 SVG 或 G-code。批量导出会保留目录中已有的同名文件。

纸面旋转与起笔纸角是两个独立设置。纸张正放且需要从右下起笔时，选 **0° 和右下**。纸张实际倒放时，选 **180°** 并对准预览绿点。90° 和 270° 会交换纸面实体宽高。写本子左页前可以先检查绿点、装订侧边距和笔架行程。

## 文档、公式与图形

| 输入 | 可用功能 |
| --- | --- |
| Word `.docx` | 标题、段落、字号、换行、分页、受支持的合并表格、OMML 公式、常见 DrawingML 形状和内嵌 SVG。可选按 Word 中明确设置的字号排版。 |
| 纯文本与 Markdown | `#` 标题，`$…$` 行内公式，`$$…$$` 独立公式。支持分式、根式、上下标和常见数学符号。 |
| 矢量与手绘 | 在画布中组合图形、鼠标手绘，或导入 [SVG 示例](examples/矢量测试图.svg)。附加图形可编辑、排序并导出为 SVG。 |
| 化学图 | 输入 SMILES，或导入 ChemDraw 等工具导出的 `.mol`。RDKit 在本机生成键线、元素符号和电荷，可随页面一起书写。 |
| 笔画字体 | 内置四种单线字形风格。可导入字体集、预览缺字，并从手写采样创建自己的字体。 |

Word 按月书的纸面尺寸重新排版。位图、EMF/WMF、SmartArt、图表、复杂填充和部分公式可能略过或降级，导入提示会列出相关内容。实际书写采用预览里的笔画。SVG 导入读取路径与支持的形状，跳过脚本和外部资源。

### 在 Word 中插入化学结构或反应图

让标记在正文或表格单元格里独占一段，然后把 `.docx` 导入月书。数字表示图形目标尺寸，单位为毫米。

```text
{{chem:CC(=O)O|28}}
{{rxn:CC(=O)O.CCO>>CC(=O)OCC.O|106|H+, Δ|eq}}
```

第一行生成乙酸结构，第二行把输入的反应物和产物排成可逆反应图。`.` 分隔同侧组分，`>>` 分隔两侧，`eq` 表示可逆箭头。需要在 Word 中直接看到结构图时，可先从月书导出所选图形的 SVG，再在 Word 中插入。

## 导入字体和制作个人字库

在「笔画字体 → 管理字库」中选择参考来源。支持已有笔画字库、电脑上录入的样字，也支持用笔在纸上书写。

- **用少量参考字学习。** 选「从参考字文件学习风格…」或「从手写样字学习风格…」。样字供模型估计字身宽窄、墨线在字格内的分布和不同方向的笔形。每个有内容骨架的字符都可以按需生成，包括参考字本身。文稿换字后也可继续使用同一个模型。
- **用纸上的笔迹学习。** 选「从纸面样字学习…」导出 A4 表，用平时写字的笔填写。允许跳格。载入照片，依次点四个黑块的中心，核对并勾选写对的格子。模型会根据纸上的墨线学习结构。 [采样表与填写说明](docs/纸面参考采样.md)
- **查看和改进模型。** 在「字库预览与文档缺字」里输入试写文字，检查已采字和未采字的模型输出。「补充训练参考，重新学习…」可增加样字或更正参考。导出的 v6 `.twfont` 同时保存模型和用于以后训练的参考资料。 [方法与验证](docs/个人笔迹生成.md)
- **安装已有成品。** 选「导入成品字库（保留版本）…」可多选月书 `.twfont`、v3/v5 `.gfont`、penplot `.psf` 或带 `character` 和 `medians` 的逐行 JSON 字库。收到 ZIP 字体包时，先解压，再多选其中需要的字体。想用现有个人字库训练，可以选「从当前字库的参考字重新学习风格（v6）」。

LaTeX 与 Word 公式的数学符号仍使用内置笔画。普通 TTF/OTF 字体需要先转换为适合走笔的单线格式。

### 更多字体来源

| 用途 | 来源与使用方法 |
| --- | --- |
| 中文文楷、黑体和拉丁手写体 | 下载 `open-wenkai-stroke.psf`、`open-hei-stroke.psf` 或 `open-caveat-stroke.psf` 后直接导入。三套字库按 SIL OFL 1.1 发布。 [penplot 字库](https://github.com/jiangmuran/penplot/tree/main/fonts) |
| 简体与繁体字形 | 从 AnimCJK 下载 `graphicsZhHans.txt` 或 `graphicsZhHant.txt`，选择中轴数据文件导入。 [AnimCJK](https://github.com/parsimonhi/animCJK) |
| 拉丁和工程符号 | Relief SingleLine 提供开放路径的拉丁字形，NormStroke 提供单线工程字母与符号。选取单线路径转换成笔画字库后使用。 [Relief SingleLine](https://github.com/isdat-type/Relief-SingleLine/tree/main/fonts/open_svg) · [NormStroke](https://github.com/octycs/norm-stroke) |

## 设备通信与兼容性

月书通过 USB 串口与运动控制器通信，默认参数为 **115200 baud、8N1**。控制器需支持 GRBL 1.1 的 G-code、状态查询和实时运动控制，并能通过 Z 轴指令抬笔、落笔。月书按控制器回执发送走笔指令。连接前请确认设备使用的协议和抬笔方式。 [GRBL 1.1 接口文档](https://github.com/gnea/grbl/blob/master/doc/markdown/interface.md)

实测记录涵盖一台广库写字机的连续书写、暂停、继续、停止和复写。

### 连接和书写

1. 在「写字机」选择设备对应的串口并点击「读取状态」。端口被占用时，先关闭正在使用该串口的程序。月书启动和离线预览期间不会打开串口。
2. 固定纸张，把抬起的笔尖对准预览绿点。先核对 X/Y 方向、实际行程和落笔距离，有需要可在抬笔后使用 1 mm 点动。走笔抬高默认 0.8 mm，可在 0–3 mm 内调整，在废纸上验证跨空白区域时笔尖不会划到纸面。
3. 点击「写当前页」，确认后开始。月书用独立进程发送笔画，切换窗口或最小化时可继续书写。换纸后手动选下一页。
4. 点击「暂停」后，月书优先写完已排队的笔画并抬笔，较长的连续轨迹由控制器就地减速暂停。看到「已暂停」后再点「继续」。保持纸张和笔架原位，续写前月书会核对控制器状态和停笔坐标。
5. 点击「停止发送」会等待运动停下来，并在控制器启动指令为空时清理旧队列。显示「已停止 · 设备空闲」后可以重新对位。「复写上次」从起点重新执行本次会话中上次确认的页面与速度。控制器报警时从设备端检查状态，弹窗的「详细信息」可查看原始错误。

使用第三方上位机运行导出的 G-code 前，抬起笔尖并对齐同一个起笔纸角，确认该点对应工作坐标原点。导出程序按项目中的落笔和抬笔高度生成，走完后会回到起点。

## 开发与打包

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
$env:QT_QPA_PLATFORM = 'offscreen'
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m wordplotter --self-test .\smoke.json
```

Windows 安装包使用 [PyInstaller](https://pyinstaller.org/) 和 [Inno Setup 6](https://jrsoftware.org/isinfo.php) 构建。建议为发布单独创建 Python 3.13 x64 虚拟环境。安装 Inno Setup 后，把 `--iscc` 指到实际安装位置。

```powershell
python -m venv .venv-build
.\.venv-build\Scripts\python.exe -m pip install -r requirements-win-build.txt
.\.venv-build\Scripts\python.exe packaging\build_windows.py --iscc 'C:\Program Files (x86)\Inno Setup 6\ISCC.exe'
```

`dist/` 会生成安装程序、源码 ZIP 和 SHA-256 校验清单。可在安装目录对 `TsukiWriter.exe` 运行 `--self-test <报告路径>` 验证安装版。发布安装程序前请按[第三方声明](THIRD_PARTY_NOTICES.md)准备对应的运行库源码与许可材料。日常开发提交源码和示例，安装程序作为 Releases 附件。

| 目录 | 内容 |
| --- | --- |
| `wordplotter/` | Qt 工作台、文档与矢量导入、排版、笔画字库、项目文件、GRBL 控制 |
| `examples/` | 文稿、SVG 与可编辑项目示例 |
| `docs/` | 界面预览 |
| `tests/` | 离屏界面、项目、排版、导入、化学图与串口模拟测试 |
| `tools/` | 单线字库构建工具 |
| `packaging/` | Windows 构建脚本、安装配置与第三方许可文本 |

## 许可

月书的第一方代码和程序采用 **PolyForm Noncommercial License 1.0.0**。个人非商业用途可免费使用、修改和按协议再分发。收费代写、商业配套分发及其他超出协议授权范围的商业用途，须另获权利人授权。协议对教育、慈善等机构的使用另有条款。 [许可全文](LICENSE)

字库和运行库分别适用各自的上游许可。 [第三方声明](THIRD_PARTY_NOTICES.md) · [字库来源](wordplotter/data/README.md)
