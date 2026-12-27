"""Tests for batch torrent downloading, deduplication, migration, and postprocessing."""

import sqlite3
import tempfile
from pathlib import Path
from unittest import mock

import pytest

from bgmi.lib.controllers import download_episodes, download_previous_failed_downloads
from bgmi.lib.postprocessor import (
    _cleanup_download_dir,
    _is_extra_file,
    move_batch_to_formatted_path,
    process_completed_downloads,
)
from bgmi.lib.table import Download, Followed, Session
from bgmi.lib.update import _migrate_download_table
from bgmi.plugin.download import DownloadStatus
from bgmi.website.model import Episode


@pytest.fixture()
def _followed_fool_night(_clean_bgmi):
    with Session.begin() as tx:
        tx.add(Followed(bangumi_name="愚者之夜", episodes=set(), season=1))
    yield
    with Session.begin() as tx:
        tx.query(Download).delete()
        tx.query(Followed).delete()


class TestBatchDownloadStrategy:
    def test_single_episodes_present_never_downloads_batch(self, _followed_fool_night, mock_download_driver):
        followed = Followed.get(Followed.bangumi_name == "愚者之夜")
        episodes = [
            Episode(
                name="愚者之夜",
                title="[NEST] 愚者之夜 [01-12Fin][1080p]",
                download="magnet:?xt=urn:btih:batch01",
                episode=1,
                episode_count=12,
                is_batch=True,
                time=200,
            ),
            Episode(
                name="愚者之夜",
                title="[Sub] 愚者之夜 [01][1080p]",
                download="magnet:?xt=urn:btih:ep01",
                episode=1,
                episode_count=1,
                is_batch=False,
                time=100,
            ),
        ]

        download_episodes(episodes, followed)

        assert mock_download_driver.add_download.call_count == 1
        called_url = mock_download_driver.add_download.call_args.kwargs["url"]
        assert "ep01" in called_url
        assert "batch01" not in called_url
        assert Followed.get(Followed.bangumi_name == "愚者之夜").episodes == {1}

    def test_batch_only_downloads_once_and_does_not_prematurely_mark_episodes(
        self, _followed_fool_night, mock_download_driver
    ):
        followed = Followed.get(Followed.bangumi_name == "愚者之夜")
        batch_list = [
            Episode(
                name="愚者之夜",
                title="[NEST] 愚者之夜 [01-12Fin][1080p]",
                download="magnet:?xt=urn:btih:batch12",
                episode=1,
                episode_count=12,
                is_batch=True,
                time=200,
            ),
            Episode(
                name="愚者之夜",
                title="[Other] 愚者之夜 S01E01~12 [1080p]",
                download="magnet:?xt=urn:btih:batch12alt",
                episode=1,
                episode_count=12,
                is_batch=True,
                time=100,
            ),
        ]

        # First update --download submits exactly one batch torrent
        download_episodes(batch_list, followed)
        assert mock_download_driver.add_download.call_count == 1

        downloads = Download.all(Download.bangumi_name == "愚者之夜")
        assert len(downloads) == 1
        assert downloads[0].is_batch is True
        assert downloads[0].episode == 1
        assert downloads[0].episode_count == 12
        assert downloads[0].status == Download.STATUS_DOWNLOADING
        # Must NOT mark followed.episodes before postprocessing confirms files on disk
        assert Followed.get(Followed.bangumi_name == "愚者之夜").episodes == set()

        # Repeated update --download while STATUS_DOWNLOADING must NOT re-submit
        download_episodes(batch_list, Followed.get(Followed.bangumi_name == "愚者之夜"))
        assert mock_download_driver.add_download.call_count == 1

    def test_batch_skipped_when_all_episodes_already_covered(self, _followed_fool_night, mock_download_driver):
        followed = Followed.get(Followed.bangumi_name == "愚者之夜")
        followed.episodes = set(range(1, 13))
        followed.save()

        batch_list = [
            Episode(
                name="愚者之夜",
                title="[NEST] 愚者之夜 [01-12Fin][1080p]",
                download="magnet:?xt=urn:btih:batch12",
                episode=1,
                episode_count=12,
                is_batch=True,
            ),
        ]

        download_episodes(batch_list, Followed.get(Followed.bangumi_name == "愚者之夜"))
        mock_download_driver.add_download.assert_not_called()

    def test_unknown_range_batch_not_redownloaded_after_completion(self, _followed_fool_night, mock_download_driver):
        batch = Episode(
            name="愚者之夜",
            title="[Sub] 愚者之夜 [S01][1080p]",
            download="magnet:?xt=urn:btih:seasonpack",
            episode=0,
            episode_count=0,
            is_batch=True,
        )

        download_episodes([batch], Followed.get(Followed.bangumi_name == "愚者之夜"))
        assert mock_download_driver.add_download.call_count == 1

        dl = Download.get(Download.bangumi_name == "愚者之夜")
        dl.downloaded()

        download_episodes([batch], Followed.get(Followed.bangumi_name == "愚者之夜"))
        assert mock_download_driver.add_download.call_count == 1

    def test_unknown_range_batch_skipped_when_episodes_already_downloaded(
        self, _followed_fool_night, mock_download_driver
    ):
        followed = Followed.get(Followed.bangumi_name == "愚者之夜")
        followed.episodes = set(range(1, 13))
        followed.save()

        episodes = [
            Episode(
                name="愚者之夜",
                title="[NEST] 愚者之夜 [01-12Fin][1080p]",
                download="magnet:?xt=urn:btih:batch12",
                episode=1,
                episode_count=12,
                is_batch=True,
            ),
            Episode(
                name="愚者之夜",
                title="愚者之夜 Fool Night (2026) [S01] [1080p x264]",
                download="magnet:?xt=urn:btih:seasonpack2",
                episode=0,
                episode_count=0,
                is_batch=True,
            ),
        ]

        download_episodes(episodes, Followed.get(Followed.bangumi_name == "愚者之夜"))
        mock_download_driver.add_download.assert_not_called()

    def test_failed_batch_retry_preserves_batch_flags(self, _followed_fool_night, mock_download_driver):
        with Session.begin() as tx:
            tx.add(
                Download(
                    bangumi_name="愚者之夜",
                    title="[NEST] 愚者之夜 [01-12Fin][1080p]",
                    episode=1,
                    episode_count=12,
                    is_batch=True,
                    download="magnet:?xt=urn:btih:retrybatch",
                    status=Download.STATUS_NOT_DOWNLOAD,
                )
            )

        download_previous_failed_downloads()

        assert mock_download_driver.add_download.call_count == 1
        dl = Download.get(Download.bangumi_name == "愚者之夜")
        assert dl.is_batch is True
        assert dl.episode_count == 12
        assert dl.status == Download.STATUS_DOWNLOADING


class TestBatchPostprocessor:
    def test_extra_file_detection(self):
        root = Path("/bangumi/.downloads/uuid-1")
        assert _is_extra_file(root / "Show" / "Show - NCOP01 [1080p].mkv", root)
        assert _is_extra_file(root / "Show" / "Show - NCED01 [1080p].mkv", root)
        assert _is_extra_file(root / "Show" / "Show - PV02 [1080p].mkv", root)
        assert _is_extra_file(root / "Show" / "SP" / "Show 01.mkv", root)
        assert _is_extra_file(root / "Show" / "Extras" / "Menu01.mkv", root)
        assert _is_extra_file(root / "Show" / "Fonts" / "01.mkv", root)
        assert _is_extra_file(root / "Show" / "Show [OVA][01].mkv", root)
        assert not _is_extra_file(root / "Show" / "[NEST] Fool Night - 01 [1080p].mkv", root)
        assert not _is_extra_file(root / "Show" / "Fool.Night.S01E12.1080p.UNCENSORED.mkv", root)

    def test_batch_move_moves_all_episodes_subtitles_and_skips_extras(self, _followed_fool_night):
        with tempfile.TemporaryDirectory() as tmpdir:
            save_root = Path(tmpdir) / "bangumi"
            downloads_root = save_root / ".downloads"
            task_dir = downloads_root / "task-uuid-1"
            torrent_dir = task_dir / "[NEST] Fool Night [01-12Fin]"
            sp_dir = torrent_dir / "SP"
            sp_dir.mkdir(parents=True)

            files = []
            for ep in range(1, 13):
                vid = torrent_dir / f"[NEST] Fool Night - {ep:02d} [1080p][HEVC-10bit][A1B2C3D4].mkv"
                vid.write_text(f"video-{ep}")
                files.append(str(vid))
                sub_chs = torrent_dir / f"[NEST] Fool Night - {ep:02d} [1080p][HEVC-10bit][A1B2C3D4].chs.ass"
                sub_chs.write_text(f"sub-chs-{ep}")
                files.append(str(sub_chs))
                if ep == 1:
                    sub_plain = torrent_dir / f"[NEST] Fool Night - {ep:02d} [1080p][HEVC-10bit][A1B2C3D4].srt"
                    sub_plain.write_text("sub-plain-1")
                    files.append(str(sub_plain))

            # Extras that must NOT overwrite episodes or pollute followed.episodes
            ncop = torrent_dir / "[NEST] Fool Night - NCOP01 [1080p].mkv"
            ncop.write_text("ncop")
            pv = torrent_dir / "[NEST] Fool Night - PV02 [1080p].mkv"
            pv.write_text("pv")
            sp = sp_dir / "[NEST] Fool Night - SP01 [1080p].mkv"
            sp.write_text("sp")
            files.extend([str(ncop), str(pv), str(sp)])

            dl = Download(
                bangumi_name="愚者之夜",
                title="[NEST] 愚者之夜 [01-12Fin][1080p]",
                episode=1,
                episode_count=12,
                is_batch=True,
                download="magnet:?xt=urn:btih:batch12",
                status=Download.STATUS_DOWNLOADING,
                task_id="hash-batch-12",
            )
            dl.save()

            mock_driver = mock.Mock()
            mock_driver.get_status.return_value = DownloadStatus.done
            mock_driver.get_files.return_value = files

            with (
                mock.patch("bgmi.lib.postprocessor.cfg") as mock_cfg,
                mock.patch("bgmi.lib.postprocessor.get_download_driver", return_value=mock_driver),
            ):
                mock_cfg.enable_path_formatter = True
                mock_cfg.download_delegate = "transmission-rpc"
                mock_cfg.save_path = save_root
                mock_cfg.path_formatter = "{name}/S{season:02d}/S{season:02d}E{episode:02d}.{suffix}"

                process_completed_downloads()

            for ep in range(1, 13):
                target_vid = save_root / "愚者之夜" / "S01" / f"S01E{ep:02d}.mkv"
                target_sub = save_root / "愚者之夜" / "S01" / f"S01E{ep:02d}.chs.ass"
                assert target_vid.exists(), f"Missing {target_vid}"
                assert target_vid.read_text() == f"video-{ep}"
                assert target_sub.exists(), f"Missing {target_sub}"
                assert target_sub.read_text() == f"sub-chs-{ep}"

            assert (save_root / "愚者之夜" / "S01" / "S01E01.srt").read_text() == "sub-plain-1"

            # Verify followed.episodes updated with actual moved episodes
            followed = Followed.get(Followed.bangumi_name == "愚者之夜")
            assert followed.episodes == set(range(1, 13))

            # Verify task download dir cleaned up, but .downloads root preserved
            assert not task_dir.exists()
            assert downloads_root.exists()

            # Verify downloader task removed and Download marked DOWNLOADED
            mock_driver.remove_download.assert_called_once_with("hash-batch-12")
            assert Download.get(Download.task_id == "hash-batch-12").status == Download.STATUS_DOWNLOADED

    def test_batch_unparseable_file_preserves_download_dir(self, _followed_fool_night):
        with tempfile.TemporaryDirectory() as tmpdir:
            save_root = Path(tmpdir) / "bangumi"
            task_dir = save_root / ".downloads" / "task-uuid-2" / "TorrentDir"
            task_dir.mkdir(parents=True)

            ep1 = task_dir / "Fool Night - 01 [1080p].mkv"
            ep1.write_text("ep1")
            mystery = task_dir / "unparseable_video.mkv"
            mystery.write_text("mystery")

            dl = Download(
                bangumi_name="愚者之夜",
                title="[NEST] 愚者之夜 [01-02][1080p]",
                episode=1,
                episode_count=2,
                is_batch=True,
                download="magnet:?xt=urn:btih:partial",
                status=Download.STATUS_DOWNLOADING,
                task_id="hash-partial",
            )
            dl.save()

            mock_driver = mock.Mock()
            mock_driver.get_status.return_value = DownloadStatus.done
            mock_driver.get_files.return_value = [str(ep1), str(mystery)]

            with (
                mock.patch("bgmi.lib.postprocessor.cfg") as mock_cfg,
                mock.patch("bgmi.lib.postprocessor.get_download_driver", return_value=mock_driver),
            ):
                mock_cfg.enable_path_formatter = True
                mock_cfg.download_delegate = "transmission-rpc"
                mock_cfg.save_path = save_root
                mock_cfg.path_formatter = "{name}/S{season:02d}/S{season:02d}E{episode:02d}.{suffix}"

                process_completed_downloads()

            # Episode 1 moved and recorded; unparseable file preserved
            assert (save_root / "愚者之夜" / "S01" / "S01E01.mkv").exists()
            assert Followed.get(Followed.bangumi_name == "愚者之夜").episodes == {1}
            assert mystery.exists()
            mock_driver.remove_download.assert_not_called()
            assert Download.get(Download.task_id == "hash-partial").status == Download.STATUS_DOWNLOADING

    def test_cleanup_download_dir_nested_and_root_safety(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            downloads_root = Path(tmpdir) / ".downloads"
            nested = downloads_root / "uuid-abc" / "TorrentFolder" / "Sub"
            nested.mkdir(parents=True)
            f = nested / "ep01.mkv"
            f.write_text("data")

            _cleanup_download_dir([str(f)])
            assert not (downloads_root / "uuid-abc").exists()
            assert downloads_root.exists()

            # Direct file inside .downloads must NOT delete .downloads root
            direct = downloads_root / "stray.mkv"
            direct.write_text("data")
            _cleanup_download_dir([str(direct)])
            assert downloads_root.exists()

    def test_batch_move_applies_season_offset_and_display_name(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            save_root = Path(tmpdir) / "bangumi"
            src_dir = save_root / ".downloads" / "uuid-3" / "BatchDir"
            src_dir.mkdir(parents=True)
            ep13 = src_dir / "Show - 13.mkv"
            ep13.write_text("v13")

            dl = mock.Mock(spec=Download)
            dl.bangumi_name = "Test Show S2"
            dl.title = "Test Show [13-24]"
            dl.is_batch = True

            with (
                mock.patch("bgmi.lib.postprocessor.cfg") as mock_cfg,
                mock.patch("bgmi.lib.postprocessor.Followed") as mock_followed,
            ):
                mock_cfg.save_path = save_root
                mock_cfg.path_formatter = "{name}/S{season:02d}/S{season:02d}E{episode:02d}.{suffix}"
                mock_f = mock.Mock(season=2, episode_offset=-12, display_name="Test Show")
                mock_followed.get.return_value = mock_f

                res = move_batch_to_formatted_path(dl, [str(ep13)])

            assert res.ok
            assert res.moved_episodes == {13}
            assert (save_root / "Test Show" / "S02" / "S02E01.mkv").exists()


class TestDownloadTableMigration:
    def test_migrate_download_table_adds_batch_columns(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db = Path(tmpdir) / "test.db"
            conn = sqlite3.connect(db)
            conn.execute(
                """
                CREATE TABLE download (
                    id INTEGER PRIMARY KEY NOT NULL,
                    bangumi_name TEXT NOT NULL,
                    title TEXT NOT NULL,
                    episode INTEGER NOT NULL,
                    download TEXT NOT NULL,
                    status INTEGER NOT NULL,
                    task_id TEXT
                )
                """
            )
            conn.commit()
            conn.close()

            _migrate_download_table(db)

            conn = sqlite3.connect(db)
            cols = [row[1] for row in conn.execute("PRAGMA table_info(download)").fetchall()]
            conn.close()
            assert "is_batch" in cols
            assert "episode_count" in cols
