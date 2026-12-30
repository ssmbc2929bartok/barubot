"""テスト用の小さな偽のアーカイブ(本物のアーカイブはテストに使わない)。"""

import json
import zipfile
from pathlib import Path
from typing import Any


def tweet(
    tweet_id: str,
    text: str,
    *,
    reply_to: str | None = None,
    quote: bool | None = None,
    urls: list[str] | None = None,
    created_at: str = "Wed Oct 10 20:19:24 +0000 2018",
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id_str": tweet_id,
        "id": tweet_id,
        "full_text": text,
        "created_at": created_at,
        "retweeted": False,
        "entities": {"urls": [{"url": "https://t.co/abc", "expanded_url": u} for u in urls or []]},
    }
    if reply_to is not None:
        data["in_reply_to_status_id_str"] = reply_to
        data["in_reply_to_status_id"] = reply_to
    if quote is not None:
        data["is_quote_status"] = quote
    return {"tweet": data}


def ytd(part: str, items: list[dict[str, Any]]) -> str:
    return f"window.YTD.tweets.{part} = " + json.dumps(items, ensure_ascii=False, indent=2)


def make_zip(path: Path, files: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return path
