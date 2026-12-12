"""Extract the symbolic composition table from the pinned Make Me a Hanzi dictionary."""

import argparse
from hashlib import sha1
import json
from pathlib import Path


DICTIONARY_BLOB = "55c9492d36590079e1e851f98b3c46bc8733f91e"
DESTINATION = Path(__file__).resolve().parents[1] / "wordplotter/data/hanzi_components/ink_ids.tsv"
# Audited whole enclosures with detached, literal interiors. A shared IDS
# operator alone does not establish this (四 attaches to the roof, for example).
DETACHED_ENCLOSURES = frozenset("国回因困囚")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dictionary", type=Path)
    parser.add_argument("--output", type=Path, default=DESTINATION)
    args = parser.parse_args()
    raw = args.dictionary.read_bytes()
    if sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest() != DICTIONARY_BLOB:
        parser.error("Expected the pinned dictionary.txt from SOURCES.md")
    entries = {}
    for line in raw.decode("utf-8").splitlines():
        row = json.loads(line)
        ids = row["decomposition"]
        if ids and (ids[0] in "⿰⿱⿲⿳" or
                    row["character"] in DETACHED_ENCLOSURES and ids.startswith("⿴囗")):
            entries[row["character"]] = ids
    with args.output.open("w", encoding="utf-8", newline="\n") as output:
        output.write(f"# Make Me a Hanzi, dictionary.txt, git blob {DICTIONARY_BLOB}\n")
        output.write("# Derived LGPL-3.0-or-later data. See SOURCES.md and accompanying license texts.\n")
        output.write("# character<TAB>literal IDS for juxtaposition and audited full enclosures\n")
        for char, ids in sorted(entries.items()):
            output.write(f"{char}\t{ids}\n")


if __name__ == "__main__":
    main()
