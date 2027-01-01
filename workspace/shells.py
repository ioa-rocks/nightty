# SPDX-License-Identifier: MPL-2.0
"""Top-bar shell tabs: one VTE terminal per tab, each remembering its view and browser folders."""

import os
from pathlib import Path
import re
import secrets
import shlex
from urllib.parse import urlsplit

from gi.repository import Gdk, Gio, GLib, Gtk, Pango, Vte

from . import session
from .appearance import prompt_markup
from .widgets import Box, button, confirm, connect_click, connect_key, scrolled


BROWSER_COMMAND_RESULT = "vte.ext.nightty.command"
if hasattr(Vte, "install_termprop"):
    Vte.install_termprop(BROWSER_COMMAND_RESULT, Vte.PropertyType.UINT, Vte.PropertyFlags.EPHEMERAL)
else:
    BROWSER_COMMAND_RESULT = None


class TabLayout(Gtk.BoxLayout):
    def do_measure(self, widget, orientation, for_size):
        sizes = Gtk.BoxLayout.do_measure(self, widget, orientation, for_size)
        if orientation == Gtk.Orientation.HORIZONTAL:
            # Give short titles room without increasing the minimum tab width.
            return sizes[0], max(sizes[1], 128), -1, -1
        return sizes


class ShellTabs:
    """Owns the terminal records, the notebook of terminals and the tab buttons in the header.

    ``terminals`` is a list of ``[terminal, pid]`` records in tab order. The tab a user is on is
    ``current``; ``browser_state_tab`` is the tab whose folders the file panes currently show, so
    switching tabs can capture one tab's browser state and restore another's.
    """

    def __init__(self, window):
        self.window = window
        self.terminals = []
        self.sequence = 0
        self.current = None
        self.restoring = False
        self.browser_state_tab = None
        self.tab_bar = Box(spacing=0)
        self.tab_popover = None
        self.notebook = Gtk.Notebook(scrollable=True)
        self.notebook.set_show_tabs(False)
        self.notebook.connect("switch-page", self.page_changed)

    def page_changed(self, _notebook, _page, _number):
        self.window.refresh_mode_buttons()

    def select(self, index):
        if index < 0 or index >= len(self.terminals):
            return
        target = self.terminals[index][0]
        previous = self.current
        if previous is not None and previous is not target:
            if self.browser_state_tab is previous:
                previous.workspace_browser = self.capture_browser_state()
        self.current = target
        self.notebook.set_current_page(index)
        self.restoring = True
        try:
            browser_mode = (target.workspace_inspector.return_mode if target.workspace_mode == "inspect"
                            else target.workspace_mode)
            if previous is not target and browser_mode in {"files", "gallery"}:
                self.restore_browser_state(target.workspace_browser)
                if self.window.panes:
                    self.browser_state_tab = target
            self.window.set_mode(target.workspace_mode)
        finally:
            self.restoring = False
        self.window.refresh_mode_buttons()
        if target.workspace_mode == "console":
            target.grab_focus()

    def capture_browser_state(self):
        if not self.window.panes:
            return dict(self.window.initial_browser_state)
        return {
            "paths": tuple(pane.path for pane in self.window.panes),
            "archives": tuple(pane.archive for pane in self.window.panes),
            "pane_modes": tuple(pane.content_stack.get_visible_child_name() for pane in self.window.panes),
            "sorts": tuple((pane.sort_key, pane.sort_reverse) for pane in self.window.panes),
            "active": self.window.active.index,
        }

    def restore_browser_state(self, browser):
        if not self.window.panes:
            return
        for pane, path, archive, mode, sorting in zip(
                self.window.panes, browser["paths"], browser["archives"],
                browser["pane_modes"], browser.get("sorts", (("name", False),) * 2)):
            pane.archive_request += 1
            pane.sort_key, pane.sort_reverse = sorting
            if (pane.path != path or pane.archive is not archive
                    or (pane.sort_key == "created" and not pane.created_loaded)):
                pane.navigate(path, archive=archive)
            elif pane.listed_rows and not pane.results_active:
                pane.show_directory_rows(pane.listed_rows)
            if mode == "gallery":
                self.window.ensure_gallery()
            pane.content_stack.set_visible_child_name(mode)
            self.window.refresh_pane_controls(pane)
            if mode == "gallery":
                pane.gallery.show()
        self.window.activate_pane(self.window.panes[browser["active"]], update=False)
        self.window.directory_changed(self.window.active)

    def switch(self, direction):
        tabs = [terminal for terminal, _pid in self.terminals]
        if not tabs:
            return
        current = self.current or tabs[0]
        target = tabs[(tabs.index(current) + direction) % len(tabs)]
        self.select(next(i for i, (terminal, _pid) in enumerate(self.terminals) if terminal is target))

    def renumber_pages(self):
        for index, (terminal, _pid) in enumerate(self.terminals):
            terminal.workspace_page_index = index

    def move(self, terminal, direction):
        if getattr(terminal, "workspace_closed", False):
            return
        index = terminal.workspace_page_index
        position = index + direction
        if not 0 <= position < len(self.terminals):
            return
        page = self.notebook.get_nth_page(index)
        self.terminals.insert(position, self.terminals.pop(index))
        self.renumber_pages()
        preceding_tab = self.terminals[position - 1][0].workspace_tab_group if position else None
        self.tab_bar.reorder_child_after(terminal.workspace_tab_group, preceding_tab)
        self.notebook.reorder_child(page, position)

    def tab_menu(self, terminal, anchor, event):
        if event.button != Gdk.BUTTON_SECONDARY:
            return False
        if self.tab_popover is not None:
            self.tab_popover.popdown()
        menu = Gtk.Popover(position=Gtk.PositionType.BOTTOM)
        point = Gdk.Rectangle()
        point.x, point.y = int(event.x), int(event.y)
        point.width = point.height = 1
        menu.set_pointing_to(point)
        content = Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin=6)

        def move(direction):
            menu.popdown()
            self.move(terminal, direction)

        def closed(popover):
            self.tab_popover = None
            popover.unparent()

        left = 1 if self.tab_bar.get_direction() == Gtk.TextDirection.RTL else -1
        for title, direction in (("Move Left", left), ("Move Right", -left)):
            item = button(title, lambda step=direction: move(step))
            item.set_sensitive(0 <= terminal.workspace_page_index + direction < len(self.terminals))
            content.append(item)

        if terminal.workspace_mode == "console" and self.has_foreground_program(terminal):
            def show_commander():
                menu.popdown()
                self.select(terminal.workspace_page_index)
                self.window.set_mode("files", allow_busy_shell=True)

            content.append(button("Show Commander", show_commander))

        def detach_for_ssh():
            menu.popdown()
            confirm(self.window, "Detach this tab for SSH?",
                    "SSH into this machine as the same user and run nightty --attach. "
                    "Run nightty --list to see detached sessions and their IDs.",
                    lambda: self.close(terminal, force=True, detach=True))

        item = button("Detach for SSH…", detach_for_ssh)
        item.set_sensitive(terminal.workspace_spawned and not terminal.workspace_exited)
        content.append(item)
        menu.set_child(content)
        menu.set_parent(anchor)
        menu.connect("closed", closed)
        self.tab_popover = menu
        menu.popup()
        return True

    def top_tab_shortcut(self, key, state):
        if not state & Gdk.ModifierType.CONTROL_MASK or state & (Gdk.ModifierType.SHIFT_MASK | Gdk.ModifierType.ALT_MASK):
            return False
        if key in {"Page_Up", "KP_Page_Up", "Prior", "KP_Prior"}:
            self.switch(-1)
        elif key in {"Page_Down", "KP_Page_Down", "Next", "KP_Next"}:
            self.switch(1)
        else:
            return False
        return True

    def update_cwd(self, terminal, *, wait_for_output=True):
        if (wait_for_output and not terminal.workspace_ready) or self.has_foreground_program(terminal):
            return
        record = next((record for record in self.terminals if record[0] is terminal), None)
        if record is None or not record[1]:
            return
        try:
            folder = Path(os.readlink(f"/proc/{record[1]}/cwd"))
        except OSError:
            return
        terminal.workspace_cwd = folder
        return folder

    def request_directory(self, terminal, folder):
        terminal.workspace_requested_folder = folder
        self.flush_commands(terminal)

    def command_prompt(self, folder):
        """Mirror the idle shell's input line without evaluating PS1 a second time."""
        terminal = self.current
        if (terminal is None or terminal.workspace_exited or not terminal.workspace_ready
                or terminal.workspace_prompt_length != 0 or terminal.workspace_pending
                or not hasattr(terminal, "get_text_range_format")):
            return None
        actual = self.update_cwd(terminal)
        if actual is None or (actual != folder and not self.same_directory(actual, folder)):
            return None
        column, row = terminal.get_cursor_position()
        # VTE joins soft wraps. Bound the lookback so a long line can't pull in scrollback.
        html, _length = terminal.get_text_range_format(
            Vte.Format.HTML, max(0, row - 7), 0, row, column)
        return prompt_markup(html) if html else None

    def queue_browser_command(self, terminal, command, folder, *, on_success=None):
        terminal.workspace_pending.append((command, folder, on_success))
        self.flush_commands(terminal)

    def flush_commands(self, terminal):
        pending = terminal.workspace_pending
        folder = pending[0][1] if pending else terminal.workspace_requested_folder
        if (folder is None or not terminal.workspace_ready or terminal.workspace_exited
                or terminal.workspace_prompt_length != 0):
            return
        actual = self.update_cwd(terminal)
        if actual is None:
            return
        attempted = terminal.workspace_attempted_folder
        terminal.workspace_attempted_folder = None
        if actual != folder and not self.same_directory(actual, folder):
            if attempted == folder:
                # The shell has shown the cd error. Discard commands for that folder.
                pending[:] = [entry for entry in pending if entry[1] != folder]
                if terminal.workspace_requested_folder == folder:
                    terminal.workspace_requested_folder = None
                return
            terminal.workspace_attempted_folder = folder
            self.send_directory_change(terminal, folder)
            return
        terminal.workspace_browser_cwd = actual
        if terminal.workspace_requested_folder == folder:
            terminal.workspace_requested_folder = None
        if pending:
            command, _folder, on_success = pending.pop(0)
            self.send_browser_line(terminal, command, on_success=on_success)

    @staticmethod
    def same_directory(actual, desired):
        try:
            return actual.samefile(desired)
        except OSError:
            return False

    @staticmethod
    def send_directory_change(terminal, folder):
        request = terminal.workspace_directory_request
        if request is not None and request.is_file():
            # Refresh an empty Bash prompt. Its hook reads the path outside the command line.
            try:
                request.write_bytes(os.fsencode(folder) + b"\0")
            except OSError:
                pass
            else:
                terminal.workspace_command_completion = None
                terminal.workspace_ready = False
                terminal.feed_child(b"\r")
                return
        ShellTabs.send_browser_line(terminal, f" cd {shlex.quote(str(folder))}")

    @staticmethod
    def send_browser_line(terminal, command, *, on_success=None):
        terminal.workspace_command_completion = None
        if on_success is not None and BROWSER_COMMAND_RESULT is not None:
            token = secrets.randbits(63) * 2
            terminal.workspace_command_completion = (token, on_success)
            completion = f"printf '\\033]666;{BROWSER_COMMAND_RESULT}=%s\\033\\134'"
            command += f" && {completion} {token} || {completion} {token + 1}"
        terminal.workspace_ready = False
        terminal.feed_child((command + "\n").encode("utf-8"))

    @staticmethod
    def browser_command_finished(terminal, prop):
        completion = terminal.workspace_command_completion
        received, token = terminal.get_termprop_uint(prop)
        if completion is None or not received or token not in (completion[0], completion[0] + 1):
            return

        def finish():
            if terminal.workspace_command_completion is completion:
                terminal.workspace_command_completion = None
                if token == completion[0]:
                    completion[1]()
            return GLib.SOURCE_REMOVE

        # The termprop handler can only call VTE's termprop APIs during signal emission.
        GLib.idle_add(finish)

    def terminal_shortcut(self, _terminal, event):
        key = (Gdk.keyval_name(event.keyval) or "").lower()
        control = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(event.state & Gdk.ModifierType.SHIFT_MASK)
        alt = bool(event.state & Gdk.ModifierType.ALT_MASK)
        if self.top_tab_shortcut(Gdk.keyval_name(event.keyval), event.state):
            return True
        if control and not shift and not alt and key == "c":
            _terminal.workspace_command_completion = None
        if (control or shift) and not alt and key in {"return", "kp_enter"}:
            self.terminal_input(_terminal, "\n", 1)
            _terminal.feed_child(b"\n")
            return True
        if (key in {"insert", "kp_insert"}
                and event.state & Gtk.accelerator_get_default_mod_mask() == Gdk.ModifierType.CONTROL_MASK):
            if _terminal.get_has_selection():
                _terminal.copy_clipboard_format(Vte.Format.TEXT)
            else:
                # VTE consumes Ctrl+Insert even when the foreground app owns the selection.
                _terminal.feed_child(b"\x1b[2;5~")
            return True
        if ((control and shift and key == "v")
                or (shift and not control and key in {"insert", "kp_insert"})) and not alt:
            self.paste_clipboard(_terminal)
            return True
        if control and shift and not alt and key in {"o", "p"}:
            _terminal.feed_child(b"\x0f" if key == "o" else b"\x10")
            return True
        if control and not shift and not alt and key in {"o", "p"}:
            if self.has_foreground_program(_terminal):
                return False
            self.window.mode_shortcut(key)
            return True
        if control and not shift and not alt and key in {"1", "2", "3", "4"}:
            if self.has_foreground_program(_terminal):
                return False
            self.window.set_mode({"1": "files", "2": "project", "3": "console", "4": "gallery"}[key])
            return True
        return False

    def terminal_input(self, terminal, value, _length):
        # VTE sends focus reports through the same signal as keyboard input.
        if value in ("\x1b[I", "\x1b[O") or self.has_foreground_program(terminal):
            return
        length = terminal.workspace_prompt_length
        if value.endswith(("\r", "\n", "\x03")):
            terminal.workspace_prompt_length = 0
            terminal.workspace_ready = False
        elif length is None:
            return
        elif value == "\x15":
            terminal.workspace_prompt_length = 0
        elif value in ("\x08", "\x7f"):
            terminal.workspace_prompt_length = max(0, length - 1)
        elif value.isprintable():
            # Count bytes so Backspace cannot undercount text in a byte-oriented shell.
            terminal.workspace_prompt_length = length + len(value.encode("utf-8"))
        else:
            # History, cursor movement and other edits can change the line in ways we cannot track.
            terminal.workspace_prompt_length = None

    def has_foreground_program(self, terminal):
        return self.foreground_job_group(terminal) is not None

    def has_running_commands(self):
        for terminal, pid in self.terminals:
            if not pid or terminal.workspace_exited:
                continue
            if self.has_foreground_program(terminal):
                return True
            # A shell at its prompt can still own background or stopped jobs.
            try:
                if Path(f"/proc/{pid}/task/{pid}/children").read_bytes().strip():
                    return True
            except OSError:
                # Preserve the confirmation when we cannot check the shell.
                return True
        return False

    def foreground_job_group(self, terminal):
        # The PTY process group determines ownership independently of browser command results.
        record = next((record for record in self.terminals if record[0] is terminal), None)
        if record is None or not record[1]:
            return None
        try:
            pty = terminal.get_pty()
            if pty is None:
                return None
            foreground = os.tcgetpgrp(pty.get_fd())
            if foreground > 0 and foreground != os.getpgid(record[1]):
                return foreground
        except OSError:
            pass
        return None

    def has_nested_bash(self, terminal):
        foreground = self.foreground_job_group(terminal)
        if foreground is None:
            return False
        try:
            args = Path(f"/proc/{foreground}/cmdline").read_bytes().removesuffix(b"\0").split(b"\0")
        except OSError:
            return False
        if os.path.basename(args[0]).lstrip(b"-") != b"bash":
            return False
        return all(arg in {b"--login", b"--noprofile", b"--norc"} or re.fullmatch(rb"-[il]+", arg)
                   for arg in args[1:])

    def new(self, command=None, reveal=True):
        terminal = Vte.Terminal()
        terminal.set_scrollback_lines(20000)
        terminal.set_allow_hyperlink(True)
        pcre2_multiline = 0x00000400
        url_regex = Vte.Regex.new_for_match(r"(?:https?|file)://[^[:space:]<>'\"()]+|mailto:[^[:space:]<>'\"()]+", -1,
                                            pcre2_multiline)
        path_regex = Vte.Regex.new_for_match(
            r"(?<![A-Za-z0-9:/])(?:(?:(?:~|\.{1,2})?/|[A-Za-z0-9_.-]+/)[A-Za-z0-9_./+@%~=-]+|[A-Za-z0-9_.-]+\.[A-Za-z0-9_-]+)(?::[0-9]+(?::[0-9]+)?)?",
            -1, pcre2_multiline)
        terminal.workspace_url_tag = terminal.match_add_regex(url_regex, 0)
        terminal.workspace_path_tag = terminal.match_add_regex(path_regex, 0)
        terminal.match_set_cursor_name(terminal.workspace_url_tag, "pointer")
        terminal.match_set_cursor_name(terminal.workspace_path_tag, "pointer")
        fonts = self.window.appearance["fonts"]
        terminal_font = Pango.FontDescription()
        terminal_font.set_family(fonts["family"])
        terminal_font.set_absolute_size(fonts["files_px"] * Pango.SCALE)
        terminal_font.set_weight(Pango.Weight(fonts["files_weight"]))
        terminal.set_font(terminal_font)

        def rgba(value):
            color = Gdk.RGBA()
            color.parse(value)
            return color

        terminal.set_colors(rgba(self.window.palette.get("terminal_foreground", self.window.palette["foreground"])),
                            rgba(self.window.palette.get("terminal_background", self.window.palette["background"])),
                            [rgba(color) for color in self.window.appearance["ansi"]])
        terminal.set_audible_bell(False)
        terminal.set_scroll_on_keystroke(True)
        connect_click(terminal, self.menu)
        connect_key(terminal, self.terminal_shortcut, capture=True)
        terminal.connect("commit", self.terminal_input)
        terminal.workspace_ready = False
        terminal.workspace_prompt_length = 0
        terminal.workspace_spawned = False
        terminal.workspace_session = None
        terminal.workspace_session_watch = 0
        terminal.workspace_ready_source = 0
        terminal.workspace_exited = False
        terminal.workspace_pending = []
        terminal.workspace_browser_refresh_pending = False
        terminal.workspace_requested_folder = None
        terminal.workspace_attempted_folder = None
        terminal.workspace_directory_request = None
        terminal.workspace_command_completion = None
        terminal.workspace_mode = "console"
        terminal.workspace_inspector = None
        terminal.workspace_output_return_mode = "files"
        terminal.workspace_project_return_mode = "files"
        terminal.workspace_browser = (self.capture_browser_state()
                                      if self.current is None
                                      or self.browser_state_tab is self.current
                                      else dict(self.current.workspace_browser))
        if self.window.mode == "console" and self.current is not None:
            self.update_cwd(self.current)
            browser = terminal.workspace_browser
            active = browser["active"]
            archive = browser["archives"][active]
            folder = (self.current.workspace_cwd
                      or (archive.root.parent if archive else browser["paths"][active]))
            if archive is None:
                paths = list(browser["paths"])
                paths[active] = folder
                browser["paths"] = tuple(paths)
        else:
            folder = (self.window.active.local_folder if self.window.active is not None
                      else self.window.initial_browser_state["paths"][0])
        terminal.workspace_cwd = folder
        # Shell directory already accounted for by the panes or a command launched from them.
        terminal.workspace_browser_cwd = folder
        shell = os.environ.get("SHELL", "/bin/bash")
        directory_sync = not command and Path(shell).name == "bash"
        if directory_sync:
            argv = [shell, "--rcfile", str(Path(__file__).with_name("bashrc")), "-i"]
        else:
            argv = command or [shell, "-i"]
        self.sequence += 1
        terminal.workspace_tab_number = self.sequence
        tab_name = str(folder)
        title = Gtk.Label(label=tab_name)
        page = scrolled(terminal)
        insert_at = (self.current.workspace_page_index + 1
                     if self.current is not None else len(self.terminals))
        preceding_tab = (self.terminals[insert_at - 1][0].workspace_tab_group
                         if insert_at else None)
        index = self.notebook.insert_page(page, title, insert_at)
        page.show()
        title.show()
        tab_group = Box(spacing=0)
        tab_group.add_css_class("top-tab-group")
        tab_group.set_layout_manager(TabLayout())
        connect_click(tab_group, lambda anchor, event: self.tab_menu(terminal, anchor, event), capture=True)
        tab_button = button(tab_name, lambda target=terminal: self.select(target.workspace_page_index))
        tab_button.add_css_class("top-tab")
        tab_button.set_tooltip_text(tab_name)
        tab_button.get_child().set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        close_button = button("×", lambda target=terminal: self.close(target))
        close_button.add_css_class("tab-close")
        close_button.set_tooltip_text(f"Close shell in {folder}")
        tab_group.pack_start(tab_button, True, False, 0)
        tab_group.pack_start(close_button, False, False, 0)
        tab_group.set_hexpand(False)
        self.tab_bar.insert_child_after(tab_group, preceding_tab)
        tab_group.show()
        terminal.workspace_tab_button = tab_button
        terminal.workspace_tab_group = tab_group
        record = [terminal, 0]
        self.terminals.insert(index, record)
        self.renumber_pages()
        if self.current is None:
            self.current = terminal
        terminal.connect("notify::window-title",
                         lambda changed, _property: self.window.refresh_tab_label(changed))
        if BROWSER_COMMAND_RESULT is not None:
            terminal.connect(f"termprop-changed::{BROWSER_COMMAND_RESULT}", self.browser_command_finished)

        def exited(*_):
            record[1] = 0
            terminal.workspace_exited = True
            terminal.workspace_ready = False
            if terminal.workspace_ready_source:
                GLib.source_remove(terminal.workspace_ready_source)
                terminal.workspace_ready_source = 0
            if not getattr(terminal, "workspace_closed", False):
                GLib.idle_add(lambda: self.close(terminal, force=True, from_shell_exit=True))

        def showing_prompt():
            return terminal is self.current and self.window.mode in {"files", "gallery"}

        def ready():
            terminal.workspace_ready_source = 0
            if not terminal.workspace_spawned or terminal.workspace_exited:
                return False
            if not terminal.workspace_ready:
                terminal.workspace_ready = True
                self.flush_commands(terminal)
            if showing_prompt():
                self.window.update_command_prompt()
            return False

        def output_changed(*_):
            if not terminal.workspace_spawned or (terminal.workspace_ready and not showing_prompt()):
                return
            if terminal.workspace_ready_source:
                GLib.source_remove(terminal.workspace_ready_source)
            terminal.workspace_ready_source = GLib.timeout_add(180, ready)

        terminal.connect("contents-changed", output_changed)

        def session_changed(_fd, _condition):
            control = terminal.workspace_session
            if not terminal.workspace_spawned:
                try:
                    pid, fd = session.receive_terminal(control)
                    terminal.set_pty(Vte.Pty.new_foreign_sync(fd))
                except (OSError, GLib.Error) as error:
                    self.window.failure(error)
                else:
                    record[1] = pid
                    terminal.workspace_spawned = True
                    GLib.timeout_add(600, lambda: False if terminal.workspace_ready_source else ready())
                    return GLib.SOURCE_CONTINUE
            terminal.workspace_session_watch = 0
            exited()
            return GLib.SOURCE_REMOVE

        env = dict(os.environ, TERM="xterm-256color", COLORTERM="truecolor")
        env["VTE_VERSION"] = str(Vte.get_major_version() * 10000
                                 + Vte.get_minor_version() * 100 + Vte.get_micro_version())
        try:
            address, control, process = session.start(folder, argv, env=env, directory_sync=directory_sync)
        except OSError as error:
            terminal.workspace_exited = True
            self.window.failure(error)
        else:
            if directory_sync:
                terminal.workspace_directory_request = address.with_name(session.DIRECTORY_REQUEST)
            terminal.workspace_session = control
            terminal.workspace_session_watch = GLib.io_add_watch(
                control.fileno(), GLib.PRIORITY_DEFAULT, GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR,
                session_changed)

            def reap(_pid, status):
                process.returncode = os.waitstatus_to_exitcode(status)

            GLib.child_watch_add(GLib.PRIORITY_DEFAULT, process.pid, reap)
        if reveal:
            self.select(index)
        else:
            self.window.refresh_mode_buttons()
        return terminal

    def release_session(self, terminal, *, detach=False):
        control = terminal.workspace_session
        if control is None:
            return False
        if terminal.get_pty() is not None:
            try:
                # VTE 0.84 can crash when its public set_pty() is passed None.
                terminal.set_pty(Vte.Pty.new_sync(Vte.PtyFlags.DEFAULT))
            except GLib.Error as error:
                if detach:
                    self.window.failure(error)
                    return False
        if terminal.workspace_session_watch:
            GLib.source_remove(terminal.workspace_session_watch)
            terminal.workspace_session_watch = 0
        terminal.workspace_session = None
        try:
            if detach:
                control.send(b"detach")
        except OSError as error:
            self.window.failure(error)
            return False
        finally:
            control.close()
        return True

    def close(self, terminal, force=False, from_shell_exit=False, detach=False):
        index = next((i for i, (candidate, _pid) in enumerate(self.terminals)
                      if candidate is terminal), None)
        if index is None:
            return
        if len(self.terminals) == 1 and not force and not detach:
            self.window.quit()
            return
        inspector = terminal.workspace_inspector
        if terminal.workspace_session is not None and not force:
            confirm(self.window, "Close this terminal tab and end its process?", None,
                    lambda: self.close(terminal, force=True))
            return
        if inspector is not None and not inspector.can_leave(
                lambda: self.close(terminal, force, from_shell_exit, detach), wait_for_save=True):
            return
        released = self.release_session(terminal, detach=detach)
        if detach and not released and terminal.workspace_session is not None:
            return
        terminal.workspace_closed = True
        was_active = terminal is self.current
        if terminal is self.window.command_terminal:
            self.window.command_terminal = None
        if self.tab_popover is not None and self.tab_popover.get_parent() is terminal.workspace_tab_group:
            self.tab_popover.popdown()
        self.notebook.remove_page(index)
        self.tab_bar.remove(terminal.workspace_tab_group)
        self.terminals.pop(index)
        self.window.remove_inspector(terminal)
        self.renumber_pages()
        if was_active:
            self.current = None
        if not self.terminals:
            if from_shell_exit:
                self.window.quit()
                return
            self.new()
        elif was_active:
            self.select(min(index, len(self.terminals) - 1))
        self.window.refresh_mode_buttons()

    def menu(self, terminal, event):
        if event.button == 1 and event.state & Gdk.ModifierType.CONTROL_MASK:
            return self.open_link(terminal, event)
        if event.button != 3:
            return False
        old_menu = getattr(terminal, "workspace_menu", None)
        if old_menu is not None:
            old_menu.popdown()
            old_menu.unparent()
        menu = Gtk.Popover()
        menu.set_parent(terminal)
        point = Gdk.Rectangle()
        point.x, point.y = int(event.x), int(event.y)
        point.width = point.height = 1
        menu.set_pointing_to(point)
        content = Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin=6)
        for title, callback in (("Copy", lambda: terminal.copy_clipboard_format(Vte.Format.TEXT)),
                                ("Paste", lambda: self.paste_clipboard(terminal)),
                                ("Send Ctrl+O", lambda: terminal.feed_child(b"\x0f"))):
            content.append(button(title, lambda action=callback: (action(), menu.popdown())))
        menu.set_child(content)
        terminal.workspace_menu = menu
        menu.popup()
        return True

    def paste_clipboard(self, terminal):
        if terminal.workspace_exited or getattr(terminal, "workspace_closed", False):
            return
        formats = Gdk.Display.get_default().get_clipboard().get_formats()
        has_image = (formats.contain_gtype(Gdk.Texture.__gtype__)
                     or any(mime.startswith("image/") for mime in formats.get_mime_types() or ()))
        if has_image and self.has_foreground_program(terminal):
            # The foreground TUI (for example Codex) reads the image itself.
            terminal.feed_child(b"\x16")
        else:
            terminal.paste_clipboard()

    def open_link(self, terminal, event):
        uri = terminal.check_hyperlink_at(event.x, event.y)
        if not uri:
            match, tag = terminal.check_match_at(event.x, event.y)
            if not match:
                return False
            if tag == terminal.workspace_url_tag:
                uri = match.rstrip('.,;:!?)\"]')
            elif tag == terminal.workspace_path_tag:
                path_text = re.sub(r":\d+(?::\d+)?$", "", match)
                path = Path(path_text).expanduser()
                if not path.is_absolute():
                    path = Path(terminal.workspace_cwd) / path
                if not path.exists():
                    return False
                uri = path.absolute().as_uri()
            else:
                return False
        if urlsplit(uri).scheme not in {"http", "https", "file", "mailto"}:
            return False
        try:
            Gio.AppInfo.launch_default_for_uri(uri, None)
        except GLib.Error as error:
            self.window.failure(error)
        return True
