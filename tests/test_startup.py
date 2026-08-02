import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import unittest
from unittest import mock


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_PATH = os.path.join(PROJECT_ROOT, "auto_enter.pyw")
LOADER = importlib.machinery.SourceFileLoader("auto_enter", APP_PATH)
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
auto_enter = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(auto_enter)


class StartupCommandTests(unittest.TestCase):
    def test_source_app_uses_pythonw_and_starts_in_background(self):
        python = r"C:\Program Files\Python313\python.exe"
        pythonw = r"C:\Program Files\Python313\pythonw.exe"
        expected = subprocess.list2cmdline(
            [pythonw, os.path.abspath(APP_PATH), auto_enter.BACKGROUND_ARGUMENT]
        )

        with (
            mock.patch.object(auto_enter.sys, "frozen", False, create=True),
            mock.patch.object(auto_enter.sys, "executable", python),
            mock.patch.object(auto_enter.os.path, "exists", return_value=True),
        ):
            command = auto_enter.startup_command()

        self.assertEqual(command, expected)

    def test_frozen_app_runs_executable_without_temporary_script_path(self):
        executable = r"C:\Program Files\Terminal Auto-Enter\TerminalAutoEnter.exe"
        expected = subprocess.list2cmdline(
            [executable, auto_enter.BACKGROUND_ARGUMENT]
        )

        with (
            mock.patch.object(auto_enter.sys, "frozen", True, create=True),
            mock.patch.object(auto_enter.sys, "executable", executable),
        ):
            command = auto_enter.startup_command()

        self.assertEqual(command, expected)


class StartupRegistryTests(unittest.TestCase):
    def test_enabling_startup_writes_current_background_command(self):
        registry_key = mock.MagicMock()
        registry_key.__enter__.return_value = registry_key

        with (
            mock.patch.object(
                auto_enter.winreg, "CreateKeyEx", return_value=registry_key
            ),
            mock.patch.object(auto_enter.winreg, "SetValueEx") as set_value,
        ):
            auto_enter.set_startup_enabled(True)

        set_value.assert_called_once_with(
            registry_key,
            auto_enter.STARTUP_VALUE_NAME,
            0,
            auto_enter.winreg.REG_SZ,
            auto_enter.startup_command(),
        )

    def test_disabling_startup_removes_registered_command(self):
        registry_key = mock.MagicMock()
        registry_key.__enter__.return_value = registry_key

        with (
            mock.patch.object(
                auto_enter.winreg, "OpenKey", return_value=registry_key
            ),
            mock.patch.object(auto_enter.winreg, "DeleteValue") as delete_value,
        ):
            auto_enter.set_startup_enabled(False)

        delete_value.assert_called_once_with(
            registry_key, auto_enter.STARTUP_VALUE_NAME
        )


if __name__ == "__main__":
    unittest.main()
