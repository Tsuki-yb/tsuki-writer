# Hanzi component memberships

`ink_ids.tsv` contains 8,426 literal IDS entries from the pinned dictionary.
8,421 start with horizontal or vertical juxtaposition. Five describe full
enclosures (国、回、囚、因、困). The personal composer uses these symbols
to identify parts and gets the pen coordinates from the user's samples.
Rebuild the table with
`python tools/build_ink_ids.py path/to/dictionary.txt`. The builder verifies
the Git blob ID and takes only the character and decomposition fields.

### Original-ink full enclosures

国 and 回 can supply a measured frame when the writer left a clear roof,
two side walls, a detached interior and a separate final sealing stroke.
The recognizer inspects complete pen segments in bounding-box units.
Short seal fragments must share an endpoint with the seal. It copies
the opening and closing paths at their recorded coordinates and fits the
literal standalone 人、大 or 木 into the old interior's bounds for 囚、因
or 困. It preserves every sample point and pen lift. Existing whole-glyph
observations retain priority. Transferring the size of 玉 directly to 口
gave an oversized inner box in held-out 回, so 国 and 回 serve as frame
donors only in this rule.

With the project's 20 starter glyphs from `open-wenkai-stroke.psf`, v5
covered 19 of 6,748 held-out CJK characters in the font. The enclosure
rule adds three (22 covered). The original-em mean symmetric centerline
distances for 囚、因、困 are 0.007, 0.007 and 0.006. After independently
normalizing each glyph to a longest side of one, ink F1 at tolerance 0.04
is 0.408, 0.928 and 0.959 respectively. On the bundled Arphic-derived
medians, training on 国、人、大、木 gives F1 of 0.912, 0.854 and 0.942
for those held-out targets. The evaluation uses
`tools/evaluate_handwriting.py`'s `compare` function. The runtime composer
reads only the symbolic table and the supplied ink.
[Public WenKai plotter font](https://github.com/jiangmuran/penplot/tree/main/fonts)

### Direct component memberships

`memberships.json.gz` contains modified Make Me a Hanzi dictionary data from
Shaunak Kishore and contributors, derived from Unihan and CJKlib. The dictionary
and this derived table use LGPL-3.0-or-later. The license texts and the upstream
Unicode copyright and permission notice are included here.
[Pinned dictionary](https://github.com/skishore/makemeahanzi/blob/bddc96d41bef78427ed0e034e9f7e31d71fd1b92/dictionary.txt) ·
[Upstream COPYING](MAKEMEAHANZI-COPYING.txt) ·
[LGPL and Unicode notice](LGPL-3.0-and-Unicode.txt) ·
[GPL text](GPL-3.0.txt)

The ordered graphics medians used for validation are from the same upstream
revision. The project's existing Hanzi Writer Data 2.0.1 medians are in
`../hanzi.json.gz`. Both sources trace back to Arphic fonts. This table stores
guide fingerprints and stroke indices. The existing graphics license covers the
bundled medians.
[Pinned graphics](https://github.com/skishore/makemeahanzi/blob/bddc96d41bef78427ed0e034e9f7e31d71fd1b92/graphics.txt) ·
[Hanzi Writer Data](https://github.com/chanind/hanzi-writer-data) ·
[Arphic Public License](../ARPHICPL.TXT)

The builder requires the exact ordered median arrays from both graphic
sources to agree, including each stroke's point order. It parses each IDS
fully and requires every stroke to map to a valid terminal path and every
terminal path to have a stroke. It retains the literal labels of terminal
direct children, including repeated labels and interleaved groups. Transitive
children and anonymous subtrees are excluded. Fingerprints also cover aligned
standalone glyphs used as exact component labels.

The pinned comparison found identical ordered coordinates for 9,568 of 9,574
bundled glyphs. These six have matching stroke counts but different median
geometry and were excluded: 瑤 (U+7464), 袤 (U+88A4), 謠 (U+8B20), 遙 (U+9059),
颻 (U+98BB), and 黧 (U+9EE7). The table contains 17,755 direct memberships for
9,063 glyphs.

To rebuild from the pinned official `dictionary.txt` and `graphics.txt` in the
project root, run the following with their local paths.

```powershell
python -m wordplotter.data.hanzi_components.build_memberships path/to/dictionary.txt path/to/graphics.txt
```

| Upstream file | Git blob ID |
| --- | --- |
| `dictionary.txt` | `55c9492d36590079e1e851f98b3c46bc8733f91e` |
| `graphics.txt` | `ef25a9208f7c4daf942d6f12be0a0f85075d140a` |
