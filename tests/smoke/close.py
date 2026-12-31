# SPDX-License-Identifier: MPL-2.0
"""Exercise native close decisions with a real shell and transfer. Run python3 -m tests.smoke.close."""

from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from workspace.app import GLib, widget_children
from workspace.cli import Application, parser
from .fakes import FakeAgents


class CloseTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        args = parser().parse_args(["--left", directory.name, "--state", str(self.root / "state")])
        self.app = Application(args, unique=False)
        self.app.set_application_id(f"pw.blackbird.CloseTest.{self.id().split('.')[-1]}")
        self.app.client = FakeAgents()
        self.app.register(None)
        self.app.activate()
        self.window = self.app.window
        self.addCleanup(self.window.destroy)
        self.addCleanup(self.window.quit, confirmed=True)
        self.wait_for(lambda: self.window.shells.current.workspace_ready)

    def wait_for(self, condition):
        deadline = time.monotonic() + 5
        while not condition():
            self.assertLess(time.monotonic(), deadline, "Timed out waiting for Nightty")
            GLib.MainContext.default().iteration(False)
            time.sleep(0.005)

    def test_idle(self):
        with patch.object(self.app, "quit") as quit_app:
            self.window.close()
            quit_app.assert_called_once()
        self.assertIsNone(self.window.quit_dialog)

    def test_running_command(self):
        window = self.window
        terminal = window.shells.current
        terminal.feed_child(b"sleep 30\n")
        self.wait_for(lambda: window.shells.has_foreground_program(terminal))
        window.close()
        dialog = window.quit_dialog
        self.assertEqual(widget_children(dialog.get_child())[1].get_text(), "Commands are running")
        dialog.close()
        self.assertIsNone(window.quit_dialog)
        self.assertTrue(window.get_visible())
        self.assertTrue(window.shells.has_foreground_program(terminal))

    def test_transfer(self):
        source = self.root / "draft"
        source.write_text("new")
        output = self.root / "output"
        output.mkdir()
        (output / source.name).write_text("original")
        window = self.window
        job = window.operations.start_transfer([source], output)
        self.wait_for(lambda: job.status == "conflict")
        terminal = window.shells.current

        window.close()
        dialog = window.quit_dialog
        self.assertEqual(widget_children(dialog.get_child())[1].get_text(), "Transfers are running")
        choices = widget_children(dialog.get_child().get_last_child())
        self.assertEqual([item.get_child().get_text() for item in choices],
                         ["Cancel", "Move to Background", "Close Anyway"])
        self.assertIs(dialog.get_default_widget(), choices[0])
        self.assertIs(dialog.get_focus(), choices[0])
        choices[0].emit("clicked")
        self.assertTrue(window.get_visible())
        self.assertFalse(job.cancel.is_set())

        window.shells.close(terminal)
        widget_children(window.quit_dialog.get_child().get_last_child())[1].emit("clicked")
        self.assertFalse(window.get_visible())
        self.assertFalse(job.cancel.is_set())
        self.app.activate()
        self.assertTrue(window.get_visible())
        self.assertIs(window.shells.current, terminal)
        self.assertIsNotNone(terminal.workspace_session)

        window.close()
        with patch.object(self.app, "quit") as quit_app:
            widget_children(window.quit_dialog.get_child().get_last_child())[2].emit("clicked")
            quit_app.assert_called_once()
        self.wait_for(lambda: job.status == "cancelled")
        self.assertIsNone(terminal.workspace_session)
        self.assertEqual((output / source.name).read_text(), "original")


if __name__ == "__main__":
    unittest.main(warnings="ignore")
