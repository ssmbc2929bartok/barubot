"""Claude の呼び出し。モデルは Haiku 5.5。temperature は送らない(400 エラーになる)。"""

from typing import Protocol

import anthropic

from barubot.generation.errors import GenerationCallError

MODEL = "claude-haiku-5-5"


class TextGenerator(Protocol):
    def generate(self, system: str, user: str, max_tokens: int) -> str:
        """文章を返す。呼び出しが失敗したら GenerationCallError。"""
        ...


def create_client(api_key: str) -> anthropic.Anthropic:
    """SDK 自身のやり直しは切る(やり直しは Cloud Tasks・Cloud Scheduler・手元のコマンドが持つ)。"""
    return anthropic.Anthropic(api_key=api_key, max_retries=0)


class ClaudeGenerator:
    def __init__(self, client: anthropic.Anthropic) -> None:
        self._client = client

    def generate(self, system: str, user: str, max_tokens: int) -> str:
        try:
            message = self._client.messages.create(
                model=MODEL,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
            )
        except anthropic.APIError as error:
            raise GenerationCallError(f"Claude の呼び出しに失敗した: {error}") from error
        return "".join(block.text for block in message.content if block.type == "text")
