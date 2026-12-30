import pytest

from barubot.pipelines.text_rules import MAX_WEIGHTED_LENGTH, text_problems, weighted_length


@pytest.mark.parametrize(
    ("value", "length"),
    [
        ("hello", 5),
        ("こんにちは", 10),
        ("abcあ", 5),
        ("café", 4),  # ラテン文字の拡張も1
        ("—“”", 3),  # U+2014・U+201C・U+201D は1
        ("👍", 2),
        ("👍🏽", 2),  # 肌の色つきも1つの絵文字
        ("👨‍👩‍👧", 2),  # ZWJ でつながった絵文字
        ("🇯🇵", 2),  # 国旗
        ("1️⃣", 2),  # キーキャップ
        ("❤️", 2),
        ("ね👍ね", 6),
        ("見て https://example.com/a/very/long/path/that/is/long ね", 4 + 1 + 23 + 1 + 2),
        ("", 0),
    ],
)
def test_weighted_length(value: str, length: int) -> None:
    assert weighted_length(value) == length


def test_limit_is_280() -> None:
    assert MAX_WEIGHTED_LENGTH == 280
    assert text_problems("あ" * 140) == []
    assert text_problems("あ" * 140 + "a") == ["文字数が上限を超えている(281/280)"]
    assert text_problems("a" * 280) == []


@pytest.mark.parametrize(
    "value",
    ["見て https://x.com", "www.example.com を見て", "example.com がいい", "詳しくは a.co.jp/x"],
)
def test_urls_are_problems(value: str) -> None:
    assert any("URL" in p for p in text_problems(value))


@pytest.mark.parametrize("value", ["@bar やあ", "やあ @bar_2", "\uff20bar やあ"])
def test_mentions_are_problems(value: str) -> None:
    assert any("メンション" in p for p in text_problems(value))


@pytest.mark.parametrize(
    "value", ["ばる〜、元気?", "メール a@b は書かない", "3.5 は小数", "e.g. です"]
)
def test_ordinary_text_has_no_problem(value: str) -> None:
    assert text_problems(value) == []


def test_empty_is_problem() -> None:
    assert text_problems("  ") == ["本文が空"]
