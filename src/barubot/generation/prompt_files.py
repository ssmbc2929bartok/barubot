"""AI への指示の文(`generation/prompts/*.txt`)を読む。"""

from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"


COMMON_RULES = "_common_rules"


def load_prompt(name: str) -> str:
    """`prompts/[name].txt` の中身。`{common_rules}` は `_common_rules.txt` に置き換える。

    JSON の例の波かっこを壊さないよう、format ではなく文字の置き換えで入れる。
    """
    text = (PROMPTS_DIR / f"{name}.txt").read_text(encoding="utf-8")
    if "{common_rules}" in text:
        rules = (PROMPTS_DIR / f"{COMMON_RULES}.txt").read_text(encoding="utf-8").strip()
        text = text.replace("{common_rules}", rules)
    return text
