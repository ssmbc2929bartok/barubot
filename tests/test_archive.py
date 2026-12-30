import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

from barubot.storage.archive import ArchiveFormatError, read_archive_tweets
from tests.archive_zip import make_zip, tweet, ytd


def test_reads_tweets_and_all_parts(tmp_path: Path) -> None:
    path = make_zip(
        tmp_path / "x.zip",
        {
            "data/tweets.js": ytd("part0", [tweet("1", "ひとつめ")]),
            "data/tweets-part1.js": ytd("part1", [tweet("2", "ふたつめ", reply_to="9")]),
            "data/tweets-part2.js": ytd("part2", [tweet("3", "みっつめ", urls=["https://a.b"])]),
            "data/deleted-tweets.js": ytd("part0", [tweet("4", "消したもの")]),
            "data/like.js": "window.YTD.like.part0 = []",
        },
    )
    tweets = read_archive_tweets(path)

    assert [t.id for t in tweets] == ["1", "2", "3"]  # 消したポスト・いいねは読まない
    first = tweets[0]
    assert first.full_text == "ひとつめ"
    assert first.created_at == datetime(2018, 10, 10, 20, 19, 24, tzinfo=UTC)
    assert first.in_reply_to_status_id is None
    assert first.is_quote_status is False
    assert tweets[1].in_reply_to_status_id == "9"
    assert tweets[2].expanded_urls == ("https://a.b",)


def test_reads_old_tweet_js_with_bom(tmp_path: Path) -> None:
    text = "\ufeff" + ytd("part0", [tweet("1", "古い形")]).replace("YTD.tweets", "YTD.tweet")
    path = make_zip(tmp_path / "x.zip", {"data/tweet.js": text})
    assert [t.full_text for t in read_archive_tweets(path)] == ["古い形"]


@pytest.mark.parametrize(
    "files",
    [
        {"data/like.js": "window.YTD.like.part0 = []"},  # tweets.js がない
        {"data/tweets.js": "[]"},  # 先頭の window.YTD… がない
        {"data/tweets.js": "window.YTD.tweets.part0 = [{"},  # JSON が壊れている
        {"data/tweets.js": 'window.YTD.tweets.part0 = [{"tweet": {"id_str": "1"}}]'},  # 項目がない
    ],
)
def test_format_errors(tmp_path: Path, files: dict[str, str]) -> None:
    with pytest.raises(ArchiveFormatError):
        read_archive_tweets(make_zip(tmp_path / "x.zip", files))


def test_not_a_zip(tmp_path: Path) -> None:
    path = tmp_path / "x.zip"
    path.write_text("zip ではない")
    with pytest.raises(zipfile.BadZipFile):
        read_archive_tweets(path)
    with pytest.raises(FileNotFoundError):
        read_archive_tweets(tmp_path / "ない.zip")
