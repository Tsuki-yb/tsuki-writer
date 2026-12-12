import pytest

from wordplotter.font import glyph
from wordplotter.handwriting_components import Component, ComponentLibrary, InkMatch, direct_components


def _bounds(strokes):
    xs, ys = zip(*(point for stroke in strokes for point in stroke))
    return min(xs), min(ys), max(xs), max(ys)


def _personalize(strokes):
    return tuple(tuple((.12 + .74 * x, .22 + .63 * y) for x, y in stroke) for stroke in strokes)


_JOINED_SUN = ((.18, .22), (.72, .21), (.74, .75), (.19, .75),
               (.18, .22), (.19, .46), (.71, .46))


def test_direct_memberships_are_named_ordered_and_bound_to_guide_geometry():
    guide = glyph("明")
    assert direct_components("明", guide) == (
        Component("日", (0, 1, 2, 3)), Component("月", (4, 5, 6, 7)),
    )
    assert direct_components("林", glyph("林")) == (
        Component("木", (0, 1, 2, 3)), Component("木", (4, 5, 6, 7)),
    )
    # Only the named first child of ⿱木⿰木木 has a direct label.
    assert direct_components("森", glyph("森")) == (Component("木", (0, 1, 2, 3)),)
    assert direct_components("非", glyph("非")) == ()
    assert direct_components("明", guide[::-1]) == ()
    assert direct_components("明", (guide[0][::-1], *guide[1:])) == ()
    assert direct_components("明", _personalize(guide)) == ()


def test_joined_whole_sample_places_one_pen_path_in_personalized_component_bounds():
    library = ComponentLibrary()
    library.add_sample("日", glyph("日"), (_JOINED_SUN,), [InkMatch(0, (0, 1, 2, 3))])

    guide = glyph("明")
    personalized = _personalize(guide)
    (placed,) = library.place("明", guide, personalized)
    assert placed.label == "日"
    assert placed.guide_indices == (0, 1, 2, 3)
    assert placed.guide_groups == ((0, 1, 2, 3),)
    assert placed.source_char == "日"
    assert placed.source_ink_indices == (0,)
    assert len(placed.ink) == 1 and len(placed.ink[0]) == len(_JOINED_SUN)
    assert _bounds(placed.ink) == pytest.approx(_bounds(personalized[:4]))
    # The path's turns and repeated point survive the affine fit.
    assert placed.ink[0][0] == placed.ink[0][4]
    assert library.place("明", guide, personalized[:-1]) == ()


def test_order_independent_standalone_sampling_preserves_opaque_pen_path():
    source = glyph("日")
    guide = glyph("明")
    library = ComponentLibrary()
    library.add_sample("日", source, (_JOINED_SUN,), ())
    (placed,) = library.place("明", guide, _personalize(guide))
    assert placed.label == "日"
    assert placed.guide_groups == ()
    assert placed.guide_indices == (0, 1, 2, 3)
    assert placed.source_ink_indices == (0,)
    assert len(placed.ink) == 1 and len(placed.ink[0]) == len(_JOINED_SUN)
    assert _bounds(placed.ink) == pytest.approx(_bounds(_personalize(guide[:4])))


def test_order_independent_coverage_needs_inner_ink_and_rejects_stray_marks():
    guide = glyph("明")
    for ink in ((_JOINED_SUN[:5],), (_JOINED_SUN, ((.4, .60), (.54, .60)))):
        library = ComponentLibrary()
        library.add_sample("日", glyph("日"), ink)
        assert library.place("明", guide, guide) == ()


def test_strict_person_component_in_big_can_supply_a_standalone_holdout():
    source = glyph("大")
    assert direct_components("大", source) == (
        Component("一", (0,)), Component("人", (1, 2)),
    )
    library = ComponentLibrary()
    ink = _personalize((source[0], source[1] + source[2]))
    library.add_sample("大", source, ink, [InkMatch(0, (0,)), InkMatch(1, (1, 2))])
    guide = glyph("人")
    (placed,) = library.place("人", guide, _personalize(guide))
    assert placed.label == "人"
    assert placed.source_char == "大"
    assert placed.source_ink_indices == (1,)
    assert placed.guide_groups == ((0, 1),)
    assert len(placed.ink) == 1
    assert _bounds(placed.ink) == pytest.approx(_bounds(_personalize(guide)))


def test_partial_matches_can_recover_a_named_part_without_borrowing_neighboring_ink():
    source = glyph("大")
    guide = glyph("人")
    library = ComponentLibrary()
    library.add_sample("大", source, _personalize(source), [InkMatch(0, (0,)), InkMatch(2, (2,))])
    (placed,) = library.place("人", guide, guide)
    assert placed.guide_groups == ()
    assert placed.source_ink_indices == (1, 2)
    assert len(placed.ink) == 2

    library = ComponentLibrary()
    library.add_sample("大", source, _personalize(source), [InkMatch(1, (0,)), InkMatch(2, (2,))])
    assert library.place("人", guide, guide) == ()


def test_named_partial_sample_transfers_only_its_complete_direct_component():
    library = ComponentLibrary()
    source = glyph("清")
    ink = _personalize(source)
    library.add_sample("清", source, ink, [InkMatch(i, (i,)) for i in range(3)])
    assert library.place("柯", glyph("柯"), glyph("柯")) == ()

    guide = glyph("河")
    (placed,) = library.place("河", guide, _personalize(guide))
    assert placed.label == "氵"
    assert placed.source_char == "清"
    assert placed.source_ink_indices == (0, 1, 2)
    assert placed.guide_groups == ((0,), (1,), (2,))
    assert _bounds(placed.ink) == pytest.approx(_bounds(_personalize(guide[:3])))


def test_interleaved_target_keeps_closing_order_and_rejects_a_join_across_components():
    guide = glyph("困")
    assert direct_components("困", guide) == (
        Component("囗", (0, 1, 6)), Component("木", (2, 3, 4, 5)),
    )
    source = glyph("囗")
    library = ComponentLibrary()
    library.add_sample("囗", source, (source[0], source[1] + source[2]),
                       [InkMatch(0, (0,)), InkMatch(1, (1, 2))])
    assert library.place("困", guide, guide) == ()

    library.add_sample("囗", source, source, [InkMatch(i, (i,)) for i in range(3)])
    (placed,) = library.place("困", guide, guide)
    assert placed.guide_indices == (0, 1, 6)
    assert placed.guide_groups == ((0,), (1,), (6,))
    assert _bounds(placed.ink) == pytest.approx(_bounds((guide[0], guide[1], guide[6])))
    library = ComponentLibrary()
    library.add_sample("囗", source, source)
    assert library.place("困", guide, guide) == ()


@pytest.mark.parametrize("matches", [
    [InkMatch(0, (0, 1, 2))],
    [InkMatch(0, (0, 1, 2, 3)), InkMatch(1, (3,))],
    [InkMatch(0, (0, 1)), InkMatch(0, (2, 3))],
    [InkMatch(0, (0, 2)), InkMatch(1, (1, 3))],
    [InkMatch(0, (2, 3)), InkMatch(1, (0, 1))],
])
def test_partial_conflicting_nonconsecutive_or_out_of_order_matches_are_rejected(matches):
    source = glyph("日")
    library = ComponentLibrary()
    wrong_ink = (((.1, .1), (.9, .9)),) * 4
    library.add_sample("日", source, wrong_ink, matches)
    guide = glyph("明")
    assert library.place("明", guide, guide) == ()


def test_match_spanning_source_components_cannot_be_reused_as_a_part():
    source = glyph("明")
    library = ComponentLibrary()
    library.add_sample("明", source, (sum(source[:5], ()),), [InkMatch(0, (0, 1, 2, 3, 4))])
    guide = glyph("晶")
    assert library.place("晶", guide, guide) == ()
