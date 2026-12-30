"""Claude の偽物。応答の列(文字列か例外)を仕込み、呼ばれるたびに先頭から返す。"""

from dataclasses import dataclass, field


@dataclass
class GenerateCall:
    system: str
    user: str
    max_tokens: int


@dataclass
class FakeTextGenerator:
    responses: list[str | Exception] = field(default_factory=list)
    calls: list[GenerateCall] = field(default_factory=list)

    def generate(self, system: str, user: str, max_tokens: int) -> str:
        self.calls.append(GenerateCall(system, user, max_tokens))
        if not self.responses:
            raise AssertionError("FakeTextGenerator に応答が仕込まれていない")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response
