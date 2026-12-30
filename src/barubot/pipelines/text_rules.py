"""生成した文をプログラムで確かめる:X の重みつきの文字数、URL、メンション(T05 3.)。

文字数は X の公開している規則(twitter-text v3)に合わせる。
- 次の範囲の文字は1、それ以外は2:U+0000〜U+10FF、U+2000〜U+200D、U+2010〜U+201F、U+2032〜U+2037
- URL は長さによらず 23
- 絵文字は、つなぎ文字(ZWJ)や肌の色などでつながった1つの絵文字を 2 と数える
上限は 280。
"""

import re

MAX_WEIGHTED_LENGTH = 280
URL_WEIGHT = 23
LIGHT_RANGES = ((0x0000, 0x10FF), (0x2000, 0x200D), (0x2010, 0x201F), (0x2032, 0x2037))

URL = re.compile(
    r"(?:https?://|www\.)\S+"
    r"|(?<![\w@.])[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*"
    r"\.(?:com|net|org|jp|io|co|me|ly|gl|be|info|dev|app|xyz|tv|us|uk|to|link|site)\b(?:/\S*)?"
)
# @ と全角の @(U+FF20)
MENTION = re.compile("(?<![A-Za-z0-9_@\uff20])[@\uff20][A-Za-z0-9_]{1,15}")

ZWJ = 0x200D
VARIATION_SELECTORS = (0xFE0E, 0xFE0F)
KEYCAP = 0x20E3
SKIN_TONES = range(0x1F3FB, 0x1F400)
REGIONAL = range(0x1F1E6, 0x1F200)
TAGS = range(0xE0020, 0xE0080)


def _weight(char: str) -> int:
    code = ord(char)
    return 1 if any(low <= code <= high for low, high in LIGHT_RANGES) else 2


def _is_emoji_part(code: int) -> bool:
    return code >= 0x1F000 or 0x2600 <= code <= 0x27BF or 0x2300 <= code <= 0x23FF


def _clusters(text: str) -> list[str]:
    """絵文字のつながり(ZWJ、肌の色、異体字セレクタ、キーキャップ、国旗、タグ)を1つにまとめる。"""
    clusters: list[str] = []
    joined = False
    for char in text:
        code = ord(char)
        attach = clusters and (
            joined
            or code in (ZWJ, KEYCAP, *VARIATION_SELECTORS)
            or code in SKIN_TONES
            or code in TAGS
            or (code in REGIONAL and len(clusters[-1]) == 1 and ord(clusters[-1]) in REGIONAL)
        )
        if attach:
            clusters[-1] += char
        else:
            clusters.append(char)
        joined = code == ZWJ
    return clusters


def weighted_length(text: str) -> int:
    """X の重みつきの文字数。"""
    total = 0
    position = 0
    for match in URL.finditer(text):
        total += _plain_length(text[position : match.start()]) + URL_WEIGHT
        position = match.end()
    return total + _plain_length(text[position:])


def _plain_length(text: str) -> int:
    total = 0
    for cluster in _clusters(text):
        if len(cluster) > 1 or _is_emoji_part(ord(cluster)):
            total += 2
        else:
            total += _weight(cluster)
    return total


def text_problems(text: str) -> list[str]:
    """作り直しの理由になる問題(空、文字数超え、URL、メンション)。なければ空。"""
    problems: list[str] = []
    if not text.strip():
        problems.append("本文が空")
    length = weighted_length(text)
    if length > MAX_WEIGHTED_LENGTH:
        problems.append(f"文字数が上限を超えている({length}/{MAX_WEIGHTED_LENGTH})")
    if URL.search(text):
        problems.append("URL を書いている(URL は書かない)")
    if MENTION.search(text):
        problems.append("@ で始まる@名を書いている(メンションはしない)")
    return problems
