# SPDX-License-Identifier: MPL-2.0
"""One directory pane: MC-style two-column file list, search results, sort and location controls."""

import argparse
import math
import os
from pathlib import Path
import queue
import threading

from gi.repository import Gdk, GLib, Graphene, Gtk, Pango

from .archives import Archive, archive_format
from .gallery import Gallery
from .model import directory_entries, sort_directory_rows
from .widgets import (Box, button, connect_click, connect_focus, connect_key, drawing_overlay, label,
                      on_resize, scrolled)

_CURRENT_ARCHIVE = object()


class _FilenameRenderer(Gtk.CellRendererText):
    """Align each filename with the prefix even when a fallback font is taller."""

    def __init__(self, baseline, **kwargs):
        super().__init__(**kwargs)
        self.baseline = baseline

    def do_snapshot(self, snapshot, widget, background_area, cell_area, flags):
        layout = widget.create_pango_layout(self.props.text)
        layout.set_single_paragraph_mode(True)
        layout.set_ellipsize(self.props.ellipsize)
        xpad = self.props.xpad
        layout.set_width(max(0, cell_area.width - 2 * xpad) * Pango.SCALE)
        # Measure after ellipsizing, which can remove the fallback glyphs.
        y = cell_area.y + (self.baseline - layout.get_baseline()) / Pango.SCALE
        snapshot.save()
        snapshot.translate(Graphene.Point().init(cell_area.x + xpad, y))
        snapshot.append_layout(layout, self.props.foreground_rgba)
        snapshot.restore()


class _FileListModel:
    def __init__(self, entries, capacity):
        self.entries, self.capacity = entries, capacity
        self.store = Gtk.ListStore(str, str, str, str, str)
        self.logical_to_stores = {}
        self.store_to_logical = {}
        self.path_to_stores = {}
        self.next_row = 0
        self.rows = min(len(entries), max(capacity, len(entries) - capacity))

    def append_rows(self, batch):
        if self.next_row >= self.rows:
            return
        empty = ["", "", "", "", ""]
        end = min(self.rows, self.next_row + batch)
        for row in range(self.next_row, end):
            for logical in (row, row + self.capacity):
                position = len(self.store)
                if logical < len(self.entries):
                    entry = self.entries[logical]
                    self.store.append(entry)
                    self.logical_to_stores.setdefault(logical, []).append(position)
                    self.store_to_logical[position] = logical
                    self.path_to_stores.setdefault(entry[3], []).append(position)
                else:
                    self.store.append(empty)
        if end == self.rows and len(self.entries) > 2 * self.capacity:
            self.store.append(empty)
            self.store.append(empty)
        self.next_row = end


class Pane(Box):
    def __init__(self, window, folder, index):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.window, self.path, self.index = window, Path(folder), index
        self.archive = None
        self.archive_request = 0
        self.previous_path = None
        self.hidden, self.generation = False, 0
        self.gallery = Gallery(self)
        self.sort_key = "name"
        self.sort_reverse = False
        self.created_loaded = False
        toolbar = Box(spacing=2, margin=7)
        toolbar.add_css_class("pane-toolbar")
        toolbar.set_margin_end(2)
        self.sort_button = button("n", lambda: self.window.show_pane_menu(self, "sort", self.sort_button))
        self.sort_button.set_has_frame(False)
        self.sort_button.add_css_class("pane-header-control")
        self.sort_button.set_tooltip_text("Sort this pane: name, ascending")
        toolbar.pack_start(self.sort_button, False, False, 0)
        self.view_button = Gtk.Button.new_from_icon_name("view-list-symbolic")
        self.view_button.set_has_frame(False)
        self.view_button.connect("clicked", lambda *_: self.window.show_pane_menu(self, "view", self.view_button))
        self.view_button.add_css_class("pane-header-control")
        self.view_button.set_tooltip_text("View: Files; choose Files, Gallery, or Info")
        toolbar.pack_start(self.view_button, False, False, 0)
        self.location_bar = Gtk.Overlay()
        self.location = Gtk.Entry()
        self.location.add_css_class("pane-address-entry")
        self.location.set_text(self.window.display_path(self.path))
        self.location.set_width_chars(4)
        self.location.set_tooltip_text(str(self.path))
        self.location.connect("activate", lambda entry: self.navigate(Path(entry.get_text()).expanduser()))
        self.location_bar.set_child(self.location)
        self.locations_button = Gtk.Button.new_from_icon_name("non-starred-symbolic")
        self.locations_button.set_has_frame(False)
        self.locations_button.connect("clicked", lambda *_: self.window.show_locations(self))
        self.locations_button.add_css_class("pane-header-control")
        self.locations_button.set_tooltip_text("Locations and favourites (Ctrl+F1 / Ctrl+F2)")
        toolbar.pack_start(self.locations_button, False, False, 0)
        self.find_button = Gtk.Button()
        self.find_button.set_child(Gtk.Image.new_from_icon_name("edit-find-symbolic"))
        self.find_button.set_has_frame(False)
        self.find_button.add_css_class("pane-header-control")
        self.find_button.add_css_class("pane-address-control")
        self.find_button.set_tooltip_text("Find files in this tree or the plocate index (Alt+F7)")
        self.find_button.update_property([Gtk.AccessibleProperty.LABEL], ["Find files"])
        self.find_button.connect("clicked", lambda *_: self.window.show_find_dialog(self))
        self.find_button.set_halign(Gtk.Align.END)
        self.find_button.set_valign(Gtk.Align.CENTER)
        self.location_bar.add_overlay(self.find_button)
        toolbar.pack_start(self.location_bar, True, True, 0)
        self.pack_start(toolbar, False, False, 0)
        self.results_active = False
        self.results_serial = 0
        self.results_cancel = None
        self.results_query = ""
        self.results_scope = "tree"
        self.results_matches = []
        self.results_created_loaded = False
        self.results_saved_marks = set()
        self.results_restore_name = None
        self.results_row = Box(spacing=8, margin=7)
        self.results_row.add_css_class("search-results-bar")
        self.results_label = label("", "search-results-label")
        self.results_row.pack_start(self.results_label, True, True, 0)
        self.results_row.pack_end(button("Close  Esc", self.close_results), False, False, 0)
        self.results_row.pack_end(button("Refresh", lambda: self.window.repeat_find(self, reveal=True)), False, False, 0)
        self.pack_start(self.results_row, False, False, 0)
        self.results_row.hide()
        self.entries = []
        self.capacity = 1
        self.file_model = _FileListModel(self.entries, self.capacity)
        self.store = self.file_model.store
        self.view = Gtk.IconView(model=self.store)
        self.view.set_selection_mode(Gtk.SelectionMode.MULTIPLE)
        self.view.set_columns(2)
        self.view.set_item_width(300)
        # Item padding adds a background-colored rim and enlarges every row.
        self.view.set_item_padding(0)
        self.view.set_row_spacing(0)
        self.view.set_column_spacing(2)
        self.view.set_margin(0)
        self.view.set_item_orientation(Gtk.Orientation.HORIZONTAL)
        self.logical_to_stores = self.file_model.logical_to_stores
        self.store_to_logical = self.file_model.store_to_logical
        self.path_to_stores = self.file_model.path_to_stores
        self.row_pitch = None
        self.top_inset = 4
        self.geometry_measured = False
        self.geometry_attempts = 0
        self.scroll_snap_source = 0
        self.snapping_scroll = False
        self.align_after_navigation = False
        self.navigation_align_serial = 0
        self.layout_pending = False
        self.selection_anchor = 0
        self.model_fill_source = 0
        self.model_pending_target = None
        self.model_pending_select = False
        self.model_pending_range = None
        self.unloaded_selected_paths = set()
        self.model_layout_target = None
        self.marked_paths = set()
        self.entry_sizes = {}
        self.info_cache = {}
        self.footer_serial = 0
        self.space_serial = 0
        self.staging_model = None
        self.displayed_directory = None
        self.directory_paths = set()
        self.listed_rows = []
        self.scan_rows = []
        self.scan_flush_source = 0
        self.placeholder_source = 0
        self.pending_restore_path = None
        # IconView otherwise gives fallback fonts (for example Japanese names)
        # taller cells, breaking the fixed-height two-column navigation grid.
        row_layout = self.view.create_pango_layout("Ag")
        self.row_text_height = row_layout.get_pixel_size()[1]
        # Shift the prefix and filename together within the fixed item width.
        marker = Gtk.CellRendererText(xpad=3, ypad=0, width_chars=1,
                                      weight=self.window.appearance["fonts"]["files_weight"])
        marker.set_fixed_size(-1, self.row_text_height)
        self.view.pack_start(marker, False)
        self.view.set_cell_data_func(marker, self.prefix_color)
        renderer = _FilenameRenderer(row_layout.get_baseline(), ellipsize=Pango.EllipsizeMode.END,
                                     xpad=1, ypad=0, weight=self.window.appearance["fonts"]["files_weight"])
        renderer.set_fixed_size(-1, self.row_text_height)
        self.renderer = renderer
        self.view.pack_start(renderer, True)
        self.view.add_attribute(renderer, "text", 1)
        self.view.set_cell_data_func(renderer, self.name_color)
        connect_key(self.view, self.move_by_key, capture=True)
        connect_click(self.view, self.focus_nearest_on_blank, capture=True)
        connect_focus(self.view, lambda *_: self.window.activate_pane(self))
        self.view.connect("item-activated", self.open)
        self.cursor_handler = self.view.connect("selection-changed", self.selected)
        self.scroll = scrolled(self.view)
        on_resize(self.scroll, self.resize_columns)
        self.scroll.get_vadjustment().connect("value-changed", self.scroll_changed)
        self.scroll_overlay = drawing_overlay(self.scroll, self.draw_column_divider)
        self.scroll_overlay.add_css_class("pane-file-list")
        self.scroll_overlay.drawing_area.add_css_class("pane-column-rule")
        self.content_stack = Gtk.Stack()
        self.content_stack.set_vhomogeneous(False)
        self.content_stack.add_css_class("pane-content")
        self.content_stack.add_named(self.scroll_overlay, "files")
        self.pack_start(self.content_stack, True, True, 0)
        self.status_box = Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        self.status_box.add_css_class("footer-box")
        self.status_box.add_css_class("pane-footer")
        self.status = label("", "footer-details")
        self.status.set_selectable(False)
        # Keep the footer steady when a fallback font has taller CJK glyphs.
        self.status.set_size_request(-1, math.ceil(self.window.appearance["fonts"]["small_px"] * 1.5))
        self.search_row = Box(spacing=6)
        self.search = Gtk.SearchEntry(placeholder_text="Go to filename")
        self.search.add_css_class("quick-goto")
        self.search.connect("changed", self.search_changed)
        self.search.connect("activate", lambda *_: self.hide_search())
        connect_key(self.search, self.search_key)
        self.search_row.pack_start(self.search, True, True, 0)
        self.search_result = label("", "muted")
        self.search_result.set_selectable(False)
        self.search_row.pack_start(self.search_result, False, False, 0)
        close_search = button("×", self.hide_search)
        close_search.add_css_class("quick-goto-close")
        close_search.set_has_frame(False)
        close_search.set_tooltip_text("Close quick goto (Esc)")
        close_search.update_property([Gtk.AccessibleProperty.LABEL], ["Close quick goto"])
        self.search_row.pack_start(close_search, False, False, 0)
        # Measure both pages so quick goto never changes the file list height.
        self.status_stack = Gtk.Stack()
        self.status_stack.add_child(self.status)
        self.status_stack.add_child(self.search_row)
        self.status_box.pack_start(self.status_stack, False, False, 0)
        folder_row = Box(spacing=12)
        self.folder_path = label("", "footer-folder")
        self.folder_path.set_selectable(False)
        folder_row.pack_start(self.folder_path, True, True, 0)
        self.folder_stats = label("", "footer-folder-stats")
        self.folder_stats.set_selectable(False)
        folder_row.pack_end(self.folder_stats, False, False, 0)
        self.status_box.pack_start(folder_row, False, False, 0)
        self.pack_start(self.status_box, False, False, 0)
        self.count = label("Loading…", "muted")
        self.count.set_selectable(False)

    @property
    def local_folder(self):
        return self.archive.root.parent if self.archive is not None else self.path

    def entries_ready(self):
        return (self.results_active or self.displayed_directory == self.path
                and (self.content_stack.get_visible_child_name() != "gallery"
                     or self.gallery.displayed_path == self.path))

    def navigate(self, path, selected_name=None, *, keep_position=False, archive=_CURRENT_ARCHIVE):
        if self.results_active:
            self.leave_results()
        if self.search_visible and not keep_position:
            self.hide_search()
        path = Path(path).expanduser()
        if not path.is_absolute():
            path = self.path / path
        path = path.absolute()
        if archive is _CURRENT_ARCHIVE:
            archive = self.archive
            if archive is not None:
                path = Path(os.path.normpath(path))
                if not path.is_relative_to(archive.root):
                    archive = None
                elif not archive.is_dir(path):
                    self.status.set_text(f"Not an archive directory: {path}")
                    return
        reload_archive = archive is not None and keep_position and path == self.path
        self.info_cache.clear()
        if path != self.path:
            self.marked_paths.clear()
        restore_path = None
        if selected_name is not None:
            restore_path = path.parent if selected_name == ".." else path / selected_name
        elif keep_position and path == self.path:
            restore_path = self.pending_restore_path
        elif path == self.path.parent:
            restore_path = self.path
        keep_position = keep_position and path == self.displayed_directory
        self.generation += 1
        generation = self.generation
        requested_created = self.sort_key == "created"
        self.created_loaded = False
        if not keep_position:
            self.stop_model_fill()
            self.listed_rows = []
        if self.scan_flush_source:
            GLib.source_remove(self.scan_flush_source)
            self.scan_flush_source = 0
        if self.placeholder_source:
            GLib.source_remove(self.placeholder_source)
            self.placeholder_source = 0
        self.scan_rows = []
        self.pending_restore_path = str(restore_path) if restore_path is not None else None
        if path != self.path:
            self.previous_path = self.path
        self.path, self.archive = path, archive
        self.location.set_text(self.window.display_path(path))
        self.location.set_tooltip_text(str(path))
        self.count.set_text("Loading…")
        announced = hasattr(self.window, "active") and hasattr(self.window, "status")
        if announced and not keep_position:
            if archive is None:
                self.window.state.remember_folder(path)
            self.window.directory_changed(self)

            def show_placeholder():
                self.placeholder_source = 0
                if generation == self.generation and not self.scan_rows:
                    self.show_directory_rows([], loading=True)
                return False

            self.placeholder_source = GLib.timeout_add(40, show_placeholder)

        batches = queue.SimpleQueue()

        def flush():
            if generation != self.generation:
                self.scan_flush_source = 0
                return False
            changed = False
            while True:
                try:
                    self.scan_rows.extend(batches.get_nowait())
                    changed = True
                except queue.Empty:
                    break
            if changed and hasattr(self.window, "active"):
                self.show_directory_rows(self.scan_rows, loading=True)
            return True

        if not keep_position and archive is None:
            self.scan_flush_source = GLib.timeout_add(80, flush)

        def displayed():
            if self.content_stack.get_visible_child_name() == "gallery":
                self.gallery.show()
            if self.window.quick_enabled:
                if self.index == 1:
                    self.window.quick_destination.set_text(str(path))
                elif not self.entries:
                    self.window.update_quick_view()

        def loaded(result):
            if generation != self.generation:
                return
            rows, self.archive = result
            self.created_loaded = requested_created
            if self.placeholder_source:
                GLib.source_remove(self.placeholder_source)
                self.placeholder_source = 0
            if self.scan_flush_source:
                GLib.source_remove(self.scan_flush_source)
                self.scan_flush_source = 0
            if not announced:
                if archive is None:
                    self.window.state.remember_folder(path)
                self.window.directory_changed(self)
            self.show_directory_rows(rows, keep_position=keep_position and not reload_archive,
                                     displayed=displayed)

        def failed(exc):
            if generation != self.generation:
                return
            if self.placeholder_source:
                GLib.source_remove(self.placeholder_source)
                self.placeholder_source = 0
            if self.scan_flush_source:
                GLib.source_remove(self.scan_flush_source)
                self.scan_flush_source = 0
            if not keep_position:
                self.show_directory_rows([])
            self.count.set_text(f"Cannot open {path}: {exc}")
            self.window.refresh_folder_footer(self)

        hidden = self.hidden

        def cancelled():
            return generation != self.generation

        def scan():
            if archive is not None:
                listing = Archive.load(archive.root, archive.kind, cancelled) if reload_archive else archive
                return ([] if cancelled() else listing.rows(path, hidden)), listing
            rows = directory_entries(path, hidden, on_batch=None if keep_position else batches.put,
                                     cancelled=cancelled, include_created=requested_created)
            return rows, None

        self.window.async_call(scan, loaded, failed, executor=self.window.listing_pool)

    def show_directory_rows(self, rows, loading=False, *, keep_position=False, displayed=None):
        path = self.path
        sorting = self.sort_key, self.sort_reverse
        rows = sort_directory_rows(rows, *sorting)
        entries = []
        directories = set()
        if path.parent != path:
            parent = str(path.parent)
            entries.append(["/..", "..", "", parent, self.window.palette["directory"]])
            directories.add(parent)
        for name, directory, symlink, size, executable, _modified, _created in rows:
            prefix = "@" if symlink else "/" if directory else "*" if executable else ""
            entry_path = str(path / name)
            entries.append([prefix + name, name,
                "" if directory else self.window.size(size), entry_path,
                self.window.file_color(name, directory, symlink, executable)])
            if directory:
                directories.add(entry_path)
        def publish(model=None):
            if sorting != (self.sort_key, self.sort_reverse):
                self.show_directory_rows(rows, loading, keep_position=keep_position, displayed=displayed)
                return
            self.displayed_directory = path
            self.listed_rows = rows
            self.entry_sizes = {str(path / name): size for name, directory, _symlink, size,
                                _exec, _modified, _created in rows if not directory}
            self.directory_paths = directories
            if loading:
                self.count.set_text(f"{len(rows)} found · loading…")
            else:
                self.count.set_text(f"{len(rows)} entries" + (" · hidden included" if self.hidden else ""))
            self.show_entries(entries, loading, model)
            self.window.refresh_folder_footer(self, request_space=keep_position)
            if displayed is not None:
                displayed()

        if keep_position:
            self.prepare_refresh(entries, publish)
        else:
            publish()

    def up(self):
        if self.results_active:
            self.close_results()
        else:
            self.navigate(self.path.parent)

    def refresh(self):
        if self.results_active:
            self.window.repeat_find(self)
            return
        self.navigate(self.path, keep_position=True)

    def begin_results(self, query, scope, preserve_marks=False, focus=True):
        if not self.results_active:
            current = self.cursor_logical()
            self.results_restore_name = (self.entries[current][1]
                                         if current is not None and current < len(self.entries) else None)
            self.results_saved_marks = self.marked_paths.copy()
        elif self.results_cancel is not None:
            self.results_cancel.set()
        self.results_serial += 1
        self.results_cancel = threading.Event()
        self.results_active = True
        self.results_query, self.results_scope = query, scope
        self.results_created_loaded = False
        if not preserve_marks:
            self.results_matches = []
            self.marked_paths.clear()
        self.generation += 1  # Discard any unfinished directory listing.
        if not preserve_marks:
            self.stop_model_fill()
        if self.scan_flush_source:
            GLib.source_remove(self.scan_flush_source)
            self.scan_flush_source = 0
        if self.placeholder_source:
            GLib.source_remove(self.placeholder_source)
            self.placeholder_source = 0
        if self.search_visible:
            self.hide_search(restore_focus=False)
        self.pending_restore_path = None
        self.displayed_directory = None
        self.results_row.show()
        if preserve_marks:
            self.count.set_text(f"{len(self.entries)} found · searching…")
        else:
            self.show_result_rows(loading=True)
        if focus:
            self.view.grab_focus()
        return self.results_serial, self.results_cancel

    def leave_results(self):
        if self.results_cancel is not None:
            self.results_cancel.set()
        self.results_serial += 1
        self.results_active = False
        self.results_row.hide()
        self.results_matches = []
        self.marked_paths = self.results_saved_marks

    def close_results(self):
        if not self.results_active:
            return
        restore_name = self.results_restore_name
        self.leave_results()
        self.navigate(self.path, selected_name=restore_name)
        self.view.grab_focus()

    def show_result_rows(self, loading=False, outcome=None, error=None, *, keep_position=False):
        entries = []
        directories = set()
        sizes = {}
        matches = sorted(self.results_matches,
                         key=lambda match: (match.path.name, str(match.path.parent).casefold()))
        sorting = self.sort_key, self.sort_reverse
        key = self.sort_key
        if key == "extension":
            matches.sort(key=lambda match: match.path.suffix.casefold(), reverse=self.sort_reverse)
        elif key in {"size", "modified", "created"}:
            matches.sort(key=lambda match: getattr(match, key) or 0, reverse=self.sort_reverse)
            if key == "created":
                matches.sort(key=lambda match: match.created is None)
        elif self.sort_reverse:
            matches.reverse()
        matches.sort(key=lambda match: not match.directory)
        for match in matches:
            path = str(match.path)
            name = match.path.name
            prefix = "@" if match.symlink else "/" if match.directory else "*" if match.executable else ""
            entries.append([prefix + name, name,
                            "" if match.directory else self.window.size(match.size), path,
                            self.window.file_color(name, match.directory, match.symlink, match.executable)])
            if match.directory:
                directories.add(path)
            else:
                sizes[path] = match.size
        count = len(entries)
        if error:
            summary = f"Search failed: {error}"
        elif loading:
            summary = f"{count} found · searching…"
        else:
            summary = f"{count} found" + (" · limit reached" if outcome and outcome.truncated else "")
            if outcome and outcome.skipped:
                summary += f" · {outcome.skipped} inaccessible"
        def publish(model=None):
            if sorting != (self.sort_key, self.sort_reverse):
                self.show_result_rows(loading, outcome, error, keep_position=keep_position)
                return
            self.directory_paths = directories
            self.entry_sizes = sizes
            self.count.set_text(summary)
            scope_label = "this tree" if self.results_scope == "tree" else "indexed files"
            self.results_label.set_text(f"FIND  {self.results_query}  ·  {scope_label}  ·  {summary}")
            self.show_entries(entries, loading, model)

        if keep_position:
            self.prepare_refresh(entries, publish)
        else:
            publish()

    def show_entries(self, entries, loading, model=None):
        old_entries = self.entries
        cursor = self.cursor_entry_path()
        keep_focus = (self is self.window.active and self.window.mode == "files"
                      and self.window.get_focus() is self.view)
        self.entries = entries
        paths = {row[3] for row in entries}
        if not loading:
            self.marked_paths.intersection_update(paths)
        restore = self.pending_restore_path
        preserve = model is not None or (restore not in paths and cursor in paths)
        self.rebuild_entries(restore_path=restore, preserve=preserve, old_entries=old_entries,
                             prepared=model)
        if not loading:
            self.pending_restore_path = None
        if keep_focus:
            self.view.grab_focus()
        self.window.refresh_file_footer(self)

    def prepare_refresh(self, entries, publish):
        # Leave the current model usable until every row of the replacement is ready.
        generation = self.generation
        model = _FileListModel(entries, self.visible_capacity())

        def build():
            nonlocal model
            if generation != self.generation:
                return False
            capacity = self.visible_capacity()
            if model.capacity != capacity:
                model = _FileListModel(entries, capacity)
            model.append_rows(256)
            if model.next_row < model.rows:
                return True
            publish(model)
            return False

        if build():
            GLib.idle_add(build)

    def favourite(self):
        if self.archive is not None:
            self.window.failure("Favourites are available for filesystem folders.")
            return
        self.window.state.toggle_favourite(self.path)
        self.window.refresh_star_buttons()

    def set_sort(self, criterion):
        if criterion == self.sort_key:
            self.sort_reverse = not self.sort_reverse
        else:
            self.sort_key, self.sort_reverse = criterion, False
        self.window.refresh_pane_controls(self)
        if self.results_active:
            if criterion == "created" and not self.results_created_loaded:
                self.window.repeat_find(self, reveal=False)
            else:
                self.show_result_rows()
        elif criterion == "created" and not self.created_loaded:
            self.refresh()
        else:
            self.show_directory_rows(self.listed_rows)
            if self.content_stack.get_visible_child_name() == "gallery":
                self.gallery.show()

    @property
    def search_visible(self):
        return self.status_stack.get_visible_child() is self.search_row

    def show_search(self):
        self.window.set_mode("files")
        self.window.activate_pane(self, update=self.window.active is not self)
        self.status_stack.set_visible_child(self.search_row)
        self.search.grab_focus()
        self.search.select_region(0, -1)

    def hide_search(self, *, restore_focus=True):
        self.status_stack.set_visible_child(self.status)
        self.search.set_text("")
        if restore_focus:
            self.view.grab_focus()

    def search_changed(self, *_):
        query = self.search.get_text().casefold().strip()
        if not query:
            self.search_result.set_text("")
            self.model_pending_target = None
            self.model_pending_range = None
            return
        matches = []
        for index, row in enumerate(self.entries):
            name = row[1].casefold()
            if name != ".." and query in name:
                matches.append((name, index))
        self.search_result.set_text(f"{len(matches)} found" if matches else "No matches")
        if matches:
            prefixes = (match for match in matches if match[0].startswith(query))
            _, index = min(prefixes, default=matches[0])
            self.focus_file_path(self.entries[index][3], select_only=True)
        else:
            self.model_pending_target = None
            self.model_pending_range = None

    def search_key(self, _entry, event):
        if Gdk.keyval_name(event.keyval) == "Escape":
            self.hide_search()
            return True
        return False

    def selected_paths(self):
        selected = sorted(self.view.get_selected_items(),
                          key=lambda path: self.store_to_logical.get(path.get_indices()[0], len(self.entries)))
        paths = []
        seen = set()
        for path in selected:
            entry_path = self.store[path][3]
            if entry_path and self.store[path][1] != ".." and entry_path not in seen:
                paths.append(Path(entry_path))
                seen.add(entry_path)
        return paths

    def selected_model_paths(self):
        return {self.store[path][3] for path in self.view.get_selected_items()
                if self.store[path][3]} | self.unloaded_selected_paths

    def current_path(self):
        logical = self.cursor_logical()
        if logical is None or logical >= len(self.entries) or self.entries[logical][1] == "..":
            return None
        return Path(self.entries[logical][3])

    def operation_paths(self):
        if self.marked_paths:
            return [Path(row[3]) for row in self.entries if row[3] in self.marked_paths]
        selected = self.selected_paths()
        return selected or ([self.current_path()] if self.current_path() is not None else [])

    def toggle_mark_current(self, advance=True):
        path = self.current_path()
        if path is None:
            return False
        key = str(path)
        if key in self.marked_paths:
            self.marked_paths.remove(key)
        else:
            self.marked_paths.add(key)
        self.view.queue_draw()
        self.window.refresh_file_footer(self)
        if advance:
            self.move_by_key(self.view, argparse.Namespace(keyval=Gdk.KEY_Down, state=0))
        return True

    def cursor_logical(self):
        has_cursor, path, _cell = self.view.get_cursor()
        return self.store_to_logical.get(path.get_indices()[0]) if has_cursor else None

    def cursor_entry_path(self):
        logical = self.model_pending_target
        if logical is None:
            logical = self.cursor_logical()
        return self.entries[logical][3] if logical is not None and logical < len(self.entries) else None

    def focus_file_path(self, path=None, *, select_only=False):
        self.model_layout_target = None
        if select_only:
            self.pending_restore_path = None
        positions = self.path_to_stores.get(str(path), ()) if path is not None else ()
        if positions:
            logical = self.store_to_logical[positions[0]]
            top = self.top_for_cursor(logical, self.visible_top())
            position = self.store_position(logical, top)
            cursor = Gtk.TreePath.new_from_indices([position]) if position is not None else None
        elif select_only:
            logical = next((i for i, row in enumerate(self.entries) if row[3] == str(path)), None)
            if logical is not None:
                self.view.handler_block(self.cursor_handler)
                self.view.unselect_all()
                self.view.handler_unblock(self.cursor_handler)
                self.unloaded_selected_paths.clear()
                self.model_pending_target = logical
                self.model_pending_select = True
                self.model_pending_range = None
            return
        else:
            cursor = self.view.get_cursor()[1]
            if cursor is None and self.store:
                cursor = Gtk.TreePath.new_from_indices([0])
        if cursor is None:
            return
        selected = self.selected_model_paths()
        if select_only:
            self.model_pending_target = None
            self.model_pending_select = False
            self.model_pending_range = None
        self.view.handler_block(self.cursor_handler)
        self.view.set_cursor(cursor, None, False)
        if select_only or len(selected) <= 1:
            self.view.unselect_all()
            self.unloaded_selected_paths.clear()
            self.view.select_path(cursor)
        self.view.handler_unblock(self.cursor_handler)
        if select_only:
            self.align_model(logical, top)
        else:
            self.view.scroll_to_path(cursor, False, 0.0, 0.0)
        self.selected()

    def model_rows(self):
        """Enough rows for each screen to show adjacent full filename columns."""
        return self.file_model.rows

    @property
    def model_next_start(self):
        return self.file_model.next_row

    def max_top(self):
        return max(0, len(self.entries) - 2 * self.capacity)

    def top_for_cursor(self, index, top):
        return min(self.max_top(), max(0, index - 2 * self.capacity + 1, min(top, index)))

    def visible_top(self):
        return min(self.max_top(), max(0, round(
            self.scroll.get_vadjustment().get_value() / max(1, self.item_pitch()))))

    def store_position(self, logical, top=None):
        positions = self.logical_to_stores.get(logical, ())
        if not positions:
            return None
        top = self.visible_top() if top is None else top
        return min(positions, key=lambda position:
                   max(top - position // 2, 0, position // 2 - top - self.capacity + 1))

    def select_logical(self, logical, top=None):
        position = self.store_position(logical, top)
        if position is not None:
            self.view.select_path(Gtk.TreePath.new_from_indices([position]))

    def nearest_logical(self, position):
        row, column = divmod(position, 2)
        logical = row + column * self.capacity
        if row < self.model_rows() and logical < len(self.entries):
            return logical
        return min(row, len(self.entries) - 1)

    def focus_nearest_on_blank(self, _view, event):
        if event.button == 3:
            path = self.view.get_path_at_pos(int(event.x), int(event.y))
            if path is None or not self.store[path][3]:
                self.window.activate_pane(self, update=self.window.active is not self)
                self.view.grab_focus()
                return True
            self.window.activate_pane(self)
            self.view.grab_focus()
            self.view.unselect_all()
            self.view.set_cursor(path, None, False)
            self.view.select_path(path)
            self.selected()
            self.toggle_mark_current(advance=False)
            return True
        if event.button != 1:
            return False
        path = self.view.get_path_at_pos(int(event.x), int(event.y))
        if path is not None and self.store[path][3]:
            return False
        self.window.activate_pane(self, update=self.window.active is not self)
        self.view.grab_focus()
        if not self.entries:
            return True
        if path is None:
            probes = (self.view.get_item_width() // 2,
                      self.view.get_item_width() * 3 // 2 + self.view.get_column_spacing())
            nearby = [(abs(event.x - x), candidate) for x in probes
                      if (candidate := self.view.get_path_at_pos(x, int(event.y))) is not None
                      and self.store[candidate][3]]
            target = (self.store_to_logical[min(nearby, key=lambda item: item[0])[1].get_indices()[0]]
                      if nearby else len(self.entries) - 1)
        else:
            target = self.nearest_logical(path.get_indices()[0])
        position = self.store_position(target)
        if position is None and self.store_to_logical:
            position = self.store_position(max(self.store_to_logical.values()))
        if position is None:
            return True
        cursor = Gtk.TreePath.new_from_indices([position])
        self.view.handler_block(self.cursor_handler)
        self.view.unselect_all()
        self.unloaded_selected_paths.clear()
        self.view.set_cursor(cursor, None, False)
        self.view.select_path(cursor)
        self.view.handler_unblock(self.cursor_handler)
        self.view.scroll_to_path(cursor, False, 0.0, 0.0)
        self.selected()
        return True

    def move_by_key(self, _view, event):
        if event.state & Gdk.ModifierType.ALT_MASK:
            return False
        key = Gdk.keyval_name(event.keyval)
        if ((key in {"Insert", "KP_Insert"} or
             key.lower() == "t" and event.state & Gdk.ModifierType.CONTROL_MASK)
                and not event.state & Gdk.ModifierType.SUPER_MASK):
            return self.toggle_mark_current()
        if (key in {"Up", "KP_Up", "Down", "KP_Down"}
                and event.state & Gdk.ModifierType.SHIFT_MASK
                and not event.state & Gdk.ModifierType.CONTROL_MASK):
            self.toggle_mark_current(advance=False)
            return self.move_by_key(_view, argparse.Namespace(
                keyval=event.keyval, state=event.state & ~Gdk.ModifierType.SHIFT_MASK))
        if not self.entries:
            return self.window.command_key(event)
        current = self.cursor_logical()
        if current is None:
            current = 0
        capacity = self.capacity
        top = self.visible_top()
        if key in {"Down", "KP_Down"}:
            target = min(current + 1, len(self.entries) - 1)
        elif key in {"Up", "KP_Up"}:
            target = max(current - 1, 0)
        elif key in {"Right", "KP_Right"}:
            target = min(current + capacity, len(self.entries) - 1)
        elif key in {"Left", "KP_Left"}:
            target = max(current - capacity, 0)
        elif key in {"Home", "KP_Home"}:
            target = 0
        elif key in {"End", "KP_End"}:
            target = len(self.entries) - 1
        elif key in {"Page_Down", "KP_Page_Down"}:
            target = min(current + 2 * capacity, len(self.entries) - 1)
        elif key in {"Page_Up", "KP_Page_Up"}:
            target = max(current - 2 * capacity, 0)
        else:
            return self.window.command_key(event)
        if key in {"Home", "KP_Home"}:
            next_top = 0
        elif key in {"End", "KP_End"}:
            next_top = self.max_top()
        elif target < top:
            step = 2 * capacity if key in {"Page_Up", "KP_Page_Up"} else capacity
            next_top = max(0, min(target, top - step))
        elif target >= top + 2 * capacity:
            step = 2 * capacity if key in {"Page_Down", "KP_Page_Down"} else capacity
            next_top = min(self.max_top(), max(top + step, target - 2 * capacity + 1))
        else:
            next_top = top
        self.pending_restore_path = None
        self.model_layout_target = None
        self.model_pending_target = None
        self.model_pending_range = None
        if target == current:
            return True
        shift = bool(event.state & Gdk.ModifierType.SHIFT_MASK)
        control = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        anchor = self.selection_anchor if shift else target
        if target not in self.logical_to_stores:
            earliest_row = target if target < capacity else target - capacity
            if earliest_row - self.model_next_start < capacity:
                self.view.handler_block(self.cursor_handler)
                self.append_model_page()
                self.view.handler_unblock(self.cursor_handler)
            if target not in self.logical_to_stores:
                if shift:
                    self.model_pending_range = (min(anchor, target), max(anchor, target))
                    self.model_pending_select = False
                    self.view.handler_block(self.cursor_handler)
                    for logical in self.logical_to_stores:
                        if self.model_pending_range[0] <= logical <= self.model_pending_range[1]:
                            self.select_logical(logical)
                    self.view.handler_unblock(self.cursor_handler)
                elif control:
                    self.model_pending_select = False
                else:
                    self.view.unselect_all()
                    self.unloaded_selected_paths.clear()
                    self.model_pending_select = True
                self.model_pending_target = target
                self.selection_anchor = anchor
                return True
        self.scroll.get_vadjustment().set_value(next_top * self.item_pitch())
        path = Gtk.TreePath.new_from_indices([self.store_position(target, next_top)])
        self.view.handler_block(self.cursor_handler)
        if not control:
            self.view.unselect_all()
            self.unloaded_selected_paths.clear()
        self.view.set_cursor(path, None, False)
        if shift:
            for logical in range(min(anchor, target), max(anchor, target) + 1):
                self.select_logical(logical, next_top)
        elif not control:
            self.select_logical(target, next_top)
        self.view.handler_unblock(self.cursor_handler)
        self.view.scroll_to_path(path, False, 0.0, 0.0)
        self.selected()
        self.selection_anchor = anchor
        return True

    def visible_capacity(self):
        height = self.scroll.get_allocated_height()
        if not height:
            return 30
        pitch = self.item_pitch()
        return max(1, int((height - self.top_inset) // max(1, pitch)))

    def item_pitch(self):
        if self.row_pitch is None:
            self.row_pitch = (self.row_text_height + 2 * self.view.get_item_padding()
                              + self.view.get_row_spacing())
        return self.row_pitch

    def scroll_changed(self, _adjustment):
        if hasattr(self, "scroll_overlay"):
            self.scroll_overlay.drawing_area.queue_draw()
        if (self.snapping_scroll or self.model_layout_target is not None
                or not self.geometry_measured or not self.entries):
            return
        if self.align_after_navigation and _adjustment.get_value() > 0:
            self.align_after_navigation = False
            if self.scroll_snap_source:
                GLib.source_remove(self.scroll_snap_source)
                self.scroll_snap_source = 0
            self.snap_scroll()
            return
        if self.scroll_snap_source:
            GLib.source_remove(self.scroll_snap_source)
        self.scroll_snap_source = GLib.timeout_add(45, self.snap_scroll)

    def clear_navigation_alignment(self, serial):
        if serial == self.navigation_align_serial:
            self.align_after_navigation = False
        return False

    def snap_scroll(self):
        self.scroll_snap_source = 0
        if self.model_layout_target is not None:
            return False
        adjustment = self.scroll.get_vadjustment()
        pitch = self.item_pitch()
        maximum = min(self.max_top() * pitch,
                      max(0, adjustment.get_upper() - adjustment.get_page_size()))
        last_row = int(maximum // pitch) * pitch
        target = min(round(adjustment.get_value() / pitch) * pitch, last_row)
        if abs(adjustment.get_value() - target) > 0.5:
            self.snapping_scroll = True
            adjustment.set_value(target)
            self.snapping_scroll = False
        self.keep_cursor_visible()
        return False

    def keep_cursor_visible(self):
        if not self.entries or self.model_layout_target is not None:
            return
        top = self.visible_top()
        current = self.cursor_logical()
        if current is not None and top <= current < top + 2 * self.capacity:
            return
        target = top if current is None or current < top else min(
            len(self.entries) - 1, top + 2 * self.capacity - 1)
        position = self.store_position(target, top)
        if position is None:
            return
        selected = self.selected_model_paths()
        self.view.handler_block(self.cursor_handler)
        if len(selected) <= 1:
            self.view.unselect_all()
            self.unloaded_selected_paths.clear()
            self.select_logical(target, top)
        self.view.set_cursor(Gtk.TreePath.new_from_indices([position]), None, False)
        self.view.handler_unblock(self.cursor_handler)
        self.selected()

    def rebuild_entries(self, restore_path=None, preserve=False, old_entries=None, prepared=None):
        selected = self.selected_model_paths() if preserve else set()
        pending_target = self.model_pending_target if preserve else None
        pending_select = pending_target is not None and self.model_pending_select
        pending_range = self.model_pending_range if preserve else None
        old_index = pending_target if pending_target is not None else self.cursor_logical()
        old_entries = self.entries if old_entries is None else old_entries
        previous_top = self.visible_top() if preserve else 0
        indexes = {row[3]: index for index, row in enumerate(self.entries)}
        selected.intersection_update(indexes)
        if pending_range is not None:
            first, last = pending_range
            selected.update(row[3] for row in old_entries[first:last + 1] if row[3] in indexes)
        if pending_select:
            selected.clear()

        index = indexes.get(restore_path)
        if index is None and preserve and old_index is not None:
            # Keep the item under the cursor, or the next surviving item if it was removed.
            index = next((indexes[old_entries[i][3]] for i in range(old_index, len(old_entries))
                          if old_entries[i][3] in indexes), None)
            if index is None:
                index = next((indexes[old_entries[i][3]] for i in range(old_index - 1, -1, -1)
                              if old_entries[i][1] != ".." and old_entries[i][3] in indexes), None)
            if index is None and self.entries:
                index = min(old_index, len(self.entries) - 1)
        index = 0 if index is None else index

        self.stop_model_fill()
        self.capacity = self.visible_capacity()
        if prepared is not None:
            self.model_layout_target = (index, None)
        self.view.handler_block(self.cursor_handler)
        self.install_model(prepared if prepared is not None else _FileListModel(self.entries, self.capacity))
        self.unloaded_selected_paths = selected.copy()
        self.model_pending_target = None
        self.model_pending_select = False
        self.model_pending_range = None
        if prepared is not None:
            for entry_path in selected:
                position = self.path_to_stores[entry_path][0]
                self.view.select_path(Gtk.TreePath.new_from_indices([position]))
            self.unloaded_selected_paths.clear()
        elif self.entries:
            self.append_model_page()
            if len(self.entries) <= 256:
                while self.model_next_start < self.model_rows():
                    self.append_model_page()
        if self.entries:
            visible_index = index
            if index not in self.logical_to_stores:
                self.model_pending_target = index
                self.model_pending_select = not selected
                visible_index = 0
            desired_top = self.top_for_cursor(visible_index, previous_top)
            position = self.store_position(visible_index, desired_top)
            self.view.set_cursor(Gtk.TreePath.new_from_indices([position]), None, False)
            if not selected:
                self.select_logical(visible_index, desired_top)
            self.selection_anchor = visible_index
            self.align_model(visible_index, desired_top,
                             settle=prepared is not None or preserve and self.model_pending_target is None)
        else:
            self.model_layout_target = None
        self.view.handler_unblock(self.cursor_handler)
        self.scroll_overlay.drawing_area.queue_draw()
        if self is self.window.active:
            self.selected()
        if self.model_next_start < self.model_rows():
            self.staging_model = _FileListModel(self.entries, self.capacity)
            self.model_fill_source = GLib.timeout_add(5, self.fill_model_page)
        if not self.geometry_measured and len(self.entries) > 2:
            self.geometry_attempts = 0
            GLib.timeout_add(30, self.measure_item_geometry)

    def install_model(self, model):
        self.file_model = model
        self.store = model.store
        self.logical_to_stores = model.logical_to_stores
        self.store_to_logical = model.store_to_logical
        self.path_to_stores = model.path_to_stores
        self.view.set_model(self.store)

    def stop_model_fill(self):
        if self.model_fill_source:
            GLib.source_remove(self.model_fill_source)
            self.model_fill_source = 0
        self.staging_model = None
        self.model_layout_target = None

    def append_model_page(self):
        start = len(self.store)
        self.file_model.append_rows(self.capacity)
        for position in range(start, len(self.store)):
            logical = self.store_to_logical.get(position)
            if logical is None:
                continue
            key = self.entries[logical][3]
            if (key in self.unloaded_selected_paths or self.model_pending_range is not None
                    and self.model_pending_range[0] <= logical <= self.model_pending_range[1]):
                self.unloaded_selected_paths.discard(key)
                if not any(self.view.path_is_selected(Gtk.TreePath.new_from_indices([existing]))
                           for existing in self.path_to_stores[key] if existing != position):
                    self.view.select_path(Gtk.TreePath.new_from_indices([position]))
        self.scroll_overlay.drawing_area.queue_draw()

    def fill_model_page(self):
        model = self.staging_model
        if model is None:
            self.model_fill_source = 0
            return False
        model.append_rows(2 * self.capacity)
        if model.next_row < model.rows:
            return True
        self.model_fill_source = 0
        self.finish_model_fill()
        return False

    def finish_model_fill(self):
        keep_focus = (self is self.window.active and self.window.mode == "files"
                      and self.window.get_focus() is self.view)
        current = self.cursor_logical()
        target = self.model_pending_target if self.model_pending_target is not None else current
        previous_top = self.visible_top()
        selected = self.selected_model_paths()
        if self.model_pending_range is not None:
            first, last = self.model_pending_range
            selected.update(self.entries[logical][3] for logical in range(first, last + 1))
        if self.model_pending_select and target is not None:
            selected = {self.entries[target][3]}
        elif not selected and target is not None:
            selected = {self.entries[target][3]}
        self.view.handler_block(self.cursor_handler)
        if target is not None:
            self.model_layout_target = (target, None)
        self.install_model(self.staging_model)
        self.staging_model = None
        self.scroll_overlay.drawing_area.queue_draw()
        desired_top = self.top_for_cursor(target, previous_top) if target is not None else previous_top
        if target is not None:
            path = Gtk.TreePath.new_from_indices([self.store_position(target, desired_top)])
            self.view.set_cursor(path, None, False)
            self.selection_anchor = target
        for entry_path in selected:
            positions = self.path_to_stores.get(entry_path, ())
            logical = self.store_to_logical.get(positions[0]) if positions else None
            position = self.store_position(logical, desired_top) if logical is not None else None
            if position is not None:
                self.view.select_path(Gtk.TreePath.new_from_indices([position]))
        if target is not None:
            self.align_model(target, desired_top)
        self.model_pending_target = None
        self.model_pending_select = False
        self.model_pending_range = None
        self.unloaded_selected_paths.clear()
        self.view.handler_unblock(self.cursor_handler)
        if keep_focus:
            self.view.grab_focus()
        if self is self.window.active:
            self.selected()

    def align_model(self, target, top, *, settle=True):
        if self.scroll_snap_source:
            GLib.source_remove(self.scroll_snap_source)
            self.scroll_snap_source = 0
        self.view.queue_resize()
        self.scroll.queue_resize()
        if settle:
            self.model_layout_target = (target, top)
            GLib.timeout_add(30, self.align_filled_model, self.store, target, top, 0)
        else:
            self.navigation_align_serial += 1
            self.align_after_navigation = True
            GLib.timeout_add(200, self.clear_navigation_alignment, self.navigation_align_serial)
        self.scroll.get_vadjustment().set_value(top * self.item_pitch())

    def align_filled_model(self, store, target, desired_top, attempts):
        if self.store is not store or self.model_layout_target != (target, desired_top):
            return False
        adjustment = self.scroll.get_vadjustment()
        desired = desired_top * self.item_pitch()
        if adjustment.get_upper() - adjustment.get_page_size() < desired - self.item_pitch():
            if attempts < 100:
                GLib.timeout_add(30, self.align_filled_model, store, target, desired_top, attempts + 1)
            else:
                self.model_layout_target = None
            return False
        adjustment.set_value(desired)
        position = self.store_position(target, desired_top)
        if position is not None:
            path = Gtk.TreePath.new_from_indices([position])
            self.view.handler_block(self.cursor_handler)
            self.view.set_cursor(path, None, False)
            self.view.handler_unblock(self.cursor_handler)
            self.view.scroll_to_path(path, False, 0.0, 0.0)
        self.model_layout_target = None
        if self is self.window.active:
            self.selected()
        return False

    def measure_item_geometry(self):
        if self.geometry_measured:
            return False
        self.geometry_attempts += 1
        if (self.view.get_realized() and len(self.store) > 2
                and self.scroll.get_vadjustment().get_value() < 1):
            first_found, first = self.view.get_cell_rect(Gtk.TreePath.new_from_indices([0]), None)
            next_found, next_row = self.view.get_cell_rect(Gtk.TreePath.new_from_indices([2]), None)
            if first_found and next_found:
                pitch = next_row.y - first.y
                if 10 <= pitch <= 80:
                    self.row_pitch = pitch
                    self.top_inset = first.y
                    self.geometry_measured = True
                    self.schedule_layout()
                    self.scroll.queue_draw()
                    return False
        return self.geometry_attempts < 80

    def name_color(self, _column, renderer, model, row, *_data):
        if self.results_active and model[row][3]:
            parent = Path(model[row][3]).parent
            if self.results_scope == "tree":
                try:
                    parent = parent.relative_to(self.path)
                except ValueError:
                    pass
            renderer.set_property("text", f"{model[row][1]}  ·  {parent}")
        selected = self.view.path_is_selected(model.get_path(row))
        marked = model[row][3] in self.marked_paths
        if not model[row][3]:
            color = self.window.palette["background"]
        elif selected and self is self.window.active:
            color = self.window.palette["accent_text"]
        elif selected:
            color = self.window.palette["subtle"]
        elif marked:
            color = self.window.palette.get("marked", "#b58900")
        else:
            color = model[row][4]
        renderer.set_property("foreground", color)

    def prefix_color(self, _column, renderer, model, row, *_data):
        display, name, _size, path, color = model[row]
        marked = path in self.marked_paths
        prefix = display[0] if display != name else " "
        renderer.set_property("text", "*" if marked else prefix)
        selected = self.view.path_is_selected(model.get_path(row))
        if selected and self is self.window.active:
            foreground = self.window.palette["accent_text"]
        elif selected:
            foreground = self.window.palette["subtle"]
        elif marked:
            foreground = self.window.palette.get("marked", "#b58900")
        else:
            foreground = color or self.window.palette["background"]
        renderer.set_property("foreground", foreground)

    def column_visible_bottom(self, height):
        # IconView's visible range can lag a model swap after a fast navigation.
        pitch = max(1, self.item_pitch())
        scroll = self.scroll.get_vadjustment().get_value()
        model_bottom = self.top_inset + self.model_next_start * pitch - scroll
        full_rows = max(0, math.floor((height + scroll - self.top_inset) / pitch))
        viewport_bottom = self.top_inset + full_rows * pitch - scroll
        return max(0, min(height, model_bottom, viewport_bottom))

    def draw_column_divider(self, widget, context):
        height = widget.get_allocated_height()
        visible_bottom = self.column_visible_bottom(height)
        background = Gdk.RGBA()
        background.parse(self.window.palette["background"])
        context.set_source_rgba(background.red, background.green, background.blue, background.alpha)
        context.rectangle(0, visible_bottom, self.view.get_allocated_width(), height - visible_bottom)
        context.fill()
        color = widget.get_style_context().get_color()
        context.set_source_rgba(color.red, color.green, color.blue, color.alpha)
        context.rectangle(self.view.get_item_width(), 0, 1, height)
        context.fill()
        return False

    def resize_columns(self, _view, allocation):
        self.schedule_layout()

    def schedule_layout(self):
        if not self.layout_pending:
            self.layout_pending = True
            GLib.idle_add(self.apply_layout)

    def apply_layout(self):
        self.layout_pending = False
        width = max(120, (self.scroll.get_allocated_width() - 16) // 2)
        if self.view.get_item_width() != width:
            self.view.set_item_width(width)
            self.scroll.queue_draw()
            self.scroll_overlay.drawing_area.queue_draw()
        if self.entries and self.visible_capacity() != self.capacity:
            self.rebuild_entries(preserve=True)
        return False

    def selected(self, *_):
        cursor = self.view.get_cursor()[1]
        invalid = [path for path in self.view.get_selected_items()
                   if path.get_indices()[0] not in self.store_to_logical]
        invalid_cursor = cursor is not None and cursor.get_indices()[0] not in self.store_to_logical
        if self.entries and (invalid or invalid_cursor):
            source = invalid[0] if invalid else cursor
            position = self.store_position(self.nearest_logical(source.get_indices()[0]))
            if position is not None:
                path = Gtk.TreePath.new_from_indices([position])
                self.view.handler_block(self.cursor_handler)
                for empty in invalid:
                    self.view.unselect_path(empty)
                self.view.set_cursor(path, None, False)
                self.view.select_path(path)
                self.view.handler_unblock(self.cursor_handler)
        if self.logical_to_stores and self.scroll.get_vadjustment().get_value() >= 0:
            top = self.visible_top()
            visible = {self.store_to_logical[position]
                       for position in range(2 * top, min(len(self.store), 2 * (top + self.capacity)))
                       if position in self.store_to_logical}
            selected_rows = [path.get_indices()[0] for path in self.view.get_selected_items()]
            selected_logicals = {self.store_to_logical[row] for row in selected_rows
                                 if row in self.store_to_logical}
            cursor_path = self.view.get_cursor()[1]
            cursor_row = cursor_path.get_indices()[0] if cursor_path is not None else None
            self.view.handler_block(self.cursor_handler)
            for logical in visible | selected_logicals:
                positions = self.logical_to_stores.get(logical, ())
                preferred = (cursor_row if cursor_row in positions else
                             self.store_position(logical, top)) if logical in selected_logicals else None
                for position in positions:
                    path = Gtk.TreePath.new_from_indices([position])
                    if position == preferred:
                        self.view.select_path(path)
                    else:
                        self.view.unselect_path(path)
            self.view.handler_unblock(self.cursor_handler)
        if _ and self.model_next_start < self.model_rows():
            self.unloaded_selected_paths.clear()
            self.model_pending_target = None
            self.model_pending_select = False
            self.model_pending_range = None
        if _:
            self.pending_restore_path = None
            self.model_layout_target = None
        logical = self.cursor_logical()
        if logical is not None:
            self.selection_anchor = logical
        # Model updates can emit selection changes in a pane that has no focus.
        if self is self.window.active and self.window.mode == "files":
            selected = self.selected_paths()
            self.window.selection = selected[0] if selected else None
        self.window.refresh_file_footer(self)
        if self.index == 0 and getattr(self.window, "quick_enabled", False) and self.window.mode == "files":
            self.window.update_quick_view()

    def open(self, _view, treepath):
        if not self.entries_ready() or not self.store[treepath][3]:
            return
        path = Path(self.store[treepath][3])
        self.archive_request += 1
        if str(path) in self.directory_paths:
            self.navigate(path)
            return
        if self.archive is not None:
            self.window.preview(path)
            return
        kind = archive_format(path)
        if kind is None:
            self.window.open_external(path)
            return
        request, generation = self.archive_request, self.generation
        self.status.set_text(f"Opening {path.name}…")

        def cancelled():
            return request != self.archive_request or generation != self.generation

        def load():
            root = path.parent.resolve() / path.name if ".." in path.parts else path
            return Archive.load(root, kind, cancelled)

        def opened(archive):
            if not cancelled() and self.content_stack.get_visible_child_name() == "files":
                self.navigate(archive.root, archive=archive)

        def failed(exc):
            if not cancelled():
                self.status.set_text(f"Cannot open {path.name}: {exc}")

        self.window.async_call(load, opened, failed, executor=self.window.listing_pool)
