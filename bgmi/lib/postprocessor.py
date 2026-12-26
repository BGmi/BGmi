"""Post-download processor: move completed downloads to formatted paths."""

import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Set, Tuple

from loguru import logger

from bgmi.config import cfg
from bgmi.lib.download import get_download_driver
from bgmi.lib.season import strip_season_suffix
from bgmi.lib.table import Download, Followed
from bgmi.plugin.download import DownloadStatus
from bgmi.utils import normalize_path, parse_episode, print_error, print_info, print_success

VIDEO_EXTENSIONS = {".mp4", ".mkv", ".avi", ".webm", ".flv", ".rmvb", ".mov", ".ts"}
SUBTITLE_EXTENSIONS = {".ass", ".srt", ".ssa", ".vtt"}

_EXTRA_DIR_NAMES = {
    "sp",
    "sps",
    "special",
    "specials",
    "extra",
    "extras",
    "bonus",
    "ova",
    "oad",
    "pv",
    "cm",
    "menu",
    "menus",
    "bdmenu",
    "preview",
    "previews",
    "ncop",
    "nced",
    "op",
    "ed",
    "oped",
    "creditless",
    "scan",
    "scans",
    "font",
    "fonts",
    "cd",
    "cds",
    "ost",
    "music",
    "特典",
    "特典映像",
    "映像特典",
    "扫图",
    "字体",
}

_EXTRA_TOKEN_PATTERN = re.compile(
    r"^(?:ncop|nced|op|ed|pv|cm|menu|bdmenu|preview|trailer|teaser|"
    r"sp|ova|oad|extra|extras|bonus|scan|scans|font|fonts)\d*$",
    re.IGNORECASE,
)
_EXTRA_SPECIAL_TOKEN_PATTERN = re.compile(r"^specials?\d+$|^specials$", re.IGNORECASE)
_EXTRA_BRACKETED_SPECIAL_PATTERN = re.compile(r"[\[【(（]\s*special\s*[\]】)）]", re.IGNORECASE)
_EXTRA_ZH_PATTERN = re.compile(r"特典|预告|預告|宣传|宣傳|番外|特别篇|特別篇")
_TOKEN_SPLIT_PATTERN = re.compile(r"[\s._\-\[\]()【】（）]+")


@dataclass
class BatchMoveResult:
    moved_episodes: Set[int] = field(default_factory=set)
    failed_files: List[str] = field(default_factory=list)
    skipped_extras: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.moved_episodes) and not self.failed_files


def format_path(
    bangumi_name: str,
    season: int,
    episode: int,
    suffix: str,
    title: str,
) -> Path:
    """Apply the path formatter template and return the target path."""
    formatted = cfg.path_formatter.format(
        name=normalize_path(bangumi_name),
        season=season,
        episode=episode,
        suffix=suffix,
        title=title,
    )
    return cfg.save_path / formatted


def _pick_video_file(files: List[str]) -> str | None:
    """Pick the first video file from the list. Falls back to first file if no video found."""
    for f in files:
        if Path(f).suffix.lower() in VIDEO_EXTENSIONS:
            return f
    return files[0] if files else None


def _resolve_followed_meta(bangumi_name: str) -> Tuple[int, int, str]:
    try:
        followed = Followed.get(Followed.bangumi_name == bangumi_name)
        season = followed.season
        episode_offset = followed.episode_offset
        name = followed.display_name or strip_season_suffix(bangumi_name)
    except Followed.NotFoundError:
        season = 1
        episode_offset = 0
        name = strip_season_suffix(bangumi_name)
    return season, episode_offset, name


def _find_task_download_root(files: List[str]) -> Optional[Path]:
    """Return the .downloads/<uuid> directory for a task, or None if not under .downloads."""
    if not files:
        return None

    first = Path(files[0])
    parts = first.parts
    for idx, part in enumerate(parts):
        if part == ".downloads":
            # Must have at least <uuid> and a file/subdir inside it (never return .downloads itself)
            if idx + 2 < len(parts):
                return Path(*parts[: idx + 2])
            return None

    return None


def _is_extra_file(path: Path, root: Optional[Path] = None) -> bool:
    """Return True if the file or its torrent-relative parent folder is non-main-episode content."""
    if root is not None:
        try:
            rel_parts = path.relative_to(root).parts[:-1]
        except ValueError:
            rel_parts = ()
    else:
        rel_parts = ()

    for folder in rel_parts:
        normalized_folder = folder.strip().lower()
        if normalized_folder in _EXTRA_DIR_NAMES:
            return True
        if _EXTRA_ZH_PATTERN.search(folder):
            return True

    stem = path.stem
    if _EXTRA_ZH_PATTERN.search(stem) or _EXTRA_BRACKETED_SPECIAL_PATTERN.search(stem):
        return True

    for token in _TOKEN_SPLIT_PATTERN.split(stem):
        if not token:
            continue
        if _EXTRA_TOKEN_PATTERN.match(token) or _EXTRA_SPECIAL_TOKEN_PATTERN.match(token):
            return True

    return False


def _move_matching_subtitles(video_src: Path, video_target: Path, all_files: List[str]) -> List[Path]:
    """Move external subtitles matching video_src's stem alongside video_target."""
    moved: List[Path] = []
    video_stem = video_src.stem

    for f in all_files:
        sub_path = Path(f)
        if sub_path == video_src or sub_path.parent != video_src.parent:
            continue
        if sub_path.suffix.lower() not in SUBTITLE_EXTENSIONS:
            continue
        if not sub_path.name.startswith(video_stem):
            continue
        if len(sub_path.name) <= len(video_stem) or sub_path.name[len(video_stem)] != ".":
            continue
        if not sub_path.exists():
            continue

        remainder = sub_path.name[len(video_stem) :]
        sub_target = video_target.parent / f"{video_target.stem}{remainder}"
        sub_target.parent.mkdir(parents=True, exist_ok=True)
        print_success(f"Moving subtitle {sub_path} -> {sub_target}")
        shutil.move(str(sub_path), str(sub_target))
        moved.append(sub_target)

    return moved


def move_to_formatted_path(dl: Download, files: List[str]) -> bool:
    """Move the first video file (and matching subtitles) to formatter-determined location.

    Returns True if move succeeded, False otherwise.
    """
    season, episode_offset, name = _resolve_followed_meta(dl.bangumi_name)

    target_file = _pick_video_file(files)
    if not target_file:
        return False

    src = Path(target_file)
    if not src.exists():
        logger.warning("File not found, skipping: {}", target_file)
        return False

    suffix = src.suffix.lstrip(".")
    target = format_path(
        bangumi_name=name,
        season=season,
        episode=dl.episode + episode_offset,
        suffix=suffix,
        title=dl.title,
    )
    target.parent.mkdir(parents=True, exist_ok=True)

    print_success(f"Moving {src} -> {target}")
    shutil.move(str(src), str(target))
    _move_matching_subtitles(src, target, files)
    return True


def move_batch_to_formatted_path(dl: Download, files: List[str]) -> BatchMoveResult:
    """Move all main-episode video files (and matching subtitles) in a batch download."""
    result = BatchMoveResult()
    season, episode_offset, name = _resolve_followed_meta(dl.bangumi_name)
    task_root = _find_task_download_root(files)

    video_files = [f for f in files if Path(f).suffix.lower() in VIDEO_EXTENSIONS]
    for file_str in video_files:
        src = Path(file_str)
        if not src.exists():
            logger.warning("Batch file not found, skipping: {}", file_str)
            result.failed_files.append(file_str)
            continue

        if _is_extra_file(src, root=task_root):
            logger.info("Skipping non-main-episode file in batch: {}", file_str)
            result.skipped_extras.append(file_str)
            continue

        ep = parse_episode(src.name)
        if ep <= 0:
            logger.warning("Failed to parse episode number from batch file: {}", file_str)
            result.failed_files.append(file_str)
            continue

        if ep in result.moved_episodes:
            logger.warning("Duplicate episode {} in batch task {}, keeping: {}", ep, dl.title, file_str)
            result.failed_files.append(file_str)
            continue

        suffix = src.suffix.lstrip(".")
        target = format_path(
            bangumi_name=name,
            season=season,
            episode=ep + episode_offset,
            suffix=suffix,
            title=src.stem,
        )
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            print_success(f"Moving {src} -> {target}")
            shutil.move(str(src), str(target))
            _move_matching_subtitles(src, target, files)
            result.moved_episodes.add(ep)
        except Exception as e:
            logger.warning("Failed to move batch file {} -> {}: {}", src, target, e)
            result.failed_files.append(file_str)

    return result


def _cleanup_download_dir(files: List[str]) -> None:
    """Remove the .downloads/<uuid>/ directory after successful move.

    Handles nested torrent directories (.downloads/<uuid>/<torrent_dir>/...)
    and refuses to delete the .downloads root itself.
    """
    if not files:
        return

    task_root = _find_task_download_root(files)
    if task_root is not None:
        if task_root.exists():
            shutil.rmtree(task_root, ignore_errors=True)
        return

    src_dir = Path(files[0]).parent
    if src_dir.name == ".downloads":
        logger.warning("Refusing to remove .downloads root directory: {}", src_dir)
        return

    if src_dir.exists():
        shutil.rmtree(src_dir, ignore_errors=True)


def _record_moved_episodes(bangumi_name: str, episodes: Set[int]) -> None:
    if not episodes:
        return
    try:
        followed = Followed.get(Followed.bangumi_name == bangumi_name)
    except Followed.NotFoundError:
        return
    followed.episodes.update(episodes)
    followed.status = Followed.STATUS_UPDATED
    followed.updated_time = int(time.time())
    followed.save()


def process_completed_downloads() -> None:
    """Check all DOWNLOADING tasks, move completed ones to formatted paths."""
    if not cfg.enable_path_formatter:
        return

    driver = get_download_driver(cfg.download_delegate)
    downloads = Download.get_all_downloads(status=Download.STATUS_DOWNLOADING)

    for dl in downloads:
        if not dl.task_id:
            continue

        try:
            status = driver.get_status(dl.task_id)
        except Exception as e:
            logger.warning("Failed to get status for task {}: {}", dl.task_id, e)
            continue

        if status == DownloadStatus.done:
            print_info(f"Download complete: {dl.title}")
            try:
                files = driver.get_files(dl.task_id)
                if not files:
                    logger.warning("No files found for completed task {}, will retry", dl.task_id)
                    continue

                if getattr(dl, "is_batch", False) is True:
                    batch_result = move_batch_to_formatted_path(dl, files)
                    if batch_result.moved_episodes:
                        _record_moved_episodes(dl.bangumi_name, batch_result.moved_episodes)

                    if batch_result.failed_files:
                        logger.warning(
                            "Batch post-processing had {} failed/unparsed file(s) for {}; "
                            "preserving download directory: {}",
                            len(batch_result.failed_files),
                            dl.title,
                            batch_result.failed_files,
                        )
                        continue

                    if not batch_result.moved_episodes:
                        logger.warning(
                            "No main-episode video files moved for batch task {}; preserving download directory",
                            dl.title,
                        )
                        continue
                else:
                    if not move_to_formatted_path(dl, files):
                        logger.warning("Move failed for {}, will retry", dl.title)
                        continue

                _cleanup_download_dir(files)

                try:
                    driver.remove_download(dl.task_id)
                except Exception as e:
                    logger.warning("Failed to remove task {} from downloader: {}", dl.task_id, e)

                dl.downloaded()
            except Exception as e:
                print_error(f"Failed to post-process {dl.title}: {e}", stop=False)
                logger.exception("Post-processing error for {}", dl.title)

        elif status == DownloadStatus.error:
            logger.error("Download failed: {}", dl.title)
            dl.status = Download.STATUS_NOT_DOWNLOAD
            dl.save()
