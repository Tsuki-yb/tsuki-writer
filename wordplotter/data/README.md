# 单线笔画数据

2026-12-11，月书从 [Hanzi Writer Data 2.0.1](https://github.com/chanind/hanzi-writer-data) 提取每个字符的 `medians`，保存为 gzip 压缩的 UTF-8 JSON。上游数据来自 [Make Me a Hanzi](https://github.com/skishore/makemeahanzi) 和 Arphic 字体，适用同目录的 [Arphic Public License](ARPHICPL.TXT)。JSON 中的 `_notice` 记录了转换内容，字形坐标保持上游数值。

使用官方数据包和原始许可文本可以重建 `hanzi.json.gz`。

```powershell
python tools\build_font.py hanzi-writer-data-2.0.1.tgz ARPHICPL.TXT
```
