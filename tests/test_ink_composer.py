from pathlib import Path

import pytest

from wordplotter.ink_composer import InkComposer


# One continuous pen with an interior return and a retraced point. Other
# shapes deliberately have different aspect, handedness, and pen counts.
LOOP = (((.16, .18), (.78, .14), (.82, .84), (.16, .80),
         (.16, .18), (.17, .48), (.73, .43)),)
HOOK = (((.12, .14), (.56, .17), (.61, .88), (.48, .79)),
        ((.17, .44), (.50, .42)))
BAR = (((.11, .48), (.39, .48), (.71, .48), (.89, .48)),)


def bounds(ink):
    xs, ys = zip(*(point for pen in ink for point in pen))
    return min(xs), min(ys), max(xs), max(ys)


def to_box(ink, left, top, right, bottom):
    x0, y0, x1, y1 = bounds(ink)
    return tuple(tuple((left + (right-left)*(x-x0)/(x1-x0),
                        top + (bottom-top)*(y-y0)/(y1-y0)) for x, y in pen) for pen in ink)


def assert_same_curve(source, output):
    """Point-order and affine invariants including repeated points and turns."""
    assert tuple(map(len, source)) == tuple(map(len, output))
    expected = to_box(source, *bounds(output))
    for original, result in zip(expected, output):
        for p, q in zip(original, result):
            assert q == pytest.approx(p)


def test_one_thin_pen_can_supply_two_or_three_complete_horizontal_strokes():
    for raw in (BAR, (((.12, .45), (.38, .43), (.47, .46), (.86, .49)),)):
        comp = InkComposer({"一": raw})
        assert comp.compose("一") == raw
        assert comp.donors("一") == ("一",)
        assert set(comp.candidates) == {"一", "二", "三"}
        for target, count in (("二", 2), ("三", 3)):
            strokes = comp.compose(target)
            assert len(strokes) == count
            assert comp.donors(target) == ("一",)
            assert comp.missing_parts(target) == ()
            assert [pen[0][1] for pen in strokes] == sorted(pen[0][1] for pen in strokes)
            for pen in strokes:
                assert len(pen) == len(raw[0])
                scale = (pen[-1][0]-pen[0][0]) / (raw[0][-1][0]-raw[0][0][0])
                for p, q in zip(raw[0], pen):
                    assert q[0]-pen[0][0] == pytest.approx(scale*(p[0]-raw[0][0][0]))
                    assert q[1]-pen[0][1] == pytest.approx(scale*(p[1]-raw[0][0][1]))
        upper, lower = comp.compose("二")
        assert upper[-1][0] - upper[0][0] < lower[-1][0] - lower[0][0]


@pytest.mark.parametrize(("target", "label", "copies"), [
    ("林", "木", 2), ("森", "木", 3), ("从", "人", 2),
    ("众", "人", 3), ("品", "口", 3), ("晶", "日", 3),
])
def test_repeated_components_keep_complete_joined_traces_and_fill_cell(target, label, copies):
    comp = InkComposer({label: LOOP})
    result = comp.compose(target)
    assert len(result) == copies
    assert comp.donors(target) == (label,)
    assert target in comp.candidates
    for pen in result:
        assert_same_curve(LOOP, (pen,))
        assert pen[0] == pen[4]
    x0, y0, x1, y1 = bounds(result)
    assert x1-x0 >= .62 and y1-y0 >= .49
    if copies == 2:
        assert bounds((result[0],))[2] < bounds((result[1],))[0]
    else:
        assert bounds((result[0],))[3] < bounds(result[1:])[1]
        assert bounds((result[1],))[2] < bounds((result[2],))[0]


def test_nested_anonymous_group_uses_intact_named_donor_even_when_its_seam_is_crossed():
    # The pen crosses the centre of 林. It cannot be harvested as two 木.
    raw = {"木": HOOK, "林": LOOP}
    comp = InkComposer(raw)
    forest = comp.compose("森")
    assert comp.donors("森") == ("木", "林")
    assert_same_curve(HOOK, forest[:2])
    assert_same_curve(LOOP, forest[2:])


def test_segmenting_nested_three_bar_sample_retains_original_pen_order():
    top = ((.28, .24), (.67, .23))
    middle = ((.32, .41), (.60, .42))
    bottom = ((.10, .72), (.87, .73))
    comp = InkComposer({"三": (bottom, top, middle)})
    assert comp.donors("二") == ("三",)
    lower, upper = comp.compose("二")
    assert lower[0][1] > upper[0][1]
    assert lower[-1][1] - lower[0][1] > 0


def test_two_original_writers_keep_different_slant_and_joins_in_novel_glyph():
    reversed_hook = tuple(tuple((1-x, y) for x, y in pen) for pen in HOOK)
    first = InkComposer({"日": LOOP, "月": HOOK}).compose("明")
    second = InkComposer({"日": reversed_hook, "月": HOOK}).compose("明")
    assert_same_curve(LOOP, first[:1])
    assert_same_curve(reversed_hook, second[:2])
    assert len(first) + 1 == len(second)
    assert first[0][1][0] > first[0][0][0]
    assert second[0][1][0] < second[0][0][0]


def test_only_exact_labels_and_all_required_parts_can_supply_a_target():
    comp = InkComposer({"水": LOOP, "心": HOOK, "青": LOOP, "中": LOOP, "门": HOOK, "口": LOOP})
    assert comp.compose("忠")
    assert comp.donors("忠") == ("中", "心")
    for char, missing in (("清", ("氵",)), ("情", ("忄",)), ("问", ("问",)),
                          ("品外", ()), ("𠀀", ("𠀀",)), ("A", ("A",))):
        assert comp.compose(char) is None and comp.donors(char) == ()
        assert comp.missing_parts(char) == missing
        assert char not in comp.candidates
    assert InkComposer({}).missing_parts("晴") == ("日", "青")
    assert InkComposer({}).missing_parts("品") == ("口",)


def test_position_specific_ears_and_same_role_preference():
    left = to_box(HOOK, .12, .18, .36, .82)
    right = to_box(LOOP, .44, .24, .86, .78)
    samples = {"阳": left + right, "阝": LOOP, "月": HOOK, "又": LOOP}
    comp = InkComposer(samples)
    assert comp.donors("阴") == ("阳", "月")
    assert_same_curve(left, comp.compose("阴")[:2])
    assert comp.compose("邓") is None
    assert comp.missing_parts("邓") == ("阝",)
    comp = InkComposer({"邓": left + right, "阝": LOOP, "月": HOOK, "者": LOOP})
    assert comp.donors("都") == ("者", "邓")
    assert comp.compose("阴") is None


@pytest.mark.parametrize("groups", [
    # Joined path runs from left to right.
    ((((.1, .2), (.23, .8), (.79, .68)),),),
    # Two pen projections overlap even though their starting points are ordered.
    (to_box(LOOP, .1, .1, .64, .8), to_box(HOOK, .43, .2, .90, .77)),
    # Two plausible internal seams for a binary IDS.
    (to_box(LOOP, .1, .1, .24, .8), to_box(LOOP, .35, .1, .50, .8),
     to_box(LOOP, .65, .1, .89, .8)),
])
def test_rejects_crossing_or_ambiguous_segmentation(groups):
    original = tuple(pen for group in groups for pen in group)
    comp = InkComposer({"河": original, "青": HOOK})
    assert comp.compose("河") == original
    assert comp.compose("清") is None
    assert comp.missing_parts("清") == ("氵",)


def test_learns_writer_slot_proportions_gaps_offsets_and_preserves_harvested_aspect():
    measured = []
    for left_end, right_start in ((.27, .39), (.47, .65)):
        left = to_box(HOOK, .10, .31, left_end, .75)
        right = to_box(LOOP, right_start, .12, .90, .88)
        # 河 and 晴 establish the exact left 氵 and right 青 in this style.
        # Change pen order across groups; retain the order *inside* each group.
        comp = InkComposer({"河": (right[0], *left), "晴": (*right, *left), "氵": LOOP})
        result = comp.compose("清")
        assert comp.donors("清") == ("河", "晴")
        assert_same_curve(left, result[:2])
        assert_same_curve(right, result[2:])
        assert bounds(result[:2]) == pytest.approx(bounds(left))
        assert bounds(result[2:]) == pytest.approx(bounds(right))
        measured.append(bounds(result[2:])[0] - bounds(result[:2])[2])
    assert measured == pytest.approx([.12, .18])


@pytest.mark.parametrize(("target", "label"), [("晶", "日"), ("森", "木"), ("品", "口")])
def test_unrelated_shallow_top_in_wen_cannot_set_three_component_tiers(target, label):
    # The sole observed vertical split has a narrow frame and a shallow 亠.
    # The other samples establish the writer's normal cell size.
    cap = to_box(HOOK, .46, .15, .54, .25)
    body = to_box(LOOP, .38, .35, .62, .85)
    samples = {label: LOOP, "月": LOOP}
    baseline = InkComposer(samples).compose(target)
    result = InkComposer(samples | {"文": cap + body}).compose(target)
    assert result == baseline
    upper = bounds(result[:1])
    lower = bounds(result[1:])
    width_ratio = (upper[2] - upper[0]) / (lower[2] - lower[0])
    height_ratio = (upper[3] - upper[1]) / (lower[3] - lower[1])
    assert .40 <= width_ratio <= .66
    assert .80 <= height_ratio <= 1.25
    assert upper[3] < lower[1]


def test_same_top_operand_retains_its_observed_shallow_proportions():
    top_wood = to_box(HOOK, .24, .12, .69, .24)
    mouth = to_box(LOOP, .15, .35, .82, .86)
    comp = InkComposer({"杏": top_wood + mouth, "木": LOOP})
    assert comp.donors("森") == ("杏", "木")
    top = comp.compose("森")[:len(top_wood)]
    assert bounds(top) == pytest.approx(bounds(top_wood))
    assert_same_curve(top_wood, top)


def test_recurses_through_named_compound_with_provenance_in_ids_order():
    samples = {"氵": HOOK, "古": LOOP, "⺼": HOOK}
    comp = InkComposer(samples)
    assert comp.donors("湖") == ("氵", "古", "⺼")
    assert len(comp.compose("湖")) == 5
    del samples["⺼"]
    comp = InkComposer(samples)
    assert comp.compose("湖") is None
    assert comp.missing_parts("湖") == ("⺼",)


def test_ignores_invalid_ink_and_snapshots_input():
    samples = {"日": LOOP, "月": (((float("nan"), .5),),), "木": ((),)}
    comp = InkComposer(samples)
    samples["月"] = HOOK
    assert comp.candidates == tuple(sorted(comp.candidates))
    assert "明" not in comp.candidates
    assert comp.donors("明") == ()
    assert comp.missing_parts("明") == ("月",)
    dots = InkComposer({"一": (((.5, .5),),)})
    assert dots.compose("二") is None


# Write the roof/right wall first and the left wall second. The closing
# stroke also runs right-to-left. These are observations, not a stroke order.
OPEN = (((.13, .17), (.89, .12), (.84, .85)), ((.14, .14), (.12, .88)))
CORE = to_box(HOOK, .32, .33, .69, .64)
SEAL = (((.85, .87), (.84, .87)), ((.84, .87), (.47, .88), (.12, .88)),
        ((.12, .88), (.125, .88)))


@pytest.mark.parametrize("donor", "国回")
def test_frame_and_lifts_survive_an_interior_replacement(donor):
    original = OPEN + CORE + SEAL
    inside = (HOOK[1], *LOOP, HOOK[0])
    comp = InkComposer({donor: original, "木": inside})
    result = comp.compose("困")
    assert comp.compose(donor) == original
    assert comp.donors("困") == (donor, "木")
    assert comp.missing_parts("困") == ()
    assert "困" in comp.candidates
    assert result[:len(OPEN)] == OPEN and result[-len(SEAL):] == SEAL
    replacement = result[len(OPEN):-len(SEAL)]
    assert_same_curve(inside, replacement)
    left, top, right, bottom = bounds(replacement)
    assert .32-1e-8 <= left < right <= .69+1e-8
    assert .33-1e-8 <= top < bottom <= .64+1e-8


@pytest.mark.parametrize("original", [
    OPEN + (CORE[0] + SEAL[1],),              # join into the seal
    (OPEN[0] + CORE[0], OPEN[1], CORE[1]) + SEAL,  # join into the opening
    (OPEN[0], CORE[0], OPEN[1], CORE[1]) + SEAL,   # interleaved lifts
    OPEN + SEAL + CORE,                       # interior after the seal
    OPEN + CORE,                              # no independent closing path
    (OPEN[0],) + CORE + SEAL,                 # no left wall
    OPEN + (((.12, .14), (.86, .77)),) + CORE + SEAL,  # segment crosses slot
    OPEN + (SEAL[1],) + CORE + SEAL,          # already closed
    OPEN + CORE + (SEAL[1], ((.63, .80),)),  # detached trailing dot
    OPEN + CORE + (((.24, .67), (.78, .67)),),  # interior bar above wall ends
])
def test_ambiguous_enclosure_is_only_available_as_the_original(original):
    comp = InkComposer({"国": original, "木": HOOK})
    assert comp.compose("国") == original
    assert comp.compose("困") is None
    assert comp.missing_parts("困") == ("困",)
    assert comp.donors("困") == () and "困" not in comp.candidates


def test_enclosure_requires_literal_donors_and_a_two_dimensional_interior():
    original = OPEN + CORE + SEAL
    for donor in "日囗口":
        assert InkComposer({donor: original, "人": HOOK}).compose("囚") is None
    comp = InkComposer({"回": original, "入": HOOK, "儿": HOOK, "大": BAR})
    assert comp.compose("囚") is None and comp.missing_parts("囚") == ("人",)
    assert comp.compose("四") is None  # its interior attaches to the roof
    assert comp.compose("因") is None and comp.missing_parts("因") == ("因",)
    assert comp.compose("囗") is None
    # Directly transferring a 玉-sized slot to 口 (or vice versa) does not
    # establish a reliable nested-box size in public-font holdouts.
    assert InkComposer({"回": original, "玉": LOOP}).compose("国") is None
    assert InkComposer({"国": original, "口": LOOP}).compose("回") is None


def test_bundled_arphic_small_sample_enclosure_holdout():
    from tools.evaluate_handwriting import compare
    from wordplotter.font import glyph

    comp = InkComposer({char: glyph(char) for char in "国人大木"})
    for target, child in zip("囚因困", "人大木"):
        assert comp.donors(target) == ("国", child)
        assert compare(comp.compose(target), glyph(target))["shape_f1"] > .84


def test_wenkai_enclosure_small_sample_holdout():
    path = Path(__file__).resolve().parents[1] / "build/windows/open-wenkai-stroke.psf"
    if not path.exists():
        pytest.skip("optional public WenKai PSF fixture")
    from tools.evaluate_handwriting import compare
    from wordplotter.stroke_fonts import GLYPH_SAMPLES, import_font

    glyphs = import_font(path).glyphs
    starter = InkComposer({c: glyphs[c] for c in GLYPH_SAMPLES})
    for char, source in zip("囚因困", "人大木"):
        assert char not in GLYPH_SAMPLES
        assert starter.donors(char) == ("国", source)
        result = starter.compose(char)
        assert result[:3] == glyphs["国"][:3] and result[-3:] == glyphs["国"][-3:]
        assert_same_curve(glyphs[source], result[3:-3])
        scores = compare(result, glyphs[char])
        assert scores["raw"] < .012
        if char in "因困":
            assert scores["shape_f1"] > .90
    # Independent holdout using 回 alone for the frame, including its
    # short final pen. No 国 or detached 口 is available in training.
    from_hui = InkComposer({c: glyphs[c] for c in "回木"})
    result = from_hui.compose("困")
    assert from_hui.donors("困") == ("回", "木")
    assert result[:3] == glyphs["回"][:3] and result[-2:] == glyphs["回"][-2:]
    assert_same_curve(glyphs["木"], result[3:-2])
    assert compare(result, glyphs["困"])["shape_f1"] > .70


def test_wenkai_training_inventory_and_disjoint_character_holdout():
    path = Path(__file__).resolve().parents[1] / "build/windows/open-wenkai-stroke.psf"
    if not path.exists():
        pytest.skip("optional public WenKai PSF fixture")
    from wordplotter.stroke_fonts import GLYPH_SAMPLES, import_font

    glyphs = import_font(path).glyphs
    starter = InkComposer({c: glyphs[c] for c in GLYPH_SAMPLES})
    assert set("林森从众忠") <= set(starter.candidates) - set(GLYPH_SAMPLES)
    for char in "林森从众忠":
        box = bounds(starter.compose(char))
        assert box[2]-box[0] > .45 and box[3]-box[1] > .38
    cjk = {c: ink for c, ink in glyphs.items() if 0x4E00 <= ord(c) <= 0x9FFF}
    training = {c: ink for c, ink in cjk.items() if ord(c) % 5}
    held_out = cjk.keys() - training.keys()
    comp = InkComposer(training)
    covered = set(comp.candidates) & held_out
    assert len(covered) > .65 * len(held_out)
    for char in covered:
        assert comp.compose(char)
        assert set(comp.donors(char)) <= training.keys() and comp.donors(char)
        assert comp.missing_parts(char) == ()
