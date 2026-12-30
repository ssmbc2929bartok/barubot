"""トークン数の見積もり。API を呼ばず、文字数で数える。"""


def estimate_tokens(text: str) -> int:
    """1文字=1トークンとして見積もる(日本語では多めに見積もる側に倒れる)。"""
    return len(text)
