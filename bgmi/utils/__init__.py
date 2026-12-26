import functools
import gzip
import itertools
import json
import os
import re
import shutil
import sys
import tarfile
import time
import traceback
from io import BytesIO
from multiprocessing.pool import ThreadPool
from pathlib import Path
from shutil import move, rmtree
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple, TypeVar

import anime_episode_parser
import requests
import semver
from anime_episode_parser import parse_episode as _parse_episode
from loguru import logger
from packaging.version import Version
from requests import Response

from bgmi import __admin_version__, __version__
from bgmi.config import BGMI_PATH, IS_WINDOWS, cfg
from bgmi.lib.constants import SUPPORT_WEBSITE
from bgmi.session import session
from bgmi.website.model import Episode

F = TypeVar("F", bound=Callable[..., Any])

if (
    IS_WINDOWS and "bash" not in os.getenv("SHELL", "").lower() and "zsh" not in os.getenv("SHELL", "").lower()
):  # pragma: no cover
    GREEN = ""
    YELLOW = ""
    RED = ""
    COLOR_END = ""
else:
    GREEN = "\033[1;32m"
    YELLOW = "\033[1;33m"
    RED = "\033[1;31m"
    COLOR_END = "\033[0m"


def print_info(message: str, indicator: bool = True) -> None:
    logger.info(message)


def print_success(message: str, indicator: bool = True) -> None:
    logger.info(message)


def print_warning(message: str, indicator: bool = True) -> None:
    logger.warning(message)


def print_error(message: str, stop: bool = True, indicator: bool = True) -> None:
    logger.error(message)
    if stop:
        sys.exit(1)


def print_version() -> str:
    return """BGmi {c}ver. {v}{e} built by {c}RicterZ{e} with ❤️

Github: https://github.com/BGmi/BGmi
Email: ricterzheng@gmail.com
Blog: https://ricterz.me""".format(
        c=YELLOW, v=__version__, e=COLOR_END
    )


def test_connection() -> bool:
    try:
        for website in SUPPORT_WEBSITE:
            if cfg.data_source == website["id"]:
                session.request("head", website["url"], timeout=10)
    except requests.RequestException:
        return False
    return True


def bug_report() -> None:  # pragma: no cover
    print_error(
        "It seems that no bangumi found, if https://bangumi.moe can \n    be opened "
        "normally, please submit issue at: https://github.com/BGmi/BGmi/issues"
    )


def get_terminal_col() -> int:  # pragma: no cover
    w, h = shutil.get_terminal_size()
    return w


FRONTEND_NPM_URL = "https://registry.npmjs.com/bgmi-frontend/"
FRONTEND_GITHUB_RELEASES_URL = "https://api.github.com/repos/BGmi/BGmi-frontend/releases"


@functools.lru_cache
def npm_package_manifest() -> Dict[str, Any]:
    r = session.get(FRONTEND_NPM_URL, timeout=60)
    r.raise_for_status()
    return r.json()  # type: ignore


@functools.lru_cache
def latest_npm_package_version() -> semver.VersionInfo:
    r = npm_package_manifest()
    versions = sorted([semver.VersionInfo.parse(x) for x in r["versions"]])

    available_versions = [v for v in versions if all(v.match(r) for r in __admin_version__)]

    if not available_versions:
        print_error("failed to find available web-ui versions")

    return max(available_versions)


@functools.lru_cache
def github_release_manifest() -> List[Dict[str, Any]]:
    r = session.get(FRONTEND_GITHUB_RELEASES_URL, timeout=60)
    r.raise_for_status()
    return r.json()  # type: ignore


def _github_release_version(release: Dict[str, Any]) -> semver.VersionInfo:
    tag = release["tag_name"].removeprefix("v")
    return semver.VersionInfo.parse(tag)


def _github_release_asset(release: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    for asset in release.get("assets", []):
        if asset.get("name", "").endswith(".tgz"):
            return asset  # type: ignore
    return None


@functools.lru_cache
def latest_github_release() -> Tuple[semver.VersionInfo, Dict[str, Any], Dict[str, Any]]:
    releases = github_release_manifest()
    candidates = []
    for release in releases:
        if release.get("draft") or release.get("prerelease"):
            continue
        asset = _github_release_asset(release)
        if asset is None:
            continue
        try:
            release_version = _github_release_version(release)
        except ValueError:
            continue
        if all(release_version.match(r) for r in __admin_version__):
            candidates.append((release_version, release, asset))

    if not candidates:
        raise RuntimeError("failed to find available web-ui GitHub release")

    return max(candidates, key=lambda item: item[0])


def latest_frontend_version() -> semver.VersionInfo:
    try:
        version, _, _ = latest_github_release()
        return version
    except Exception as e:
        logger.warning("failed to check GitHub frontend release, fallback to npm: {}", e)
        return latest_npm_package_version()


def _is_newer_version(available: str, current: str) -> bool:
    return Version(available) > Version(current)


def check_update(mark: bool = True) -> None:
    def update() -> None:
        try:
            print_info("Checking update ...")
            pypi = session.get("https://pypi.org/pypi/bgmi/json", timeout=60).json()
            version = pypi["info"]["version"]

            with open(os.path.join(BGMI_PATH, "latest"), "w", encoding="utf8") as f:
                f.write(version)

            if _is_newer_version(version, __version__):
                print_warning(
                    "Please update bgmi to the latest version {}{}{}."
                    "\nThen execute `bgmi upgrade` to migrate database".format(GREEN, version, COLOR_END)
                )
            else:
                print_success("Your BGmi is the latest version.")

            if cfg.front_static_path.joinpath("package.json").exists():
                admin_version = latest_frontend_version()

                with open(os.path.join(cfg.front_static_path, "package.json"), encoding="utf8") as f:
                    local_version = semver.VersionInfo.parse(json.loads(f.read())["version"])

                if admin_version > local_version:
                    get_web_admin(method="update")
            else:
                print_info("Use 'bgmi install' to install BGmi frontend / download delegate")
            if not mark:
                update()
                raise SystemExit
        except Exception as e:
            print_warning(f"Error occurs when checking update, {e!s}")

    version_file = BGMI_PATH.joinpath("version")
    if not version_file.exists():
        with version_file.open("w", encoding="utf8") as f:
            f.write(str(int(time.time())))
        update()

    try:
        data = int(version_file.read_text(encoding="utf8"))
        if time.time() - 7 * 24 * 3600 > data:
            version_file.write_text(str(int(time.time())), encoding="utf8")
            update()
    except ValueError:
        pass


def parse_episode_detail(episode_title: str) -> Tuple[int, int, bool]:
    """Parse episode start, episode count, and whether the title is a batch release.

    Returns ``(episode, episode_count, is_batch)``:
    - Single episode: ``(ep, 1, False)``
    - Known-range batch: ``(start, count, True)`` where ``count > 1``
    - Pure season-pack / unknown-range batch: ``(0, 0, True)``
    - Unparseable: ``(0, 0, False)``
    """
    parse_info = getattr(anime_episode_parser, "parse_episode_info", None)
    if callable(parse_info):
        info = parse_info(episode_title)
        start = info.start or 0
        count = info.count or 0
        if info.is_batch:
            if start > 0 and count > 1:
                return start, count, True
            return 0, 0, True
        if start > 0 and count == 1:
            return start, 1, False
        return 0, 0, False

    # Compatibility fallback for anime-episode-parser == 0.0.15
    s, c = _parse_episode(episode_title)
    if c is not None and c > 1 and s is not None and s > 0:
        return s, c, True
    if c == 1 and s is not None and s > 0:
        return s, 1, False
    return 0, 0, False


def parse_episode(episode_title: str) -> int:
    episode, episode_count, is_batch = parse_episode_detail(episode_title)
    if not is_batch and episode_count == 1:
        return episode
    return 0


_slash_pattern = re.compile(r"/+")


def normalize_path(url: str) -> str:
    """
    normalize link to path
    """
    url = _slash_pattern.sub("/", url)
    illegal_char = [":", "*", "?", '"', "<", ">", "|", "'"]
    for char in illegal_char:
        url = url.replace(char, "")

    return url.lstrip("/")


def bangumi_save_path(bangumi_name: str) -> Path:
    name = normalize_path(bangumi_name)

    r = cfg.save_path_map.get(name)
    if r is None:
        return cfg.save_path.joinpath(name)

    if r.is_absolute():
        return r

    return cfg.save_path.joinpath(r)


def get_web_admin(method: str) -> None:
    print_info(f"{method[0].upper() + method[1:]}ing BGmi frontend")
    try:
        admin_version, release, asset = latest_github_release()
        version = {
            "version": str(admin_version),
            "source": "github",
            "tag_name": release["tag_name"],
            "html_url": release["html_url"],
            "asset": asset["name"],
        }
        tar_url = asset["browser_download_url"]
    except requests.exceptions.ConnectionError:
        print_warning("failed to download web admin from GitHub release, fallback to npm")
    except json.JSONDecodeError:
        print_warning("failed to download web admin from GitHub release, fallback to npm")
    except Exception as e:
        print_warning(f"failed to find BGmi frontend GitHub release, fallback to npm: {e!s}")
    else:
        _install_web_admin_from_tarball(method=method, tar_url=tar_url, version=version)
        return

    try:
        admin_version = latest_npm_package_version()
        r = npm_package_manifest()
        version = r["versions"][str(admin_version)]
        tar_url = version["dist"]["tarball"]
    except requests.exceptions.ConnectionError:
        print_warning("failed to download web admin")
        return
    except json.JSONDecodeError:
        print_warning("failed to download web admin")
        return

    _install_web_admin_from_tarball(method=method, tar_url=tar_url, version=version)


def _install_web_admin_from_tarball(method: str, tar_url: str, version: Dict[str, Any]) -> None:
    tar = session.get(tar_url, timeout=60)
    tar.raise_for_status()
    admin_zip = BytesIO(tar.content)
    with gzip.GzipFile(fileobj=admin_zip) as f:
        tar_file = BytesIO(f.read())

    if cfg.front_static_path.exists():
        rmtree(cfg.front_static_path)
    cfg.front_static_path.mkdir(parents=True, exist_ok=True)

    with tarfile.open(fileobj=tar_file) as tar_file_obj:
        tar_file_obj.extractall(path=cfg.front_static_path)

    for file in os.listdir(os.path.join(cfg.front_static_path, "package", "dist")):
        move(
            os.path.join(cfg.front_static_path, "package", "dist", file),
            os.path.join(cfg.front_static_path, file),
        )

    with open(os.path.join(cfg.front_static_path, "package.json"), "w+", encoding="utf8") as pkg:
        pkg.write(json.dumps(version, ensure_ascii=False, indent=2))
    print_success("Web admin page {} successfully. version: {}".format(method, version["version"]))


def convert_cover_url_to_path(cover_url: str) -> Tuple[str, str]:
    """
    convert bangumi cover to file path

    :param cover_url: bangumi cover path
    :type cover_url:str
    :rtype: str,str
    :return: dir_path, file_path
    """

    cover_url = normalize_path(cover_url)
    file_path = os.path.join(cfg.save_path, ".cover")
    file_path = os.path.join(file_path, cover_url)
    dir_path = os.path.dirname(file_path)

    return dir_path, file_path


def download_file(url: str) -> Optional[Response]:
    logger.debug("downloading {}", url)
    if url.startswith(("https://", "http://")):
        print_info(f"Download: {url}")
        try:
            return session.get(url, timeout=60)
        except requests.exceptions.RequestException as e:
            print_warning(f"Failed to download {url}: {e}")
            logger.warning("Failed to download {}: {}", url, e)
    return None


T = TypeVar("T")


def chunks(iterable: Iterable[T], size: int) -> Iterable[Iterable[T]]:
    it = iter(iterable)
    chunk = tuple(itertools.islice(it, size))
    while chunk:
        yield chunk
        chunk = tuple(itertools.islice(it, size))


def download_cover(cover_url_list: List[str]) -> None:
    cover_url_list = [url for url in cover_url_list if url]
    if not cover_url_list:
        return

    p = ThreadPool(3)
    content_list = []

    for chunk in chunks(cover_url_list, 9):
        content_list.extend(p.map(download_file, chunk))
    p.close()

    for index, r in enumerate(content_list):
        if not r:
            continue

        dir_path, file_path = convert_cover_url_to_path(cover_url_list[index])
        if not os.path.exists(dir_path):
            os.makedirs(dir_path)
        with open(file_path, "wb") as f:
            f.write(r.content)


def episode_filter_regex(data: List[Episode], regex: Optional[str] = None) -> List[Episode]:
    """

    :param data: list of bangumi dict
    :param regex: regex
    """
    if regex:
        try:
            match = re.compile(regex)
            data = [s for s in data if match.findall(s.title)]
        except re.error as e:
            if os.getenv("DEBUG"):  # pragma: no cover
                traceback.print_exc()
                raise e
            print_warning(f"can't compile regex {regex}, skipping filter by regex")

    if cfg.enable_global_filters:
        exclude_keywords = [t.strip().lower() for t in cfg.global_filters]
        data = [x for x in data if not x.contains_any_words(exclude_keywords)]

    return data
