import time
from unittest import mock

import pytest

from bgmi.lib.table import Bangumi, Followed
from bgmi.main import main_for_test
from bgmi.script import ScriptRunner
from bgmi.website.base import BaseWebsite
from bgmi.website.model import Episode, SubtitleGroup, WebsiteBangumi
from tests.conftest import bangumi_name_1, bangumi_name_2


class FakeWebsite(BaseWebsite):
    """Deterministic in-memory website for offline CLI end-to-end tests."""

    def __init__(self) -> None:
        now = int(time.time())
        self._subtitle_groups = [
            SubtitleGroup(id="sg-1", name="MockSub"),
            SubtitleGroup(id="sg-2", name="AltSub"),
        ]
        self._bangumi = [
            WebsiteBangumi(
                id="fake-1",
                name="测试番剧A",
                update_day="Mon",
                cover="https://example.com/cover-a.jpg",
                subtitle_group=self._subtitle_groups,
                episodes=[
                    Episode(
                        name="测试番剧A",
                        title="[MockSub] 测试番剧A [01][720P][MP4]",
                        download="magnet:?xt=urn:btih:fakea01",
                        episode=1,
                        time=now,
                        subtitle_group="sg-1",
                    ),
                    Episode(
                        name="测试番剧A",
                        title="[MockSub] 测试番剧A [02][1080P][MP4]",
                        download="magnet:?xt=urn:btih:fakea02",
                        episode=2,
                        time=now,
                        subtitle_group="sg-1",
                    ),
                ],
            ),
            WebsiteBangumi(
                id="fake-2",
                name="测试番剧B",
                update_day="Tue",
                cover="https://example.com/cover-b.jpg",
                subtitle_group=[self._subtitle_groups[0]],
                episodes=[
                    Episode(
                        name="测试番剧B",
                        title="[MockSub] 测试番剧B [01][720P][MP4]",
                        download="magnet:?xt=urn:btih:fakeb01",
                        episode=1,
                        time=now,
                        subtitle_group="sg-1",
                    ),
                ],
            ),
        ]

    def fetch_bangumi_calendar(self) -> list[WebsiteBangumi]:
        return [b.model_copy(deep=True) for b in self._bangumi]

    def fetch_episode_of_bangumi(
        self,
        bangumi_id: str,
        max_page: int,
        subtitle_list: list[str] | None = None,
    ) -> list[Episode]:
        for b in self._bangumi:
            if b.id == bangumi_id:
                episodes = [e.model_copy(deep=True) for e in b.episodes]
                if subtitle_list:
                    episodes = [e for e in episodes if e.subtitle_group in subtitle_list]
                return episodes
        return []

    def fetch_single_bangumi(
        self,
        bangumi_id: str,
        subtitle_list: list[str] | None = None,
        max_page: int = 3,
    ) -> WebsiteBangumi | None:
        for b in self._bangumi:
            if b.id == bangumi_id:
                copy = b.model_copy(deep=True)
                if subtitle_list:
                    copy.episodes = [e for e in copy.episodes if e.subtitle_group in subtitle_list]
                return copy
        return None

    def search_by_keyword(self, keyword: str, count: int | None = None) -> list[Episode]:
        results = []
        for b in self._bangumi:
            for e in b.episodes:
                if keyword in e.title or keyword in b.name:
                    results.append(e.model_copy(deep=True))
        return results

    def search_by_tag(
        self,
        tag: str,
        subtitle: str | None = None,
        count: int | None = None,
    ) -> list[Episode]:
        results = self.search_by_keyword(tag, count=count)
        if subtitle:
            results = [e for e in results if subtitle in e.title]
        return results


@pytest.fixture(autouse=True)
def _fake_website():
    fake = FakeWebsite()
    with (
        mock.patch("bgmi.lib.fetch.website", fake),
        mock.patch("bgmi.lib.controllers.website", fake),
        mock.patch("bgmi.main.website", fake),
    ):
        yield fake


@pytest.fixture()
def bangumi_names(_fake_website):
    return [b.name for b in _fake_website.fetch_bangumi_calendar()]


@pytest.fixture()
def bangumi_subtitles(_fake_website):
    return [sg.name for sg in _fake_website.fetch_bangumi_calendar()[0].subtitle_group[:1]]


def test_gen_nginx_conf():
    main_for_test("gen nginx.conf --server-name _".split())


@pytest.mark.usefixtures("_clean_bgmi")
def test_cal_force_update():
    class MockWebsite(FakeWebsite):
        def fetch_bangumi_calendar(self):
            bangumi = super().fetch_bangumi_calendar()
            bangumi[0].update_day = "Unknown"
            return bangumi

    with mock.patch("bgmi.lib.controllers.website", MockWebsite()):
        main_for_test("cal -f".split())
        assert [
            x.name for x in Bangumi.all(Bangumi.update_day == "Unknown")
        ], "at least 1 bangumi's update_time is 'Unknown'"


def test_cal_config():
    main_for_test(["config", "--help"])


def test_install_refreshes_crontab():
    with (
        mock.patch("bgmi.main.create_dir"),
        mock.patch("bgmi.main.init_db"),
        mock.patch("bgmi.main.install_crontab") as install_crontab,
        mock.patch("bgmi.main.write_default_config"),
        mock.patch("bgmi.main.update_database"),
    ):
        main_for_test(["install", "--no-web"])

    install_crontab.assert_called_once()


@pytest.mark.usefixtures("_clean_bgmi")
def test_list_with_empty_seen_episodes():
    Bangumi(id="empty-seen", name="Empty Seen", update_day="Mon").save()
    Followed(bangumi_name="Empty Seen", episodes=set()).save()

    main_for_test(["list"])


@pytest.mark.usefixtures("_clean_bgmi")
def test_cal_with_empty_seen_episodes():
    Bangumi(id="empty-seen", name="Empty Seen", update_day="Mon").save()
    Followed(bangumi_name="Empty Seen", episodes=set()).save()

    main_for_test(["cal"])


@pytest.mark.usefixtures("_ensure_data")
def test_add():
    main_for_test(["add", bangumi_name_2, "--episode", "1"])
    assert Followed.get(Followed.bangumi_name == bangumi_name_2).status == Followed.STATUS_FOLLOWED
    assert Followed.get(Followed.bangumi_name == bangumi_name_2).episode == 1


@pytest.mark.usefixtures("_ensure_data")
def test_seen_forget():
    f = Followed.get(Followed.bangumi_name == bangumi_name_1)
    assert 2 in f.episodes
    main_for_test(["seen", "forget", bangumi_name_1, "2"])
    f = Followed.get(Followed.bangumi_name == bangumi_name_1)
    assert 2 not in f.episodes


@pytest.mark.usefixtures("_ensure_data")
def test_seen_mark():
    f = Followed.get(Followed.bangumi_name == bangumi_name_1)
    assert 3 not in f.episodes
    main_for_test(["seen", "mark", bangumi_name_1, "3"])
    f = Followed.get(Followed.bangumi_name == bangumi_name_1)
    assert 3 in f.episodes


@pytest.mark.usefixtures("_clean_bgmi")
def test_update(bangumi_names):
    main_for_test(["add", *bangumi_names])
    main_for_test(["update"])


@pytest.mark.usefixtures("_clean_bgmi")
def test_update_script():
    main_for_test(["update"])
    script_obj = ScriptRunner().get_model("TEST_BANGUMI")
    assert script_obj.episodes == {2, 3}, "TEST_BANGUMI from script_example.py episode should be {2, 3} after update"


@pytest.mark.usefixtures("_clean_bgmi")
def test_update_single(bangumi_names):
    name = bangumi_names[0]
    main_for_test(["add", name])
    main_for_test(["update", name])


@pytest.mark.usefixtures("_clean_bgmi")
def test_search(bangumi_names):
    main_for_test(["search", bangumi_names[0], "--regex-filter", ".*"])


@pytest.mark.usefixtures("_clean_bgmi")
def test_search_tag(bangumi_names, bangumi_subtitles):
    name = bangumi_names[0]
    subtitle = bangumi_subtitles[0]
    main_for_test(["search", "--tag", "--subtitle", subtitle, name, "--regex-filter", ".*720P.*"])


@pytest.mark.usefixtures("_clean_bgmi")
def test_delete(bangumi_names):
    name = bangumi_names[0]
    main_for_test(["add", name, "--episode", "0"])
    main_for_test(["delete", name])


@pytest.mark.usefixtures("_clean_bgmi")
def test_delete_batch(bangumi_names):
    main_for_test(["add", *bangumi_names, "--episode", "0"])
    main_for_test("delete  --clear-all --yes".split())


@pytest.mark.usefixtures("_clean_bgmi")
def test_filter(bangumi_names):
    name = bangumi_names[0]
    main_for_test(["add", name, "--episode", "0"])
    main_for_test(["filter", name, "--subtitle", "", "--exclude", "MKV", "--regex", "720p|720P"])
    f = Followed.get(Followed.bangumi_name == name)
    assert not f.include
    assert not f.subtitle


@pytest.mark.usefixtures("_clean_bgmi")
def test_fetch(bangumi_names):
    name = bangumi_names[0]
    main_for_test(["add", name, "--episode", "0"])
    main_for_test(["fetch", name])
