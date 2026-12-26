import contextlib
import datetime
import re
import time
from collections import defaultdict
from typing import List, Optional
from xml.etree import ElementTree

import bs4
import yarl
from bs4 import BeautifulSoup
from strsimpy.normalized_levenshtein import NormalizedLevenshtein

from bgmi.config import cfg
from bgmi.session import session as requests
from bgmi.utils import parse_episode_detail, print_info
from bgmi.website.base import BaseWebsite
from bgmi.website.model import Episode, SubtitleGroup, WebsiteBangumi

server_root = str(cfg.mikan_url).rstrip("/") + "/"
login_url = f"{server_root}Account/Login"
REQUEST_TIMEOUT = 30

_COVER_URL = server_root[:-1]

# Example: /Home/ExpandEpisodeTable?bangumiId=2242&subtitleGroupId=34&take=65
bangumi_episode_expand_api = f"{server_root}Home/ExpandEpisodeTable"

_BACKGROUND_IMAGE_PATTERN = re.compile(r"url\([\"']?(?P<url>.*?)[\"']?\)")

_CN_WEEK = {
    "星期日": "Sun",
    "星期一": "Mon",
    "星期二": "Tue",
    "星期三": "Wed",
    "星期四": "Thu",
    "星期五": "Fri",
    "星期六": "Sat",
    "OVA": "Unknown",
}

_DAY_OF_WEEK = {
    0: "星期日",
    1: "星期一",
    2: "星期二",
    3: "星期三",
    4: "星期四",
    5: "星期五",
    6: "星期六",
    8: "OVA",
}


def get_weekly_bangumi():
    """
    network
    """
    r = get_text(server_root)
    soup = bs4.BeautifulSoup(r, "html.parser")
    for day_of_week in [x for x in range(9) if x != 7]:
        d = soup.find("div", attrs={"class": "sk-bangumi", "data-dayofweek": str(day_of_week)})
        if d:
            with contextlib.suppress(KeyError):
                yield _CN_WEEK[_DAY_OF_WEEK[day_of_week]], d


def parse_episodes(content, bangumi_id, subtitle_list=None) -> List[Episode]:
    result = []
    soup = BeautifulSoup(content, "html.parser")
    container = soup.find("div", class_="central-container")
    if container is None and any(
        str(tag.get("data-bangumiid")) == str(bangumi_id)
        for tag in soup.select(".sk-bangumi span.greyout[data-bangumiid]")
    ):
        # Resource-less detail URLs redirect to the calendar. Only accept the
        # matching grey entry as evidence; unexpected/error pages still fail.
        return []
    assert isinstance(container, bs4.Tag), "Central container not found or not a Tag"

    episode_container_list = {}
    expand_subtitle_map = {}
    for tag in container.contents:  # type: ignore
        if not hasattr(tag, "attrs"):
            continue

        class_names = tag.attrs.get("class")
        if class_names is not None and "episode-expand" in class_names:
            expand_subtitle_map[tag.attrs.get("data-subtitlegroupid", None)] = True

        subtitle_id = tag.attrs.get("id", False)
        if subtitle_list:
            if subtitle_id in subtitle_list:
                episode_container_list[tag.attrs.get("id", None)] = tag.find_next_sibling("div", class_="episode-table")
        elif subtitle_id:
            episode_container_list[tag.attrs.get("id", None)] = tag.find_next_sibling("div", class_="episode-table")

    for subtitle_id, container in episode_container_list.items():  # type: ignore
        _container = container
        if subtitle_id in expand_subtitle_map:
            expand_r = requests.get(
                bangumi_episode_expand_api,
                params={
                    "bangumiId": bangumi_id,
                    "subtitleGroupId": subtitle_id,
                    "take": 200,
                },
                timeout=REQUEST_TIMEOUT,
            ).text
            expand_soup = BeautifulSoup(expand_r, "html.parser")
            _container = expand_soup.find("table")  # type: ignore

        assert isinstance(_container, bs4.Tag), f"Failed to parse bangumi {bangumi_id} subtitle {subtitle_id}"

        for tr in _container.find_all("tr")[1:]:
            assert isinstance(tr, bs4.Tag), "tr is not a Tag"

            title_field = tr.find("a", class_="magnet-link-wrap")
            assert isinstance(title_field, bs4.Tag), "Magnet link not found or not a Tag"
            title = title_field.text

            td_list = tr.find_all("td")
            assert len(td_list) > 2, "Not enough td elements found"

            time_string_col = td_list[3]
            assert isinstance(time_string_col, bs4.Tag), "Time string not found or not a Tag"

            magnet_link = tr.find("a", class_="magnet-link")
            assert isinstance(magnet_link, bs4.Tag), "Magnet link not found or not a Tag"

            time_string = time_string_col.string or ""
            episode, episode_count, is_batch = parse_episode_detail(title)
            result.append(
                Episode(
                    download=magnet_link.attrs["data-clipboard-text"],
                    subtitle_group=str(subtitle_id),
                    title=title,
                    episode=episode,
                    episode_count=episode_count,
                    is_batch=is_batch,
                    time=int(time.mktime(time.strptime(time_string, "%Y/%m/%d %H:%M"))),
                )
            )

    return result


def parser_day_bangumi(soup) -> List[WebsiteBangumi]:
    """

    :param soup:
    :type soup: bs4.Tag
    """
    li = []
    for s in soup.find_all("li"):
        url = s.select_one('a[href^="/Home/Bangumi/"][title]')
        span = s.find("span")
        if url:
            name = url["title"]
            url = url["href"]
            bangumi_id = url.split("/")[-1]
            li.append(WebsiteBangumi(name=name, id=bangumi_id, cover=_COVER_URL + span["data-src"]))
        else:
            poster = s.select_one("span.greyout[data-bangumiid][data-src]")
            title = s.select_one(".an-info .date-text[title]")
            if poster is not None and title is not None:
                li.append(
                    WebsiteBangumi(
                        name=title["title"],
                        id=poster["data-bangumiid"],
                        cover=_normalize_cover_url(poster["data-src"]),
                    )
                )
    return li


def mikan_login():
    r = requests.get(login_url, timeout=REQUEST_TIMEOUT)
    soup = BeautifulSoup(r.text, "html.parser")
    token = soup.find("input", attrs={"name": "__RequestVerificationToken"})["value"]

    r = requests.post(
        login_url,
        data={
            "UserName": cfg.mikan_username,
            "Password": cfg.mikan_password,
            "__RequestVerificationToken": token,
        },
        headers={"Referer": server_root},
        allow_redirects=False,
        timeout=REQUEST_TIMEOUT,
    )

    if "&#x767B;&#x5F55;&#x5931;&#x8D25;&#xFF0C;&#x8BF7;&#x91CD;&#x8BD5;" in r.text:  # 实际为 "登录失败，请重试"
        raise ValueError("mikan login failed with wrong username or password")


def get_text(url, params=None):
    if not cfg.mikan_username or not cfg.mikan_password:
        return requests.get(url, params=params, timeout=REQUEST_TIMEOUT).text

    for _ in range(2):
        r = requests.get(url, params=params, timeout=REQUEST_TIMEOUT)
        if r.headers.get("content-type").startswith("text/html"):
            if "退出" in r.text:
                return r.text
            mikan_login()
        else:
            return r.text

    raise ValueError("mikan login failed")


def _normalize_cover_url(cover_url: str) -> str:
    return str(yarl.URL(server_root).join(yarl.URL(cover_url))).split("?")[0]


class Mikanani(BaseWebsite):
    def parse_bangumi_details_page(self, r):
        subtitle_groups = defaultdict(dict)

        soup = BeautifulSoup(r, "html.parser")

        # info
        bangumi_info = {"status": 0}
        left_container = soup.select_one("div.pull-left.leftbar-container")
        if left_container is None:
            return None
        title = left_container.find("p", class_="bangumi-title")
        if title is None:
            return None
        day = title.find_next_sibling("p", class_="bangumi-info")
        bangumi_info["name"] = title.text
        bangumi_info["update_time"] = _CN_WEEK[day.text[-3:]]
        poster = left_container.find("div", class_="bangumi-poster")
        if poster is not None:
            background_image = poster.attrs.get("style", "")
            cover_match = _BACKGROUND_IMAGE_PATTERN.search(background_image)
            if cover_match:
                bangumi_info["cover"] = _normalize_cover_url(cover_match.group("url"))

        ######
        soup = BeautifulSoup(r, "html.parser")
        container = soup.find("div", class_="central-container")
        episode_container_list = {}
        for tag in container.contents:
            if not hasattr(tag, "attrs"):
                continue
            subtitle_id = tag.attrs.get("id", False)
            if subtitle_id:
                episode_container_list[tag.attrs.get("id")] = tag.find_next_sibling("div", class_="episode-table")

        for subtitle_id, container in episode_container_list.items():
            subtitle_groups[str(subtitle_id)]["episode"] = []
            for tr in container.find_all("tr")[1:]:
                title = tr.find("a", class_="magnet-link-wrap").text
                time_string = tr.find_all("td")[3].string
                subtitle_groups[str(subtitle_id)]["episode"].append(
                    {
                        "download": tr.find("a", class_="magnet-link").attrs["data-clipboard-text"],
                        "subtitle_group": str(subtitle_id),
                        "title": title,
                        "episode": self.parse_episode(title),
                        "time": int(time.mktime(time.strptime(time_string, "%Y/%m/%d %H:%M"))),
                    }
                )

        ######
        nr = []
        dv = soup.find("div", class_="leftbar-nav")
        li_list = dv.ul.find_all("li")
        for li in li_list:
            a = li.find("a")
            subtitle = {
                "id": a.attrs["data-anchor"][1:],
                "name": a.text,
            }
            nr.append(subtitle)

        bangumi_info["subtitle_group"] = [SubtitleGroup(**x) for x in nr]
        return bangumi_info

    def search_by_tag(self, tag: str, subtitle: Optional[str] = None, count: Optional[int] = None) -> List[Episode]:
        r = get_text(server_root + "Home/Search", params={"searchstr": tag})
        s = BeautifulSoup(r, "html.parser")
        animate = s.find_all("div", attrs={"class": "an-info-group"})[0]
        assert isinstance(animate, bs4.Tag), "Animate [div.an-info-group] not found or not a Tag"

        animate_name = animate.text.strip()
        # Look for a link element in parent hierarchy
        link_element = animate.find_parent("a", href=True)
        assert isinstance(link_element, bs4.Tag), "Animate link not found or not a Tag"

        animate_link = link_element["href"]
        assert isinstance(animate_link, str), "Animate link not found or not a string"

        animate_id = animate_link.split("/")[-1]
        print_info(f"Matched animate: {animate_name} ({animate_id})")
        animate_link = animate_link.lstrip("/")

        r = get_text(server_root + animate_link)
        s = BeautifulSoup(r, "html.parser")

        lowest_distance = 1.0
        best_sim_match_group = None

        normalized_levenshtein = NormalizedLevenshtein()

        subgroup_list = s.find_all("div", attrs={"class": "subgroup-text"})
        for subgroup in subgroup_list:
            assert isinstance(subgroup, bs4.Tag), "Subgroup [div.subgroup-text] not found or not a Tag"

            subgroup_names = []
            subgroup_links = []
            sub_info = {}

            for href_ele in subgroup.find_all("a", href=True):
                assert isinstance(href_ele, bs4.Tag), "Subgroup link not found or not a Tag"

                link = str(href_ele["href"]) if href_ele["href"] else None

                subgroup_link_prefix = "/Home/PublishGroup/"
                rss_link_prefix = "/RSS/Bangumi"
                if link:
                    if link.startswith(subgroup_link_prefix):
                        subgroup_names.append(href_ele.text)
                        subgroup_links.append(link[len(subgroup_link_prefix) :])

                    if link.startswith(rss_link_prefix):
                        req: str = link[len(rss_link_prefix) + 1 :]
                        for r in req.split("&"):
                            key, val = r.split("=", maxsplit=1)
                            sub_info[key] = val
            if not subgroup_names:
                continue

            if subtitle:
                cmp_text = " ".join(subgroup_names)
                sim_distance = normalized_levenshtein.distance(cmp_text, subtitle)
                if sim_distance < lowest_distance:
                    lowest_distance = sim_distance
                    best_sim_match_group = (subgroup, subgroup_names, subgroup_links, sub_info)
            else:
                best_sim_match_group = (subgroup, subgroup_names, subgroup_links, sub_info)
                break

        if not best_sim_match_group:
            return []
        subgroup, subgroup_names, subgroup_links, sub_info = best_sim_match_group
        bangumi_id, subgroup_id = sub_info["bangumiId"], sub_info["subgroupid"]
        rss_url = f"{server_root}RSS/Bangumi?bangumiId={bangumi_id}&subgroupid={subgroup_id}"

        subtitle_group = " ".join(subgroup_names)
        if subtitle:
            print_info(f"Matched subtitle: {subtitle_group} ({subgroup_id})")
        else:
            print_info(f"Use first subtitle: {subtitle_group} ({subgroup_id})")

        r = get_text(rss_url)
        rss_root = ElementTree.fromstring(r)

        result = []
        for item in rss_root[0].findall("item"):
            enclosure_el = item.find("enclosure")
            link = enclosure_el.attrib.get("url") if enclosure_el is not None else None
            title_el = item.find("title")
            title: Optional[str] = title_el.text if title_el is not None else None

            xmlns = "{https://mikanani.me/0.1/}"
            torrent = item.find(f"{xmlns}torrent")
            pub_date_el = torrent.find(f"{xmlns}pubDate") if torrent is not None else None
            pub_date = pub_date_el.text if pub_date_el is not None else None

            if link and title and pub_date:
                pub_date = pub_date.split(".")[0]
                pub_date_ts = int(datetime.datetime.strptime(pub_date, "%Y-%m-%dT%H:%M:%S").timestamp())

                episode, episode_count, is_batch = self.parse_episode_detail(title)
                result.append(
                    Episode(
                        download=str(yarl.URL(link).update_query({"dn": title})),
                        name=animate_name,
                        title=title,
                        subtitle_group=subtitle_group,
                        episode=episode,
                        episode_count=episode_count,
                        is_batch=is_batch,
                        time=pub_date_ts,
                    )
                )
        result = result[::-1]
        return result

    def search_by_keyword(self, keyword, count=None):
        result = []
        r = get_text(server_root + "Home/Search", params={"searchstr": keyword})
        s = BeautifulSoup(r, "html.parser")
        td_list = s.find_all("tr", attrs={"class": "js-search-results-row"})
        for tr in td_list:
            title = tr.find("a", class_="magnet-link-wrap").text
            time_string = tr.find_all("td")[3].string
            u = yarl.URL(tr.find("a", class_="magnet-link").attrs.get("data-clipboard-text", ""))
            episode, episode_count, is_batch = self.parse_episode_detail(title)
            result.append(
                Episode(
                    download=str(u.update_query({"dn": title})),
                    name=keyword,
                    title=title,
                    episode=episode,
                    episode_count=episode_count,
                    is_batch=is_batch,
                    time=int(time.mktime(time.strptime(time_string, "%Y/%m/%d %H:%M"))),
                )
            )
        return result

    def fetch_episode_of_bangumi(self, bangumi_id, max_page=cfg.max_path, subtitle_list=None):
        r = get_text(server_root + f"Home/Bangumi/{bangumi_id}")
        return parse_episodes(r, bangumi_id, subtitle_list)

    def fetch_bangumi_calendar(self) -> List[WebsiteBangumi]:
        bangumi_list = []
        for update_time, day in get_weekly_bangumi():
            for obj in parser_day_bangumi(day):
                obj.update_day = update_time
                obj.cover = obj.cover.split("?")[0]
                bangumi_list.append(obj)
        return bangumi_list

    def fetch_single_bangumi(
        self,
        bangumi_id: str,
        subtitle_list: Optional[List[str]] = None,
        max_page: int = 0,
    ) -> Optional[WebsiteBangumi]:
        html = get_text(server_root + f"Home/Bangumi/{bangumi_id}")
        info = self.parse_bangumi_details_page(html)
        if info is None:
            return None
        return WebsiteBangumi(
            name=info["name"],
            id=bangumi_id,
            status=info["status"],
            update_day=info["update_time"],
            cover=info.get("cover", ""),
            subtitle_group=info["subtitle_group"],
            episodes=parse_episodes(html, bangumi_id, subtitle_list),
        )
