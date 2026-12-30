"""話題の傾向の要約を作る(FR-13、設計書 5. 話題の傾向の要約)。"""

from collections.abc import Iterable
from pathlib import Path
from typing import Annotated, Protocol

from pydantic import Field

from barubot.generation.claude import TextGenerator
from barubot.generation.json_output import AiOutput, parse_json_output
from barubot.generation.tokens import estimate_tokens

PROMPT_PATH = Path(__file__).resolve().parent.parent / "generation" / "prompts" / "summary.txt"
MAX_INPUT_TOKENS = 50_000  # 読ませる過去投稿の合計の上限
MAX_OUTPUT_TOKENS = 8_000
SEPARATOR = "\n---\n"
ORDER_HEADING = "本人からの注文:"


class PastPostTextReader(Protocol):
    def iter_past_post_texts_newest_first(self) -> Iterable[str]: ...


class NoPastPostsError(Exception):
    """要約の材料になる過去投稿がない。"""


class SummaryOutput(AiOutput):
    """要約を作る AI の出力(1項目)。"""

    text: Annotated[str, Field(min_length=1)]


def collect_recent_texts(texts: Iterable[str], max_tokens: int = MAX_INPUT_TOKENS) -> list[str]:
    """新しい順の本文を、合計が `max_tokens` を超えない所まで集める。"""
    collected: list[str] = []
    total = 0
    for text in texts:
        tokens = estimate_tokens(text) + (estimate_tokens(SEPARATOR) if collected else 0)
        if total + tokens > max_tokens:
            break
        collected.append(text)
        total += tokens
    return collected


def build_system_prompt(order: str | None) -> str:
    prompt = PROMPT_PATH.read_text(encoding="utf-8").rstrip("\n")
    if order:
        prompt += f"\n\n{ORDER_HEADING}\n{order}"
    return prompt


def create_summary(order: str | None, reader: PastPostTextReader, generator: TextGenerator) -> str:
    """過去投稿から要約(Markdown)を作って返す。

    AI の呼び出しの失敗は GenerationCallError、出力の形の違いは GenerationOutputError。
    過去投稿が1件もないときは NoPastPostsError(AI は呼ばない)。
    """
    texts = collect_recent_texts(reader.iter_past_post_texts_newest_first())
    if not texts:
        raise NoPastPostsError("pastPosts に過去投稿がない(先に import-archive を打つ)")
    output = generator.generate(
        build_system_prompt(order), SEPARATOR.join(texts), MAX_OUTPUT_TOKENS
    )
    return parse_json_output(output, SummaryOutput).text
