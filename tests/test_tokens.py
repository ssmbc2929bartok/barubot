from barubot.generation.tokens import estimate_tokens


def test_one_character_is_one_token() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("こんにちは") == 5
    assert estimate_tokens("hello, world") == 12
