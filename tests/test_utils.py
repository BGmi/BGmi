import shutil
from pathlib import Path
from typing import List, Tuple
from unittest import mock

from bgmi.config import cfg
from bgmi.front.index import get_player
from bgmi.utils import (
    _is_newer_version,
    episode_filter_regex,
    latest_github_release,
    parse_episode,
    parse_episode_detail,
)
from bgmi.website.model import Episode

_episode_cases: List[Tuple[str, int]] = [
    (
        "[YMDR][哥布林殺手][Goblin Slayer][2018][01][1080p][AVC][JAP][BIG5][MP4-AAC][繁中]",
        1,
    ),
    (
        (
            "I.Became.a.Legend.after.My.10.Year.Long.Last.Stand.S01E01."
            "When.I.Returned.Home.Id.Become.a.Hero.1080p.CR.WEB-DL.AAC2.0.H.264-VARYG.mkv"
        ),
        1,
    ),
    ("弱弱老师.Yowayowa.Sensei.S01..1080p.UNCENSORED.ADN.WEB-DL [2026]", 0),
    ("【安達與島村】【第二話】【1080P】【繁體中文】【AVC】", 2),
    ("のんのんびより のんすとっぷ 第02话 BIG5 720p MP4", 2),
    ("OVA 噬血狂袭 Strike the Blood IV [E01][720P][GB][BDrip]", 1),
    ("Kumo Desu ga, Nanika - 01 v2 [1080p][繁体]", 1),
    ("Re Zero Isekai Seikatsu S02 - 17 [Baha][1080p][AVC AAC]", 17),
    # range as 0
    ("[从零开始的异世界生活 第二季_Re Zero S2][34-35][繁体][720P][MP4]", 0),
    ("Strike The Blood IV][OVA][05-06][1080P][GB][MP4]", 0),
    ("[Legend of the Galactic Heroes 银河英雄传说][全110话+外传+剧场版][MKV][外挂繁中]", 0),
    ("不知道什么片 全二十话", 0),
    ("不知道什么片 全20话", 0),
    (
        (
            "[Lilith-Raws] 如果究极进化的完全沉浸 RPG 比现实还更像垃圾游戏的话 / Full Dive - 02 [Baha][WEB-DL][1080p][AVC AAC][CHT][MP4]"
        ),
        2,
    ),
    (
        "[Lilith-Raws] 86 - Eighty Six - 01 [Baha][WEB-DL][1080p][AVC AAC][CHT][MP4]",
        1,
    ),
    (
        (
            "六四位元字幕组★躲在超市后门抽烟的两人 Super no Ura de Yani Suu Futari"
            "★07(abema先行版)★1920x1080★AVC AAC MP4★繁体中文"
        ),
        7,
    ),
    (
        (
            "[7³ACG] 躲在超市后门抽烟的两人/Super no Ura de Yani Suu Futari S01 | "
            "01-12 [简繁字幕] WEBRip 1080p AV1 AAC 2.0"
        ),
        0,
    ),
    ("[银色子弹字幕组][名侦探柯南][第1068集 圆谷光彦的侦探笔记][简日双语MP4][1080P]", 1068),
    ("[银色子弹字幕组][名侦探柯南][第1071集 工藤优作的推理秀（前篇）][简日双语MP4][1080P]", 1071),
]


def test_episode_parse():
    for title, episode in _episode_cases:
        assert (
            parse_episode(title) == episode
        ), f"\ntitle: {title!r}\nepisode: {episode}\nparsed episode: {parse_episode(title)}"


def test_parse_episode_detail():
    assert parse_episode_detail("[NEST] 愚者之夜 / Fool Night [01-12Fin][1080p][简繁日内封]") == (1, 12, True)
    assert parse_episode_detail("[SubGroup] 愚者之夜 S01E01~12 [1080p][WEB-DL]") == (1, 12, True)
    assert parse_episode_detail("[SubGroup] 愚者之夜 [S01][1080p]") == (0, 0, True)
    assert parse_episode_detail("[SubGroup] Anime (2024-2025) [1080p][x265][10bit][A1B2C3D4]") == (0, 0, False)
    assert parse_episode_detail("[NEST] Fool Night - 03 [1080p].mkv") == (3, 1, False)


def test_remove_dupe():
    e = Episode.remove_duplicated_bangumi(
        [
            Episode(name="1", title="1", download="1", episode=1),
            Episode(name="1", title="1", download="1", episode=1),
            Episode(name="2", title="2", download="2", episode=2),
            Episode(name="2", title="2", download="2", episode=2),
            Episode(name="3", title="3", download="3", episode=3),
            Episode(name="5", title="5", download="5", episode=5),
        ]
    )
    assert len(e) == 4, e
    assert {x.episode for x in e} == {1, 2, 3, 5}


def test_episode_regex():
    e = episode_filter_regex(
        [
            Episode(name="1", title="720", download="1", episode=1),
            Episode(name="2", title="1080", download="1", episode=1),
            Episode(name="2", title="23", download="2", episode=2),
            Episode(name="1", title="17202", download="2", episode=2),
            Episode(name="3", title="..71..", download="3", episode=3),
            Episode(name="5", title="no", download="5", episode=5),
        ],
        ".*720.*",
    )
    assert len(e) == 2, e
    assert {x.name for x in e} == {"1"}


def test_episode_exclude_word():
    assert Episode(title="a b c", download="").contains_any_words(["a"])
    assert Episode(title="A B c", download="").contains_any_words(["a", "b"])
    assert not Episode(title="a b c", download="").contains_any_words(["d", "ab"])


def test_latest_github_release_selects_compatible_tgz_asset():
    latest_github_release.cache_clear()
    with mock.patch(
        "bgmi.utils.github_release_manifest",
        return_value=[
            {
                "tag_name": "v1.9.9",
                "draft": False,
                "prerelease": False,
                "assets": [{"name": "bgmi-frontend-1.9.9.tgz"}],
            },
            {
                "tag_name": "v2.1.3",
                "draft": False,
                "prerelease": False,
                "assets": [{"name": "bgmi-frontend-2.1.3.tgz"}],
            },
        ],
    ):
        version, release, asset = latest_github_release()

    assert str(version) == "2.1.3"
    assert release["tag_name"] == "v2.1.3"
    assert asset["name"] == "bgmi-frontend-2.1.3.tgz"


def test_newer_version_compares_numeric_components():
    assert _is_newer_version("10.0.0", "9.9.9")
    assert _is_newer_version("5.0.10", "5.0.9")
    assert _is_newer_version("5.0.0", "5.0.0b1")
    assert _is_newer_version("5.0.0b2", "5.0.0b1")
    assert not _is_newer_version("5.0.9", "5.0.10")


def test_get_player():
    shutil.rmtree(cfg.save_path.joinpath("test-save-path"), ignore_errors=True)

    cfg.save_path.joinpath("test-save-path")
    cfg.save_path_map["test-save-path"] = Path("./test-save-path/ss/")

    shutil.copytree(
        Path(__file__).joinpath("../fixtures/test-save-path").resolve(), cfg.save_path.joinpath("test-save-path")
    )

    assert get_player("test-save-path") == {
        1: {"path": "/test-save-path/ss/1/q/bigger.mkv"},
        2: {"path": "/test-save-path/ss/2/2.mp4"},
    }
