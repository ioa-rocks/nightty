# SPDX-License-Identifier: MPL-2.0
"""Bounded file reads for the inspector and safe saves for its text editor."""

import os
import stat
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from weakref import WeakValueDictionary

from gi.repository import Gio

VIEW_PAGE_BYTES = 128 * 1024
EDIT_MAX_BYTES = 1024 * 1024
EDIT_SIZE_WARNING = "This file is too large to edit. The editor limit is 1 MiB. Press F3 to view it."
_edit_save_locks = WeakValueDictionary()
_edit_save_locks_guard = Lock()


def open_regular(path):
    # Avoid blocking if a file is replaced by a FIFO before it is opened.
    stream = os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb")
    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
        stream.close()
        raise ValueError("Only regular files can be read here.")
    return stream


@dataclass(frozen=True)
class FilePage:
    text: str
    number: int
    last: int
    start: int
    end: int
    size: int
    binary: bool


def text_boundary(stream, offset):
    """Prefer a nearby line ending, or keep a split character together."""
    lookback = 4096
    stream.seek(offset - lookback)
    sample = stream.read(lookback + 1)
    newline = sample.rfind(b"\n", 0, lookback)
    if newline != -1:
        return offset - lookback + newline + 1
    if len(sample) > lookback and sample[lookback] == 0x0a and sample[lookback - 1] == 0x0d:
        return offset - 1
    for byte in reversed(sample[lookback - 2:]):
        if byte & 0xc0 != 0x80:
            break
        offset -= 1
    return offset


def read_page(path, number=0):
    with open_regular(path) as stream:
        size = os.fstat(stream.fileno()).st_size
        return read_stream_page(stream, size, number)


def read_stream_page(stream, size, number=0):
    sample = stream.read(8192)
    binary = b"\0" in sample
    # Some virtual files report a size of zero despite having contents.
    if size == 0:
        stream.seek(0)
        data = stream.read(VIEW_PAGE_BYTES)
        start, size, number, last = 0, len(data), 0, 0
    else:
        last = (size - 1) // VIEW_PAGE_BYTES
        number = max(0, min(number, last))
        start, end = number * VIEW_PAGE_BYTES, min((number + 1) * VIEW_PAGE_BYTES, size)
        if not binary:
            if start:
                start = text_boundary(stream, start)
            if end < size:
                end = text_boundary(stream, end)
        stream.seek(start)
        data = stream.read(max(0, end - start))
    if binary:
        rows = []
        for position in range(0, len(data), 16):
            row = data[position:position + 16]
            ascii_text = "".join(chr(byte) if 32 <= byte < 127 else "." for byte in row)
            rows.append(f"{start + position:08x}  {row.hex(' '):47}  |{ascii_text}|")
        content = "\n".join(rows)
    else:
        encoding = "utf-8-sig" if start == 0 else "utf-8"
        content = data.decode(encoding, errors="replace").replace("\0", "␀")
    return FilePage(content, number, last, start, start + len(data), size, binary)


def file_version(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@dataclass
class EditFile:
    path: Path
    target: Path
    version: tuple
    etag: str
    bom: bool
    newline: str

    def save(self, text):
        if self.newline != "\n":
            text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", self.newline)
        contents = text.encode("utf-8-sig" if self.bom else "utf-8")
        # Hold the same lock across the check and replace for tabs that opened
        # this file, including through different names for the same inode.
        with _edit_save_locks_guard:
            save_lock = _edit_save_locks.setdefault(self.version[:2], Lock())
        with save_lock:
            if (self.path.resolve(strict=True) != self.target
                    or file_version(self.target.stat()) != self.version):
                raise ValueError("The file changed on disk. Your edits are still in the editor.")
            file = Gio.File.new_for_path(str(self.target))
            _saved, etag = file.replace_contents(contents, self.etag, False, Gio.FileCreateFlags.NONE, None)
            return etag, file_version(self.target.stat())


def read_editable(path, info):
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Only regular text files can be edited.")
    if info.st_size > EDIT_MAX_BYTES:
        raise ValueError(EDIT_SIZE_WARNING)
    target = path.resolve(strict=True)
    version = file_version(info)
    file = Gio.File.new_for_path(str(target))
    etag = file.query_info("etag::value", Gio.FileQueryInfoFlags.NONE, None).get_etag()
    with open_regular(target) as stream:
        data = stream.read(EDIT_MAX_BYTES + 1)
        read_version = file_version(os.fstat(stream.fileno()))
    if len(data) > EDIT_MAX_BYTES:
        raise ValueError(EDIT_SIZE_WARNING)
    if read_version != version or file_version(path.stat()) != version:
        raise ValueError("The file changed while it was being opened. Try opening it again.")
    if b"\0" in data:
        raise ValueError("The editor supports UTF-8 text files. Press F3 to view this file.")
    try:
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("The editor supports UTF-8 text files. Press F3 to view this file.") from exc
    newline = "\n"
    if "\r" in content:
        without_crlf = content.replace("\r\n", "")
        if "\r\n" in content and "\r" not in without_crlf and "\n" not in without_crlf:
            newline = "\r\n"
        elif "\n" not in content:
            newline = "\r"
        if newline != "\n":
            content = content.replace(newline, "\n")
    return content, EditFile(path, target, version, etag, data.startswith(b"\xef\xbb\xbf"), newline)
