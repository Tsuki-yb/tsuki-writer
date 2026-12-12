"""Writer regression tests and opt-in leave-one-out evaluation on local private fonts.

Set WORDPLOTTER_WRITER_EVAL_DIR to a directory containing the two original
20-character twfont files and run pytest -s -k original_writers to print scores.
"""
import json
import os
from pathlib import Path

import numpy as np
import pytest

from wordplotter.font import glyph
from wordplotter.writer_model import WriterModel


def _transform(char, function):
    return tuple(tuple(function(x, y) for x, y in p) for p in glyph(char))


def _points(paths):
    return np.concatenate(paths)


def test_single_character_learns_axial_tilt_from_unordered_fragments():
    # The only training character is exported as disjoint, reversed pieces.
    paths = tuple(((.2 + .03*(i+1), .7 - .009*(i+1)),
                   (.2 + .03*i, .7 - .009*i)) for i in reversed(range(20)))
    model = WriterModel.fit({"-": paths})
    reversed_input = tuple(p[::-1] for p in reversed(paths))
    assert model == WriterModel.fit({"-": reversed_input})
    intact = WriterModel.fit({"-": (((.2, .7), (.8, .52)),)})
    for a, b in zip(model.render("="), intact.render("=")):
        np.testing.assert_allclose(a, b, atol=.005)
    for p in model.render("="):
        dx, dy = np.subtract(p[-1], p[0])
        assert dx > .3 and -.38 < dy/dx < -.12
    assert model.render(" ") == ()
    assert model.render("😀") is None


@pytest.mark.parametrize("raw", [(), (((.3, .2),),), (((.3, .2), (.3001, .2001)),),
                                 (((float("nan"), 0), (.8, .8)),),
                                 tuple(((i/10, .32), (i/10, .325)) for i in range(10))])
def test_dust_and_invalid_signal_are_rejected(raw):
    with pytest.raises(ValueError, match="墨线"):
        WriterModel.fit({"木": raw})


def test_noise_rejection_and_no_reference_retention():
    trace = [(.2 + i/100, .3 + i/400) for i in range(50)]
    clean = {"-": [list(trace)]}
    model = WriterModel.fit(clean)
    clean["-"][0].insert(25, (.94, .03))
    clean["-"].extend([[ (.99, .99) ], [(.04, .02), (.043, .023)]])
    noisy = WriterModel.fit(clean)
    np.testing.assert_allclose(_points(noisy.render("H")), _points(model.render("H")), atol=.004)
    result = noisy.render("-")
    assert len(result) == 1
    assert result[0] != tuple(trace)
    assert set(result[0]).isdisjoint(trace)
    clean.clear()
    assert noisy.render("-") == result
    value = noisy.to_dict()
    assert set(value) == {"version", "wide", "narrow"}
    assert all(len(value[k]) == 30 and all(type(x) is float for x in value[k]) for k in ("wide", "narrow"))
    assert WriterModel.from_dict(json.loads(json.dumps(value))).render("-") == result
    value["narrow"][0] = 0.
    assert noisy.render("-") == result


@pytest.mark.parametrize(("key", "value"), [
    ("version", True), ("version", 2), ("sample", {}), ("wide", {}),
    ("narrow", [0]*17), ("narrow", [True]*30), ("wide", ["0"]*30),
    ("wide", [float("nan")]*30), ("narrow", [float("inf")]*30),
    ("wide", [10**900]*30), ("wide", [0]*29+[.46]),
])
def test_deserializer_rejects_invalid_model(key, value):
    payload = {"version": 1, "wide": [0]*30, "narrow": [0]*30, key: value}
    with pytest.raises(ValueError):
        WriterModel.from_dict(payload)


def test_full_library_is_bounded_and_order_independent(monkeypatch):
    import wordplotter.writer_model as module

    neutral = glyph("H")
    monkeypatch.setattr(module, "glyph", lambda c: neutral)
    class CountingMap(dict):
        def __getitem__(self, key):
            reads.append(key)
            return super().__getitem__(key)
    chars = [chr(0x4e00+i) for i in range(7118)] + list("A0a")
    samples = CountingMap.fromkeys(chars, neutral)
    reads = []
    m = WriterModel.fit(samples)
    selected = list(reads)
    assert len(selected) == 99
    assert set("A0a") <= set(selected)
    assert min(ord(c) for c in selected if ord(c) >= 0x4e00) < 0x4e00+900
    assert max(map(ord, selected)) > 0x4e00+6200
    reads.clear()
    assert WriterModel.fit(CountingMap.fromkeys(reversed(chars), neutral)) == m
    assert selected == reads


def _ink(paths):
    # Independent quadrature and evaluation frame. Preserve aspect ratio and
    # give each unit of arc equal mass, independent of input sampling density.
    p = np.concatenate([s[:-1] for s in paths if len(s) > 1])
    d = np.concatenate([np.diff(s, axis=0) for s in paths if len(s) > 1])
    lengths = np.linalg.norm(d, axis=1)
    mask = lengths > 1e-9
    p, d, lengths = p[mask], d[mask], lengths[mask]
    ends = lengths.cumsum()
    t = (np.arange(400)+.5)*ends[-1]/400
    i = np.searchsorted(ends, t)
    u = d[i] / lengths[i, None]
    return p[i]+(t-ends[i]+lengths[i])[:, None]*u, u


def _metrics(paths, expected):
    a, u = _ink(paths)
    b, v = _ink(expected)
    def normalize(p):
        width = np.ptp(p, axis=0)
        return (p-p.min(axis=0)-width/2)/width.max()
    def distance(p, q):
        sq = np.sum((p[:, None, :]-q)**2, axis=2)
        return (np.sqrt(sq.min(axis=1)).mean() + np.sqrt(sq.min(axis=0)).mean())/2
    def distribution(u):
        theta = np.linspace(0., np.pi, 12, endpoint=False)
        kernels = (u @ np.stack((np.cos(theta), np.sin(theta))))**16
        return np.mean(kernels/kernels.sum(axis=1, keepdims=True), axis=0)
    def internal(p, u):
        frame = (p - p.min(axis=0)) / np.maximum(np.ptp(p, axis=0), .02)
        # Smooth axial selection of transverse bars. Conditional quantiles
        # compare whitespace and placement inside independently scaled boxes.
        out = []
        for axis in range(2):
            order = frame[:, axis].argsort()
            w = (.01 + u[order, 1-axis]**6).cumsum()
            out.extend(np.interp([.2,.35,.5,.65,.8], w/w[-1], frame[order, axis]))
        return np.array(out)
    return np.array([distance(a, b), distance(normalize(a), normalize(b)),
                     abs(internal(a, u)-internal(b, v)).mean(),
                     abs(distribution(u)-distribution(v)).sum()*.5])


def _affine(model):
    value = model.to_dict()
    for key in ("wide", "narrow"):
        value[key][4:8] = [0.]*4
        value[key][10:] = [0.]*20
    return WriterModel.from_dict(value)


def test_internal_spacing_generalizes_to_unseen_crossbars():
    def warp(x, y):
        return x, y + .105*np.sin(np.pi*y)**2
    samples = {c: _transform(c, warp) for c in "目王田工丰三"}
    model = WriterModel.fit(samples)
    baseline = _affine(model)
    score = []
    for c in "里日重":
        actual = _transform(c, warp)
        score.append([_metrics(m.render(c), actual)[2] for m in (baseline, model)])
    before, after = np.mean(score, axis=0)
    assert after < .85*before


def test_model_learns_bow_on_an_unseen_straight_stroke():
    # Controlled change of pen shape at fixed horizontal endpoints.
    def bowed(sign):
        observed = []
        for pen in glyph("="):
            a, b = pen
            observed.append(tuple((a[0] + t*(b[0]-a[0]), a[1]+sign*.08*4*t*(1-t))
                                  for t in np.linspace(0, 1, 26)))
        return WriterModel.fit({"=": observed}).render("-")[0]
    for sign in (-1, 1):
        p = bowed(sign)
        assert sign*(p[len(p)//2][1] - (p[0][1]+p[-1][1])/2) > .012


def test_chinese_only_transfers_tilt_to_latin_with_neutral_proportions():
    samples = {c: _transform(c, lambda x, y: (.2+.65*x, .24+.60*y-.18*x)) for c in "十土王"}
    model = WriterModel.fit(samples)
    bars = model.render("E")
    a, b = bars[-1][0], bars[-1][-1]
    assert -.17 < (b[1]-a[1])/(b[0]-a[0]) < -.035
    assert abs(b[0]-a[0] - (glyph("E")[-1][-1][0]-glyph("E")[-1][0][0])) < .002
    assert model.wide[:2] != (0., 0.)
    assert model.narrow[:4] == (0.,)*4


def test_small_marks_keep_bearing_and_size_under_large_scale_training():
    model = WriterModel.fit({c: _transform(c, lambda x,y: (.07+1.25*x, .01+1.22*y)) for c in "HEI"})
    for char in ".,·。":
        reference, drawn = _points(glyph(char)), _points(model.render(char))
        assert np.ptp(drawn, axis=0).max() <= 1.301*np.ptp(reference, axis=0).max()
        assert np.max(abs((drawn.max(0)+drawn.min(0))-(reference.max(0)+reference.min(0)))) < .12


def test_pen_endpoints_and_deviation_after_plotter_simplification(monkeypatch):
    import wordplotter.writer_model as module
    model = WriterModel.fit({c: _transform(c, lambda x,y: (.13+.78*x, .08+.82*y)) for c in "永日木"})
    chars = "月明木"
    output = [model.render(c) for c in chars]
    monkeypatch.setattr(module, "_simplify", lambda p, tolerance: p)
    for char, compact in zip(chars, output):
        smooth = model.render(char)
        assert sum(map(len, compact)) <= 3*sum(map(len, glyph(char)))
        assert sum(map(len, compact)) < sum(map(len, smooth)) / 3
        assert len(compact) == len(smooth)
        for dense, line in zip(smooth, compact):
            assert (dense[0], dense[-1]) == (line[0], line[-1])
            edges = np.diff(line, axis=0)
            rel = np.asarray(dense)[:,None,:] - line[:-1]
            t = (rel*edges).sum(axis=2) / np.maximum((edges**2).sum(axis=1), 1e-12)
            errors = np.linalg.norm(rel - np.clip(t, 0., 1.)[...,None]*edges, axis=2)
            assert errors.min(axis=1).max() <= .0018001


def test_original_writers():
    folder = os.environ.get("WORDPLOTTER_WRITER_EVAL_DIR")
    if not folder:
        pytest.skip("Set WORDPLOTTER_WRITER_EVAL_DIR to evaluate the original private samples.")
    from wordplotter.stroke_fonts import import_font
    files = sorted(Path(folder).glob("*.twfont"))
    sources = {}
    for file in files:
        font = import_font(file)
        if len(font.sample_glyphs) == 20:
            sources[font.name] = font.sample_glyphs
    assert len(sources) == 2
    assert len(set.intersection(*(set(s) for s in sources.values()))) == 20
    for name, samples in sorted(sources.items()):
        scores = []
        for c in sorted(samples):
            model = WriterModel.fit({k: v for k, v in samples.items() if k != c})
            scores.append([_metrics(paths, samples[c]) for paths in
                           (glyph(c), _affine(model).render(c), model.render(c))])
        neutral, affine, full = np.mean(scores, axis=0)
        print(name, "raw, aligned, internal, axial TV", "neutral", neutral, "affine", affine, "full", full)
        assert (full < neutral).all()
        assert full[2] < affine[2]


