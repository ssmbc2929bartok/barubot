"""生成の失敗(設計書 6.)。本番ではふつうの失敗として、やり直しに乗せる。"""


class GenerationError(Exception):
    """生成の失敗の親。"""


class GenerationCallError(GenerationError):
    """AI の呼び出しそのものが失敗した(通信、API のエラーなど)。"""


class GenerationOutputError(GenerationError):
    """AI の出力が決めた JSON の形になっていない(壊れている、項目の不足・余計な項目など)。"""
