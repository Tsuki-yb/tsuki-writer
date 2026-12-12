"""Offline leave-one-character-out evaluation of personal handwriting composers.

Run from the project with python tools/evaluate_handwriting.py.
Pass local font paths to override discovery in LOCALAPPDATA/TsukiWriter/fonts.
An optional --output-dir outside the checkout receives JSON and a self-contained
HTML review with private traces. Without it, the script only prints scores.

Raw distances are in em units. Shape distances independently center and scale
each glyph to a longest ink-box side of one, retaining aspect ratio. Ink F1
uses a tolerance of 0.04 in that frame. Pen-down counts and endpoint distances
describe trace differences that a visual centerline comparison can miss.
"""

import argparse
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from html import escape
from itertools import combinations, pairwise
import json
from math import ceil, dist, hypot, sqrt
import os
from pathlib import Path
from statistics import mean, median
import sys
from unicodedata import name


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from wordplotter import handwriting_generation, ink_composer
from wordplotter.font import glyph
from wordplotter.model import Strokes
from wordplotter.stroke_fonts import compose_legacy_ink_font, import_font


METHODS = ("v4", "new", "standard")
LABELS = {"v4": "0.4 template transfer", "new": "0.5 source ink", "standard": "Standard"}
GROUPS = ("日曰目白田", "日月", "人入八", "大太犬天", "木本未末", "土士工王",
          "中申甲由", "口囗回国", "水永", "小心", "山川", "己已巳", "aodq",
          "oO0", "AH", "HNh", "ftlI1")
STEP = .02
SHAPE_TOLERANCE = .04
TIE = 1e-6
SCORES = ("raw", "shape", "shape_f1", "shape_missing", "shape_extra", "center_error",
          "size_error", "normalized_length_error", "stroke_error", "pen_endpoint_error")


def _bounds(strokes: Strokes) -> tuple[float, float, float, float]:
    xs, ys = zip(*(point for stroke in strokes for point in stroke))
    return min(xs), min(ys), max(xs), max(ys)


def normalize(strokes: Strokes) -> Strokes:
    """Center and uniformly scale by the longer ink-box side, retaining aspect ratio."""
    left, top, right, bottom = _bounds(strokes)
    scale = max(right - left, bottom - top) or 1.0
    x, y = (left + right) / 2, (top + bottom) / 2
    return tuple(tuple((.5 + (px - x) / scale, .5 + (py - y) / scale) for px, py in stroke)
                 for stroke in strokes)


@dataclass(frozen=True)
class Ink:
    segments: tuple[tuple[float, float, float, float, float], ...]
    queries: tuple[tuple[float, float, float], ...]
    length: float


@lru_cache(maxsize=512)
def _ink(strokes: Strokes) -> Ink:
    segments, queries = [], []
    length = 0.0
    for stroke in strokes:
        has_length = False
        for (x, y), (px, py) in pairwise(stroke):
            dx, dy = px - x, py - y
            span = hypot(dx, dy)
            if not span:
                continue
            has_length = True
            length += span
            segments.append((x, y, dx, dy, 1 / (span * span)))
            count = ceil(span / STEP)
            for index in range(count):
                fraction = (index + .5) / count
                queries.append((x + dx * fraction, y + dy * fraction, span / count))
        if not has_length:
            x, y = stroke[0]
            segments.append((x, y, 0, 0, 0))
            queries.append((x, y, STEP))
    return Ink(tuple(segments), tuple(queries), length)


def _directed(source: Ink, target: Ink) -> tuple[float, float]:
    """Arc-length-weighted mean distance and fraction beyond the ink tolerance."""
    error, outside, total = 0.0, 0.0, 0.0
    for x, y, weight in source.queries:
        best = float("inf")
        for px, py, dx, dy, inverse_square in target.segments:
            ax, ay = x - px, y - py
            fraction = (ax * dx + ay * dy) * inverse_square
            if fraction >= 1:
                ax, ay = ax - dx, ay - dy
            elif fraction > 0:
                ax, ay = ax - dx * fraction, ay - dy * fraction
            best = min(best, ax * ax + ay * ay)
        error += sqrt(best) * weight
        outside += weight * (best > SHAPE_TOLERANCE ** 2)
        total += weight
    return error / total, outside / total


def _symmetric(first: Ink, second: Ink) -> tuple[float, float, float]:
    forward, extra = _directed(first, second)
    backward, missing = _directed(second, first)
    return (forward + backward) / 2, extra, missing


def _endpoint_error(first: Strokes, second: Strokes) -> float:
    errors = []
    for end in (0, -1):
        for source, target in ((first, second), (second, first)):
            errors.append(mean(min(dist(path[end], other[end]) for other in target) for path in source))
    return mean(errors)


def compare(predicted: Strokes, recorded: Strokes) -> dict[str, float]:
    """Compare raw ink, aligned ink, and pen-down segmentation."""
    raw, _, _ = _symmetric(_ink(predicted), _ink(recorded))
    aligned, aligned_recorded = normalize(predicted), normalize(recorded)
    candidate, expected = _ink(aligned), _ink(aligned_recorded)
    shape, extra, missing = _symmetric(candidate, expected)
    precision, recall = 1 - extra, 1 - missing
    a, b, c, d = _bounds(predicted)
    x, y, u, v = _bounds(recorded)
    return {
        "raw": raw, "shape": shape,
        "shape_f1": 2 * precision * recall / (precision + recall) if precision + recall else 0.0,
        "shape_missing": missing, "shape_extra": extra,
        "center_error": hypot(a + c - x - u, b + d - y - v) / 2,
        "size_error": hypot(c - a - (u - x), d - b - (v - y)),
        "normalized_length_error": abs(candidate.length - expected.length),
        "stroke_delta": len(predicted) - len(recorded),
        "stroke_error": abs(len(predicted) - len(recorded)),
        "pen_endpoint_error": _endpoint_error(aligned, aligned_recorded),
    }


@lru_cache(maxsize=4096)
def _shape(first: Strokes, second: Strokes) -> float:
    return _symmetric(_ink(normalize(first)), _ink(normalize(second)))[0]


@dataclass(frozen=True)
class Prediction:
    strokes: Strokes | None
    origin: str


@dataclass(frozen=True)
class Case:
    char: str
    recorded: Strokes | None
    predictions: dict[str, Prediction]
    scores: dict[str, dict[str, float]]


def _predict(char, samples, prior, new) -> Case:
    standard = glyph(char)
    prior_strokes, prior_origin = prior.synthesize(char)
    new_strokes = new.compose(char)
    origin = "generated" if new_strokes else "missing"
    predictions = {
        "v4": Prediction(prior_strokes, prior_origin),
        "new": Prediction(new_strokes, origin),
        "standard": Prediction(standard, "standard" if standard else "missing"),
    }
    recorded = samples.get(char)
    scores = {method: compare(result.strokes, recorded) for method, result in predictions.items()
              if recorded and result.strokes}
    return Case(char, recorded, predictions, scores)


def evaluate(samples: dict[str, Strokes], groups: tuple[str, ...]) -> list[Case]:
    cases = []
    for char in sorted(samples):
        training = {other: ink for other, ink in samples.items() if other != char}
        cases.append(_predict(char, samples, handwriting_generation.PersonalComposer(training),
                              ink_composer.InkComposer(training)))
    targets = tuple(dict.fromkeys(char for group in groups for char in group if char not in samples))
    if targets:
        prior = handwriting_generation.PersonalComposer(dict(samples))
        new = ink_composer.InkComposer(dict(samples))
        cases.extend(_predict(char, samples, prior, new) for char in targets)
    return cases


def _script(char: str) -> str:
    unicode_name = name(char, "")
    if unicode_name.startswith("CJK"):
        return "hanzi"
    return "latin" if unicode_name.startswith("LATIN") else "other"


def _summary(cases: list[Case]) -> dict:
    methods = {}
    for method in METHODS:
        scored = [case.scores[method] for case in cases if method in case.scores]
        methods[method] = {
            "n": len(scored),
            "origins": dict(sorted(Counter(case.predictions[method].origin for case in cases).items())),
            "mean": {key: mean(score[key] for score in scored) for key in SCORES} if scored else {},
            "median": {key: median(score[key] for score in scored) for key in SCORES} if scored else {},
        }
    paired = {}
    for baseline in ("v4", "standard"):
        paired[baseline] = {}
        for key in ("raw", "shape", "stroke_error"):
            deltas = [case.scores["new"][key] - case.scores[baseline][key] for case in cases
                      if "new" in case.scores and baseline in case.scores]
            paired[baseline][key] = {
                "n": len(deltas), "mean_delta": mean(deltas) if deltas else None,
                "wins": sum(delta < -TIE for delta in deltas),
                "ties": sum(abs(delta) <= TIE for delta in deltas),
                "losses": sum(delta > TIE for delta in deltas),
            }
    return {"n": len(cases), "methods": methods, "new_vs_baseline": paired}


def _confusions(cases: list[Case], group: str, mode: str) -> list[dict]:
    index = {case.char: case for case in cases}
    references = {char: index[char].recorded if mode == "recorded" else glyph(char) for char in group}
    rows = []
    for char, expected in references.items():
        peers = {other: ink for other, ink in references.items() if char != other and ink}
        if not expected or not peers:
            continue
        for method, prediction in index[char].predictions.items():
            if not prediction.strokes:
                continue
            correct = _shape(prediction.strokes, expected)
            wrong, rival = min((_shape(prediction.strokes, ink), other) for other, ink in peers.items())
            rows.append({"char": char, "method": method, "rival": rival, "correct": correct,
                         "wrong": wrong, "margin": wrong - correct})
    return sorted(rows, key=lambda row: (row["margin"], row["char"], row["method"]))


def _source_report(label: str, version: int, cases: list[Case], groups: tuple[str, ...]) -> dict:
    held_out = [case for case in cases if case.recorded]
    return {
        "label": label, "source_revision": version, "held_out": _summary(held_out),
        "by_script": {script: _summary([case for case in held_out if _script(case.char) == script])
                      for script in sorted({_script(case.char) for case in held_out})},
        "cases": [
            {"char": case.char, "fold": "held_out" if case.recorded else "full_source_review",
             "recorded_strokes": len(case.recorded) if case.recorded else None,
             "predictions": {method: {"origin": result.origin,
                                      "strokes": len(result.strokes) if result.strokes else None,
                                      "scores": case.scores.get(method)}
                             for method, result in case.predictions.items()}}
            for case in cases
        ],
        "confusions": {
            group: {mode: _confusions(cases, group, mode) for mode in ("recorded", "standard_proxy")}
            for group in groups
        },
    }


def _cross_source(evaluated: list[tuple[dict, list[Case]]]) -> list[dict]:
    result = []
    for (first, left), (second, right) in combinations(evaluated, 2):
        overlap = {case.char: case.recorded for case in right if case.recorded}
        scores = [{"char": case.char, **compare(case.recorded, overlap[case.char])}
                  for case in left if case.recorded and case.char in overlap]
        scores.sort(key=lambda score: (-score["shape"], score["char"]))
        result.append({"sources": [first["label"], second["label"]], "n": len(scores),
                       "mean": {key: mean(score[key] for score in scores) for key in SCORES} if scores else {},
                       "cases": scores})
    return result


def _same_pen(source, output) -> bool:
    """Check point order and shape under a positive per-axis placement transform."""
    if len(source) != len(output):
        return False
    for axis in (0, 1):
        before = [p[axis] for p in source]
        after = [p[axis] for p in output]
        lo, hi = min(before), max(before)
        a, b = min(after), max(after)
        if hi == lo:
            if b - a > 2e-6:
                return False
            continue
        gain = (b - a) / (hi - lo)
        if gain <= 0 or any(abs(a + (x - lo) * gain - y) > 2e-6 for x, y in zip(before, after)):
            return False
    return True


def audit_ink(font) -> dict:
    originals = font.sample_glyphs
    total = matched = 0
    failures = []
    for char, donors in font.donor_chars.items():
        source_pens = [pen for donor in donors for pen in originals[donor]]
        for index, pen in enumerate(font.glyphs[char]):
            total += 1
            if any(_same_pen(raw, pen) for raw in source_pens):
                matched += 1
            else:
                failures.append((char, index))
    return {"originals": len(originals), "assembled": len(font.donor_chars), "tested_pens": total,
            "matched_pens": matched, "unmatched": failures}


def _worst(cases: list[Case], score, limit: int) -> list[Case]:
    return sorted(cases, key=lambda case: (-score(case), case.char))[:limit]


def _print_source(report: dict, cases: list[Case], limit: int) -> None:
    print(f"\n{report['label']} (v{report['source_revision']})")
    for label, block in {"held out": report["held_out"], **report["by_script"]}.items():
        print(f"  {label} ({block['n']} glyphs)  raw / shape / shape F1 / pen-down count MAE")
        for method, stats in block["methods"].items():
            values = stats["mean"]
            means = " / ".join(f"{values[k]:.3f}" for k in ("raw", "shape", "shape_f1", "stroke_error") if k in values)
            print(f"    {LABELS[method]:12} n={stats['n']:2} {means or '—'}  {stats['origins']}")
    scored = [case for case in cases if "new" in case.scores]
    rankings = (
        ("Worst new shape", scored, lambda case: case.scores["new"]["shape"]),
        ("Worst new shape delta vs 0.4", [case for case in scored if "v4" in case.scores],
         lambda case: case.scores["new"]["shape"] - case.scores["v4"]["shape"]),
    )
    for label, rows, key in rankings:
        worst = _worst(rows, key, limit)
        print(f"  {label}: " + ", ".join(f"{case.char} {key(case):+.3f}" for case in worst))
    counts = _worst(scored, lambda case: case.scores["new"]["stroke_error"], limit)
    print("  Largest new pen-down count errors (recorded→new): " + ", ".join(
        f"{case.char} {len(case.recorded)}→{len(case.predictions['new'].strokes)}" for case in counts))
    for mode in ("recorded", "standard_proxy"):
        rows = [row for group in report["confusions"].values() for row in group[mode]]
        print(f"  Negative confusion margins ({mode}): " + ", ".join(
            f"{method} {sum(r['margin'] < -TIE for r in rows if r['method'] == method)}"
            f"/{sum(r['method'] == method for r in rows)}" for method in METHODS))
        risky = sorted((row for row in rows if row["method"] == "new"), key=lambda row: row["margin"])
        print("    Lowest new margins: "
              + ", ".join(f"{r['char']}→{r['rival']} {r['margin']:+.3f}" for r in risky[:limit]))


def _svg(strokes: Strokes, css: str) -> str:
    paths = []
    for index, stroke in enumerate(strokes):
        points = " ".join(f"{x*100:.3f},{y*100:.3f}" for x, y in stroke)
        x, y = stroke[0]
        paths.append(f'<polyline points="{points}"/><circle cx="{x*100:.3f}" cy="{y*100:.3f}" r="1.5">'
                     f"<title>Pen-down {index + 1}</title></circle>")
    return (f'<svg class="{css}" viewBox="-5 -5 110 110" aria-hidden="true">'
            '<rect x="0" y="0" width="100" height="100"/>' + "".join(paths) + "</svg>")


def _tile(strokes: Strokes | None, label: str, scores: dict | None = None) -> str:
    pictures = _svg(strokes, "raw") + _svg(normalize(strokes), "shape") if strokes else "—"
    count = f" · {len(strokes)} pen-down" if strokes else ""
    distances = (f"<br>raw {scores['raw']:.3f} · shape {scores['shape']:.3f} · "
                 f"F1 {scores['shape_f1']:.2f}") if scores else ""
    return f"<td>{pictures}<div>{escape(label)}{count}{distances}</div></td>"


def _review(evaluated: list[tuple[dict, list[Case]]]) -> str:
    parts = ["""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Personal handwriting comparison</title><style>
body{font:15px system-ui,sans-serif;margin:2rem;color:#1b2934;background:#f8fafc}
table{border-collapse:collapse;margin:1rem 0 2rem;background:white}
th,td{border:1px solid #cad3dd;padding:.45rem .7rem;text-align:center;vertical-align:top}
th[scope=row]{font-size:1.25rem;vertical-align:middle}svg{width:104px;height:104px;}
rect{stroke:#d2d8df;stroke-width:.6;fill:#fff}polyline{fill:none;stroke:#1b2934;
stroke-width:1.55;stroke-linecap:round;stroke-linejoin:round}circle{fill:#247bb2}
.shape{display:none}#normalize:checked~main .raw{display:none}
#normalize:checked~main .shape{display:inline}details{margin:1rem 0}summary{cursor:pointer}
</style><h1>Personal handwriting comparison</h1>
<input id="normalize" type="checkbox"><label for="normalize">Center and scale glyphs</label>
<main><p>Blue dots mark pen-down starts. Shape scores retain aspect ratio.
Lower distance is better. Higher F1 is better.</p>"""]
    for report, cases in evaluated:
        parts.append(f"<h2>{escape(report['label'])}</h2>")
        for title, rows in (("Held out, worst new shape first", [case for case in cases if case.recorded]),
                            ("Unrecorded characters, trained on all samples", [case for case in cases if not case.recorded])):
            parts.append(f"<details open><summary>{title}</summary><table><thead><tr><th>Character</th>"
                         "<th>Recorded</th>" + "".join(f"<th>{LABELS[method]}</th>" for method in METHODS)
                         + "</tr></thead><tbody>")
            for case in sorted(rows, key=lambda item: -item.scores.get("new", {}).get("shape", -1)):
                parts.append(f'<tr><th scope="row">{escape(case.char)}</th>' + _tile(case.recorded, "Recorded")
                             + "".join(_tile(p.strokes, p.origin, case.scores.get(method))
                                       for method, p in case.predictions.items()) + "</tr>")
            parts.append("</tbody></table></details>")
        parts.append("<details><summary>Targeted confusion margins</summary>"
                     "<p>Margin = distance to closest rival minus distance to the correct character."
                     " Negative values favor the rival. Standard proxy rows use bundled references.</p>")
        for group, modes in report["confusions"].items():
            parts.append(f"<details><summary>{escape(group)}</summary><table><thead><tr><th>Reference</th>"
                         "<th>Method</th><th>Character → rival</th><th>Margin</th></tr></thead><tbody>")
            for mode, rows in modes.items():
                for row in rows:
                    pair = escape(row["char"] + "→" + row["rival"])
                    parts.append(f"<tr><td>{mode}</td><td>{LABELS[row['method']]}</td><td>{pair}</td>"
                                 f"<td>{row['margin']:+.3f}</td></tr>")
            parts.append("</tbody></table></details>")
        parts.append("</details>")
    return "\n".join((*parts, "</main></html>"))


def _output_paths(folder: Path) -> tuple[Path, Path]:
    paths = tuple((folder / filename).resolve() for filename in ("metrics.json", "review.html"))
    if folder.resolve().is_relative_to(ROOT) or any(path.is_relative_to(ROOT) for path in paths):
        raise ValueError("Private evaluation output must be outside the project checkout.")
    return paths


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", type=Path, nargs="*", help="local personal .twfont files")
    parser.add_argument("--group", action="append", help="replace default confusion groups (repeatable)")
    parser.add_argument("--outliers", type=int, default=5, help="number of outliers printed per ranking")
    parser.add_argument("--output-dir", type=Path, help="directory outside the checkout for private reports")
    args = parser.parse_args(argv)
    if args.outliers < 1:
        parser.error("--outliers must be positive")
    groups = tuple(dict.fromkeys(args.group or GROUPS))
    if any(len(group) < 2 or len(set(group)) != len(group) or any(c.isspace() for c in group)
           for group in groups):
        parser.error("confusion groups require at least two distinct characters without spaces")
    try:
        outputs = _output_paths(args.output_dir) if args.output_dir else None
        local = os.environ.get("LOCALAPPDATA")
        paths = args.sources or (sorted((Path(local) / "TsukiWriter" / "fonts").glob("*.twfont")) if local else [])
        if not paths:
            parser.error("no local sources found, pass one or more personal .twfont paths")
        fonts = sorted((import_font(path) for path in paths), key=lambda font: font.name)
        if any(not font.personal or len(font.sample_glyphs) < 3 for font in fonts):
            parser.error("each source must contain at least three original personal samples")
        fingerprints = {module.__name__: sha256(Path(module.__file__).read_bytes()).hexdigest()
                        for module in (handwriting_generation, ink_composer)}
        evaluated = []
        for font in fonts:
            cases = evaluate(font.sample_glyphs, groups)
            report = _source_report(font.name, font.style_revision, cases, groups)
            report["ink_audit"] = audit_ink(compose_legacy_ink_font(font))
            _print_source(report, cases, args.outliers)
            evaluated.append((report, cases))
        cross_source = _cross_source(evaluated)
        all_held_out = [case for _, cases in evaluated for case in cases if case.recorded]
        total = _summary(all_held_out)
        print(f"\nPooled holdouts ({total['n']})")
        for method, stats in total["methods"].items():
            if stats["n"]:
                print(f"  {LABELS[method]:12} raw {stats['mean']['raw']:.3f} · shape {stats['mean']['shape']:.3f}"
                      f" · F1 {stats['mean']['shape_f1']:.3f}")
        for pair in cross_source:
            if pair["n"]:
                print(f"\nRecorded vs recorded ({pair['n']} shared)  raw {pair['mean']['raw']:.3f} · "
                      f"shape {pair['mean']['shape']:.3f} · "
                      f"worst {''.join(row['char'] for row in pair['cases'][:args.outliers])}")
        if outputs:
            args.output_dir.mkdir(parents=True, exist_ok=True)
            data = {"protocol": "leave-one-character-out-v1", "shape_tolerance": SHAPE_TOLERANCE,
                    "integration_step": STEP, "composer_sha256": fingerprints, "pooled_held_out": total,
                    "sources": [report for report, _ in evaluated], "recorded_vs_recorded": cross_source}
            outputs[0].write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            outputs[1].write_text(_review(evaluated), encoding="utf-8")
            print(f"\nPrivate reports written to {args.output_dir.resolve()}")
    except (OSError, ValueError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
