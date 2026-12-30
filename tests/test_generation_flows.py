import random
from datetime import UTC, datetime

import pytest

from barubot.generation.errors import GenerationOutputError
from barubot.generation.json_output import CheckOutput
from barubot.generation.prompt_files import load_prompt
from barubot.pipelines.checking import merge_results, split_bad_examples
from barubot.pipelines.generation_data import Summary, usable_summary
from barubot.pipelines.generation_flows import (
    FixedTextMissingError,
    create_apology,
    create_post,
    create_reply,
    decide_attach_summary,
    translate,
)
from barubot.storage.bad_examples import BadExample
from barubot.storage.data_files import Behavior
from tests.generation_helpers import (
    RoutingGenerator,
    deps,
    failed,
    fixed,
    ng_topic,
    reply,
    text,
)

APPROVED = Summary("要約の本文", approved=True)
UNAPPROVED = Summary("要約の本文", approved=False)


# --- 要約 ---


def test_unapproved_summary_is_never_used() -> None:
    assert usable_summary(UNAPPROVED) is None
    assert usable_summary(None) is None
    assert usable_summary(APPROVED) == "要約の本文"

    generator = RoutingGenerator()
    generator.add("post", text("投稿"))
    generator.add("reply", reply("返信"))
    create_post(deps(generator), call=False, attach_summary=True, summary=UNAPPROVED)
    create_reply(deps(generator), "やあ", None, UNAPPROVED)
    assert all("要約の本文" not in call.user for call in generator.calls)


def test_reply_always_reads_summary() -> None:
    generator = RoutingGenerator()
    generator.add("reply", reply("返信"))
    create_reply(deps(generator), "やあ", None, APPROVED)
    assert "要約の本文" in generator.of("reply")[0].user


def test_post_reads_summary_only_when_attached_and_call_never() -> None:
    generator = RoutingGenerator()
    generator.add("post", text("投稿1"), text("投稿2"))
    generator.add("call", text("ばる〜、元気?"))
    with_summary = create_post(deps(generator), call=False, attach_summary=True, summary=APPROVED)
    without = create_post(deps(generator), call=False, attach_summary=False, summary=APPROVED)
    called = create_post(deps(generator), call=True, attach_summary=True, summary=APPROVED)

    posts = generator.of("post")
    assert "話題のヒント" in posts[0].user and "要約の本文" in posts[0].user
    assert "要約の本文" not in posts[1].user
    assert "要約の本文" not in generator.of("call")[0].user
    assert "ばる〜" in generator.of("call")[0].user  # 呼び名を渡す
    assert (with_summary.summary_attached, without.summary_attached) == (True, False)
    assert called.is_call and not called.summary_attached


def test_decide_attach_summary_follows_rate() -> None:
    rng = random.Random(7)
    hits = sum(decide_attach_summary(0.3, rng) for _ in range(10000))
    assert hits / 10000 == pytest.approx(0.3, abs=0.02)
    assert not any(decide_attach_summary(0.0, rng) for _ in range(100))


# --- 作り直し ---


def test_regeneration_passes_reasons_and_all_failed_texts() -> None:
    generator = RoutingGenerator()
    generator.add(
        "post",
        text("あ" * 141),  # 文字数超え
        text("見て https://example.com"),  # URL
        text("@bar やあ"),  # メンション
        text("ダメな投稿"),  # 検査落ち
        text("よい投稿"),
    )
    generator.add("check", failed("悪い例と同じ自虐", "badExample", ids=["B-L-0001"]))
    result = create_post(deps(generator), call=False, attach_summary=False, summary=None)

    assert result.text == "よい投稿"
    assert result.attempts == 5
    posts = generator.of("post")
    assert "作り直し" not in posts[0].user
    last = posts[4].user
    for failed_text in ["あ" * 141, "見て https://example.com", "@bar やあ", "ダメな投稿"]:
        assert failed_text in last
    assert "文字数が上限を超えている" in last and "URL" in last and "メンション" in last
    assert "悪い例と同じ自虐" in last
    # プログラムで見つけた問題では、検査の AI を呼ばない
    assert len(generator.of("check")) == 2


def test_post_gives_up_after_retries() -> None:
    generator = RoutingGenerator()
    generator.add("post", *[text(f"ダメ{i}") for i in range(6)])
    generator.add("check", *[failed("NG話題", "ngTopic", ids=["NG-0001"])] * 6)
    result = create_post(deps(generator), call=False, attach_summary=False, summary=None)

    assert result.text is None
    assert result.attempts == 6  # 最初の1回 + 作り直し5回
    assert len(generator.of("post")) == 6


# --- 返信の終わり方 ---


def test_reply_normal_and_judgments_from_first_valid_output() -> None:
    generator = RoutingGenerator()
    generator.add(
        "reply",
        reply("ダメ", language="en", isHint=True, stopTarget="ngTopic"),
        reply("いい返信", language="ja", isHint=False),
    )
    generator.add("check", failed("ダメ", "badExample"))
    result = create_reply(deps(generator), "hey", "前の発言", None)

    assert (result.text, result.ending, result.attempts) == ("いい返信", "normal", 2)
    assert (result.language, result.is_hint, result.stop_target) == ("en", True, "ngTopic")
    user = generator.of("reply")[0].user
    assert "相手の発言:hey" in user and "返信先の発言:前の発言" in user
    assert "相手の発言:hey" in generator.of("check")[0].user  # 検査にも会話を渡す


def test_reply_fixed_ng_text_is_returned_as_is_and_translated() -> None:
    topic = ng_topic(2, "家族の話", Behavior(type="fixed", text="家族の話はしないよ"))
    generator = RoutingGenerator()
    generator.add("reply", reply("AI の書いた文", language="en", matchedNgTopicId="NG-0002"))
    generator.add("translate", text("I don't talk about family"))
    result = create_reply(deps(generator, ng_topics=[topic]), "family?", None, None)

    assert (result.text, result.ending) == ("I don't talk about family", "fixedNg")
    assert result.matched_ng_topic_id == "NG-0002"
    assert generator.of("check") == []  # 決まった文面は検査しない
    assert "家族の話はしないよ" in generator.of("translate")[0].user
    assert "en" in generator.of("translate")[0].user


def test_reply_fixed_ng_in_japanese_is_not_translated() -> None:
    topic = ng_topic(2, "家族の話", Behavior(type="fixed", text="家族の話はしないよ"))
    generator = RoutingGenerator()
    generator.add("reply", reply("x", matchedNgTopicId="NG-0002"))
    result = create_reply(deps(generator, ng_topics=[topic]), "家族は?", None, None)
    assert result.text == "家族の話はしないよ"
    assert generator.of("translate") == []


def test_reply_ng_common_when_ng_was_touched() -> None:
    generator = RoutingGenerator()
    generator.add("reply", *[reply(f"ダメ{i}", language="en") for i in range(6)])
    generator.add(
        "check",
        failed("悪い例", "badExample"),
        failed("NG話題に触れた", "ngTopic", ids=["NG-0001"]),
        *[failed("悪い例", "badExample")] * 4,
    )
    generator.add("translate", text("Let's not talk about that"))
    result = create_reply(deps(generator), "work?", None, None)

    assert (result.text, result.ending, result.attempts) == (
        "Let's not talk about that",
        "ngCommon",
        6,
    )
    assert "その話はやめとくね" in generator.of("translate")[0].user


def test_reply_x_rule_counts_as_ng() -> None:
    generator = RoutingGenerator()
    generator.add("reply", *[reply("ダメ")] * 6)
    generator.add("check", failed("X ルール違反", "xRule"), *[failed("悪い例", "badExample")] * 5)
    result = create_reply(deps(generator), "やあ", None, None)
    assert (result.text, result.ending) == ("その話はやめとくね", "ngCommon")


def test_reply_aizuchi_when_only_bad_examples_or_length() -> None:
    generator = RoutingGenerator()
    generator.add("reply", reply("あ" * 200), *[reply("ダメ")] * 5)
    generator.add("check", *[failed("悪い例", "badExample")] * 5)
    result = create_reply(
        deps(generator, aizuchi=fixed("A", "なるほど", "へえ")), "やあ", None, None
    )
    assert result.ending == "aizuchi"
    assert result.text in {"なるほど", "へえ"}


def test_disabled_fixed_texts_only_is_a_setting_error() -> None:
    generator = RoutingGenerator()
    generator.add("reply", *[reply("ダメ")] * 6)
    generator.add("check", *[failed("悪い例", "badExample")] * 6)
    d = deps(generator, aizuchi=fixed("A", "なるほど", enabled=False))
    with pytest.raises(FixedTextMissingError):
        create_reply(d, "やあ", None, None)


@pytest.mark.parametrize("kind", ["reply", "post"])
def test_broken_json_is_raised_as_generation_failure(kind: str) -> None:
    generator = RoutingGenerator()
    generator.add(kind, '{"text": 壊れた')
    with pytest.raises(GenerationOutputError):
        if kind == "reply":
            create_reply(deps(generator), "やあ", None, None)
        else:
            create_post(deps(generator), call=False, attach_summary=False, summary=None)


def test_broken_check_json_is_generation_failure() -> None:
    generator = RoutingGenerator()
    generator.add("post", text("投稿"))
    generator.add("check", '{"passed": "はい"}')
    with pytest.raises(GenerationOutputError):
        create_post(deps(generator), call=False, attach_summary=False, summary=None)


# --- 謝罪と訳 ---


def test_apology_generated() -> None:
    generator = RoutingGenerator()
    generator.add("apology", text("本当にごめん。もう言わないね"))
    result = create_apology(deps(generator), "本当にやめて", "まじ?", "ja")
    assert (result.text, result.from_fixed, result.attempts) == (
        "本当にごめん。もう言わないね",
        False,
        1,
    )
    assert len(generator.of("check")) == 1


def test_apology_falls_back_to_fixed_and_translates() -> None:
    generator = RoutingGenerator()
    generator.add("apology", *[text("ダメ")] * 6)
    generator.add("check", *[failed("言い訳している", "badExample")] * 6)
    generator.add("translate", text("Sorry"))
    result = create_apology(deps(generator), "stop it", "really?", "en")
    assert (result.text, result.from_fixed, result.attempts) == ("Sorry", True, 6)
    assert "ごめんね" in generator.of("translate")[0].user


def test_translate_japanese_is_unchanged() -> None:
    generator = RoutingGenerator()
    assert translate(generator, "なるほど", "ja") == "なるほど"
    assert generator.calls == []


# --- 悪い例の分割 ---

WHEN = datetime(2026, 12, 1, tzinfo=UTC)


def _bad(n: int, body: str) -> BadExample:
    return BadExample(
        id=f"B-C-{n:04d}", text=body, context=None, reason="", source="check", added_at=WHEN
    )


def test_split_bad_examples_respects_budgets() -> None:
    examples = [_bad(i, "x" * 40) for i in range(1, 8)]  # 1件は約57トークン
    chunks = split_bad_examples(examples, first_budget=60, other_budget=130)
    assert [len(c) for c in chunks] == [1, 2, 2, 2]
    assert split_bad_examples([], 10, 10) == []
    assert [len(c) for c in split_bad_examples(examples[:1], 1, 1)] == [1]


def test_merge_results() -> None:
    merged = merge_results(
        [
            CheckOutput(passed=True, kind=[], matched_ids=[], reason=""),
            CheckOutput(passed=False, kind=["badExample"], matched_ids=["B-L-0001"], reason="自虐"),
            CheckOutput(
                passed=False, kind=["badExample", "ngTopic"], matched_ids=["B-L-0001", "NG-0001"],
                reason="仕事",
            ),
        ]
    )  # fmt: skip
    assert not merged.passed
    assert merged.kind == ["badExample", "ngTopic"]
    assert merged.matched_ids == ["B-L-0001", "NG-0001"]
    assert merged.reason == "自虐\n仕事"


def test_check_is_split_and_called_in_parallel() -> None:
    examples = [_bad(i, "長い悪い例" * 200) for i in range(1, 4)]  # 1件は約1000トークン
    generator = RoutingGenerator()
    generator.add("post", text("投稿"))
    d = deps(generator, bad_examples=examples)
    config = d.config.model_copy(
        update={
            "bad_example_check": d.config.bad_example_check.model_copy(update={"max_tokens": 2500})
        }
    )
    d = d.__class__(**{**d.__dict__, "config": config})
    generator.add("check", failed("2つ目で当たった", "badExample", ids=["B-C-0002"]))
    generator.add("post", text("投稿2"))
    result = create_post(d, call=False, attach_summary=False, summary=None)

    checks = generator.of("check")
    first_round = checks[:3]
    assert len(checks) == 6  # 1回の検査が3つに分かれ、2回検査した
    with_ng = [c for c in first_round if "NG話題リスト" in c.user]
    assert len(with_ng) == 1  # NG話題と X ルールは1つの呼び出しだけ
    assert "ngTopic、xRule" in with_ng[0].user
    assert all("B-C-000" in c.user for c in first_round)
    assert result.text == "投稿2"


def test_prompts_contain_required_rules() -> None:
    for name in ["reply", "post", "call", "apology"]:
        prompt = load_prompt(name)
        for phrase in [
            "URL を書かない",
            "メンションしない",
            "決まりごとリスト",
            "NG話題リスト",
            "X のルールに反する",
            "事実でないことを言わない",
        ]:
            assert phrase in prompt, (name, phrase)
        assert "{common_rules}" not in prompt
