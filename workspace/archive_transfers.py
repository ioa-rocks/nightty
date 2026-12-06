# SPDX-License-Identifier: MPL-2.0
"""Stream archive selections through the regular copy job."""

import os
import stat

from .model import Transfer


class ArchiveCopy(Transfer):
    def __init__(self, sources, destination, *, archive, target_name=None, interactive=False):
        super().__init__(sources, destination, target_name=target_name, interactive=interactive)
        self.archive = archive

    def run(self):
        if self.cancel.is_set():
            return super().run()
        try:
            with self.archive.reader() as reader:
                self.reader = reader
                try:
                    root = self.archive.root
                    self.archive_paths = {root.parent.resolve() / root.name, root.resolve()}
                    return super().run()
                finally:
                    del self.reader
        except Exception as exc:
            self.status, self.error = "failed", str(exc)
            return self

    def _source_info(self, source):
        return self.archive.info(source)

    def _check_destination(self, _source, target, _info):
        if target in self.archive_paths:
            raise ValueError(f"Cannot replace the source archive: {target}")

    def _copy(self, source, target, replace=None):
        self._check_destination(source, target, None)
        return super()._copy(source, target, replace)

    def _source_children(self, source):
        return self.archive.child_paths(source)

    def _open_source(self, source):
        return self.archive.open(source, self.reader)

    def _copy_metadata(self, source, target):
        info = self._source_info(source)
        if not info.directory:
            os.chmod(target, 0o600 | (info.st_mode & stat.S_IXUSR))
        if info.st_mtime is not None:
            os.utime(target, (info.st_mtime, info.st_mtime))
