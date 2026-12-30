"""AI に渡す材料の文を組み立てる。材料の1件ずつの書き方は、トークンの数え方にも使う。"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from barubot.generation.tokens import estimate_tokens
from barubot.storage.data_files import Answer, NgTopic, Rule

Mode = Literal["reply", "post"]


@dataclass(frozen=True)
class PastText:
    text: str
    posted_at: datetime


@dataclass(frozen=True)
class BlogText:
    heading: str
    text: str


@dataclass
class Materials:
    persona: str
    ng_topics: list[NgTopic]
    rules: list[Rule]
    summary: str | None = None
    latest_posts: list[str] = field(default_factory=list)
    conversation: str | None = None
    answers: list[Answer] = field(default_factory=list)
    past_posts: list[PastText] = field(default_factory=list)
    blog: list[BlogText] = field(default_factory=list)


# --- 1件ずつの書き方 ---


def format_answer(answer: Answer) -> str:
    return f"- 場面:{answer.situation}\n  答え:{answer.answer}\n"


def format_past(post: PastText) -> str:
    return f"- {post.text}\n"


def format_blog(chunk: BlogText) -> str:
    return f"### {chunk.heading}\n{chunk.text}\n"


def format_latest(text: str) -> str:
    return f"- {text}\n"


def format_ng_topic(topic: NgTopic) -> str:
    lines = [f"- [{topic.id}] {topic.topic}"]
    if topic.description:
        lines.append(f"  説明・具体例:{topic.description}")
    if topic.behavior.type == "instruction":
        lines.append(f"  当たったときの振る舞い(指示):{topic.behavior.text}")
    elif topic.behavior.type == "fixed":
        lines.append(f"  決まった文面:{topic.behavior.text}")
    return "\n".join(lines) + "\n"


def format_rule(rule: Rule) -> str:
    line = f"- [{rule.id}] {rule.rule}"
    if rule.description:
        line += f"\n  説明:{rule.description}"
    return line + "\n"


def format_conversation(partner_text: str, reply_target_text: str | None) -> str:
    lines = []
    if reply_target_text:
        lines.append(f"返信先の発言:{reply_target_text}")
    lines.append(f"相手の発言:{partner_text}")
    return "\n".join(lines) + "\n"


# --- 組み立て ---


def ng_section(topics: Sequence[NgTopic]) -> str:
    body = "".join(format_ng_topic(t) for t in topics) or "(なし)\n"
    return f"# NG話題リスト(触れない話題)\n{body}"


def rules_section(rules: Sequence[Rule]) -> str:
    body = "".join(format_rule(r) for r in rules) or "(なし)\n"
    return f"# 決まりごとリスト(必ず守る)\n{body}"


def fixed_sections(materials: Materials, mode: Mode) -> str:
    """全文を読ませる材料。"""
    tone_only = mode == "post"
    parts = [
        "# 口調・性格の設定文" + ("(口調の手本としてだけ)" if tone_only else "") + "\n",
        materials.persona.strip() + "\n\n",
        ng_section(materials.ng_topics) + "\n",
        rules_section(materials.rules) + "\n",
    ]
    if materials.summary:
        title = "話題のヒント(本人の話題の傾向)" if tone_only else "本人の話題の傾向の要約"
        parts.append(f"# {title}\n{materials.summary.strip()}\n\n")
    latest = "".join(format_latest(t) for t in materials.latest_posts) or "(なし)\n"
    title = "本人の最新ポスト(新しい順)" + ("(口調の手本としてだけ)" if tone_only else "")
    parts.append(f"# {title}\n{latest}\n")
    if materials.conversation:
        parts.append(f"# 会話\n{materials.conversation}\n")
    return "".join(parts)


def fixed_tokens(materials: Materials, mode: Mode) -> int:
    return estimate_tokens(fixed_sections(materials, mode))


def render_materials(materials: Materials, mode: Mode) -> str:
    tone = "(口調の手本としてだけ。内容は使わない)" if mode == "post" else ""
    past_tone = "(口調の手本としてだけ)" if mode == "post" else ""
    answers = "".join(format_answer(a) for a in materials.answers) or "(なし)\n"
    past = "".join(format_past(p) for p in materials.past_posts) or "(なし)\n"
    blog = "".join(format_blog(b) for b in materials.blog) or "(なし)\n"
    return (
        fixed_sections(materials, mode)
        + f"# 回答集(本人がシチュエーションに答えたもの){tone}\n{answers}\n"
        + f"# 本人の過去の投稿{past_tone}\n{past}\n"
        + f"# 本人のブログ記事の一部{past_tone}\n{blog}"
    )


def failures_section(failures: Sequence[tuple[str, str]]) -> str:
    """作り直しのときに足す:それまでにダメだった文すべてと理由。"""
    if not failures:
        return ""
    lines = ["\n# 作り直し:前にダメだった文と理由(同じ失敗をしない)"]
    for text, reason in failures:
        lines.append(f"- 文:{text}\n  理由:{reason}")
    return "\n".join(lines) + "\n"
