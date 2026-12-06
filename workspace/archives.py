# SPDX-License-Identifier: MPL-2.0
"""Read-only archive formats and a directory index shared by the browser panes."""

import os
import stat
import tarfile
import zipfile
from collections.abc import Callable, Iterable
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath
from typing import BinaryIO


@dataclass(frozen=True)
class ArchiveEntry:
    st_mode: int
    st_size: int = 0
    st_mtime: float | None = None
    member: object = None

    @property
    def directory(self):
        return stat.S_ISDIR(self.st_mode)

    @property
    def st_mtime_ns(self):
        return int((self.st_mtime or 0) * 1_000_000_000)


def zip_entries(reader):
    for member in reader.infolist():
        mode = (member.external_attr >> 16) if member.create_system == 3 else 0
        if stat.S_IFMT(mode) not in {0, stat.S_IFREG, stat.S_IFDIR}:
            continue
        directory = member.is_dir() or stat.S_ISDIR(mode)
        try:
            modified = datetime(*member.date_time).timestamp()
        except ValueError:
            modified = 0
        yield member.orig_filename, ArchiveEntry(
            stat.S_IFDIR | 0o555 if directory else stat.S_IFREG | (mode & 0o555) | 0o400,
            0 if directory else member.file_size, modified, member)


def tar_entries(reader):
    for member in reader:
        if not (member.isdir() or member.isfile()):
            continue
        modified = member.mtime
        if not -62_135_596_800 < modified < 253_402_214_400:
            modified = 0
        yield member.name, ArchiveEntry(
            stat.S_IFDIR | 0o555 if member.isdir() else stat.S_IFREG | (member.mode & 0o555) | 0o400,
            0 if member.isdir() else member.size, modified, member)


@dataclass(frozen=True)
class ArchiveFormat:
    suffixes: tuple[str, ...]
    reader: Callable
    entries: Callable[..., Iterable[tuple[str, ArchiveEntry]]]
    stream: Callable[..., BinaryIO]


def open_tar(stream):
    return tarfile.open(fileobj=stream)


FORMATS = (
    ArchiveFormat((".zip",), zipfile.ZipFile, zip_entries, zipfile.ZipFile.open),
    ArchiveFormat((".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz", ".tbz2", ".tar.xz", ".txz"),
                  open_tar, tar_entries, tarfile.TarFile.extractfile),
)


def archive_format(path):
    name = path.name.lower()
    return next((kind for kind in FORMATS if name.endswith(kind.suffixes)), None)


class Archive:
    """Index member names without extracting them. Paths below root are browser addresses."""

    def __init__(self, root, kind):
        self.root = root
        self.kind = kind
        self.version = None
        self.entries = {PurePosixPath(): ArchiveEntry(stat.S_IFDIR | 0o555)}
        self.children = {PurePosixPath(): {}}

    @classmethod
    def load(cls, root, kind, cancelled=lambda: False):
        archive = cls(root, kind)
        with archive.reader() as reader:
            for name, entry in kind.entries(reader):
                if cancelled():
                    break
                archive.add(name, entry)
        return archive

    def add(self, name, entry):
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or not path.parts or "\x00" in name:
            return
        # GTK needs UTF-8 names, whereas tar can store arbitrary filename bytes.
        try:
            name.encode("utf-8")
        except UnicodeEncodeError:
            return
        # Ensure that a file with the same name as an implicit directory
        # cannot hide its children. Keep the first copy of duplicate files.
        for parent in reversed(path.parents):
            if parent not in self.children:
                self.put(parent, ArchiveEntry(stat.S_IFDIR | 0o555))
        if entry.directory or path not in self.entries:
            self.put(path, entry)

    def put(self, path, entry):
        self.entries[path] = entry
        self.children[path.parent][path.name] = path
        if entry.directory:
            self.children.setdefault(path, {})

    def relative(self, path):
        return PurePosixPath(path.relative_to(self.root))

    def info(self, path):
        entry = self.entries.get(self.relative(path))
        if entry is None:
            raise FileNotFoundError(f"No such archive member: {path}")
        return entry

    def is_dir(self, path):
        entry = self.entries.get(self.relative(path))
        return entry is not None and entry.directory

    def child_paths(self, folder):
        if not self.info(folder).directory:
            raise NotADirectoryError(str(folder))
        return (self.root / path for path in self.children[self.relative(folder)].values())

    def rows(self, folder, hidden):
        rows = []
        for path in self.child_paths(folder):
            if hidden or not path.name.startswith("."):
                entry = self.info(path)
                rows.append((path.name, entry.directory, False, entry.st_size,
                             not entry.directory and bool(entry.st_mode & 0o111),
                             entry.st_mtime, None))
        return rows

    @contextmanager
    def reader(self):
        with os.fdopen(os.open(self.root, os.O_RDONLY | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("Only regular archive files can be opened.")
            version = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            if self.version is None:
                self.version = version
            elif version != self.version:
                raise ValueError("The archive changed on disk. Refresh the pane and try again.")
            with self.kind.reader(stream) as reader:
                yield reader

    @contextmanager
    def open(self, path, reader=None):
        entry = self.info(path)
        if entry.directory:
            raise IsADirectoryError(str(path))
        with (self.reader() if reader is None else nullcontext(reader)) as opened:
            with self.kind.stream(opened, entry.member) as stream:
                yield stream
