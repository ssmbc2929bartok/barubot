"""生成の流れ:雑談投稿・呼ぶ回、返信、謝罪、訳(T05)。

X への投稿や Firestore の記録・停止の判断はしない。「何を投稿・返信するか」を決めて返す。
AI の出力が決めた JSON の形でないときは、生成の失敗(GenerationError)が上に伝わる。
"""

import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from barubot.generation.claude import TextGenerator
from barubot.generation.json_output import ReplyOutput, TextOutput, parse_json_output
from barubot.generation.prompt_files import load_prompt
from barubot.pipelines.checking import check_text
from barubot.pipelines.generation_data import GenerationData, Summary, usable_summary
from barubot.pipelines.materials import (
    MaterialContext,
    MaterialStore,
    select_post_materials,
    select_reply_materials,
)
from barubot.pipelines.prompt_builder import (
    failures_section,
    format_conversation,
    ng_section,
    render_materials,
    rules_section,
)
from barubot.pipelines.text_rules import MAX_WEIGHTED_LENGTH, text_problems, weighted_length
from barubot.retrieval.embedder import Embedder
from barubot.retrieval.vector_search import VectorSearch
from barubot.storage.config import Config
from barubot.storage.data_files import FixedText

GENERATE_TOKENS = 1_000
JAPANESE = "ja"

ReplyEnding = Literal["normal", "fixedNg", "ngCommon", "aizuchi"]


class FixedTextMissingError(Exception):
    """相槌・NG話題の共通の文面・決まった謝罪のうち、有効なものが1件もない(設定の誤り)。"""


@dataclass(frozen=True)
class GenerationDeps:
    generator: TextGenerator
    embedder: Embedder
    search: VectorSearch
    store: MaterialStore
    data: GenerationData
    config: Config
    rng: random.Random
    now: Callable[[], datetime]

    def material_context(self) -> MaterialContext:
        return MaterialContext(
            data=self.data,
            store=self.store,
            embedder=self.embedder,
            search=self.search,
            config=self.config.material,
            latest_count=self.config.latest_posts.max_count,
            rng=self.rng,
            now=self.now(),
        )


class PostResult(BaseModel):
    text: str | None  # None なら投稿しない(作り直しを使い切った)
    is_call: bool
    summary_attached: bool
    attempts: int
    failure_reasons: list[str]


class ReplyResult(BaseModel):
    text: str
    ending: ReplyEnding
    language: str
    is_hint: bool
    is_serious_stop: bool
    is_stop_request: bool
    stop_target: Literal["ngTopic", "rule", "unknown"]
    matched_ng_topic_id: str | None
    attempts: int
    failure_reasons: list[str]


class ApologyResult(BaseModel):
    text: str
    from_fixed: bool  # 作り直しを使い切って、決まった謝罪の文面を使った
    attempts: int


@dataclass(frozen=True)
class _Verdict:
    passed: bool
    reason: str
    touched_ng: bool  # NG話題か X ルール違反に触れた


def _verdict(deps: GenerationDeps, text: str, context: str | None, prefix: str = "") -> _Verdict:
    problems = text_problems(text)
    length = weighted_length(prefix + text)
    if prefix and length > MAX_WEIGHTED_LENGTH and not any("文字数" in p for p in problems):
        problems.append(
            f"文字数が上限を超えている(先頭のメンションを含めて {length}/{MAX_WEIGHTED_LENGTH})"
        )
    if problems:
        return _Verdict(False, "、".join(problems), False)
    result = check_text(
        deps.generator,
        text,
        context=context,
        ng_topics=deps.data.enabled_ng_topics,
        bad_examples=deps.data.bad_examples,
        max_tokens=deps.config.bad_example_check.max_tokens,
    )
    touched = "ngTopic" in result.kind or "xRule" in result.kind
    return _Verdict(result.passed, result.reason or "検査に通らなかった", touched)


def pick_fixed(texts: Sequence[FixedText], rng: random.Random, kind: str) -> str:
    enabled = [text.text for text in texts if text.enabled]
    if not enabled:
        raise FixedTextMissingError(f"{kind} の有効な文面が1件もない")
    return rng.choice(enabled)


def translate(generator: TextGenerator, text: str, language: str) -> str:
    """決まった文面を相手の言語に訳す(日本語ならそのまま)。訳文は検査しない。"""
    if language == JAPANESE:
        return text
    user = f"# 訳す言語(言語コード)\n{language}\n\n# 訳す文\n{text}\n"
    output = generator.generate(load_prompt("translate"), user, GENERATE_TOKENS)
    return parse_json_output(output, TextOutput).text


def decide_attach_summary(rate: float, rng: random.Random) -> bool:
    """雑談投稿で要約を添えるか(呼び出し側が `settings/runtime` の確率で決める)。"""
    return rng.random() < rate


# --- 雑談投稿・呼ぶ回 ---


def create_post(
    deps: GenerationDeps,
    *,
    call: bool,
    attach_summary: bool,
    summary: Summary | None,
    prefix: str = "",
) -> PostResult:
    """雑談投稿(呼ぶ回なら本アカウントを呼ぶ投稿)。使い切ったら投稿しない。

    `prefix`(呼ぶ回のメンション)は、プログラムが本文の先頭に足す。文字数は足したあとで数え、
    返す文にも含める。メンションの禁止は AI の書いた本文だけに当てる。
    """
    summary_text = None if call else usable_summary(summary) if attach_summary else None
    materials = select_post_materials(deps.material_context(), summary_text)
    system = load_prompt("call" if call else "post")
    base = render_materials(materials, "post")
    if call:
        base += f"\n# 呼び名\n{deps.config.call.name}\n"
    failures: list[tuple[str, str]] = []
    attempts = deps.config.regenerate.max_retries + 1
    for attempt in range(1, attempts + 1):
        output = deps.generator.generate(system, base + failures_section(failures), GENERATE_TOKENS)
        text = parse_json_output(output, TextOutput).text.strip()
        verdict = _verdict(deps, text, None, prefix)
        if verdict.passed:
            return PostResult(
                text=prefix + text,
                is_call=call,
                summary_attached=summary_text is not None,
                attempts=attempt,
                failure_reasons=[reason for _, reason in failures],
            )
        failures.append((text, verdict.reason))
    return PostResult(
        text=None,
        is_call=call,
        summary_attached=summary_text is not None,
        attempts=attempts,
        failure_reasons=[reason for _, reason in failures],
    )


# --- 返信 ---


def create_reply(
    deps: GenerationDeps,
    partner_text: str,
    reply_target_text: str | None,
    summary: Summary | None,
) -> ReplyResult:
    """返信する文と、どの終わり方か、AI の判定を返す。"""
    conversation = format_conversation(partner_text, reply_target_text)
    materials = select_reply_materials(
        deps.material_context(), partner_text, usable_summary(summary), conversation
    )
    system = load_prompt("reply")
    base = render_materials(materials, "reply")
    fixed_topics = {
        topic.id: topic.behavior.text
        for topic in deps.data.enabled_ng_topics
        if topic.behavior.type == "fixed" and topic.behavior.text
    }
    first: ReplyOutput | None = None
    failures: list[tuple[str, str]] = []
    touched_ng = False
    attempts = deps.config.regenerate.max_retries + 1

    def result(text: str, ending: ReplyEnding, attempt: int) -> ReplyResult:
        assert first is not None
        return ReplyResult(
            text=text,
            ending=ending,
            language=first.language,
            is_hint=first.is_hint,
            is_serious_stop=first.is_serious_stop,
            is_stop_request=first.is_stop_request,
            stop_target=first.stop_target,
            matched_ng_topic_id=first.matched_ng_topic_id,
            attempts=attempt,
            failure_reasons=[reason for _, reason in failures],
        )

    for attempt in range(1, attempts + 1):
        raw = deps.generator.generate(system, base + failures_section(failures), GENERATE_TOKENS)
        output = parse_json_output(raw, ReplyOutput)
        if first is None:
            first = output  # 判定は最初に形が正しく返ってきた回の値を使う
        fixed = fixed_topics.get(output.matched_ng_topic_id or "")
        if fixed is not None:
            # 決まった文面の NG話題:AI の文は使わず、文面をそのまま返す(検査しない)
            return result(translate(deps.generator, fixed, first.language), "fixedNg", attempt)
        text = output.text.strip()
        verdict = _verdict(deps, text, conversation)
        if verdict.passed:
            return result(text, "normal", attempt)
        touched_ng = touched_ng or verdict.touched_ng
        failures.append((text, verdict.reason))

    assert first is not None
    if touched_ng:
        fallback = pick_fixed(deps.data.ng_common, deps.rng, "NG話題の共通の文面")
        ending: ReplyEnding = "ngCommon"
    else:
        fallback = pick_fixed(deps.data.aizuchi, deps.rng, "相槌")
        ending = "aizuchi"
    return result(translate(deps.generator, fallback, first.language), ending, attempts)


# --- 謝罪 ---


def create_apology(
    deps: GenerationDeps, partner_text: str, reply_target_text: str | None, language: str
) -> ApologyResult:
    """本気の制止への謝罪。使い切ったら決まった謝罪の文面(日本語以外は訳す)。"""
    conversation = format_conversation(partner_text, reply_target_text)
    system = load_prompt("apology")
    base = (
        f"# 口調・性格の設定文\n{deps.data.persona.strip()}\n\n"
        + ng_section(deps.data.enabled_ng_topics)
        + "\n"
        + rules_section(deps.data.enabled_rules)
        + f"\n# 会話\n{conversation}"
    )
    failures: list[tuple[str, str]] = []
    attempts = deps.config.regenerate.max_retries + 1
    for attempt in range(1, attempts + 1):
        raw = deps.generator.generate(system, base + failures_section(failures), GENERATE_TOKENS)
        text = parse_json_output(raw, TextOutput).text.strip()
        verdict = _verdict(deps, text, conversation)
        if verdict.passed:
            return ApologyResult(text=text, from_fixed=False, attempts=attempt)
        failures.append((text, verdict.reason))
    fixed = pick_fixed(deps.data.apology, deps.rng, "決まった謝罪")
    return ApologyResult(
        text=translate(deps.generator, fixed, language), from_fixed=True, attempts=attempts
    )
