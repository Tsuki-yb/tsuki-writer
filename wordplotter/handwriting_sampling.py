"""Practice sets and local checkpoints for handwriting capture."""

from dataclasses import dataclass
from collections import defaultdict
import json
from pathlib import Path
from string import ascii_letters
from unicodedata import category

from PySide6.QtCore import QIODevice, QSaveFile

from .model import Strokes
from .ink_composer import InkComposer
from .stroke_fonts import GLYPH_SAMPLES, is_glyph_character


# Mix basic strokes with repeated radicals and characters that put those radicals
# in different positions. Each longer set keeps the earlier set as a warm-up.
_PRACTICE = tuple(dict.fromkeys(
    GLYPH_SAMPLES
    + "一二三十人口上下工土王田目手女子马力九也了之用"
    + "BDESbdegimn0123456789，。！？"
    + "明林休好河海湖清情请晴讲语诗时问间同周回园因困"
    + "春香字安家空思念志想忘我你他她从众森晶品炎北比"
    + "YZjqrstuy、：；（）"
    + "刀刃分切到前利别刘外多名各路足走赶起超还近远道"
    + ascii_letters + "[]+-=%"
    + "扌打找把推拉提拍持指排接摘报汽法没波消深流游洗"
    + "绿红线纸级细结给绍经练续纟丝门闻闪闭开关美着羊"
))
SAMPLE_GOALS = (len(GLYPH_SAMPLES), 80, 140, 220)
DRAFT_SUFFIX = ".twdraft"
_DRAFT_FORMAT = "tsuki-handwriting-draft"
_MAX_DRAFT_BYTES = 96 * 1024 * 1024


def practice_characters(goal: int) -> tuple[str, ...]:
    return _PRACTICE[:goal]


def document_practice_plan(samples: dict[str, Strokes], counts: dict[str, int]) -> tuple[str, ...]:
    """Promote standalone samples that can complete several missing document glyphs."""
    composer = InkComposer(samples)
    weights = {}
    related = defaultdict(list)
    for char, frequency in counts.items():
        missing = composer.missing_parts(char)
        if char in samples or not missing:
            continue
        weights[char] = frequency
        if len(missing) == 1:
            part = missing[0]
            # InkComposer needs an observed left/right slot for 阝. Its
            # standalone sample can only satisfy the literal document glyph.
            if part != char and part != "阝" and part not in samples and is_glyph_character(part):
                related[part].append(frequency)
    for part, demand in related.items():
        if len(demand) >= 2:
            weights[part] = weights.get(part, 0) + sum(demand)
    return tuple(sorted(weights, key=lambda char: -weights[char]))


@dataclass
class SamplingDraft:
    name: str
    samples: dict[str, Strokes]
    character: str
    strokes: Strokes
    notice: str
    advances: dict[str, float]
    goal: int
    document_mode: bool

    def save(self, path: Path):
        if path.suffix.casefold() != DRAFT_SUFFIX:
            raise ValueError("请使用 .twdraft 草稿扩展名。")
        payload = {"format": _DRAFT_FORMAT, "version": 1, **vars(self)}
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        if len(data) > _MAX_DRAFT_BYTES:
            raise ValueError("草稿大小超过 96 MiB。")
        file = QSaveFile(str(path))
        if not file.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError(file.errorString())
        if file.write(data) != len(data) or not file.commit():
            raise OSError(file.errorString())

    @classmethod
    def load(cls, path: Path):
        with path.open("rb") as file:
            data = file.read(_MAX_DRAFT_BYTES + 1)
        if len(data) > _MAX_DRAFT_BYTES:
            raise ValueError("草稿大小超过 96 MiB。")
        try:
            payload = json.loads(data)
        except (RecursionError, ValueError) as error:
            raise ValueError("无法读取手写采样草稿。") from error
        if (not isinstance(payload, dict) or payload.get("format") != _DRAFT_FORMAT
                or type(payload.get("version")) is not int or payload["version"] != 1):
            raise ValueError("需要月书手写采样草稿（.twdraft）。")
        name, notice = payload.get("name"), payload.get("notice")
        if (not isinstance(name, str) or len(name) > 80 or any(category(char) == "Cs" for char in name)
                or not isinstance(notice, str) or len(notice) > 32_768
                or any(category(char) == "Cs" for char in notice)):
            raise ValueError("草稿的名称或字库备注无效。")
        samples, advances = payload.get("samples"), payload.get("advances")
        if not isinstance(samples, dict) or len(samples) > 65_535 or not isinstance(advances, dict):
            raise ValueError("草稿的字样或字宽无效。")
        if any(not is_glyph_character(char) for char in samples):
            raise ValueError("草稿中有无效的采样字符。")
        samples = {char: _read_strokes(strokes) for char, strokes in samples.items()}
        if not all(samples.values()) or any(char not in samples or type(width) not in (float, int)
                                           or not 0 < width <= 1 for char, width in advances.items()):
            raise ValueError("草稿包含空字样或无效字宽。")
        char, goal, document_mode = (payload.get(key) for key in ("character", "goal", "document_mode"))
        if not is_glyph_character(char) or type(goal) is not int or goal not in SAMPLE_GOALS or type(document_mode) is not bool:
            raise ValueError("草稿的采样位置或目标无效。")
        return cls(name, samples, char, _read_strokes(payload.get("strokes")), notice, advances, goal, document_mode)


def _read_strokes(value) -> Strokes:
    if not isinstance(value, list) or any(not isinstance(stroke, list) or not stroke for stroke in value):
        raise ValueError("草稿包含无效笔画。")
    if sum(map(len, value)) > 32_767:
        raise ValueError("一个字的笔迹点数超过上限。")
    strokes = []
    for stroke in value:
        points = []
        for point in stroke:
            if (not isinstance(point, list) or len(point) != 2
                    or any(type(coordinate) not in (int, float) or not 0 <= coordinate <= 1 for coordinate in point)):
                raise ValueError("草稿笔迹点必须位于 0–1 的字格内。")
            points.append(tuple(point))
        strokes.append(tuple(points))
    return tuple(strokes)
