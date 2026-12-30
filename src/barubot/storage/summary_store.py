"""話題の傾向の要約の置き場所(非公開バケットの `summary/[日付].md`)と、要約を添える確率。

日付は日本時間の `YYYY-MM-DD`(作った日付、または置き換えた日付)。
最新の版に加えて、2つ前までの過去の版を残す(設計書 3.)。
"""

import re
from datetime import date

from barubot.storage.bucket import BucketStore
from barubot.storage.firestore_models import RuntimeSettings

PREFIX = "summary/"
KEPT_VERSIONS = 3  # 最新+2つ前まで
_NAME = re.compile(r"\Asummary/(?P<date>\d{4}-\d{2}-\d{2})\.md\Z")


def version_path(day: date) -> str:
    return f"{PREFIX}{day.isoformat()}.md"


def list_versions(bucket: BucketStore) -> list[tuple[date, str]]:
    """`summary/` の下の版を、(日付, パス)の新しい順で返す。名前の形が違うものは無視する。"""
    versions: list[tuple[date, str]] = []
    for path in bucket.list(PREFIX):
        match = _NAME.match(path)
        if match is None:
            continue
        try:
            day = date.fromisoformat(match.group("date"))
        except ValueError:
            continue
        versions.append((day, path))
    return sorted(versions, reverse=True)


def read_version(bucket: BucketStore, n: int) -> tuple[date, str]:
    """n 個前(0が最新)の版の日付と本文。その版がないときは LookupError。"""
    versions = list_versions(bucket)
    if n < 0 or n >= len(versions):
        raise LookupError(f"{n} 個前の要約がない(版は {len(versions)} 個)")
    day, path = versions[n]
    return day, bucket.read_text(path)


def replace_latest(bucket: BucketStore, text: str, today: date) -> None:
    """最新の版を置き換え、名前を `today` の日付にする。版がなければ新しい版として書く。

    名前が変わるときは、新しいファイルを書いてから古いファイルを消す(途中で失敗しても要約がなくならない)。
    """
    versions = list_versions(bucket)
    new_path = version_path(today)
    bucket.write_text(new_path, text)
    if versions:
        _, old_path = versions[0]
        if old_path != new_path:
            bucket.delete(old_path)


def add_version(bucket: BucketStore, text: str, today: date) -> None:
    """新しい版として書き(同じ日付があれば上書き)、2つ前より古い版を消す。"""
    bucket.write_text(version_path(today), text)
    for _, path in list_versions(bucket)[KEPT_VERSIONS:]:
        bucket.delete(path)


def summary_rate(runtime: RuntimeSettings, initial_rate: float) -> float:
    """雑談投稿で要約を添える確率。`settings/runtime` に `summaryRate` がなければ初期値
    (`config.toml` の `summary.initial_rate`)を使う。T09・T10 もこれを使う。"""
    return initial_rate if runtime.summary_rate is None else runtime.summary_rate
