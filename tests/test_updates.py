import importlib.machinery
import importlib.util
import io
import os
import re
import unittest
from unittest import mock


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_PATH = os.path.join(PROJECT_ROOT, "auto_enter.pyw")
ISS_PATH = os.path.join(PROJECT_ROOT, "installer", "TerminalAutoEnter.iss")
BUILD_PATH = os.path.join(PROJECT_ROOT, "build.ps1")
LOADER = importlib.machinery.SourceFileLoader("auto_enter", APP_PATH)
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
auto_enter = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(auto_enter)


class VersionTests(unittest.TestCase):
    def test_tag_with_prefix_and_suffix_parses_to_numbers(self):
        self.assertEqual(auto_enter.parse_version("v1.6.0"), (1, 6, 0))
        self.assertEqual(auto_enter.parse_version("2.0.0-beta.1"), (2, 0, 0))
        self.assertEqual(auto_enter.parse_version("1.7"), (1, 7, 0))

    def test_unparsable_tag_sorts_low_instead_of_raising(self):
        self.assertEqual(auto_enter.parse_version("nightly"), (0, 0, 0))
        self.assertEqual(auto_enter.parse_version(None), (0, 0, 0))

    def test_only_a_later_release_counts_as_newer(self):
        self.assertTrue(auto_enter.is_newer("1.7.0", "1.6.0"))
        self.assertTrue(auto_enter.is_newer("v1.6.1", "1.6.0"))
        self.assertTrue(auto_enter.is_newer("1.10.0", "1.9.0"))
        self.assertFalse(auto_enter.is_newer("1.6.0", "1.6.0"))
        self.assertFalse(auto_enter.is_newer("1.5.9", "1.6.0"))


class ReleasePayloadTests(unittest.TestCase):
    def payload(self, assets):
        return {
            "tag_name": "v1.7.0",
            "body": "  what changed  ",
            "html_url": "https://github.com/dahbimoad/TerminalAutoEnter/releases/tag/v1.7.0",
            "assets": assets,
        }

    def test_setup_exe_is_chosen_over_other_release_files(self):
        assets = [
            {"name": "SHA256SUMS.txt",
             "browser_download_url": "https://example/sums", "size": 12},
            {"name": "TerminalAutoEnter-Setup-1.7.0.exe",
             "browser_download_url": "https://example/setup.exe", "size": 13400000},
        ]

        info = auto_enter.release_info(self.payload(assets))

        self.assertEqual(info["version"], "1.7.0")
        self.assertEqual(info["notes"], "what changed")
        self.assertEqual(info["asset_url"], "https://example/setup.exe")
        self.assertEqual(info["asset_name"], "TerminalAutoEnter-Setup-1.7.0.exe")
        self.assertEqual(info["asset_size"], 13400000)

    def test_release_without_an_installer_offers_no_download(self):
        info = auto_enter.release_info(self.payload([{"name": "notes.md"}]))

        self.assertIsNone(info["asset_url"])
        self.assertEqual(info["page_url"], self.payload([])["html_url"])

    def test_missing_release_page_falls_back_to_the_releases_url(self):
        info = auto_enter.release_info({"tag_name": "v1.7.0"})

        self.assertEqual(info["page_url"], auto_enter.RELEASES_PAGE_URL)
        self.assertEqual(info["notes"], "")


class AutoCheckScheduleTests(unittest.TestCase):
    def settings(self, values):
        return mock.patch.object(
            auto_enter, "setting_read",
            side_effect=lambda name, default=None: values.get(name, default),
        )

    ON = {auto_enter.AUTO_CHECK_VALUE: 1}

    def test_nothing_is_checked_until_the_user_opts_in(self):
        with self.settings({auto_enter.LAST_CHECK_VALUE: "0"}):
            self.assertFalse(auto_enter.auto_check_enabled())
            self.assertFalse(auto_enter.auto_check_due(now=99999999))

    def test_check_is_due_when_a_day_has_passed(self):
        with self.settings(dict(self.ON, **{auto_enter.LAST_CHECK_VALUE: "1000"})):
            self.assertTrue(auto_enter.auto_check_due(now=1000 + 24 * 3600))

    def test_check_is_not_due_again_within_the_day(self):
        with self.settings(dict(self.ON, **{auto_enter.LAST_CHECK_VALUE: "1000"})):
            self.assertFalse(auto_enter.auto_check_due(now=1500))

    def test_check_is_due_when_the_clock_moved_backwards(self):
        with self.settings(dict(self.ON, **{auto_enter.LAST_CHECK_VALUE: "9000"})):
            self.assertTrue(auto_enter.auto_check_due(now=100))

    def test_opting_back_out_stops_automatic_checks(self):
        with self.settings({auto_enter.AUTO_CHECK_VALUE: 0,
                            auto_enter.LAST_CHECK_VALUE: "0"}):
            self.assertFalse(auto_enter.auto_check_due(now=99999999))

    def test_a_junk_setting_value_is_treated_as_off(self):
        with self.settings({auto_enter.AUTO_CHECK_VALUE: "yes please"}):
            self.assertFalse(auto_enter.auto_check_enabled())


class DownloadTests(unittest.TestCase):
    class FakeResponse(io.BytesIO):
        def __init__(self, data, length):
            super().__init__(data)
            self.headers = {"Content-Length": str(length)} if length else {}

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            self.close()
            return False

    def download(self, payload, length, destination, **kwargs):
        response = self.FakeResponse(payload, length)
        with mock.patch.object(auto_enter.urllib.request, "urlopen",
                               return_value=response):
            return auto_enter.download_installer(
                "https://example/setup.exe", destination, **kwargs)

    def test_installer_is_written_to_disk(self):
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            target = os.path.join(folder, "setup.exe")

            self.download(b"x" * 5000, 5000, target)

            with open(target, "rb") as saved:
                self.assertEqual(saved.read(), b"x" * 5000)

    def test_a_truncated_download_is_rejected_not_installed(self):
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            target = os.path.join(folder, "setup.exe")

            with self.assertRaises(OSError):
                self.download(b"x" * 10, 5000, target)

    def test_cancelling_stops_the_download(self):
        import tempfile
        import threading

        cancel = threading.Event()
        cancel.set()
        with tempfile.TemporaryDirectory() as folder:
            target = os.path.join(folder, "setup.exe")

            with self.assertRaises(auto_enter.UpdateCancelled):
                self.download(b"x" * 5000, 5000, target, cancel=cancel)


class InstallerHandoverTests(unittest.TestCase):
    def test_silent_switches_relaunch_the_visible_app(self):
        args = auto_enter.installer_arguments(relaunch_hidden=False)

        self.assertIn("/SILENT", args)
        self.assertIn("/CLOSEAPPLICATIONS", args)
        self.assertIn("/RELAUNCH=1", args)
        self.assertNotIn("/BACKGROUND=1", args)

    def test_an_app_in_the_tray_comes_back_to_the_tray(self):
        self.assertIn("/BACKGROUND=1",
                      auto_enter.installer_arguments(relaunch_hidden=True))

    def test_installer_is_detached_so_it_outlives_this_process(self):
        with mock.patch.object(auto_enter.subprocess, "Popen") as popen:
            auto_enter.run_installer(r"C:\Temp\setup.exe")

        command, kwargs = popen.call_args
        self.assertEqual(command[0][0], r"C:\Temp\setup.exe")
        self.assertTrue(kwargs["creationflags"] & auto_enter.DETACHED_PROCESS)


class VersionSyncTests(unittest.TestCase):
    """The updater compares APP_VERSION with the release tag, and releases are
    named after the installer's MyAppVersion. Drift breaks the check silently."""

    def test_app_version_matches_the_installer_version(self):
        with open(ISS_PATH, encoding="utf-8") as script:
            found = re.search(r'^#define\s+MyAppVersion\s+"([^"]+)"',
                              script.read(), re.MULTILINE)

        self.assertIsNotNone(found, "MyAppVersion missing from the Inno script")
        self.assertEqual(auto_enter.APP_VERSION, found.group(1))


class PackagingTests(unittest.TestCase):
    """A onefile build unpacked Python and its DLLs into %TEMP% on every launch
    and loaded python313.dll from there. An update that started the brand new
    exe a second after writing it could lose that race and die with "Failed to
    load Python DLL", which is what shipping real installed files avoids. Going
    back to onefile would bring the crash back, so say so here."""

    def test_the_app_is_built_as_a_folder_not_a_single_exe(self):
        with open(BUILD_PATH, encoding="utf-8-sig") as script:
            build = script.read()

        command = re.search(r"^python -m PyInstaller.*$", build, re.MULTILINE)
        self.assertIsNotNone(command, "PyInstaller is not called by build.ps1")
        self.assertIn("--onedir", command.group(0))
        self.assertNotIn("--onefile", command.group(0))

    def test_the_installer_ships_that_whole_folder(self):
        with open(ISS_PATH, encoding="utf-8-sig") as script:
            installer = script.read()

        source = re.search(r"^Source:.*dist.*?$", installer, re.MULTILINE)
        self.assertIsNotNone(source, "the app is not installed from anywhere")
        self.assertIn(r"dist\TerminalAutoEnter\*", source.group(0))
        # Python lives in an _internal subfolder, so a flat copy ships an app
        # that cannot start.
        self.assertIn("recursesubdirs", installer)


if __name__ == "__main__":
    unittest.main()
