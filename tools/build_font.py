import gzip
import json
import shutil
import tarfile
from argparse import ArgumentParser
from pathlib import Path, PurePosixPath


NOTICE = (
    "2026-12-11: Tsuki Writer extracted the single-line medians from Hanzi Writer Data 2.0.1 "
    "and compressed them as a UTF-8 JSON file. See ARPHICPL.TXT for the Arphic Public License."
)


def write_medians(glyphs: dict, target: Path) -> None:
    medians = {"_notice": NOTICE, **glyphs}
    data = json.dumps(medians, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    target.write_bytes(gzip.compress(data, compresslevel=9, mtime=0))


def command(source: Path, license_file: Path, target: Path) -> None:
    glyphs = {}
    with tarfile.open(source, "r|gz") as archive:
        for entry in archive:
            member = PurePosixPath(entry.name)
            if not entry.isfile() or member.suffix != ".json" or len(member.stem) != 1 or entry.size > 200_000:
                continue
            with archive.extractfile(entry) as stream:
                glyphs[member.stem] = json.load(stream)["medians"]
    if len(glyphs) < 9_000:
        raise ValueError(f"Expected the complete Hanzi Writer dataset, got {len(glyphs)} glyphs")
    target.parent.mkdir(parents=True, exist_ok=True)
    write_medians(glyphs, target)
    shutil.copyfile(license_file, target.with_name("ARPHICPL.TXT"))
    print(f"Packed {len(glyphs)} glyphs into {target.name}.")


if __name__ == "__main__":
    parser = ArgumentParser(description="Extract the single-line medians from Hanzi Writer Data 2.0.1.")
    parser.add_argument("archive", type=Path, help="Hanzi Writer Data .tar.gz")
    parser.add_argument("license", type=Path, help="The original ARPHICPL.TXT")
    options = parser.parse_args()
    target = Path(__file__).resolve().parents[1] / "wordplotter" / "data" / "hanzi.json.gz"
    command(options.archive, options.license, target)
