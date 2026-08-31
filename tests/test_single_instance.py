import importlib.machinery
import importlib.util
import os
import threading
import unittest
import uuid


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_PATH = os.path.join(PROJECT_ROOT, "auto_enter.pyw")
LOADER = importlib.machinery.SourceFileLoader("auto_enter", APP_PATH)
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
auto_enter = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(auto_enter)


class RecordingRoot:
    """Stands in for the Tk root: runs the callback and remembers it happened."""

    def __init__(self):
        self.rung = threading.Event()

    def after(self, _delay, callback):
        callback()
        self.rung.set()


class SingleInstanceTests(unittest.TestCase):
    def setUp(self):
        self.name = r"Local\TerminalAutoEnter-test-" + uuid.uuid4().hex
        self.instances = []

    def tearDown(self):
        for instance in self.instances:
            instance.release()

    def new_instance(self):
        # A name of our own, so a real copy of the app running on this machine
        # neither fails these tests nor is disturbed by them.
        instance = auto_enter.SingleInstance(self.name)
        self.instances.append(instance)
        return instance

    def test_first_copy_claims_the_app_and_the_second_is_turned_away(self):
        self.assertTrue(self.new_instance().claim())
        self.assertFalse(self.new_instance().claim())

    def test_the_name_is_free_again_once_the_running_copy_releases_it(self):
        running = self.new_instance()
        self.assertTrue(running.claim())
        running.release()

        self.assertTrue(self.new_instance().claim())

    def test_a_second_launch_brings_the_running_window_back(self):
        running = self.new_instance()
        self.assertTrue(running.claim())
        root = RecordingRoot()
        running.listen(root, lambda: None)

        self.assertTrue(self.new_instance().ring())

        self.assertTrue(root.rung.wait(2), "the running copy was never told to show")

    def test_a_ring_during_a_slow_start_is_not_lost(self):
        # The doorbell exists from claim(), not from listen(), so a launch that
        # lands while the window is still being built still gets through.
        running = self.new_instance()
        self.assertTrue(running.claim())
        self.assertTrue(self.new_instance().ring())

        root = RecordingRoot()
        running.listen(root, lambda: None)

        self.assertTrue(root.rung.wait(2), "a ring before listening was dropped")

    def test_ringing_with_nothing_running_says_so(self):
        self.assertFalse(self.new_instance().ring())


if __name__ == "__main__":
    unittest.main()
