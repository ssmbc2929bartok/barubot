"""進み具合の知らせ方。`(済んだ件数, 全体の件数)` を受け取る。"""

from collections.abc import Callable

Progress = Callable[[int, int], None]


def no_progress(done: int, total: int) -> None:
    """何も出さない。"""
