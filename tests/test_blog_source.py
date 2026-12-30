import httpx
import pytest

from barubot.storage.blog_source import BlogArticle, BlogFetchError, WordPressBlogSource


def _item(n: int, protected: bool = False) -> dict[str, object]:
    return {
        "link": f"https://blog.example/{n}/",
        "title": {"rendered": f"題 {n} &amp; <b>太字</b>"},
        "content": {"rendered": f"<p>本文{n}</p>", "protected": protected},
    }


def _source(handler: httpx.MockTransport) -> WordPressBlogSource:
    return WordPressBlogSource("https://blog.example/", http=httpx.Client(transport=handler))


def test_reads_all_pages_by_total_pages_header() -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        page = int(request.url.params["page"])
        items = [_item(1), _item(2, protected=True)] if page == 1 else [_item(3)]
        return httpx.Response(200, json=items, headers={"X-WP-TotalPages": "2"})

    articles = _source(httpx.MockTransport(handler)).list_articles()

    assert articles == [
        BlogArticle("題 1 & 太字", "https://blog.example/1/", "<p>本文1</p>"),
        BlogArticle("題 3 & 太字", "https://blog.example/3/", "<p>本文3</p>"),
    ]  # パスワードつきの記事は入れない
    assert [r.url.params["page"] for r in sent] == ["1", "2"]
    params = sent[0].url.params
    assert sent[0].url.path == "/wp-json/wp/v2/posts"  # 投稿だけ(固定ページは /pages)
    assert params["per_page"] == "100"
    assert params["_fields"] == "link,title,content"


def test_without_header_stops_on_short_page() -> None:
    pages = [[_item(i) for i in range(100)], [_item(100)]]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=pages[int(request.url.params["page"]) - 1])

    assert len(_source(httpx.MockTransport(handler)).list_articles()) == 101


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500),
        httpx.Response(404, json={"code": "rest_no_route"}),
        httpx.Response(200, text="<html>WordPress ではない</html>"),
        httpx.Response(200, json={"posts": []}),
        httpx.Response(200, json=[{"title": {"rendered": "リンクがない"}}]),
    ],
)
def test_errors_are_blog_fetch_error(response: httpx.Response) -> None:
    with pytest.raises(BlogFetchError):
        _source(httpx.MockTransport(lambda r: response)).list_articles()


def test_network_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("つながらない", request=request)

    with pytest.raises(BlogFetchError):
        _source(httpx.MockTransport(handler)).list_articles()
