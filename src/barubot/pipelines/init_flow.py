"""init の出題づくり:分類の一覧と、10件ずつのシチュエーション(設計書 5. init)。"""

from collections import Counter
from collections.abc import Callable, Sequence

from barubot.generation.claude import TextGenerator
from barubot.generation.errors import GenerationError
from barubot.generation.json_output import (
    AiOutput,
    CategoriesOutput,
    InitItem,
    InitOutput,
    parse_json_output,
)
from barubot.generation.prompt_files import load_prompt
from barubot.storage.data_files import Answer

ATTEMPTS = 3  # すぐ呼び直す回数(最初の1回を含む)
RECENT_ANSWERS = 30  # AI に渡す直近の回答の件数
CATEGORY_TOKENS = 1_000
SITUATION_TOKENS = 4_000


class InitGenerationError(Exception):
    """3回続けて、AI の呼び出しが失敗したか、JSON が壊れていた。"""


def _call[T: AiOutput](
    generator: TextGenerator,
    system: str,
    user: str,
    max_tokens: int,
    model: type[T],
    check: Callable[[T], None] | None = None,
) -> T:
    last: Exception | None = None
    for _ in range(ATTEMPTS):
        try:
            output = parse_json_output(generator.generate(system, user, max_tokens), model)
            if check is not None:
                check(output)
            return output
        except (GenerationError, ValueError) as error:
            last = error
    raise InitGenerationError(f"{ATTEMPTS} 回続けて失敗した: {last}") from last


def _persona_block(persona: str) -> str:
    return f"# 口調・性格の設定文\n{persona.strip()}\n"


def generate_categories(generator: TextGenerator, persona: str) -> list[str]:
    """分類の一覧の案(重複と前後の空白を除く)。"""
    output = _call(
        generator,
        load_prompt("init_categories"),
        _persona_block(persona),
        CATEGORY_TOKENS,
        CategoriesOutput,
    )
    return list(dict.fromkeys(name.strip() for name in output.categories if name.strip()))


def category_counts(categories: Sequence[str], answers: Sequence[Answer]) -> dict[str, int]:
    """一覧の分類ごとの件数(一覧にない分類は後ろに足す)。"""
    counts = Counter(answer.category for answer in answers)
    result = {name: counts.get(name, 0) for name in categories}
    result.update({name: n for name, n in counts.items() if name not in result})
    return result


def build_situation_request(
    persona: str,
    categories: Sequence[str],
    answers: Sequence[Answer],
    count: int,
    weaknesses: Sequence[str] = (),
) -> str:
    """出題を頼む文:設定文、分類ごとの件数、これまでの出題全件、直近の回答30件、件数。"""
    counts = category_counts(categories, answers)
    lines = [_persona_block(persona), "# 分類の一覧(いまの件数)"]
    lines += [f"- {name}:{counts[name]} 件" for name in categories]
    lines.append("\n# これまでの出題(全件)")
    lines += [f"- {answer.situation}" for answer in answers] or ["(まだない)"]
    lines.append(f"\n# 直近の回答({RECENT_ANSWERS}件まで)")
    recent = answers[-RECENT_ANSWERS:]
    for answer in recent:
        reply = "(NG。答えたくない話題)" if answer.is_ng else answer.answer
        lines.append(f"- シチュエーション:{answer.situation}\n  回答:{reply}")
    if not recent:
        lines.append("(まだない)")
    if weaknesses:
        lines.append(
            "\n# 弱点(ローカル検査で本人が NG にした、ばるぼっとの発言)\n"
            "これらの弱点を補う(同じ失敗をしないための手本になる)シチュエーションにする"
        )
        lines += [f"- {text}" for text in weaknesses]
    lines.append(f"\n# 作る件数\n{count} 件")
    return "\n".join(lines) + "\n"


def generate_situations(
    generator: TextGenerator,
    persona: str,
    categories: Sequence[str],
    answers: Sequence[Answer],
    count: int,
    weaknesses: Sequence[str] = (),
) -> list[InitItem]:
    """`count` 件の出題。件数が違えば壊れた JSON と同じく呼び直す。"""

    def check(output: InitOutput) -> None:
        if len(output.items) != count:
            raise ValueError(f"{count} 件のはずが {len(output.items)} 件だった")

    user = build_situation_request(persona, categories, answers, count, weaknesses)
    output = _call(
        generator, load_prompt("init_situations"), user, SITUATION_TOKENS, InitOutput, check
    )
    return list(output.items)
