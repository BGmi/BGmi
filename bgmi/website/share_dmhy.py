import os
import re
import time
import urllib.parse
from typing import List

import requests
from bs4 import BeautifulSoup, Tag
from loguru import logger

from bgmi.config import cfg
from bgmi.session import session
from bgmi.utils import print_error
from bgmi.website.base import BaseWebsite
from bgmi.website.model import Episode, SubtitleGroup, WebsiteBangumi

base_url = str(cfg.share_dmhy_url)


def fetch_url(url, **kwargs):
    ret = None
    try:
        ret = session.get(url, timeout=120, **kwargs, headers={"user-agent": "bgmi-cli"}).text
    except requests.ConnectionError:
        logger.error("Create connection to {}... failed", base_url)
        print_error("Check internet connection or try to set a DMHY mirror site with share_dmhy_url in config")

    return ret


def parse_bangumi_with_week_days(content, update_time, array_name) -> List[WebsiteBangumi]:
    content = re.sub("'\\+encodeURIComponent\\('(.*?)'\\)\\+'", "\\1", content)
    content = re.sub("encodeURIComponent\\('(.*?)'\\)", "'URLE#\\1'", content)
    r = re.compile(array_name + "\\.push\\(\\['(.*?)','(.*?)','(.*?)','(.*?)','(.*?)'\\]\\)")
    ret = r.findall(content)

    bangumi_list = []

    for bangumi_row in ret:
        (cover_url, name, keyword, subtitle_raw, _) = bangumi_row
        if keyword.startswith("URLE#"):
            keyword = urllib.parse.quote(keyword[5:])
        bangumi = WebsiteBangumi(id=keyword)
        cover = re.findall("(/images/.*)$", cover_url)[0]

        bs = BeautifulSoup(subtitle_raw, "html.parser")
        a_list = bs.find_all("a")

        for a in a_list:
            if not isinstance(a, Tag):
                continue
            subtitle_group_name = a.get_text(strip=True)
            subtitle_group_id_raw = re.findall("team_id%3A(.+)$", str(a["href"]))

            if (not subtitle_group_id_raw) or not subtitle_group_name:
                continue

            subtitle_group_id = subtitle_group_id_raw[0]

            bangumi.subtitle_group.append(SubtitleGroup(id=subtitle_group_id, name=subtitle_group_name))

        bangumi.name = name
        bangumi.update_day = update_time
        bangumi.id = keyword
        bangumi.cover = base_url + cover

        # append to bangumi_list
        bangumi_list.append(bangumi)

    return bangumi_list


def parse_subtitle_list(content):
    subtitle_list = []

    bs = BeautifulSoup(content, "html.parser")
    li_list = bs.find_all("li", {"class": "team-item"})

    for li in li_list:
        subtitle_group_name = li.span.a.get("title")
        subtitle_group_id_raw = re.findall(r"team_id\/(.+)$", li.span.a.get("href"))

        if (not subtitle_group_id_raw) or not subtitle_group_name:
            continue

        subtitle_group_id = subtitle_group_id_raw[0]
        # append to subtitle_list
        subtitle_list.append({"id": subtitle_group_id, "name": subtitle_group_name})

    return subtitle_list


def unique_subtitle_list(raw_list):
    ret = []
    id_list = list({i["id"] for i in raw_list})
    for row in raw_list:
        if row["id"] in id_list:
            ret.append(row)
            del id_list[id_list.index(row["id"])]

    return ret


class DmhySource(BaseWebsite):
    def search_by_keyword(self, keyword, count=None):
        """
        return a list of dict with at least 4 key: download, name, title, episode
        example:
        ```
            [
                {
                    'name':"路人女主的养成方法",
                    'download': 'magnet:?xt=urn:btih:what ever',
                    'title': "[澄空学园] 路人女主的养成方法 第12话 MP4 720p  完",
                    'episode': 12
                },
            ]
        ```
        :param keyword: search key word
        :type keyword: str
        :param count: how many page to fetch from website
        :type count: int

        :return: list of episode search result
        :rtype: list[dict]
        """
        if count is None:
            count = 3

        result = []
        search_url = base_url + "/topics/list/"
        for i in range(count):
            params = {"keyword": keyword, "page": i + 1}

            if os.environ.get("DEBUG", False):  # pragma: no cover
                print(search_url, params)

            r = fetch_url(search_url, params=params)
            bs = BeautifulSoup(r, "html.parser")

            table = bs.find("table", {"id": "topic_list"})
            if table is None:
                break
            tr_list = table.tbody.find_all("tr")
            for tr in tr_list:
                if "class" not in tr.attrs or len(tr.attrs["class"]) != 0:
                    continue
                td_list = tr.find_all("td")

                if td_list[1].a["class"][0] != "sort-2":
                    continue

                time_string = td_list[0].span.string
                name = keyword
                title = td_list[2].find("a", {"target": "_blank"}).get_text(strip=True)
                download = td_list[3].a["href"]
                episode, episode_count, is_batch = self.parse_episode_detail(title)
                t = int(time.mktime(time.strptime(time_string, "%Y/%m/%d %H:%M")))

                result.append(
                    Episode(
                        name=name,
                        title=title,
                        download=download,
                        episode=episode,
                        episode_count=episode_count,
                        is_batch=is_batch,
                        time=t,
                    )
                )

        return result

    def fetch_bangumi_calendar(self):
        week_days_mapping = [
            ("Sun", "sunarray"),
            ("Mon", "monarray"),
            ("Tue", "tuearray"),
            ("Wed", "wedarray"),
            ("Thu", "thuarray"),
            ("Fri", "friarray"),
            ("Sat", "satarray"),
        ]

        bangumi_list = []

        url = base_url + "/cms/page/name/programme.html"

        r = fetch_url(url)

        for update_day, array_name in week_days_mapping:
            b_list = parse_bangumi_with_week_days(r, update_day, array_name)
            bangumi_list.extend(b_list)

        return bangumi_list

    def _resolve_team_id(self, subtitle_name):
        """Look up team_id from calendar data by subtitle group name."""
        bangumi_list = self.fetch_bangumi_calendar()
        for b in bangumi_list:
            for sg in b.subtitle_group:
                if sg.name == subtitle_name:
                    return sg.id
        return None

    def search_by_tag(self, tag, subtitle=None, count=None):
        if count is None:
            count = 3

        result = []
        search_url = base_url + "/topics/list/"

        team_id = None
        if subtitle:
            team_id = self._resolve_team_id(subtitle)

        for i in range(count):
            params = {"keyword": tag, "page": i + 1}
            if team_id:
                params["team_id"] = team_id
            r = fetch_url(search_url, params=params)
            if not r:
                break
            bs = BeautifulSoup(r, "html.parser")
            table = bs.find("table", {"id": "topic_list"})
            if table is None:
                break
            tr_list = table.tbody.find_all("tr")
            for tr in tr_list:
                if "class" not in tr.attrs or len(tr.attrs["class"]) != 0:
                    continue
                td_list = tr.find_all("td")
                if td_list[1].a["class"][0] != "sort-2":
                    continue

                time_string = td_list[0].span.string
                title = td_list[2].find("a", {"target": "_blank"}).get_text(strip=True)
                download = td_list[3].a["href"]
                episode, episode_count, is_batch = self.parse_episode_detail(title)
                t = int(time.mktime(time.strptime(time_string, "%Y/%m/%d %H:%M")))

                subtitle_group = ""
                tag_list = td_list[2].find_all("span", {"class": "tag"})
                for span_tag in tag_list:
                    a = span_tag.find("a")
                    if a:
                        subtitle_group = a.get_text(strip=True)
                        break

                result.append(
                    Episode(
                        name=tag,
                        title=title,
                        subtitle_group=subtitle_group,
                        download=download,
                        episode=episode,
                        episode_count=episode_count,
                        is_batch=is_batch,
                        time=t,
                    )
                )

        return result

    def fetch_episode_of_bangumi(self, bangumi_id, max_page=cfg.max_path, subtitle_list=None):
        """
        get all episode by bangumi id
        example
        ```
            [
                {
                    "download": "magnet:?xt=urn:btih:e43b3b6b53dd9fd6af1199e112d3c7ff15",
                    "subtitle_group": "58a9c1c9f5dc363606ab42ec",
                    "title": "【喵萌奶茶屋】★七月新番★[来自深渊/Made in Abyss][07][GB][720P]",
                    "episode": 0,
                    "time": 1503301292
                },
            ]
        ```

        :param bangumi_id: bangumi_id
        :param subtitle_list: list of subtitle group
        :type subtitle_list: list
        :param max_page: how many page you want to crawl if there is no subtitle list
        :type max_page: int
        :return: list of bangumi
        :rtype: list[dict]
        """
        result = []
        keyword = bangumi_id
        search_url = base_url + "/topics/list/"
        for i in range(max_page):
            url = search_url + "?keyword=" + keyword + "&page=" + str(i + 1)

            if os.environ.get("DEBUG", False):  # pragma: no cover
                print(url)

            r = fetch_url(url)
            bs = BeautifulSoup(r, "html.parser")

            table = bs.find("table", {"id": "topic_list"})
            if table is None:
                break
            tr_list = table.tbody.find_all("tr")
            for tr in tr_list:
                if "class" not in tr.attrs or len(tr.attrs["class"]) != 0:
                    continue
                td_list = tr.find_all("td")

                if td_list[1].a["class"][0] != "sort-2":
                    continue

                time_string = td_list[0].span.string
                name = keyword
                title = td_list[2].find("a", {"target": "_blank"}).get_text(strip=True)
                download = td_list[3].a["href"]
                episode, episode_count, is_batch = self.parse_episode_detail(title)
                t = int(time.mktime(time.strptime(time_string, "%Y/%m/%d %H:%M")))
                subtitle_group = ""

                tag_list = td_list[2].find_all("span", {"class": "tag"})

                for tag in tag_list:
                    href = tag.a.get("href")
                    if href is None:
                        continue

                    team_id_raw = re.findall(r"team_id\/(.*)$", href)
                    if len(team_id_raw) == 0:
                        continue
                    subtitle_group = team_id_raw[0]

                if subtitle_list and subtitle_group not in subtitle_list:
                    continue

                if os.environ.get("DEBUG", False):  # pragma: no cover
                    print(name, title, subtitle_group, download, episode, t)

                result.append(
                    Episode(
                        title=title,
                        subtitle_group=subtitle_group,
                        download=download,
                        episode=episode,
                        episode_count=episode_count,
                        is_batch=is_batch,
                        time=t,
                    )
                )

        return result
