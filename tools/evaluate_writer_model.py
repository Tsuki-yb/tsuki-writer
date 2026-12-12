"""Paired leave-one-character-out audit of two local 20-character captures.

python tools/evaluate_writer_model.py A.twfont B.twfont --output-dir PRIVATE_DIR

The JSON and PNG outputs contain personal handwriting. The two source files
must have identical character inventories. Only original captures enter fit().
"""

import argparse
from bisect import bisect_right
from hashlib import sha256
from itertools import accumulate, pairwise
import json
from math import ceil, dist, isfinite
import os
from pathlib import Path
from statistics import mean
import sys
from unicodedata import name

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.evaluate_handwriting import TIE, _same_pen, compare, normalize
from wordplotter.font import glyph
from wordplotter.stroke_fonts import import_font

SIDES = ("A", "B")
METRICS = ("shape", "raw", "center_error", "size_error", "stroke_error", "shape_f1")


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def split_samples(paths):
    captures, inputs = {}, {}
    for side, path in zip(SIDES, paths, strict=True):
        font = import_font(path)
        captures[side] = font.sample_glyphs
        if len(captures[side]) != 20:
            raise ValueError(f"{side} must have exactly 20 original captures")
        inputs[side] = dict(name=font.name, sha256=digest(path), revision=font.style_revision)
    if captures["A"].keys() != captures["B"].keys():
        raise ValueError("The two character sets differ")
    if captures["A"] == captures["B"]:
        raise ValueError("Both sources contain the same trajectories")
    return captures, inputs


def synthetic(neutral, side):
    # Both known transforms preserve pen order and count. Separate test fixture.
    width, shear, dx, dy = (.54, -.14, -.06, .03) if side == "A" else (.83, .14, .06, -.03)
    return tuple(tuple((.5 + dx + width * (x - .5) + shear * (y - .5),
                        .5 + dy + .76 * (y - .5)) for x, y in pen) for pen in neutral)


def pen_length(pen):
    return sum(dist(a, b) for a, b in pairwise(pen))


def inject_spike(training):
    """One in-frame horizontal out-and-back excursion. Never touch the target."""
    char = sorted(training)[len(training) // 2]
    paths = list(training[char])
    i = max(range(len(paths)), key=lambda k: pen_length(paths[k]))
    pen = paths[i]
    j = len(pen) // 2
    x, y = pen[j]
    tip = (x + (.12 if x <= .5 else -.12), y)
    paths[i] = pen[:j + 1] + (tip, (x, y)) + pen[j + 1:]
    return {**training, char: tuple(paths)}, dict(char=char, pen=i, point=j,
                                                   base=(x, y), tip=tip,
                                                   added_length=pen_length(paths[i]) - pen_length(pen))


def add_short_branches(training):
    """Simulate small extracted branches attached to both ends of every pen."""
    noisy = {}
    for char, paths in training.items():
        additions = []
        for pen in paths:
            for x, y in (pen[0], pen[-1]):
                tip = (x + (.012 if x < .5 else -.012), y + (.009 if y < .5 else -.009))
                additions.append(((x, y), tip))
        noisy[char] = paths + tuple(additions)
    return noisy


def reversal_rate(paths):
    """Fraction of centered ink probe positions with a tight 0.04-side hairpin.

    Compare points 0.02 arc units before/after each probe. Chord <= 0.01
    detects local return; tight intentional hooks and retracing also count.
    """
    hits = probes = 0
    for pen in normalize(paths):
        arc = list(accumulate((dist(p, q) for p, q in pairwise(pen)), initial=0.0))
        def at(s):
            i = min(bisect_right(arc, s) - 1, len(arc) - 2)
            f = (s - arc[i]) / (arc[i + 1] - arc[i]) if arc[i + 1] > arc[i] else 0
            return tuple(a + (b - a) * f for a, b in zip(pen[i], pen[i + 1]))
        for k in range(2, ceil(arc[-1] / .01)):
            s = k * .01
            if s + .02 > arc[-1]:
                break
            hits += dist(at(s - .02), at(s + .02)) <= .01
            probes += 1
    return dict(hits=hits, probes=probes, fraction=hits / probes if probes else 0)


def render(model, char):
    paths = model.render(char)
    if not paths:
        return None
    if any(not pen or any(len(p) != 2 or not all(map(isfinite, p)) for p in pen) for pen in paths):
        raise ValueError(f"Invalid geometry from render({char!r})")
    return tuple(tuple(tuple(p) for p in pen) for pen in paths)


def evaluate(fit, captures, neutral, *, stress):
    rows = []
    for char, base in neutral.items():
        refs = {side: captures[side][char] for side in SIDES}
        geometry = dict(ref_A=refs["A"], ref_B=refs["B"], neutral=base)
        scores, spikes = {}, {}
        for side in SIDES:
            training = {c: pen for c, pen in sorted(captures[side].items()) if c != char}
            result = render(fit(training), char)
            geometry[side] = result
            if stress:
                noisy, injection = inject_spike(training)
                altered = render(fit(noisy), char)
                spikes[side] = dict(injection=injection, prediction=altered, drift=None, shape_delta=None)
                if result and altered:
                    spikes[side]["drift"] = compare(altered, result)
                    spikes[side]["shape_delta"] = compare(altered, refs[side])["shape"] - compare(result, refs[side])["shape"]
                branch = render(fit(add_short_branches(training)), char)
                spikes[side]["branches"] = dict(prediction=branch,
                    drift=compare(branch, result) if branch and result else None,
                    shape_delta=compare(branch, refs[side])["shape"] - compare(result, refs[side])["shape"]
                    if branch and result else None)
        for method in (*SIDES, "neutral"):
            pred = geometry[method]
            scores[method] = {side: compare(pred, refs[side]) for side in SIDES} if pred else {}
        script = name(char, "").split()[0]
        rows.append(dict(char=char, script={"CJK": "汉字", "LATIN": "拉丁字母"}.get(script, "其他"),
                         geometry=geometry, scores=scores, spikes=spikes,
                         observed_gap=compare(refs["A"], refs["B"])["shape"],
                         predicted_gap=compare(geometry["A"], geometry["B"])["shape"]
                         if geometry["A"] and geometry["B"] else None,
                         reversals={k: reversal_rate(v) for k, v in geometry.items() if v}))
    return rows


def training_audit(models, captures):
    audit = {}
    for side, samples in captures.items():
        model = models[side]
        audit[side] = {}
        for char, trace in sorted(samples.items()):
            pred = render(model, char)
            score = compare(pred, trace) if pred else {}
            same_order = pred and [len(p) for p in pred] == [len(p) for p in trace]
            affine_copy = bool(same_order and _same_pen(tuple(p for pen in trace for p in pen),
                                                       tuple(p for pen in pred for p in pen)))
            audit[side][char] = dict(rendered=pred is not None, exact=pred == trace,
                                     affine_copy=affine_copy,
                                     near_shape=bool(score and score["shape"] <= 1e-5),
                                     scores=score, prediction=pred)
    return audit


def wtl(values):
    """Counts of lower, tied (within 1e-6), higher."""
    return [sum(d < -TIE for d in values), sum(abs(d) <= TIE for d in values), sum(d > TIE for d in values)]


def avg(values):
    values = list(values)
    return mean(values) if values else None


def summarize(rows):
    summary = {}
    for side, other in (("A", "B"), ("B", "A")):
        paired = [r for r in rows if r["scores"][side]]
        block = {"n": len(paired), "total": len(rows)}
        for method in (side, "neutral"):
            block[method] = {k: avg(r["scores"][method][side][k] for r in paired) for k in METRICS}
        for metric in ("raw", "shape", "stroke_error"):
            block[metric + "_vs_neutral"] = wtl([r["scores"][side][side][metric] - r["scores"]["neutral"][side][metric]
                                                 for r in paired])
        block["own_vs_other"] = wtl([r["scores"][side][side]["shape"] - r["scores"][side][other]["shape"]
                                     for r in paired])
        summary[side] = block
    complete = [r for r in rows if r["predicted_gap"] is not None]
    assignment = [sum(r["scores"][s][s]["shape"] - r["scores"][s][o]["shape"]
                      for s, o in (("A", "B"), ("B", "A"))) for r in complete]
    summary["pair"] = dict(n=len(complete), assignment=wtl(assignment),
                           observed_gap=avg(r["observed_gap"] for r in complete),
                           predicted_gap=avg(r["predicted_gap"] for r in complete))
    return summary


def f4(x):
    return "—" if x is None else f"{x:.4f}"


def report(data):
    lines = ["# 两套电脑采样的同字留出实测", "",
             f"模型源码 SHA-256 为 `{data['sha256']['wordplotter/writer_model.py']}`。", "",
             "每套 20 字。每次双方同时留一个字，各用其余 19 字重新拟合。每字每套只有一次电脑采样。"
             "模型 A、B 对应输入参数的顺序。图中的小点是落笔位置。", "",
             "shape 为两字分别按笔迹框居中、最长边归一后，双向弧长加权的点至线段平均距离。"
             "raw 在原 em 坐标测量。框中心和宽高误差均取二维欧氏距离。"
             "笔数取抬落笔分段数的绝对误差。各字等权，表中骨架与模型使用同一批成功字。", "",
             "| 数据 | 目标 | 方法 | 成功/总数 | shape ↓ | raw ↓ | 框中心 ↓ | 框宽高 ↓ | 笔数 MAE ↓ | 墨线 F1 ↑ |",
             "|---|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for label, summary in data["summaries"].items():
        for side in SIDES:
            block = summary[side]
            for key in (side, "neutral"):
                numbers = " | ".join(f4(block[key][m]) for m in METRICS)
                method = "模型 " + side if key == side else "中性骨架"
                lines.append(f"| {label} | {side} | {method} | {block['n']}/{block['total']} | {numbers} |")
    lines += ["", "## 同字风格区分", "",
              "分别将每个预测与两套同字采样比较。成对分配比较 A→A 加 B→B 与交换后的 shape 总和。"
              "胜/平/负使用 0.000001 容差。距离差很小的胜次与明显胜次均计作一字。", "",
              "| 数据 | A 偏向 A | B 偏向 B | 正确配对胜/平/负 | 采样间 shape | 预测间 shape |",
              "|---|---|---|---|---:|---:|"]
    for label, s in data["summaries"].items():
        pair = s["pair"]
        lines.append(f"| {label} | {s['A']['own_vs_other']} | {s['B']['own_vs_other']} | {pair['assignment']} | "
                     f"{f4(pair['observed_gap'])} | {f4(pair['predicted_gap'])} |")
    lines += ["", "## 中性骨架与训练字复贴检查", ""]
    for side in SIDES:
        s = data["summaries"]["实采全体"][side]
        checks = list(data["training_audit"][side].values())
        lines.append(f"- {side} 模型相对骨架，shape 胜/平/负 {s['shape_vs_neutral']}，raw {s['raw_vs_neutral']}，"
                     f"笔数误差 {s['stroke_error_vs_neutral']}。另用全部 20 字训练，"
                     f"成功渲染 {sum(c['rendered'] for c in checks)}/20，逐点相同 {sum(c['exact'] for c in checks)}，"
                     f"逐点可由整字平移及横纵缩放重合 {sum(c['affine_copy'] for c in checks)}，"
                     f"归一后中心线几何距离 ≤ 0.00001 的有 {sum(c['near_shape'] for c in checks)}。")
    lines += ["", "## 毛刺敏感性", "",
              "原采样直接用于主评分。对每个留出字，复制其训练集，取按码点排序的中位字符，"
              "在最长笔中点索引处向水平方向插入 0.12 em 的去程和原路返回。"
              "该字总弧长增加 0.24 em。重新拟合，保持留出采样不变。JSON 逐折保存字符、笔号、点号、尖端和输出。", ""]
    for side in SIDES:
        scored = [(r["char"], r["spikes"][side]) for r in data["real"] if r["spikes"][side]["drift"]]
        if scored:
            char, worst = max(scored, key=lambda p: p[1]["drift"]["raw"])
            lines.append(f"- {side} 的 {len(scored)}/20 个可比预测，平均原框漂移 "
                         f"{f4(avg(s['drift']['raw'] for _, s in scored))} em，最大 {char} "
                         f"{f4(worst['drift']['raw'])} em。对留出采样的 shape 误差平均变化 "
                         f"{avg(s['shape_delta'] for _, s in scored):+.6f}，最大绝对变化 "
                         f"{max(abs(s['shape_delta']) for _, s in scored):.6f}。")
        else:
            lines.append(f"- {side} 的毛刺扰动缺少可比预测（0/20）。")
    lines += ["", "补充压力测试在 19 个训练字每一笔的两个端点，各附上一条独立的 0.015 em 斜短枝，"
              "模拟提取中心线时多出的短分支。每条短枝各轴移动 0.012、0.009 em，方向分别朝向字格中线。"
              "重新训练，仍与未经修改的留出采样对照。", ""]
    for side in SIDES:
        ds = [(r["char"], r["spikes"][side]["branches"]) for r in data["real"] if r["spikes"][side]["branches"]["drift"]]
        if ds:
            char, peak = max(ds, key=lambda t: t[1]["drift"]["raw"])
            lines.append(f"- {side} 短枝试验 {len(ds)}/20，平均原框漂移 "
                         f"{avg(d['drift']['raw'] for _, d in ds):.6f} em，最大 {char} {peak['drift']['raw']:.6f} em，"
                         f"留出 shape 平均变化 {avg(d['shape_delta'] for _, d in ds):+.6f}。")
        else:
            lines.append(f"- {side} 短枝试验 0/20 个可比预测。")
    lines += ["", "按居中归一后的弧长每 0.01 取一点，前后各 0.02 弧长两端的弦长 ≤ 0.01 记一次局部折回。"
              "表内为逐字折回探针比例的均值。正常钩笔、连笔和重描也可能被计入。", "",
              "| A 采样 | A 预测 | 中性 | B 预测 | B 采样 |", "|---:|---:|---:|---:|---:|",
              "| " + " | ".join(f4(avg(r["reversals"][k]["fraction"] for r in data["real"] if k in r["reversals"]))
                                for k in ("ref_A", "A", "neutral", "B", "ref_B")) + " |",
              "", "## 误差最大的留出字", ""]
    for side in SIDES:
        scored = [r for r in data["real"] if r["scores"][side]]
        for r in sorted(scored, key=lambda r: -r["scores"][side][side]["shape"])[:3]:
            sc = r["scores"][side][side]
            lines.append(f"- {side} · {r['char']}，模型 shape {sc['shape']:.4f}，骨架 "
                         f"{r['scores']['neutral'][side]['shape']:.4f}。采样 {len(r['geometry']['ref_'+side])} 笔，"
                         f"预测 {len(r['geometry'][side])} 笔。")
    lines += ["", "合成对照对同一中性骨架分别施加两种已知的宽度、倾斜和平移，"
              "也逐字留出。该项检验已知形变的区分能力。实采结果以本机电脑轨迹为参照。"
              "每套每字仅采一次，结论限于这两套电脑样本。", "",
              "逐字几何、指标、模型源码及输入文件的 SHA-256 指纹见 metrics.json。"]
    return "\n".join(lines) + "\n"


def draw_sheet(path, title, caption, rows, bands, *, model_sha, centered=False):
    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QPainter, QPen, QPolygonF

    ink = "#233641"
    cell, left, top, pitch = 118, 140, 126, 120
    width = left + cell * len(rows) + 20
    height = top + pitch * len(bands) + 12
    image = QImage(width * 2, height * 2, QImage.Format.Format_RGB32)
    image.setText("Model-SHA256", model_sha)
    image.fill(QColor("#fbfaf7"))
    p = QPainter(image)
    p.scale(2, 2)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    def label(x, baseline, value, size, color=ink, bold=False):
        font = QFont(QFontDatabase.families(QFontDatabase.WritingSystem.SimplifiedChinese)[0])
        font.setPixelSize(size)
        font.setBold(bold)
        p.setFont(font)
        p.setPen(QColor(color))
        p.drawText(QPointF(x, baseline), value)
    try:
        label(20, 38, f"{title}   ·   {model_sha[:12]}", 26, bold=True)
        label(20, 72, caption, 16)
        for j, row in enumerate(rows):
            label(left + j * cell + cell / 2 - 12, top - 12, row["char"], 23, bold=True)
        for i, (key, text, color) in enumerate(bands):
            y = top + i * pitch
            label(20, y + 57, text, 19, color, bold=True)
            for j, row in enumerate(rows):
                x = left + j * cell
                p.setPen(QPen(QColor("#dcded9"), 1))
                p.setBrush(QColor("#ffffff"))
                p.drawRect(QRectF(x + 5, y + 3, 107, 107))
                paths = row["geometry"].get(key)
                if not paths:
                    label(x + 33, y + 58, "缺字", 15)
                    continue
                for pen in normalize(paths) if centered else paths:
                    points = QPolygonF([QPointF(x + 11 + u * 95, y + 9 + v * 95) for u, v in pen])
                    p.setPen(QPen(QColor(color), 1.55, Qt.PenStyle.SolidLine,
                                  Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                    p.drawPolyline(points)
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QColor(color))
                    p.drawEllipse(points[0], 1.6, 1.6)
    finally:
        p.end()
    if not image.save(str(path)):
        raise OSError(f"Cannot save {path}")


def figures(out, data, label_font):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QStandardPaths
    from PySide6.QtGui import QFontDatabase, QGuiApplication
    app = QGuiApplication.instance() or QGuiApplication([])
    if label_font and QFontDatabase.addApplicationFont(str(label_font)) < 0:
        raise ValueError("Could not load --label-font")
    if not QFontDatabase.families(QFontDatabase.WritingSystem.SimplifiedChinese):
        for folder in QStandardPaths.standardLocations(QStandardPaths.StandardLocation.FontsLocation):
            for filename in ("msyh.ttc", "NotoSansCJK-Regular.ttc", "SourceHanSansSC-Regular.otf"):
                for path in Path(folder).rglob(filename):
                    QFontDatabase.addApplicationFont(str(path))
    if not QFontDatabase.families(QFontDatabase.WritingSystem.SimplifiedChinese):
        raise ValueError("Specify a local CJK label font with --label-font")
    a, b, neutral = "#1b5074", "#884425", "#52615d"
    bands = [("ref_A", "A 电脑采样", a), ("A", "A 留出预测", a), ("neutral", "中性骨架", neutral),
             ("B", "B 留出预测", b), ("ref_B", "B 电脑采样", b)]
    model_sha = data["sha256"]["wordplotter/writer_model.py"]
    for start in (0, 10):
        rows = data["real"][start:start+10]
        for centered, frame in ((False, "原框"), (True, "等比居中")):
            draw_sheet(out / f"同字留出-{frame}-{start//10+1}.png", f"同字留出 · {frame}",
                       "每列同一个字。A、B 各用自己的其余 19 字拟合，小点标出每次落笔。", rows, bands,
                       centered=centered, model_sha=model_sha)
    if data["unrecorded"]:
        draw_sheet(out / "未采样新字.png", "两套均未采样的新字 · 原框",
                   "各用完整 20 字训练。此组只检查可读性与风格差异，没有同字采样可供计分。",
                   data["unrecorded"], [("A", "A 预测", a), ("neutral", "中性骨架", neutral), ("B", "B 预测", b)],
                   model_sha=model_sha)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", type=Path, nargs=2, metavar="TWFONT")
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--label-font", type=Path, help="local CJK font for offline chart labels")
    args = parser.parse_args()
    out = args.output_dir.resolve()
    if out.is_relative_to(ROOT) and not out.is_relative_to(ROOT / "build"):
        parser.error("Choose a private directory outside the checkout or in ignored build/")
    captures, inputs = split_samples(args.sources)
    chars = sorted(captures["A"], key=lambda c: (not name(c, "").startswith("CJK"), ord(c)))
    neutral = {c: glyph(c) for c in chars}
    if not all(neutral.values()):
        parser.error("A captured character has no neutral reference")
    model_path = ROOT / "wordplotter/writer_model.py"
    if not model_path.exists():
        parser.error("wordplotter/writer_model.py is required for model scores")
    files = [Path(__file__).resolve(), ROOT / "tools/evaluate_handwriting.py", model_path,
             ROOT / "wordplotter/font.py", ROOT / "wordplotter/latin.py", ROOT / "wordplotter/data/hanzi.json.gz"]
    hashes = {p.relative_to(ROOT).as_posix(): digest(p) for p in files}
    from wordplotter.writer_model import WriterModel
    fit = WriterModel.fit
    real = evaluate(fit, captures, neutral, stress=True)
    controls = {side: {c: synthetic(s, side) for c, s in neutral.items()} for side in SIDES}
    controlled = evaluate(fit, controls, neutral, stress=False)
    summaries = {"实采全体": summarize(real)}
    for kind in sorted({r["script"] for r in real}):
        summaries["实采 · " + kind] = summarize([r for r in real if r["script"] == kind])
    summaries["已知形变合成对照"] = summarize(controlled)
    unrecorded = []
    models = {s: fit(dict(sorted(captures[s].items()))) for s in SIDES}
    for c in "明林想河问安成Bgy":
        if c not in neutral and glyph(c):
            predictions = {s: render(models[s], c) for s in SIDES}
            unrecorded.append(dict(char=c, geometry={"neutral": glyph(c), **predictions}))
    audit = training_audit(models, captures)
    if any(hashes[p.relative_to(ROOT).as_posix()] != digest(p) for p in files):
        raise RuntimeError("Evaluation code or reference data changed during the run. Rerun with a stable revision.")
    data = dict(inputs=inputs, sha256=hashes, chars=chars, real=real, controlled=controlled,
                summaries=summaries, training_audit=audit, unrecorded=unrecorded)
    out.mkdir(exist_ok=True, parents=True)
    figures(out, data, args.label_font)
    (out / "metrics.json").write_text(json.dumps(data, ensure_ascii=False, allow_nan=False,
                                                separators=(",", ":")), encoding="utf-8")
    result = report(data)
    (out / "实测结果.md").write_text(result, encoding="utf-8")
    print(result)


if __name__ == "__main__":
    main()
