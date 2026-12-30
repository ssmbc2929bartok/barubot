"""Claude Admin API(使用額)の偽物。値の列(ドルか None)を仕込める。"""

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class FakeCostReporter:
    values: list[float | None] = field(default_factory=list)
    calls: list[datetime] = field(default_factory=list)

    def month_to_date_usd(self, now: datetime) -> float | None:
        self.calls.append(now)
        if not self.values:
            raise AssertionError("FakeCostReporter に値が仕込まれていない")
        return self.values.pop(0)
