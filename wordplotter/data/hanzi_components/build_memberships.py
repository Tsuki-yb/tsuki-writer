"""Build the component table from local, pinned upstream files. See SOURCES.md."""

from argparse import ArgumentParser
from collections import Counter, defaultdict
import gzip
import json
from pathlib import Path
from unicodedata import name

from wordplotter.font import _dataset, glyph
from wordplotter.handwriting_components import _guide_fingerprint


# The pinned dictionary uses the original twelve IDS operators.
_ARITY = dict(zip("⿰⿱⿲⿳⿴⿵⿶⿷⿸⿹⿺⿻", (2, 2, 3, 3, 2, 2, 2, 2, 2, 2, 2, 2)))


def _leaves(ids: str) -> dict[tuple[int, ...], str]:
    """Read a complete IDS and map each terminal path to its exact label."""
    leaves = {}
    remaining = [()]
    for token in ids:
        if not remaining:
            return {}
        path = remaining.pop()
        if token in _ARITY:
            remaining.extend(path + (index,) for index in reversed(range(_ARITY[token])))
        elif name(token, "").startswith(("CJK ", "KANGXI RADICAL ")):
            leaves[path] = token
        else:
            return {}
    return leaves if not remaining else {}


def _direct_memberships(record: dict, stroke_count: int) -> tuple:
    leaves = _leaves(record["decomposition"])
    if not leaves or () in leaves or len(record["matches"]) != stroke_count:
        return ()
    groups = defaultdict(list)
    for index, match in enumerate(record["matches"]):
        if match is None:
            return ()
        path = tuple(match)
        if any(type(item) is not int for item in path) or path not in leaves:
            return ()
        groups[path].append(index)
    if groups.keys() != leaves.keys():
        return ()
    return tuple(
        (label, groups[path])
        for path, label in sorted(leaves.items())
        if len(path) == 1 and label != record["character"]
    )


def _rows(path: Path):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            yield json.loads(line)


def build(dictionary: Path, graphics: Path) -> tuple[dict, Counter]:
    bundled = _dataset()
    counts = Counter(bundled=len(bundled))
    aligned = {}
    for row in _rows(graphics):
        char, medians, strokes = row["character"], row["medians"], row["strokes"]
        if char in bundled:
            counts["shared"] += 1
            if medians == bundled[char] and len(medians) == len(strokes):
                aligned[char] = len(medians)
            else:
                counts["geometry_mismatch"] += 1
    counts["exact_ordered_geometry"] = len(aligned)

    members = {}
    for record in _rows(dictionary):
        char = record["character"]
        if char in aligned:
            groups = _direct_memberships(record, aligned[char])
            if groups:
                members[char] = groups
    labels = {label for groups in members.values() for label, indices in groups if len(indices) >= 2}
    fingerprints = {}
    for char in sorted(members.keys() | (labels & aligned.keys())):
        standard = glyph(char)
        if not standard or len(standard) != aligned[char]:
            raise ValueError(f"Unexpected bundled guide for {char!r}")
        fingerprints[char] = (_guide_fingerprint(standard), members.get(char, ()))
    counts["glyphs_with_direct_memberships"] = len(members)
    counts["direct_memberships"] = sum(map(len, members.values()))
    counts["fingerprinted_glyphs"] = len(fingerprints)
    return {
        "version": 1,
        "_notice": (
            "Modified Make Me a Hanzi dictionary metadata (LGPL-3.0-or-later). "
            "Direct IDS memberships extracted and checked against ordered graphics. "
            "See SOURCES.md, MAKEMEAHANZI-COPYING.txt, LGPL-3.0-and-Unicode.txt and GPL-3.0.txt."
        ),
        "glyphs": fingerprints,
    }, counts


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("dictionary", type=Path)
    parser.add_argument("graphics", type=Path)
    args = parser.parse_args()
    result, report = build(args.dictionary, args.graphics)
    target = Path(__file__).with_name("memberships.json.gz")
    payload = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    target.write_bytes(gzip.compress(payload, mtime=0))
    for key, value in report.items():
        print(f"{key}: {value}")
