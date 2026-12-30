"""X のデータアーカイブ(zip)から、ポストを読み出す。

`data/tweets.js`(分かれていれば `data/tweets-part*.js` も)を読み、先頭の
`window.YTD.tweets.partN = ` を外して JSON として読む。古いアーカイブの `data/tweet.js` も読む。
通常のポストの見分け方と本文の整え方は、pipelines が受け持つ。
"""

import json
import re
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

TWEETS_FILE = re.compile(r"(?:^|/)data/tweets?(?:-part(\d+))?\.js$")
YTD_PREFIX = re.compile(r"^\s*window\.YTD\.[\w.]+\s*=\s*")
CREATED_AT_FORMAT = "%a %b %d %H:%M:%S %z %Y"  # 例:Wed Oct 10 20:19:24 +0000 2018


class ArchiveFormatError(Exception):
    """アーカイブの形が想定と違う。"""


@dataclass(frozen=True)
class ArchiveTweet:
    id: str
    full_text: str
    created_at: datetime
    in_reply_to_status_id: str | None
    is_quote_status: bool
    expanded_urls: tuple[str, ...]


def _parse_tweet(item: dict[str, Any]) -> ArchiveTweet:
    tweet = item.get("tweet", item)
    urls = (tweet.get("entities") or {}).get("urls") or []
    return ArchiveTweet(
        id=str(tweet["id_str"]),
        full_text=str(tweet["full_text"]),
        created_at=datetime.strptime(str(tweet["created_at"]), CREATED_AT_FORMAT),
        in_reply_to_status_id=tweet.get("in_reply_to_status_id_str") or None,
        is_quote_status=bool(tweet.get("is_quote_status", False)),
        expanded_urls=tuple(str(url["expanded_url"]) for url in urls if url.get("expanded_url")),
    )


def _parse_file(name: str, text: str) -> list[ArchiveTweet]:
    match = YTD_PREFIX.match(text)
    if match is None:
        raise ArchiveFormatError(f"{name} の先頭が window.YTD.… = の形でない")
    try:
        items = json.loads(text[match.end() :].strip().rstrip(";"))
    except json.JSONDecodeError as error:
        raise ArchiveFormatError(f"{name} を JSON として読めない: {error}") from error
    if not isinstance(items, list):
        raise ArchiveFormatError(f"{name} の中身が配列でない")
    try:
        return [_parse_tweet(item) for item in items]
    except (KeyError, TypeError, ValueError) as error:
        raise ArchiveFormatError(f"{name} のポストの形が違う: {error!r}") from error


def read_archive_tweets(zip_path: Path) -> list[ArchiveTweet]:
    """zip の中のすべてのポスト(リプライなども含む)を返す。

    zip が開けなければ FileNotFoundError か zipfile.BadZipFile、形が違えば ArchiveFormatError。
    """
    with zipfile.ZipFile(zip_path) as archive:
        found = [(m, name) for name in archive.namelist() if (m := TWEETS_FILE.search(name))]
        # tweets.js、tweets-part1.js、tweets-part2.js … の順
        names = [name for m, name in sorted(found, key=lambda f: int(f[0].group(1) or 0))]
        if not names:
            raise ArchiveFormatError("zip の中に data/tweets.js が見つからない")
        tweets: list[ArchiveTweet] = []
        for name in names:
            tweets.extend(_parse_file(name, archive.read(name).decode("utf-8-sig")))
    return tweets
