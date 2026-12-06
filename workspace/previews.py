# SPDX-License-Identifier: MPL-2.0
"""Thumbnail and inspector renderers for files that need an external decoder."""

from datetime import datetime
import os
import stat
import subprocess

import gi
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, Gio, GLib

from .documents import open_regular, read_editable, read_page, read_stream_page


def format_size(value):
    """Human-readable byte count with binary units."""
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024



def pdf_pixbuf(path, edge):
    """Render the first PDF page at thumbnail or inspector size."""
    result = subprocess.run(
        ["pdftocairo", "-f", "1", "-l", "1", "-singlefile", "-scale-to", str(edge),
         "-png", str(path), "-"],
        capture_output=True, check=True, timeout=10,
    )
    loader = GdkPixbuf.PixbufLoader.new_with_type("png")
    loader.write(result.stdout)
    loader.close()
    pixbuf = loader.get_pixbuf()
    if pixbuf is None:
        raise ValueError("PDF has no renderable first page")
    return pixbuf


def file_details(path):
    info = path.stat()
    content_type = Gio.content_type_guess(str(path), None)[0] or "application/octet-stream"
    directory = stat.S_ISDIR(info.st_mode)
    description = "Directory" if directory else Gio.content_type_get_description(content_type) or content_type
    details = ["Name", path.name, "", "Type", description, content_type,
               "", "Size", "—" if directory else f"{format_size(info.st_size)} ({info.st_size:,} bytes)",
               "", "Modified", datetime.fromtimestamp(info.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
               "", "Permissions", stat.filemode(info.st_mode),
               "", "Owner", f"{info.st_uid}:{info.st_gid}",
               "", "Location", str(path.parent)]
    try:
        file_info = Gio.File.new_for_path(str(path)).query_info(
            Gio.FILE_ATTRIBUTE_TIME_CREATED, Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, None)
        if file_info.has_attribute(Gio.FILE_ATTRIBUTE_TIME_CREATED):
            created = file_info.get_attribute_uint64(Gio.FILE_ATTRIBUTE_TIME_CREATED)
            details += ["", "Created", datetime.fromtimestamp(created).strftime("%Y-%m-%d %H:%M:%S")]
    except GLib.Error:
        pass
    try:
        filesystem = os.statvfs(path)
        details += ["", "Available on filesystem",
                    format_size(filesystem.f_bavail * filesystem.f_frsize)]
    except OSError:
        pass
    if path.is_symlink():
        details += ["", "Link target", os.readlink(path)]
    return info, content_type, details


def read_editor(path):
    info, _content_type, details = file_details(path)
    try:
        return "edit", read_editable(path, info), "\n".join(details)
    except (OSError, ValueError, GLib.Error) as exc:
        return "text", str(exc), "\n".join(details)


def read_archive_page(archive, path, number=0):
    with archive.open(path) as stream:
        return read_stream_page(stream, archive.info(path).st_size, number)


def archive_preview(archive, path, width, height, expanded):
    entry = archive.info(path)
    details = ["Name", path.name, "", "Archive", str(archive.root),
               "", "Member", archive.relative(path).as_posix()]
    if entry.st_mtime is not None:
        details.extend(["", "Modified",
                        datetime.fromtimestamp(entry.st_mtime).strftime("%Y-%m-%d %H:%M:%S")])
    if entry.directory:
        details.extend(["", "Entries", str(sum(1 for _child in archive.child_paths(path)))])
        return ("directory" if expanded else "text",
                "Directory\n\nPress Enter to browse it.", "\n".join(details))
    details.extend(["", "Size", f"{format_size(entry.st_size)} ({entry.st_size:,} bytes)"])
    kind = Gio.content_type_guess(str(path), None)[0] or "application/octet-stream"
    if kind.startswith("image/") and entry.st_size <= 16 * 1024 * 1024:
        with archive.open(path) as stream:
            data = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(stream.read()))
        pixbuf = GdkPixbuf.Pixbuf.new_from_stream_at_scale(data, width, height, True, None)
        return "image", pixbuf, "\n".join(details)
    if expanded:
        return "page", read_archive_page(archive, path), "\n".join(details)
    with archive.open(path) as stream:
        content = stream.read(300001)
    result = ("Press F3 to inspect this file." if b"\0" in content else
              content[:300000].decode("utf-8", errors="replace")
              + ("\n\n[Preview truncated]" if len(content) > 300000 else ""))
    return "text", result, "\n".join(details)


def read_preview(path, width, height, *, expanded=False, archive=None):
    """Read inspector content, or a single excerpt for Commander's quick view."""
    if archive is not None:
        return archive_preview(archive, path, width, height, expanded)
    info, content_type, details = file_details(path)
    try:
        if stat.S_ISDIR(info.st_mode):
            with os.scandir(path) as entries:
                count = sum(1 for _entry in entries)
            details += ["", "Entries", str(count)]
            kind = "directory" if expanded else "text"
            return kind, "Directory\n\nPress Enter to browse it.", "\n".join(details)
        if not stat.S_ISREG(info.st_mode):
            return "text", "Preview is available for regular files and directories.", "\n".join(details)
        if content_type.startswith("image/"):
            _format, image_width, image_height = GdkPixbuf.Pixbuf.get_file_info(str(path))
            details += ["", "Dimensions", f"{image_width} × {image_height} px"]
            result = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), width, height, True)
            return "image", result, "\n".join(details)
        if content_type == "application/pdf":
            details += ["", "Preview", "First page"]
            return "image", pdf_pixbuf(path, max(width, height)), "\n".join(details)
        if expanded:
            return "page", read_page(path), "\n".join(details)
        with open_regular(path) as stream:
            content = stream.read(300001)
        if b"\0" in content:
            result = "Press F3 to inspect this file."
        else:
            result = content[:300000].decode("utf-8", errors="replace")
            result += "\n\n[Preview truncated]" if len(content) > 300000 else ""
        return "text", result, "\n".join(details)
    except Exception as exc:
        return "text", f"Preview unavailable: {exc}", "\n".join(details)
