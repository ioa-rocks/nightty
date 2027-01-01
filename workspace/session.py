# SPDX-License-Identifier: MPL-2.0
"""Own a terminal across Nightty and SSH attachments, without interpreting its byte stream."""

import argparse
import array
from contextlib import suppress
import errno
import json
import os
from pathlib import Path
import pty
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import termios
import time
import tty


SCRIPT = Path(__file__).resolve()
PACKET = 4096
STATUS_PACKET = 32768
SESSION_ROOT = Path("/tmp")
SESSION_PREFIX = "nightty-"
DIRECTORY_REQUEST = "directory-request"


def channel():
    return socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)


def send_terminal(client, master, pid):
    client.sendmsg([str(pid).encode()], [
        (socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [master])),
    ])


def receive_terminal(client):
    fds = array.array("i")
    message, controls, _, _ = client.recvmsg(
        PACKET, socket.CMSG_SPACE(fds.itemsize), socket.MSG_CMSG_CLOEXEC)
    for level, kind, data in controls:
        if (level, kind) == (socket.SOL_SOCKET, socket.SCM_RIGHTS):
            fds.frombytes(data[:len(data) - len(data) % fds.itemsize])
    if len(fds) == 1 and message.isdigit():
        return int(message), fds[0]
    for fd in fds:
        os.close(fd)
    raise OSError(message.decode(errors="replace") or "Terminal session ended during startup")


def start(folder, argv, *, env=None, directory_sync=False):
    directory = Path(tempfile.mkdtemp(prefix=SESSION_PREFIX, dir=SESSION_ROOT))
    address = directory / "session"
    if directory_sync:
        env = dict(os.environ if env is None else env,
                   NIGHTTY_DIRECTORY_REQUEST=str(directory / DIRECTORY_REQUEST))
    client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    try:
        process = subprocess.Popen(
            [sys.executable, str(SCRIPT), "_serve", str(server.fileno()), str(address), *argv],
            cwd=folder, env=env, pass_fds=(server.fileno(),), start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except Exception:
        client.close()
        shutil.rmtree(directory)
        raise
    finally:
        server.close()
    return address, client, process


def session_id(address):
    return address.parent.name.removeprefix(SESSION_PREFIX)


def session_details(pid, master):
    folder = ""
    program = ""
    with suppress(OSError):
        folder = os.readlink(f"/proc/{pid}/cwd")
    with suppress(OSError):
        foreground = os.tcgetpgrp(master)
        program = Path(f"/proc/{foreground or pid}/comm").read_text(errors="replace").rstrip("\n")
    return program, folder


def detached_sessions():
    sessions = {}
    for directory in sorted(SESSION_ROOT.glob(f"{SESSION_PREFIX}*")):
        address = directory / "session"
        try:
            info = directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                continue
            with channel() as client:
                client.settimeout(0.25)
                client.connect(str(directory / "status"))
                details = client.recv(STATUS_PACKET)
                if details:
                    sessions[session_id(address)] = (address, *json.loads(details))
        except (OSError, ValueError):
            continue
    return sessions


def list_sessions(sessions):
    if not sessions:
        print("No detached Nightty sessions.")
        return
    print(f"{'ID':<10} {'PROGRAM':<17} DIRECTORY")
    for identifier, (_address, program, folder) in sessions.items():
        # Paths and process names may contain terminal control characters.
        program, folder = (
            "".join(char if char.isprintable() else "?" for char in value)
            for value in (program, folder)
        )
        print(f"{identifier:<10} {program or '-':<17} {folder or '-'}")


def resolve_session(identifier):
    # Earlier Nightty versions copied an absolute socket path.
    if identifier and Path(identifier).is_absolute():
        return Path(identifier)
    sessions = detached_sessions()
    if identifier is not None:
        if identifier in sessions:
            return sessions[identifier][0]
        raise OSError(f"No detached Nightty session with ID {identifier!r}")
    if len(sessions) == 1:
        return next(iter(sessions.values()))[0]
    if not sessions:
        raise OSError("No detached Nightty sessions")
    list_sessions(sessions)
    raise OSError("Multiple sessions are detached. Pass a session ID to attach")


def stop_shell(pid, master):
    # When the last master closes the kernel hangs up the foreground process group.
    # Also notify the shell, which may be waiting for a foreground job.
    with suppress(ProcessLookupError):
        os.kill(pid, signal.SIGHUP)
    os.close(master)
    deadline = time.monotonic() + 0.5
    while time.monotonic() < deadline:
        if os.waitpid(pid, os.WNOHANG)[0]:
            return
        time.sleep(0.025)
    with suppress(ProcessLookupError):
        os.kill(pid, signal.SIGKILL)
    os.waitpid(pid, 0)


def serve(owner, address, argv):
    os.set_inheritable(owner.fileno(), False)
    client = owner
    with channel() as listener, channel() as status:
        listener.bind(str(address))
        listener.listen()
        status.bind(str(address.with_name("status")))
        status.listen()
        pid, master = pty.fork()
        if pid == 0:
            try:
                if termios.tcgetwinsize(0) == (0, 0):
                    termios.tcsetwinsize(0, (24, 80))
                signal.signal(signal.SIGPIPE, signal.SIG_DFL)
                signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
                os.execvpe(argv[0], argv, os.environ)
            except (OSError, termios.error) as error:
                os.write(2, f"{error}\r\n".encode())
            finally:
                os._exit(127)

        shell_exited = False
        keep = False
        try:
            send_terminal(owner, master, pid)
            while True:
                shell_exited = bool(os.waitpid(pid, os.WNOHANG)[0])
                if shell_exited:
                    return
                watched = [listener, status, client if client is not None else master]
                ready, _, _ = select.select(watched, [], [], 0.15)
                if client in ready:
                    try:
                        request = client.recv(PACKET)
                    except ConnectionResetError:
                        request = b""
                    if client is owner and request == b"keep":
                        keep = True
                        continue
                    if client is owner and not (keep or request == b"detach"):
                        return
                    client.close()
                    client = None
                if master in ready:
                    # Drain background output so a detached process can keep running.
                    try:
                        if not os.read(master, 65536):
                            return
                    except OSError as error:
                        if error.errno == errno.EIO:
                            return
                        if error.errno != errno.EAGAIN:
                            raise
                if listener in ready:
                    incoming, _ = listener.accept()
                    with suppress(BrokenPipeError, ConnectionResetError):
                        if client is None:
                            send_terminal(incoming, master, pid)
                            client = incoming
                        else:
                            incoming.send(b"Session already attached")
                    if client is not incoming:
                        incoming.close()
                if status in ready:
                    incoming, _ = status.accept()
                    with incoming, suppress(BrokenPipeError, ConnectionResetError):
                        if client is None:
                            incoming.send(json.dumps(session_details(pid, master)).encode())
        finally:
            if client is not None:
                client.close()
            if shell_exited:
                os.close(master)
            else:
                stop_shell(pid, master)


def run_server(fd, address, argv):
    with socket.socket(fileno=fd) as owner:
        try:
            serve(owner, address, argv)
        except OSError as error:
            with suppress(OSError):
                owner.send(str(error).encode()[:PACKET])
            return 1
        finally:
            address.with_name("status").unlink(missing_ok=True)
            address.with_name(DIRECTORY_REQUEST).unlink(missing_ok=True)
            address.unlink(missing_ok=True)
            address.parent.rmdir()
    return 0


def relay(master, terminal):
    to_terminal = b""
    to_master = b""
    size = None
    while True:
        current_size = termios.tcgetwinsize(terminal)
        if current_size != size:
            if all(current_size):
                termios.tcsetwinsize(master, current_size)
            if size is None:
                with suppress(ProcessLookupError):
                    foreground = os.tcgetpgrp(master)
                    if foreground > 0:
                        os.killpg(foreground, signal.SIGWINCH)
            size = current_size
        readers = []
        writers = []
        if to_terminal:
            writers.append(terminal)
        else:
            readers.append(master)
        if to_master:
            writers.append(master)
        else:
            readers.append(terminal)
        readable, writable, _ = select.select(readers, writers, [], 0.1)
        if master in readable:
            try:
                to_terminal = os.read(master, 65536)
            except BlockingIOError:
                continue
            except OSError as error:
                if error.errno == errno.EIO:
                    return
                raise
            if not to_terminal:
                return
        if terminal in readable:
            with suppress(BlockingIOError):
                to_master = os.read(terminal, 65536)
                if not to_master:
                    return
        if terminal in writable:
            with suppress(BlockingIOError):
                to_terminal = to_terminal[os.write(terminal, to_terminal):]
        if master in writable:
            with suppress(BlockingIOError):
                to_master = to_master[os.write(master, to_master):]


def interrupted(_signal, _frame):
    raise KeyboardInterrupt


def interact(client, *, keep=False):
    terminal = os.open("/dev/tty", os.O_RDWR | os.O_NONBLOCK | os.O_NOCTTY)
    try:
        _pid, master = receive_terminal(client)
        try:
            os.set_blocking(master, False)
            signal.signal(signal.SIGHUP, interrupted)
            signal.signal(signal.SIGTERM, interrupted)
            saved = termios.tcgetattr(terminal)
            try:
                tty.setraw(terminal, termios.TCSANOW)
                if keep:
                    client.send(b"keep")
                relay(master, terminal)
            finally:
                with suppress(termios.error):
                    termios.tcsetattr(terminal, termios.TCSANOW, saved)
        finally:
            os.close(master)
    finally:
        os.close(terminal)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "_serve":
        _, _, fd, address, *argv = sys.argv
        return run_server(int(fd), Path(address), argv)
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("list", help="list detached sessions on this host")
    actions.add_parser("attach", help="attach a detached session").add_argument(
        "id", nargs="?", help="session ID, optional when only one session is detached")
    actions.add_parser("new", help="start a detachable session on this host").add_argument(
        "program", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    try:
        if args.action == "list":
            list_sessions(detached_sessions())
        elif args.action == "attach":
            address = resolve_session(args.id)
            with channel() as client:
                client.connect(str(address))
                interact(client)
        else:
            argv = args.program
            if argv[:1] == ["--"]:
                argv = argv[1:]
            address, client, process = start(
                Path.cwd(), argv or [os.environ.get("SHELL", "/bin/bash"), "-i"])
            with client:
                print(f"Nightty session {session_id(address)}", file=sys.stderr, flush=True)
                interact(client, keep=True)
            process.poll()
    except KeyboardInterrupt:
        return 0
    except (OSError, termios.error) as error:
        print(f"Nightty {args.action}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
