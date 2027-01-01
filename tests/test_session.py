# SPDX-License-Identifier: MPL-2.0
"""Exercise the live PTY handoff with a real child and Unix sockets."""

import os
from pathlib import Path
import select
import sys
import tempfile
import unittest
from unittest.mock import patch

from workspace import session


class TerminalSessionTests(unittest.TestCase):
    @staticmethod
    def read_to(master, marker):
        output = b""
        while marker not in output:
            if not select.select([master], [], [], 3)[0]:
                raise AssertionError(f"Timed out waiting for {marker!r}; received {output!r}")
            chunk = os.read(master, 4096)
            if not chunk:
                raise AssertionError(f"Terminal closed before {marker!r}; received {output!r}")
            output += chunk
        return output

    def test_detach_preserves_the_child_and_input_bytes(self):
        program = (
            "import os, tty; tty.setraw(0); os.write(1, b'ready'); "
            "os.write(1, os.read(0, 1).hex().encode())"
        )
        with tempfile.TemporaryDirectory() as folder, patch.object(session, "SESSION_ROOT", Path(folder)):
            address, owner, server = session.start(Path(folder), [sys.executable, "-c", program])
            self.addCleanup(server.wait, 5)
            identifier = session.session_id(address)
            with owner:
                owner.settimeout(3)
                initial_pid, master = session.receive_terminal(owner)
                try:
                    self.read_to(master, b"ready")
                    self.assertEqual(session.detached_sessions(), {})
                    with session.channel() as busy:
                        busy.settimeout(3)
                        busy.connect(str(address))
                        with self.assertRaisesRegex(OSError, "already attached"):
                            session.receive_terminal(busy)
                finally:
                    os.close(master)
                owner.send(b"detach")
            detached = session.detached_sessions()
            self.assertEqual(list(detached), [identifier])
            self.assertEqual(detached[identifier][0], address)
            self.assertEqual(detached[identifier][2], folder)
            self.assertEqual(session.resolve_session(None), address)
            with session.channel() as remote:
                remote.settimeout(3)
                remote.connect(str(session.resolve_session(identifier)))
                remote_pid, master = session.receive_terminal(remote)
                try:
                    self.assertEqual(remote_pid, initial_pid)
                    self.assertEqual(session.detached_sessions(), {})
                    os.write(master, b"\n")
                    self.assertIn(b"0a", self.read_to(master, b"0a"))
                finally:
                    os.close(master)
            self.assertEqual(server.wait(3), 0)
            self.assertFalse(address.exists())
            self.assertEqual(session.detached_sessions(), {})

    def test_closing_the_nightty_owner_ends_the_session(self):
        with tempfile.TemporaryDirectory() as folder:
            address, owner, server = session.start(
                Path(folder), [sys.executable, "-c", "import signal; signal.pause()"])
            self.addCleanup(server.wait, 5)
            with owner:
                owner.settimeout(3)
                pid, master = session.receive_terminal(owner)
                os.close(master)
            self.assertEqual(server.wait(3), 0)
            self.assertFalse(address.exists())
            self.assertFalse(Path(f"/proc/{pid}").exists())

    def test_bash_directory_sync_refreshes_the_prompt_without_a_history_entry(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            home = root / "home"
            home.mkdir()
            (home / ".bashrc").write_text("PS1='nightty:\\w> '\nHISTCONTROL=\nHISTIGNORE=\n")
            destination = root / "folder with spaces and 'quotes'"
            destination.mkdir()
            history = home / "history"
            rcfile = session.SCRIPT.with_name("bashrc")
            address, owner, server = session.start(
                root, ["/bin/bash", "--rcfile", str(rcfile), "-i"], directory_sync=True,
                env=dict(os.environ, HOME=str(home), HISTFILE=str(history), TERM="dumb"))
            self.addCleanup(server.wait, 5)
            with owner:
                owner.settimeout(3)
                pid, master = session.receive_terminal(owner)
                try:
                    self.read_to(master, os.fsencode(f"nightty:{root}> "))
                    request = address.with_name(session.DIRECTORY_REQUEST)
                    request.write_bytes(os.fsencode(destination) + b"\0")
                    os.write(master, b"\r")
                    output = self.read_to(master, os.fsencode(f"nightty:{destination}> "))
                    self.assertNotIn(b"cd ", output)
                    self.assertEqual(Path(os.readlink(f"/proc/{pid}/cwd")), destination)
                    os.write(master, b"cd .\nexit\n")
                    self.read_to(master, b"exit\r\n")
                finally:
                    os.close(master)
            self.assertEqual(server.wait(3), 0)
            self.assertEqual([line for line in history.read_text().splitlines()
                              if line.lstrip().startswith("cd ")], ["cd ."])
            self.assertFalse(address.parent.exists())
