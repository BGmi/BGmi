import os
import subprocess
import sys
from unittest import mock

import pytest
import yarl

from bgmi.website.mikan import Mikanani


@pytest.mark.parametrize("url", ["https://mirror.example", "http://mirror.example/"])
@pytest.mark.parametrize("source", ["config", "env"])
def test_custom_mikan_url(tmp_path, url, source):
    env = {**os.environ, "BGMI_PATH": str(tmp_path), "BGMI_MIKAN_URL": "https://env.example"}
    if source == "config":
        (tmp_path / "config.toml").write_text(f'mikan_url = "{url}"\n', encoding="utf-8")
    else:
        env["BGMI_MIKAN_URL"] = url

    # Import in a fresh process: config, scraper URLs and adapters initialize at startup.
    script = """
import sys
from unittest import mock
from bs4 import BeautifulSoup
from bgmi.config import cfg
from bgmi.session import session
from bgmi.website import mikan

root = sys.argv[1].rstrip("/") + "/"
assert str(cfg.mikan_url) == root
assert mikan.server_root == root
assert mikan.login_url == root + "Account/Login"
assert mikan.bangumi_episode_expand_api == root + "Home/ExpandEpisodeTable"
assert session.get_adapter(root).max_retries.total == 3
with mock.patch.object(mikan, "get_text", return_value="") as get_text:
    assert mikan.Mikanani().search_by_keyword("test") == []
    get_text.assert_called_once_with(root + "Home/Search", params={"searchstr": "test"})
html = '<ul><li><span data-src="/images/cover.jpg"></span><a href="/Home/Bangumi/1" title="Test"></a></li></ul>'
assert mikan.parser_day_bangumi(BeautifulSoup(html, "html.parser"))[0].cover == root.rstrip("/") + "/images/cover.jpg"
assert mikan._normalize_cover_url("/images/cover.jpg?width=400") == root.rstrip("/") + "/images/cover.jpg"
"""
    subprocess.run([sys.executable, "-c", script, url], env=env, check=True)


@pytest.mark.parametrize("method", ["search_by_keyword", "search_by_tag"])
@pytest.mark.parametrize(
    "link",
    [
        "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&tr=https://tracker.example/1"
        "&tr=https://tracker.example/2&dn=old",
        "https://example.com/episode.torrent?token=test&dn=old",
    ],
)
def test_search_preserves_download_query_parameters(method, link):
    title = "Test Show 01"
    if method == "search_by_keyword":
        pages = [
            f"""
            <table><tr class="js-search-results-row">
              <td><a class="magnet-link-wrap">{title}</a>
              <a class="magnet-link" data-clipboard-text="{link.replace("&", "&amp;")}"></a></td>
              <td></td><td></td><td>2026/07/04 12:00</td>
            </tr></table>
        """
        ]
    else:
        pages = [
            '<a href="/Home/Bangumi/123"><div class="an-info-group">Test Show</div></a>',
            '<div class="subgroup-text"><a href="/Home/PublishGroup/34">Group</a>'
            '<a href="/RSS/Bangumi?bangumiId=123&amp;subgroupid=34">RSS</a></div>',
            f"""<rss><channel><item><title>{title}</title>
              <enclosure url="{link.replace("&", "&amp;")}"/>
              <torrent xmlns="https://mikanani.me/0.1/"><pubDate>2026-07-04T12:00:00</pubDate></torrent>
            </item></channel></rss>""",
        ]

    with mock.patch("bgmi.website.mikan.get_text", side_effect=pages):
        episodes = getattr(Mikanani(), method)("keyword")

    assert len(episodes) == 1
    actual = yarl.URL(episodes[0].download)
    original = yarl.URL(link)
    assert actual.with_query(None) == original.with_query(None)
    for key in original.query:
        if key != "dn":
            assert actual.query.getall(key) == original.query.getall(key)
    assert actual.query.getall("dn") == [title]


MIKAN_BANGUMI_HTML = """
<div class="pull-left leftbar-container">
  <img src="/images/subscribed-badge.svg" class="subscribed-badge" />
  <div class="bangumi-poster" style="background-image: url('/images/Bangumi/202604/c68609a0.jpg?width=400&height=560&format=webp');"></div>
  <p class="bangumi-title">大欺诈师</p>
  <p class="bangumi-info">更新时间：星期一</p>
</div>
<div class="leftbar-nav">
  <ul><li><a data-anchor="#34">极影字幕社</a></li></ul>
</div>
<div class="central-container">
  <div id="34"></div>
  <div class="episode-table">
    <table>
      <tr><th>title</th><th>download</th><th>size</th><th>time</th></tr>
      <tr>
        <td></td>
        <td>
          <a class="magnet-link-wrap">大欺诈师 01</a>
          <a class="magnet-link" data-clipboard-text="magnet:?xt=urn:btih:1"></a>
        </td>
        <td></td>
        <td>2026/07/04 12:00</td>
      </tr>
    </table>
  </div>
</div>
"""


def test_mikan_fetch_single_bangumi_includes_cover():
    with mock.patch("bgmi.website.mikan.get_text", return_value=MIKAN_BANGUMI_HTML):
        bangumi = Mikanani().fetch_single_bangumi("2242")

    assert bangumi is not None
    assert bangumi.cover == "https://mikanani.me/images/Bangumi/202604/c68609a0.jpg"


MIKAN_GREY_CALENDAR = """
<div class="sk-bangumi" data-dayofweek="1"><ul>
<li><span class="b-lazy greyout" data-bangumiid="123" data-src="/images/upcoming.jpg?width=400"></span>
<div class="an-info"><div class="date-text">此番组下暂无作品</div>
<div class="date-text" title="待播番剧">待播番剧</div></div></li>
<li><span data-src="/images/current.jpg"></span>
<a href="/Home/Bangumi/456" title="已上线番剧">已上线番剧</a></li>
</ul></div>
<div class="sk-bangumi" data-dayofweek="7"><ul>
<li><span class="greyout" data-bangumiid="789" data-src="/images/movie.jpg"></span>
<div class="an-info"><div class="date-text" title="剧场版">剧场版</div></div></li>
</ul></div>
"""


def test_calendar_includes_grey_entries_but_still_skips_movies():
    with mock.patch("bgmi.website.mikan.get_text", return_value=MIKAN_GREY_CALENDAR):
        entries = Mikanani().fetch_bangumi_calendar()
    assert [(b.id, b.name, b.update_day) for b in entries] == [("123", "待播番剧", "Mon"), ("456", "已上线番剧", "Mon")]
    assert entries[0].cover == "https://mikanani.me/images/upcoming.jpg"


def test_grey_detail_redirect_has_no_episodes():
    with mock.patch("bgmi.website.mikan.get_text", return_value=MIKAN_GREY_CALENDAR):
        website = Mikanani()
        assert website.fetch_single_bangumi("123") is None
        assert website.fetch_episode_of_bangumi("123") == []


def test_missing_detail_is_not_silently_ignored():
    with mock.patch("bgmi.website.mikan.get_text", return_value=MIKAN_GREY_CALENDAR):
        with pytest.raises(AssertionError, match="Central container"):
            Mikanani().fetch_episode_of_bangumi("999")


@pytest.mark.usefixtures("_ensure_data")
def test_grey_entry_can_be_subscribed_and_wait_for_resources():
    from bgmi.lib import controllers
    from bgmi.lib.table import Bangumi

    website = Mikanani()
    with mock.patch("bgmi.website.mikan.get_text", return_value=MIKAN_GREY_CALENDAR):
        website.fetch()
        assert controllers.add("待播番剧")["status"] == "success"
        assert website.get_maximum_episode(Bangumi.get(Bangumi.id == "123")) == []


MIKAN_YUZU_HOME_JSON = """
<html><body>
<script id="mikan-data" type="application/json">
{
  "schema": "mikan.api/v1",
  "items": [
    {
      "id": 4134,
      "title": "茉莉花官吏传",
      "type": "TV",
      "dayOfWeek": "星期二",
      "coverUrl": "/images/Bangumi/202701/ddf09c92.jpg?width=400",
      "updatedAt": "2026-12-13T13:49:58"
    },
    {
      "id": 4152,
      "title": "物语系列 外传季&怪物季：业物语 火怜逢我",
      "type": "TV",
      "dayOfWeek": "星期四",
      "coverUrl": "/images/Bangumi/202612/5eeb6a7f.jpg",
      "updatedAt": null
    },
    {
      "id": 4121,
      "title": "怪兽8号 鸣海的平日",
      "type": "OVA",
      "dayOfWeek": "星期六",
      "coverUrl": "/images/Bangumi/202610/4cbdea0e.jpg",
      "updatedAt": "2026-09-27T01:00:00"
    },
    {
      "id": 4143,
      "title": "最终乐章 吹响吧！上低音号 后篇",
      "type": "剧场版",
      "dayOfWeek": "星期日",
      "coverUrl": "/images/Bangumi/202701/9f95ebb0.jpg",
      "updatedAt": null
    }
  ],
  "page": 1,
  "pageSize": 4,
  "total": 4,
  "hasMore": false
}
</script>
</body></html>
"""

MIKAN_YUZU_HOME_HTML = """
<section class="yz-page yz-dow" data-dayofweek="4">
  <ul>
    <li class="yz-card yz-card--none" data-bangumi-id="4152">
      <div class="yz-card__cover"><span class="yz-poster greyout"><img src="/images/Bangumi/202612/5eeb6a7f.jpg?width=400" /></span></div>
      <div class="yz-card__body"><div class="yz-card__title" title="业物语 火怜逢我">业物语 火怜逢我</div></div>
    </li>
    <li class="yz-card" data-bangumi-id="4134">
      <div class="yz-card__cover"><button class="yz-poster"><img src="/images/Bangumi/202701/ddf09c92.jpg?width=400" /></button></div>
      <div class="yz-card__body"><a class="yz-card__title" href="/Home/Bangumi/4134" title="茉莉花官吏传">茉莉花官吏传</a></div>
    </li>
  </ul>
</section>
<section class="yz-page yz-dow" data-dayofweek="7">
  <ul>
    <li class="yz-card yz-card--none" data-bangumi-id="4143">
      <div class="yz-card__cover"><span class="yz-poster greyout"><img src="/images/movie.jpg" /></span></div>
      <div class="yz-card__body"><div class="yz-card__title" title="剧场版">剧场版</div></div>
    </li>
  </ul>
</section>
"""

MIKAN_YUZU_BANGUMI_HTML = """
<html><body>
<script id="mikan-data" type="application/json">
{
  "schema": "mikan.api/v1",
  "id": 2242,
  "title": "大欺诈师",
  "type": "TV",
  "dayOfWeek": "星期三",
  "coverUrl": "/images/Bangumi/202007/89c68b66.jpg?width=400",
  "subtitleGroups": [
    {"id": 357, "name": "SweetSub", "episodeCount": 56},
    {"id": 34, "name": "极影字幕社", "episodeCount": 2}
  ]
}
</script>
<section class="yz-panel yz-gsec" id="357" data-subtitle-group-id="357">
  <div class="yz-gsec__head">
    <h2 class="yz-gsec__title"><a href="/Home/PublishGroup/212">SweetSub</a></h2>
    <a class="yz-gsec__rss" href="/RSS/Bangumi?bangumiId=2242&amp;subgroupid=357">RSS</a>
  </div>
  <table class="yz-table">
    <tr class="js-episode" data-magnet="magnet:?xt=urn:btih:aaa">
      <td></td>
      <td><a class="yz-table__name" href="/Home/Episode/aaa">[SweetSub][大欺诈师][01]</a></td>
      <td class="yz-table__size">500MB</td>
      <td class="yz-table__time"><time>2026/07/04 12:00</time></td>
    </tr>
  </table>
  <button class="yz-gsec__more js-more-episodes" data-url="/Home/ExpandEpisodeTable" data-take="65">显示更多</button>
</section>
<section class="yz-panel yz-gsec" id="34" data-subtitle-group-id="34">
  <div class="yz-gsec__head">
    <h2 class="yz-gsec__title"><a href="/Home/PublishGroup/33">极影字幕社</a></h2>
    <a class="yz-gsec__rss" href="/RSS/Bangumi?bangumiId=2242&amp;subgroupid=34">RSS</a>
  </div>
  <table class="yz-table">
    <tr class="js-episode" data-magnet="magnet:?xt=urn:btih:bbb">
      <td></td>
      <td><a class="yz-table__name" href="/Home/Episode/bbb">[极影字幕社][大欺诈师][02]</a></td>
      <td class="yz-table__size">500MB</td>
      <td class="yz-table__time"><time>2026/07/11 12:00</time></td>
    </tr>
  </table>
</section>
</body></html>
"""

MIKAN_YUZU_EXPAND_HTML = """
<table class="yz-table">
  <tr class="js-episode" data-magnet="magnet:?xt=urn:btih:aaa1">
    <td></td>
    <td><a class="yz-table__name" href="/Home/Episode/aaa1">[SweetSub][大欺诈师][01]</a></td>
    <td class="yz-table__size">500MB</td>
    <td class="yz-table__time"><time>2026/07/04 12:00</time></td>
  </tr>
  <tr class="js-episode" data-magnet="magnet:?xt=urn:btih:aaa2">
    <td></td>
    <td><a class="yz-table__name" href="/Home/Episode/aaa2">[SweetSub][大欺诈师][02]</a></td>
    <td class="yz-table__size">500MB</td>
    <td class="yz-table__time"><time>2026/07/11 12:00</time></td>
  </tr>
</table>
"""


def test_yuzu_calendar_mikan_data_includes_grey_and_ova_skips_movies():
    with mock.patch("bgmi.website.mikan.get_text", return_value=MIKAN_YUZU_HOME_JSON):
        entries = Mikanani().fetch_bangumi_calendar()
    assert [(b.id, b.name, b.update_day) for b in entries] == [
        ("4134", "茉莉花官吏传", "Tue"),
        ("4152", "物语系列 外传季&怪物季：业物语 火怜逢我", "Thu"),
        ("4121", "怪兽8号 鸣海的平日", "Unknown"),
    ]
    assert entries[0].cover == "https://mikanani.me/images/Bangumi/202701/ddf09c92.jpg"


def test_yuzu_calendar_html_fallback():
    with mock.patch("bgmi.website.mikan.get_text", return_value=MIKAN_YUZU_HOME_HTML):
        entries = Mikanani().fetch_bangumi_calendar()
    assert [(b.id, b.name, b.update_day) for b in entries] == [
        ("4152", "业物语 火怜逢我", "Thu"),
        ("4134", "茉莉花官吏传", "Thu"),
    ]
    assert entries[0].cover == "https://mikanani.me/images/Bangumi/202612/5eeb6a7f.jpg"


@pytest.mark.parametrize("calendar_html", [MIKAN_YUZU_HOME_JSON, MIKAN_YUZU_HOME_HTML])
def test_yuzu_grey_detail_redirect_has_no_episodes(calendar_html):
    with mock.patch("bgmi.website.mikan.get_text", return_value=calendar_html):
        website = Mikanani()
        assert website.fetch_single_bangumi("4152") is None
        assert website.fetch_episode_of_bangumi("4152") == []
        with pytest.raises(AssertionError, match="Central container"):
            website.fetch_episode_of_bangumi("9999")


def test_yuzu_fetch_single_bangumi_and_expand():
    mock_expand_resp = mock.Mock(text=MIKAN_YUZU_EXPAND_HTML)
    with (
        mock.patch("bgmi.website.mikan.get_text", return_value=MIKAN_YUZU_BANGUMI_HTML),
        mock.patch("bgmi.website.mikan.requests.get", return_value=mock_expand_resp) as mock_get,
    ):
        bangumi = Mikanani().fetch_single_bangumi("2242")

    assert bangumi is not None
    assert bangumi.name == "大欺诈师"
    assert bangumi.update_day == "Wed"
    assert bangumi.cover == "https://mikanani.me/images/Bangumi/202007/89c68b66.jpg"
    assert [(s.id, s.name) for s in bangumi.subtitle_group] == [("357", "SweetSub"), ("34", "极影字幕社")]
    assert [(e.subtitle_group, e.episode, e.download) for e in bangumi.episodes] == [
        ("357", 1, "magnet:?xt=urn:btih:aaa1"),
        ("357", 2, "magnet:?xt=urn:btih:aaa2"),
        ("34", 2, "magnet:?xt=urn:btih:bbb"),
    ]
    mock_get.assert_called_once()


def test_yuzu_fetch_episode_respects_subtitle_filter():
    with (
        mock.patch("bgmi.website.mikan.get_text", return_value=MIKAN_YUZU_BANGUMI_HTML),
        mock.patch("bgmi.website.mikan.requests.get") as mock_get,
    ):
        episodes = Mikanani().fetch_episode_of_bangumi("2242", subtitle_list=["34"])

    assert [(e.subtitle_group, e.episode) for e in episodes] == [("34", 2)]
    mock_get.assert_not_called()


def test_yuzu_search_by_keyword_mikan_data():
    search_html = """
    <html><body>
    <script id="mikan-data" type="application/json">
    {
      "schema": "mikan.api/v1",
      "items": [
        {
          "bangumiId": 0,
          "title": "【喵萌奶茶屋】[业物语 火怜逢我][02][1080p]",
          "publishedAt": "2027-01-01T12:06:00",
          "magnetUrl": "magnet:?xt=urn:btih:0ef5ae53d2d85f44cbad6ec4182a796aa1ae8d02&tr=https://tracker.example/1"
        }
      ],
      "page": 1,
      "pageSize": 100,
      "total": 1,
      "hasMore": false
    }
    </script>
    </body></html>
    """
    with mock.patch("bgmi.website.mikan.get_text", return_value=search_html):
        episodes = Mikanani().search_by_keyword("业物语")

    assert len(episodes) == 1
    ep = episodes[0]
    assert ep.name == "业物语"
    assert ep.episode == 2
    assert ep.time == 1798805160
    url = yarl.URL(ep.download)
    assert url.query.getall("tr") == ["https://tracker.example/1"]
    assert url.query.getall("dn") == [ep.title]


def test_yuzu_search_by_keyword_html_fallback():
    search_html = """
    <table class="yz-table">
      <tr class="js-episode" data-magnet="magnet:?xt=urn:btih:1234&amp;tr=https://tracker.example/1">
        <td></td>
        <td><a class="yz-table__name">[Sub][Test Show][03]</a></td>
        <td class="yz-table__size">300MB</td>
        <td class="yz-table__time"><time>2027/01/01 20:06</time></td>
      </tr>
    </table>
    """
    with mock.patch("bgmi.website.mikan.get_text", return_value=search_html):
        episodes = Mikanani().search_by_keyword("Test Show")

    assert len(episodes) == 1
    assert episodes[0].episode == 3
    assert yarl.URL(episodes[0].download).query.getall("dn") == ["[Sub][Test Show][03]"]


def test_yuzu_search_by_tag():
    search_html = """
    <ul>
      <li class="yz-card" data-bangumi-id="2242">
        <a href="/Home/Bangumi/2242" title="大欺诈师">大欺诈师</a>
      </li>
    </ul>
    """
    rss_xml = """<rss><channel><item>
      <title>[SweetSub][大欺诈师][01]</title>
      <enclosure url="https://mikanani.me/Download/20210806/aaa.torrent"/>
      <torrent xmlns="https://mikanani.me/0.1/"><pubDate>2021-08-06T03:23:00</pubDate></torrent>
    </item></channel></rss>"""

    with mock.patch("bgmi.website.mikan.get_text", side_effect=[search_html, MIKAN_YUZU_BANGUMI_HTML, rss_xml]):
        episodes = Mikanani().search_by_tag("大欺诈师", subtitle="SweetSub")

    assert len(episodes) == 1
    assert episodes[0].subtitle_group == "SweetSub"
    assert episodes[0].episode == 1


def test_yuzu_search_by_tag_no_match_returns_empty():
    with mock.patch("bgmi.website.mikan.get_text", return_value="<html><body></body></html>"):
        assert Mikanani().search_by_tag("nonexistent") == []
