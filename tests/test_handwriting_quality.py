from pathlib import Path
import runpy

import pytest


ROOT = Path(__file__).resolve().parents[1]
QUALITY = runpy.run_path(str(ROOT / "tools/evaluate_handwriting.py"))
compare = QUALITY["compare"]


def test_shape_score_ignores_translation_and_uniform_scale():
    recorded = (((.1, .1), (.4, .1), (.4, .7)), ((.25, .4), (.55, .4)))
    transformed = tuple(tuple((.2 + .4*x, .3 + .4*y) for x, y in stroke) for stroke in recorded)

    result = compare(transformed, recorded)

    assert result["shape"] == pytest.approx(0, abs=1e-12)
    assert result["shape_f1"] == 1
    assert result["pen_endpoint_error"] == pytest.approx(0, abs=1e-12)
    assert result["raw"] > .05


def test_shape_score_keeps_aspect_ratio_and_flags_extra_ink():
    recorded = (((0., 0.), (1., 0.), (1., 1.)),)
    squashed = (((0., 0.), (.5, 0.), (.5, 1.)),)
    extra = (*recorded, ((0., 1.), (1., 1.)))

    assert compare(squashed, recorded)["shape"] > .1
    result = compare(extra, recorded)
    assert result["shape_extra"] > .3
    assert result["shape_missing"] == 0
    assert compare(recorded, extra)["shape_missing"] == pytest.approx(result["shape_extra"])


def test_pen_lifts_and_direction_have_separate_trace_metrics():
    recorded = (((0., 0.), (1., 1.)),)
    interrupted = (((0., 0.), (.5, .5)), ((.5, .5), (1., 1.)))
    reversed_path = (recorded[0][::-1],)

    result = compare(interrupted, recorded)
    assert result["shape"] == pytest.approx(0, abs=1e-12)
    assert result["stroke_delta"] == 1
    assert result["pen_endpoint_error"] > 0
    assert compare(reversed_path, recorded)["shape"] == pytest.approx(0, abs=1e-12)
    assert compare(reversed_path, recorded)["pen_endpoint_error"] > 1
    assert compare((((.2, .3),),), (((.4, .8),),))["shape"] == 0


def test_evaluation_holds_out_only_the_target_and_scores_only_recorded_ink(monkeypatch):
    trained = []
    recorded = (((.2, .2), (.8, .8)),)
    samples = dict.fromkeys("日木水", recorded)

    class Composer:
        def __init__(self, training):
            self.samples = dict(training)
            self.training = frozenset(training)
            trained.append(self.training)

        def compose(self, char):
            assert char not in self.training
            return recorded

        def synthesize(self, char):
            return self.compose(char), "assisted"

    monkeypatch.setattr(QUALITY["ink_composer"], "InkComposer", Composer)
    monkeypatch.setattr(QUALITY["handwriting_generation"], "PersonalComposer", Composer)
    cases = QUALITY["evaluate"](samples, ("日曰", "曰目"))

    assert [case.char for case in cases] == [*sorted(samples), "曰", "目"]
    assert trained == [frozenset(set(samples) - {char}) for char in sorted(samples) for _ in range(2)] + [
        frozenset(samples), frozenset(samples),
    ]
    for case in cases[:3]:
        assert case.scores["new"]["shape"] == pytest.approx(0)
        assert case.predictions["new"].origin == "generated"
    for case in cases[3:]:
        assert case.recorded is None and case.scores == {}
    assert QUALITY["_confusions"](cases, "日曰", "recorded") == []
    assert len(QUALITY["_confusions"](cases, "日曰", "standard_proxy")) == 6


def test_review_path_must_be_outside_the_checkout(tmp_path):
    metrics, html = QUALITY["_output_paths"](tmp_path)
    assert metrics == (tmp_path / "metrics.json").resolve()
    assert html == (tmp_path / "review.html").resolve()
    with pytest.raises(ValueError, match="outside the project checkout"):
        QUALITY["_output_paths"](ROOT / "build/windows")
