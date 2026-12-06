# SPDX-License-Identifier: MPL-2.0
"""The shared F3 viewer and F4 editor surface."""

from itertools import islice

from gi.repository import Gdk, GLib, Gtk, Pango

from .documents import read_page
from .highlighting import HIGHLIGHT_MAX_BYTES, syntax_colors
from .previews import file_details, read_archive_page, read_editor, read_preview
from .widgets import Box, button, confirm, label, scrolled, textview


def page_colors(path, page):
    if not page.binary and page.size <= HIGHLIGHT_MAX_BYTES:
        return syntax_colors(path.name, page.text)
    return []


class Inspector:
    def __init__(self, window, return_mode):
        self.window = window
        self.return_mode = return_mode
        self.path = self.page = self.edit_file = None
        self.archive = None
        self.editing = self.saving = self.loading_page = self.directory = False
        self.after_save = None
        self.serial = self.color_serial = self.color_timer = 0
        self.color_tags = {}
        self.widget = Box(orientation=Gtk.Orientation.VERTICAL)
        self.widget.add_css_class("inspector")

        toolbar = Box(spacing=8)
        toolbar.add_css_class("inspector-toolbar")
        self.widget.append(toolbar)
        toolbar.append(button("← Back  Esc", window.close_inspector))
        self.name = label("", "heading")
        self.name.set_hexpand(True)
        toolbar.append(self.name)
        self.toggle_button = button("Edit  F4", self.toggle)
        toolbar.append(self.toggle_button)
        self.save_button = button("Save  F2", self.save)
        toolbar.append(self.save_button)

        body = Gtk.Box()
        body.set_vexpand(True)
        self.widget.append(body)
        self.preview_stack = Gtk.Stack(hexpand=True)
        self.preview_stack.set_hhomogeneous(False)
        self.preview_stack.set_vhomogeneous(False)
        self.document = textview()
        self.document.add_css_class("inspector-document")
        self.document.set_left_margin(12)
        self.document.set_right_margin(12)
        self.document.set_top_margin(8)
        self.document.set_bottom_margin(8)
        self.buffer = self.document.get_buffer()
        self.buffer.set_max_undo_levels(128)
        self.buffer.connect("changed", self.document_changed)
        self.buffer.connect("modified-changed", self.modified_changed)
        self.document_scroll = scrolled(self.document)
        wheel = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
        wheel.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        wheel.connect("scroll", self.scroll_page)
        self.document_scroll.add_controller(wheel)
        self.preview_stack.add_named(self.document_scroll, "text")
        self.preview_stack.add_named(Gtk.Box(css_classes=["inspector-loading"]), "loading")
        self.image = Gtk.Picture()
        self.preview_stack.add_named(self.image, "image")
        body.append(self.preview_stack)

        details_box = Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        details_box.add_css_class("inspector-details")
        details_box.append(label("PROPERTIES", "section"))
        self.details = label("", "muted")
        self.details.set_wrap(True)
        self.details.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.details.set_max_width_chars(17)
        self.details.set_ellipsize(Pango.EllipsizeMode.NONE)
        details_box.append(self.details)
        details_scroll = scrolled(details_box)
        details_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        details_scroll.set_size_request(178, -1)
        body.append(details_scroll)

        footer = Box(spacing=6)
        footer.add_css_class("inspector-footer")
        self.widget.append(footer)
        self.status = label("", "footer-details")
        self.status.set_hexpand(True)
        self.status.connect("notify::label", lambda widget, _: widget.set_tooltip_text(widget.get_text()))
        footer.append(self.status)
        self.previous = button("‹ Previous", lambda: self.load_page(self.page.number - 1))
        self.next = button("Next ›", lambda: self.load_page(self.page.number + 1))
        footer.append(self.previous)
        footer.append(self.next)

    @property
    def dirty(self):
        return self.edit_file is not None and self.buffer.get_modified()

    def can_leave(self, action, *, wait_for_save=False):
        if self.saving:
            if wait_for_save:
                self.after_save = action
            return False
        if not self.dirty:
            return True

        def discard():
            self.buffer.set_modified(False)
            action()

        confirm(self.window, f"Discard unsaved changes to {self.path.name}?",
                "Use F2 or Ctrl+S to save your changes before leaving the editor.", discard)
        return False

    def clear(self):
        self.serial += 1
        self.cancel_colors()
        self.path = self.page = self.edit_file = None
        self.archive = None
        self.editing = self.directory = self.loading_page = False
        self.document.set_editable(False)
        self.document.set_cursor_visible(False)
        self.buffer.set_enable_undo(False)
        self.buffer.set_text("")
        self.image.set_paintable(None)
        self.details.set_text("")

    def open(self, path, editing=False, *, archive=None):
        if not self.can_leave(lambda: self.open(path, editing, archive=archive)):
            return
        self.clear()
        self.archive = archive
        self.path, self.editing = path, editing
        self.name.set_text(path.name)
        self.details.set_text("Reading file details…")
        self.status.set_text("Loading…")
        self.set_document("")
        self.update_buttons()

        def read():
            kind, result, details = (read_editor(path) if editing
                                     else read_preview(path, 1200, 860, expanded=True, archive=archive))
            colors = []
            if kind == "page":
                colors = page_colors(path, result)
            elif kind == "edit":
                colors = syntax_colors(path.name, result[0])
            return kind, result, details, colors

        def shown(value):
            kind, result, details, colors = value
            self.details.set_text(details)
            self.status.set_text("Editing" if kind == "edit" else "Viewing")
            if kind == "image":
                self.image.set_paintable(Gdk.Texture.new_for_pixbuf(result))
                self.preview_stack.set_visible_child_name("image")
            elif kind == "page":
                self.show_page(result, colors)
            elif kind == "edit":
                content, edit_file = result
                self.set_document(content, editable=True, colors=colors)
                self.edit_file = edit_file
                self.update_buttons()
            else:
                self.directory = kind == "directory"
                self.set_document(result)
                if editing:
                    self.status.set_text("Editing unavailable")

        def failed(exc):
            self.details.set_text("")
            self.status.set_text("File unavailable")
            self.set_document(str(exc))

        self.run_io(read, shown, failed)

    def run_io(self, operation, callback, on_error):
        serial = self.serial

        def current(handler, value):
            if serial == self.serial:
                handler(value)

        self.window.async_call(operation, lambda value: current(callback, value),
                               lambda exc: current(on_error, exc))

    def set_document(self, content, *, editable=False, at_end=False, colors=()):
        if colors:
            self.preview_stack.set_visible_child_name("loading")
        self.buffer.set_enable_undo(False)
        self.buffer.set_text(content)
        self.buffer.set_enable_undo(editable)
        self.buffer.set_modified(False)

        def reveal():
            self.document.set_editable(editable)
            self.document.set_cursor_visible(editable)
            self.preview_stack.set_visible_child_name("text")
            self.scroll_document(at_end)
            self.focus_document()

        if colors:
            status = self.status.get_text()
            self.status.set_text("Highlighting…")

            def highlighted():
                self.status.set_text(status)
                reveal()

            self.apply_colors(self.color_serial, colors, highlighted)
        else:
            reveal()

    def focus_document(self):
        if self.document.get_mapped():
            self.document.grab_focus()

    def scroll_document(self, at_end):
        where = self.buffer.get_end_iter() if at_end else self.buffer.get_start_iter()
        self.buffer.place_cursor(where)
        if at_end:
            self.document.scroll_to_mark(self.buffer.get_insert(), 0, True, 0, 1)
        else:
            adjustment = self.document_scroll.get_vadjustment()
            adjustment.set_value(adjustment.get_lower())

    def update_buttons(self):
        self.toggle_button.set_label("View  F3" if self.editing else "Edit  F4")
        self.toggle_button.set_sensitive(not self.saving and self.archive is None)
        self.save_button.set_visible(self.editing)
        self.save_button.set_sensitive(self.dirty and not self.saving)
        multi = self.page is not None and self.page.last > 0
        self.previous.set_visible(multi)
        self.next.set_visible(multi)
        if multi:
            self.previous.set_sensitive(self.page.number > 0 and not self.loading_page)
            self.next.set_sensitive(self.page.number < self.page.last and not self.loading_page)

    def toggle(self):
        if self.path is not None and self.archive is None:
            self.open(self.path, editing=not self.editing)

    def document_changed(self, _buffer):
        if self.edit_file is not None:
            self.schedule_colors()

    def modified_changed(self, _buffer):
        if self.edit_file is not None:
            self.update_buttons()
            self.status.set_text("Modified" if self.dirty else "Editing")

    def save(self):
        if not self.dirty or self.saving:
            return
        edit_file = self.edit_file
        content = self.buffer.get_text(*self.buffer.get_bounds(), True)
        self.saving = True
        self.document.set_editable(False)
        self.update_buttons()
        self.status.set_text("Saving…")

        def finish():
            self.saving = False
            self.document.set_editable(True)
            self.update_buttons()
            self.focus_document()
            action, self.after_save = self.after_save, None
            if action is not None:
                action()

        def saved(result):
            etag, version, details = result
            edit_file.etag, edit_file.version = etag, version
            self.buffer.set_modified(False)
            if details is not None:
                self.details.set_text("\n".join(details))
            self.status.set_text("Saved")
            paths = {edit_file.path, edit_file.target}
            for pane in self.window.panes:
                if pane.results_active:
                    affected = any(str(path) in pane.entry_sizes for path in paths)
                else:
                    affected = any(path.parent == pane.path for path in paths)
                if affected:
                    pane.refresh()
            finish()

        def failed(exc):
            self.status.set_text(f"Could not save. {exc}")
            finish()

        def write():
            etag, version = edit_file.save(content)
            try:
                _info, _content_type, details = file_details(edit_file.path)
            except (OSError, GLib.Error):
                details = None
            return etag, version, details

        self.run_io(write, saved, failed)

    def show_page(self, page, colors, *, at_end=False):
        self.cancel_colors()
        self.page = page
        self.update_buttons()
        if page.last:
            kind = "Hex · " if page.binary else ""
            self.status.set_text(f"{kind}Bytes {page.start + 1:,}–{page.end:,} of {page.size:,}")
        else:
            self.status.set_text("Hex view" if page.binary else "Viewing")
        self.set_document(page.text, at_end=at_end, colors=colors)

    def load_page(self, number, *, at_end=False):
        page = self.page
        if (page is None or self.loading_page or number == page.number
                or not 0 <= number <= page.last):
            return False
        path = self.path
        archive = self.archive
        self.loading_page = True
        self.status.set_text("Reading…")
        self.update_buttons()

        def read():
            result = read_page(path, number) if archive is None else read_archive_page(archive, path, number)
            return result, page_colors(path, result)

        def shown(value):
            self.loading_page = False
            self.show_page(*value, at_end=at_end)

        def failed(exc):
            self.loading_page = False
            self.status.set_text(f"Could not read this section. {exc}")
            self.update_buttons()

        self.run_io(read, shown, failed)
        return True

    def page_at_edge(self, backwards):
        if self.page is None or not self.page.last:
            return False
        if self.loading_page:
            return True
        adjustment = self.document_scroll.get_vadjustment()
        value = adjustment.get_value()
        if backwards and value <= adjustment.get_lower() + self.document.get_top_margin() + 1:
            return self.load_page(self.page.number - 1, at_end=True)
        bottom = adjustment.get_upper() - adjustment.get_page_size()
        if not backwards and value >= bottom - self.document.get_bottom_margin() - 1:
            return self.load_page(self.page.number + 1)
        return False

    def scroll_page(self, _controller, _dx, dy):
        return dy != 0 and self.page_at_edge(dy < 0)

    def move_by_page(self, backwards):
        if not self.page.last:
            return False
        if not self.page_at_edge(backwards):
            adjustment = self.document_scroll.get_vadjustment()
            step = adjustment.get_page_increment()
            adjustment.set_value(adjustment.get_value() + (-step if backwards else step))
        return True

    def key(self, key, ctrl, shift, alt):
        if self.editing and (key == "F2" or (ctrl and not shift and not alt and key.lower() == "s")):
            self.save()
            return True
        if key == "Escape" or (key == "F3" and not self.editing):
            self.window.close_inspector()
            return True
        if key == "F3" or (key == "F4" and not self.editing):
            self.toggle()
            return True
        if key == "F4":
            self.document.grab_focus()
            return True
        if self.directory and key in {"Return", "KP_Enter"} and self.window.active is not None:
            path, archive = self.path, self.archive
            self.window.close_inspector()
            self.window.active.navigate(path, archive=archive)
            return True
        if self.page is None or shift or alt:
            return False
        if ctrl and key in {"Home", "End", "KP_Home", "KP_End"}:
            end = key.endswith("End")
            target = self.page.last if end else 0
            if not self.loading_page and self.page.number == target:
                self.scroll_document(end)
            else:
                self.load_page(target, at_end=end)
            return True
        if not ctrl:
            if key in {"Page_Up", "KP_Page_Up", "Prior", "KP_Prior"}:
                return self.move_by_page(True)
            if key in {"Page_Down", "KP_Page_Down", "Next", "KP_Next"}:
                return self.move_by_page(False)
        return False

    def cancel_colors(self):
        self.color_serial += 1
        if self.color_timer:
            GLib.source_remove(self.color_timer)
            self.color_timer = 0

    def schedule_colors(self):
        self.cancel_colors()
        self.color_timer = GLib.timeout_add(180, self.request_colors)

    def request_colors(self):
        self.color_timer = 0
        serial = self.color_serial
        filename = self.path.name
        if self.buffer.get_char_count() > HIGHLIGHT_MAX_BYTES:
            self.apply_colors(serial, [])
        else:
            content = self.buffer.get_text(*self.buffer.get_bounds(), True)
            self.window.async_call(lambda: syntax_colors(filename, content),
                                   lambda spans: self.apply_colors(serial, spans),
                                   lambda _exc: self.apply_colors(serial, []))
        return False

    def apply_colors(self, serial, spans, on_done=None):
        if serial != self.color_serial:
            return
        self.buffer.remove_all_tags(*self.buffer.get_bounds())
        pending = iter(spans)

        def apply_batch():
            if serial != self.color_serial:
                return False
            batch = list(islice(pending, 256))
            for start, end, color in batch:
                tag = self.color_tags.get(color)
                if tag is None:
                    tag = self.buffer.create_tag(None, foreground="#" + color)
                    self.color_tags[color] = tag
                self.buffer.apply_tag(tag, self.buffer.get_iter_at_offset(start),
                                      self.buffer.get_iter_at_offset(end))
            if len(batch) == 256:
                return True
            if on_done is not None:
                on_done()
            return False

        if spans:
            GLib.idle_add(apply_batch)
