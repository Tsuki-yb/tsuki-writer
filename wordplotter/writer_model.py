"""Learn an offline writer profile from unordered, unoriented y-down em polylines.

Version 1 contains two fixed-size coefficient vectors. Each fit observation is
one character, regardless of its sampling rate or number of pen lifts. Only
the bundled standard skeleton supplies topology, stroke phase and pen order.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import blake2s
from math import ceil
from unicodedata import category, east_asian_width

import numpy as np

from .font import glyph
from .handwriting_synthesis import _simplify
from .model import Strokes


# log width/height, x/y bearing, two interior harmonics per axis, two shears,
# axial stretch and chord-normal bow for four unoriented chord directions,
# eight conditional spacing weights, then two cross-section terms per axis.
_LIMIT = np.array([1.35, 1.35, .47, .47, .12, .06, .12, .06, .40, .40,
                   *([.28] * 4), *([.20] * 4), *([.32] * 8), *([.75, .45] * 2)])
_AXES = np.array([(1., 0.), (2 ** -.5, 2 ** -.5), (0., 1.), (-2 ** -.5, 2 ** -.5)])
_NORMALS = np.column_stack((-_AXES[:, 1], _AXES[:, 0]))
_QUANTILES = np.array([.15, .28, .4, .5, .6, .72, .85])
_BUDGET = {"wide": 96, "narrow": 48}


def _group(char):
    return "wide" if east_asian_width(char) in {"W", "F"} else "narrow"


def _candidates(samples, group):
    # Give common letters, digits and symbols their own strata. Across the CJK
    # repertoire sample all codepoint quantiles, including the end of the file.
    keys = sorted(c for c in samples if isinstance(c, str) and len(c) == 1
                  and not c.isspace() and _group(c) == group)
    strata = {}
    for i, char in enumerate(keys):
        if group == "wide":
            band = 8 * i // len(keys)
        else:
            band = (char.isascii(), char.isupper(), char.islower(), char.isdigit())
        strata.setdefault(band, []).append(char)
    for chars in strata.values():
        chars.sort(key=lambda c: blake2s(ord(c).to_bytes(4, "big"), digest_size=8).digest())
    buckets = list(strata.values())
    for row in range(min(max(map(len, buckets), default=0), 3 * _BUDGET[group])):
        for chars in buckets:
            if row < len(chars):
                yield chars[row]


def _clean(raw):
    if not isinstance(raw, (tuple, list)):
        return []
    paths = []
    for stroke in raw:
        if not isinstance(stroke, (tuple, list)) or len(stroke) < 2:
            continue
        try:
            points = np.asarray(stroke)
            if points.ndim != 2 or points.shape[1] != 2 or points.dtype.kind not in "fiu":
                continue
            if not ((points >= 0) & (points <= 1)).all():
                continue
            points = points.astype(float)
        except (TypeError, ValueError, OverflowError):
            continue
        points = points[np.r_[True, np.any(points[1:] != points[:-1], axis=1)]]
        if len(points) < 2:
            continue
        # An isolated mouse excursion has two long legs and close neighbours.
        # Do this simultaneously so reversing the trace makes the same decision.
        lengths = np.linalg.norm(np.diff(points, axis=0), axis=1)
        bridge = np.linalg.norm(points[2:] - points[:-2], axis=1)
        spike = np.minimum(lengths[1:], lengths[:-1]) > np.maximum(.045, 4 * bridge)
        points = points[np.r_[True, ~spike, True]]
        if np.ptp(points, axis=0).max() <= 1e-7:
            continue
        path = tuple(map(tuple, points))
        paths.append(min(path, path[::-1]))
    if not paths:
        return []
    # Short skeleton fragments carry evidence when connected. A cloud of
    # isolated clicks or tiny disconnected dashes cannot establish a frame.
    paths.sort()
    long = []
    cells = {}
    ends = []
    for index, path in enumerate(paths):
        pts = np.asarray(path)
        if np.ptp(pts, axis=0).max() >= .047:
            long.append(index)
        ends.append([tuple(int(v * 80) for v in p) for p in (path[0], path[-1])])
        for cell in ends[-1]:
            cells.setdefault(cell, []).append(index)
    valid = set(long)
    remaining = set(cells)
    while remaining:
        cell = remaining.pop()
        queue, component, members = [cell], [cell], set()
        while queue:
            x, y = queue.pop()
            for i in cells[x, y]:
                members.add(i)
                for other in ends[i]:
                    if other in remaining:
                        remaining.remove(other)
                        queue.append(other)
                        component.append(other)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    other = (x + dx, y + dy)
                    if other in remaining:
                        remaining.remove(other)
                        queue.append(other)
                        component.append(other)
        if members & valid or np.ptp(component, axis=0).max() >= 5:
            valid.update(members)
    return [np.asarray(paths[i]) for i in sorted(valid)]


def _rounded(points):
    """Trim each corner locally and connect its tangency points by a quadratic."""
    if len(points) <= 2:
        return points
    vertex = points[1:-1]
    prev, after = points[:-2] - vertex, points[2:] - vertex
    l0 = np.linalg.norm(prev, axis=1, keepdims=True)
    l1 = np.linalg.norm(after, axis=1, keepdims=True)
    radius = np.minimum(.035, .35 * np.minimum(l0, l1))
    a = radius * prev / np.maximum(l0, 1e-12)
    b = radius * after / np.maximum(l1, 1e-12)
    t = np.linspace(0., 1., 5)[None, :, None]
    arcs = vertex[:, None, :] + a[:, None, :] * (1 - t)**2 + b[:, None, :] * t**2
    return np.vstack((points[0], arcs.reshape(-1, 2), points[-1]))


def _guide(raw):
    paths = []
    for stroke in raw:
        points = _rounded(np.asarray(stroke, dtype=float))
        arc = np.r_[0., np.linalg.norm(np.diff(points, axis=0), axis=1).cumsum()]
        if arc[-1] < 1e-8:
            paths.append(np.repeat(points[:1], 2, axis=0))
            continue
        steps = np.linspace(0., arc[-1], max(9, ceil(arc[-1] / .018) + 1))
        paths.append(np.column_stack([np.interp(steps, arc, axis) for axis in points.T]))
    return paths


def _cloud(paths, count=240):
    """Equal arc-length mass quadrature, with a tangent at every location."""
    starts = np.concatenate([p[:-1] for p in paths])
    vec = np.concatenate([np.diff(p, axis=0) for p in paths])
    length = np.linalg.norm(vec, axis=1)
    good = length > 1e-10
    starts, vec, length = starts[good], vec[good], length[good]
    if not len(length):
        return None
    end = length.cumsum()
    step = (np.arange(count) + .5) * (end[-1] / count)
    index = np.searchsorted(end, step)
    unit = vec[index] / length[index, None]
    return starts[index] + (step - end[index] + length[index])[:, None] * unit, unit


def _frame(points):
    lo, hi = np.quantile(points, [.0125, .9875], axis=0)
    return (lo + hi) * .5, hi - lo


def _harmonics(t):
    z = np.pi * np.clip(t, 0., 1.)
    return np.column_stack((np.sin(z), np.sin(2 * z)))


def _layout(points, tangents):
    center, span = _frame(points)
    unit = (points-center)/np.maximum(span, .025) + .5
    bands, features = [], []
    for axis in range(2):
        # Ink crossing each axis locates vertical stems (x) and bars (y).
        index = unit[:, axis].argsort()
        weights = (.025 + tangents[index, 1-axis]**6).cumsum()
        q = np.interp(_QUANTILES, weights/weights[-1], unit[index, axis])
        bands.append(q)
        features.append([q.mean()-.5, q[-1]-q[0]-.70])
    return np.array(bands), np.clip(features, -.55, .55)


def _place(paths, frame, coeff):
    center, width = frame
    scale = np.exp(coeff[:2])
    origin = .5 + (center - .5) * scale + coeff[2:4]
    result = []
    for p in paths:
        d = p - center
        u = d / np.maximum(width, .12) + .5
        offset = np.column_stack([_harmonics(u[:, i]) @ coeff[4+i*2:6+i*2] for i in range(2)])
        if len(coeff) > 26:
            across = np.clip(u[:, ::-1] - .5, -.6, .6)
            offset += (across * (u-.5) * coeff[26::2]
                       + (across**2 - 1/12) * coeff[27::2])
        base = (d + width * offset) * scale
        result.append(origin + base + base[:, ::-1] * coeff[8:10])
    return result


def _moments(points, unit, mass):
    """Smooth ink and orientation histograms for one or a batch of shapes."""
    lo, hi = points.min(axis=1, keepdims=True), points.max(axis=1, keepdims=True)
    frame = (points-lo) / np.maximum(hi-lo, .035)
    mass = mass / mass.sum(axis=1, keepdims=True)
    angle = np.arange(12) * np.pi/12
    axial = (unit @ np.stack((np.cos(angle), np.sin(angle))))**16
    hist = (mass[..., None]*axial/axial.sum(axis=-1, keepdims=True).clip(1e-10)).sum(axis=1)
    blocks = [hist]
    for axis in range(2):
        # Smooth cumulative mass at five cuts inside the ink box. Transverse
        # ink locates stems/bars, total ink also sees open space and diagonals.
        z = frame[:, :, axis, None] - np.linspace(.14, .86, 5)
        left = .5 - .5*np.tanh(z/.10)
        transverse = mass*(.02 + unit[:, :, 1-axis]**6)
        transverse /= transverse.sum(axis=1, keepdims=True)
        blocks.extend(((transverse[..., None]*left).sum(axis=1),
                       .55*(mass[..., None]*left).sum(axis=1)))
        for cross in (.17, .5, .83):
            weight = mass * np.exp(-.5*((frame[:, :, 1-axis]-cross)/.18)**2)
            pos = frame[:, :, axis]
            blocks.append((.55*(weight*pos).sum(axis=1)/weight.sum(axis=1))[:,None])
    return np.concatenate(blocks, axis=1)


_FLEX = np.r_[4:8, 10:30]


def _effective(coeff, features):
    c = coeff.copy()
    c[4:8] += np.einsum("ij,ijk->ik", features, c[18:26].reshape(2,2,2)).ravel()
    c[4:8] = np.clip(c[4:8], -_LIMIT[4:8], _LIMIT[4:8])
    return c


def _equations(paths, frame, features, coeff, target):
    # Displacement derivatives for this guide only. Evaluate perturbed
    # geometries in one batch, preserving pen lifts in every measurement.
    c = _effective(coeff, features)
    placed = _place(paths, frame, c)
    center, span = frame
    points, derivatives, starts = [], [], []
    offset = 0
    for raw, path in zip(paths, placed):
        n = len(path)
        b = np.zeros((30, n, 2))
        u = (raw-center)/np.maximum(span, .12) + .5
        for axis in range(2):
            h = _harmonics(u[:, axis]).T
            cross = np.clip(u[:, 1-axis]-.5, -.6, .6)
            k = 4+2*axis
            b[k:k+2, :, axis] = h
            k = 18+4*axis
            b[k:k+4, :, axis] = (features[axis,:,None,None]*h).reshape(4,n)
            b[26+2*axis:28+2*axis, :, axis] = [cross*(u[:,axis]-.5), cross**2-1/12]
        b *= span*np.exp(c[:2])
        b += b[:,:,::-1]*c[8:10]
        pens = _pen_basis(path)
        b[10:18] = pens.transpose(1,0,2)
        points.append(path + np.einsum("ijk,j->ik", pens, c[10:18]))
        derivatives.append(b[_FLEX])
        starts.extend(range(offset, offset+n-1))
        offset += n
    p = np.concatenate(points)
    b = np.concatenate(derivatives, axis=1)
    batch = np.concatenate((p[None], p[None] + .02*b))
    a = batch[:, starts]
    delta = batch[:, np.asarray(starts)+1] - a
    mass = np.linalg.norm(delta, axis=-1)
    actual = _moments(a+.5*delta, delta/np.maximum(mass[..., None], 1e-10), mass)
    jac = (actual[1:]-actual[0])/.02
    diff = target-actual[0]
    # Huber weighting, and one vote per glyph regardless of its ink length.
    weighted = jac*np.minimum(1., .09/np.maximum(abs(diff), 1e-9))
    return weighted@jac.T, weighted@diff


def _slope(tangents, axis):
    main, cross = tangents[:, axis], tangents[:, 1-axis]
    mask = np.abs(main) > .88
    if mask.sum() < 12:
        return np.nan
    return np.median(cross[mask] / main[mask])


def _pen_basis(p):
    # Stroke topology/phase is evaluated on the neutral guide exclusively.
    # Eighth-power directional kernels blend across adjacent axial families.
    chord = p[-1] - p[0]
    length = np.linalg.norm(chord)
    arc = np.r_[0., np.linalg.norm(np.diff(p, axis=0), axis=1).cumsum()]
    phase = arc / max(arc[-1], 1e-9)
    weights = (_AXES @ (chord / max(length, 1e-9))) ** 8
    weights /= max(weights.sum(), 1e-9)
    # Suppress unreliable chord directions on nearly closed loops.
    weights *= min(1., length / max(.45 * arc[-1], .01))**2
    extension = (phase - .5)[:, None, None] * chord[None, None, :] * weights[None, :, None]
    bow = (4 * phase * (1-phase) * length)[:, None, None] * (weights[:, None] * _NORMALS)
    return np.concatenate((extension, bow), axis=1)


def _fit_pens(paths, ref):
    # Unordered bidirectional point registration with an axial tangent cost.
    # Eight ridge coefficients are shared across all pens. Reversed tangents
    # and fragmentation of the reference have no semantic significance.
    p = np.concatenate(paths)
    b = np.concatenate([_pen_basis(path) for path in paths])
    tangents = np.concatenate([np.gradient(path, axis=0) for path in paths])
    tangents /= np.maximum(np.linalg.norm(tangents, axis=1, keepdims=True), 1e-9)
    if len(p) > 280:
        i = np.linspace(0, len(p)-1, 280, dtype=int)
        p, b, tangents = p[i], b[i], tangents[i]
    r, v = ref
    cost = np.sum((p[:, None, :] - r)**2, axis=2) + .009 * (1 - (tangents @ v.T)**2)
    i = np.r_[np.arange(len(p)), cost.argmin(axis=0)]
    j = np.r_[cost.argmin(axis=1), np.arange(len(r))]
    residual = r[j] - p[i]
    weight = np.minimum(1., .035 / np.maximum(np.linalg.norm(residual, axis=1), 1e-9))
    # Exclude mismatches, and withhold coefficients for absent orientations.
    weight *= cost[i, j] < .018
    design = b[i].transpose(0, 2, 1).reshape(-1, 8)
    weighted = design.T * np.repeat(weight, 2)
    info = weighted @ design
    # Eliminate a nuisance translation before estimating bow. Otherwise a
    # frame fitted to a curved bar absorbs its mean deflection into the bearing.
    nuisance = np.tile(np.eye(2), (len(i), 1))
    coupling = weighted @ nuisance
    info -= coupling @ coupling.T / max(1., weight.sum())
    rhs = weighted @ residual.ravel() - coupling @ (weight @ residual) / max(1., weight.sum())
    fit = np.linalg.solve(info + np.eye(8)*.13, rhs)
    return np.where(info.diagonal() > .012, fit, np.nan)


def _observe(paths, ref, few):
    ink, direction = ref
    gp, tangent = _cloud(paths)
    fc, fw = _frame(gp)
    rc, rw = _frame(ink)
    coeff = np.zeros(18)
    active = (fw >= .085) & (rw >= .035)
    coeff[:2] = np.where(active, np.log(np.maximum(rw, .01) / np.maximum(fw, .01)), np.nan)
    scale = np.exp(np.nan_to_num(np.clip(coeff[:2], -_LIMIT[:2], _LIMIT[:2])))
    coeff[2:4] = rc - (.5 + (fc - .5) * scale)
    limit = _LIMIT[:18]
    placed = _place(paths, (fc, fw), np.nan_to_num(np.clip(coeff, -limit, limit)))
    _, oriented = _cloud(placed)
    for axis in range(2):
        coeff[9-axis] = _slope(direction, axis) - _slope(oriented, axis)
    if few:
        # With one or two examples use directly observable spacing, bow and
        # extension. There are too few identities to cross-fit a regression.
        placed = _place(paths, (fc, fw), np.nan_to_num(np.clip(coeff, -limit, limit)))
        expected, _ = _layout(*_cloud(placed))
        observed, _ = _layout(ink, direction)
        for axis in range(2):
            b = _harmonics(expected[axis])
            delta = np.clip(observed[axis] - expected[axis], -.2, .2)
            coeff[4+2*axis:6+2*axis] = (np.linalg.solve(b.T@b + np.eye(2)*.8, b.T@delta)
                                         if active[axis] else np.nan)
        placed = _place(paths, (fc, fw), np.nan_to_num(np.clip(coeff, -limit, limit)))
        coeff[10:] = _fit_pens(placed, ref)

    summary = _moments(ink[None], direction[None], np.ones((1,len(ink))))[0]
    return (np.clip(coeff, -limit, limit), _layout(gp, tangent)[1],
            (paths, (fc, fw), summary))


def _robust_mean(observations):
    result = []
    for col in np.asarray(observations).T:
        values = col[np.isfinite(col)]
        if not len(values):
            result.append(0.)
            continue
        # Robust glyph-balanced location, with a small zero-centred prior.
        middle = np.median(values)
        radius = max(.014, 1.7 * np.median(np.abs(values - middle)))
        result.append(float(np.round(np.clip(values, middle-radius, middle+radius).sum()
                                     / (len(values) + .35), 8)))
    return np.array(result)


def _pool(observations):
    values, features, records = zip(*observations)
    packed = np.r_[_robust_mean(values), np.zeros(12)]
    if len(records) >= 3:
        packed[_FLEX] = 0.
        info, rhs = [], []
        for (paths, frame, target), descriptor in zip(records, features):
            gram, score = _equations(paths, frame, descriptor, packed, target)
            info.append(gram)
            rhs.append(score)
        # Each family has to predict ink distribution on the other training
        # identities. A cross-fitted gain shrinks unreliable deformations.
        ridge = np.diag(.018*(len(records)+3) / _LIMIT[_FLEX]**2)
        total, scores = np.sum(info, axis=0)+ridge, np.sum(rhs, axis=0)
        groups = ((0,1,12,13,14,15), (2,3,16,17,18,19), (4,5,6,7),
                  (8,9,10,11), (20,21), (22,23))
        evidence = np.eye(len(groups))*.002
        response = np.full(len(groups), .0005)
        for gram, observation in zip(info, rhs):
            held = np.linalg.solve(total-gram, scores-observation)
            parts = np.zeros((len(groups), len(_FLEX)))
            for i, indices in enumerate(groups):
                parts[i, list(indices)] = held[list(indices)]
            evidence += parts@gram@parts.T
            response += parts@observation
        gain = np.zeros(len(groups))
        for _ in range(12):
            for i in range(len(groups)):
                gain[i] = np.clip(gain[i] + (response[i]-evidence[i]@gain)/evidence[i,i], 0., 1.)
        flex = np.linalg.solve(total, scores)
        for g, indices in zip(gain, groups):
            flex[list(indices)] *= g
        packed[_FLEX] = flex
    return tuple(np.clip(packed, -_LIMIT, _LIMIT).round(8).tolist())


@dataclass(frozen=True, slots=True)
class WriterModel:
    wide: tuple[float, ...]
    narrow: tuple[float, ...]

    @classmethod
    def fit(cls, samples: Mapping[str, Strokes]) -> WriterModel:
        if not isinstance(samples, Mapping):
            raise ValueError("参考样字需要按字符提供。")
        profiles = {}
        for group, budget in _BUDGET.items():
            selected = []
            for attempts, char in enumerate(_candidates(samples, group)):
                if attempts >= 3 * budget or len(selected) == budget:
                    break
                raw = glyph(char)
                if not raw:
                    continue
                paths = _clean(samples[char])
                if paths:
                    selected.append((raw, _cloud(paths)))
            if selected:
                profiles[group] = _pool([_observe(_guide(raw), cloud, len(selected) < 3)
                                         for raw, cloud in selected])
        if not profiles:
            raise ValueError("抽取的参考字缺少可用的连续墨线或标准骨架。")
        for missing in _BUDGET.keys() - profiles.keys():
            shared = np.zeros(len(_LIMIT))
            shared[8:10] = .45 * np.asarray(next(iter(profiles.values()))[8:10])
            profiles[missing] = tuple(shared.round(8).tolist())
        return cls(profiles["wide"], profiles["narrow"])

    def render(self, char: str) -> Strokes | None:
        if not isinstance(char, str) or len(char) != 1:
            return None
        raw = glyph(char)
        if not raw:
            return raw
        coeff = np.asarray(getattr(self, _group(char)))
        paths = _guide(raw)
        cloud = _cloud(paths)
        center = _frame(cloud[0]) if cloud is not None else (np.asarray(raw[0][0]), np.zeros(2))
        if cloud is not None:
            _, features = _layout(*cloud)
            coeff = _effective(coeff, features)
        mark = category(char)[0] in "PS"
        if mark:
            # A punctuation mark's side bearing and baseline carry meaning.
            # Scale about its own center and limit writer-induced drift.
            coeff[:2] = np.clip(coeff[:2], -.20, .20)
            coeff[2:4] = np.clip(coeff[2:4], -.03, .03) + (center[0]-.5)*(1-np.exp(coeff[:2]))
        shaped = []
        for path in _place(paths, center, coeff):
            path += np.einsum("ijk,j->ik", _pen_basis(path), coeff[10:18])
            shaped.append(_rounded(path))
        # Uniform fit and translation preserve tangents at the em boundary.
        points = np.concatenate(shaped)
        if mark:
            guide_size = np.ptp(np.concatenate(paths), axis=0).max()
            if 0. < guide_size <= .32:
                shrink = min(1., 1.3*guide_size/max(1e-9, np.ptp(points, axis=0).max()))
                anchor = (points.min(axis=0)+points.max(axis=0))*.5
                shaped = [anchor + (p-anchor)*shrink for p in shaped]
                points = np.concatenate(shaped)
        scale = max(1., np.ptp(points, axis=0).max())
        shift = np.maximum(-points.min(axis=0)/scale, np.minimum(0., 1.-points.max(axis=0)/scale))
        return tuple(_simplify(tuple(map(tuple, np.clip(p/scale + shift, 0., 1.).round(7).tolist())), .0018)
                     for p in shaped)

    def to_dict(self) -> dict:
        return {"version": 1, "wide": list(self.wide), "narrow": list(self.narrow)}

    @classmethod
    def from_dict(cls, value: dict) -> WriterModel:
        if (not isinstance(value, dict) or value.keys() != {"version", "wide", "narrow"}
                or type(value["version"]) is not int or value["version"] != 1):
            raise ValueError("无效的书写模型版本或字段。")
        groups = []
        for key in ("wide", "narrow"):
            v = value[key]
            if (not isinstance(v, list) or len(v) != len(_LIMIT)
                    or any(type(x) not in (int, float) or not -float(limit) <= x <= float(limit)
                           for x, limit in zip(v, _LIMIT))):
                raise ValueError("无效的书写模型系数。")
            groups.append(tuple(map(float, v)))
        return cls(*groups)


