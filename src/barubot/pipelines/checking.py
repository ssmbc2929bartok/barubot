"""検査:悪い例・NG話題・X ルール違反を1回の AI の呼び出しで判定する(FR-06、FR-16)。

悪い例が `bad_example_check.max_tokens` に収まらなければ分けて並列に呼ぶ。1回目に NG話題と
X ルールの判定を含め、2回目以降は悪い例の判定だけにする。どれか1つでも不合格なら不合格。
"""

from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor

from barubot.generation.claude import TextGenerator
from barubot.generation.json_output import CheckOutput, parse_json_output
from barubot.generation.prompt_files import load_prompt
from barubot.generation.tokens import estimate_tokens
from barubot.pipelines.prompt_builder import ng_section
from barubot.storage.bad_examples import BadExample
from barubot.storage.data_files import NgTopic

CHECK_OUTPUT_TOKENS = 1_000


def format_bad_example(example: BadExample) -> str:
    lines = [f"- [{example.id}] {example.text}"]
    if example.context:
        lines.append(f"  (そのときの相手の発言・場面:{example.context})")
    if example.reason:
        lines.append(f"  理由:{example.reason}")
    return "\n".join(lines) + "\n"


def _request(
    text: str,
    context: str | None,
    ng_topics: Sequence[NgTopic] | None,
    examples: Sequence[BadExample],
) -> str:
    judge = []
    if examples:
        judge.append("badExample")
    if ng_topics is not None:
        judge += ["ngTopic", "xRule"]
    parts = [f"# 判定すること\n{'、'.join(judge)}\n"]
    if context:
        parts.append(f"# 会話\n{context.strip()}\n")
    parts.append(f"# 検査する文\n{text}\n")
    if ng_topics is not None:
        parts.append(ng_section(ng_topics))
    if examples:
        parts.append("# 悪い例\n" + "".join(format_bad_example(e) for e in examples))
    return "\n".join(parts)


def split_bad_examples(
    examples: Sequence[BadExample], first_budget: int, other_budget: int
) -> list[list[BadExample]]:
    """1回目は `first_budget`、2回目以降は `other_budget` に収まるように分ける(1件は必ず入る)。"""
    chunks: list[list[BadExample]] = []
    current: list[BadExample] = []
    used = 0
    for example in examples:
        size = estimate_tokens(format_bad_example(example))
        budget = first_budget if not chunks else other_budget
        if current and used + size > budget:
            chunks.append(current)
            current, used = [], 0
        current.append(example)
        used += size
    if current:
        chunks.append(current)
    return chunks


def merge_results(results: Sequence[CheckOutput]) -> CheckOutput:
    kinds = list(dict.fromkeys(kind for result in results for kind in result.kind))
    ids = list(dict.fromkeys(i for result in results for i in result.matched_ids))
    reasons = [r.reason.strip() for r in results if not r.passed and r.reason.strip()]
    return CheckOutput(
        passed=all(result.passed for result in results),
        kind=kinds,
        matched_ids=ids,
        reason="\n".join(reasons),
    )


def check_text(
    generator: TextGenerator,
    text: str,
    *,
    context: str | None,
    ng_topics: Sequence[NgTopic],
    bad_examples: Sequence[BadExample],
    max_tokens: int,
) -> CheckOutput:
    """検査する。AI の出力が JSON の形でなければ GenerationOutputError(生成の失敗)。"""
    system = load_prompt("check")
    base_first = estimate_tokens(system + _request(text, context, ng_topics, []))
    base_other = estimate_tokens(system + _request(text, context, None, []))
    chunks = split_bad_examples(bad_examples, max_tokens - base_first, max_tokens - base_other)
    requests = [_request(text, context, ng_topics, chunks[0] if chunks else [])]
    requests += [_request(text, context, None, chunk) for chunk in chunks[1:]]

    def call(user: str) -> CheckOutput:
        output = generator.generate(system, user, CHECK_OUTPUT_TOKENS)
        return parse_json_output(output, CheckOutput)

    if len(requests) == 1:
        return call(requests[0])
    with ThreadPoolExecutor(max_workers=len(requests)) as pool:
        return merge_results(list(pool.map(call, requests)))
