# SPDX-License-Identifier: MPL-2.0

from io import BytesIO
from pathlib import Path
import stat
import tarfile
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from workspace.archive_transfers import ArchiveCopy
from workspace.archives import Archive, archive_format


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.destination = self.folder / "out"
        self.destination.mkdir()

    def test_zip_indexes_implicit_folders_and_skips_unsafe_members(self):
        path = self.folder / "Sample.ZIP"
        with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("nested", "file colliding with a folder")
            archive.writestr("nested/readme.txt", "hello")
            archive.writestr("nested/.hidden", "secret")
            archive.writestr("empty/", "")
            archive.writestr("../escape.txt", "outside")
            archive.writestr("/escape.txt", "outside")
            link = ZipInfo("nested/link")
            link.create_system = 3
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(link, "../../escape.txt")

        index = Archive.load(path, archive_format(path))
        self.assertEqual({row[0] for row in index.rows(path, False)}, {"nested", "empty"})
        self.assertTrue(index.info(path / "nested").directory)
        self.assertEqual([row[0] for row in index.rows(path / "nested", False)], ["readme.txt"])
        self.assertEqual({row[0] for row in index.rows(path / "nested", True)}, {"readme.txt", ".hidden"})
        self.assertEqual(index.rows(path / "empty", False), [])
        with index.open(path / "nested/readme.txt") as stream:
            self.assertEqual(stream.read(), b"hello")
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_compressed_tar_directory_copy_uses_normal_conflict_and_merge(self):
        path = self.folder / "Sample.tar.gz"
        with tarfile.open(path, "w:gz") as archive:
            data = b"from the archive"
            file = tarfile.TarInfo("docs/readme.txt")
            file.size = len(data)
            file.mode = 0o755
            archive.addfile(file, BytesIO(data))
            link = tarfile.TarInfo("docs/link")
            link.type = tarfile.LNKTYPE
            link.linkname = "docs/readme.txt"
            archive.addfile(link)
            archive.addfile(tarfile.TarInfo("docs/empty.txt"))

        index = Archive.load(path, archive_format(path))
        target = self.destination / "docs"
        target.mkdir()
        existing = target / "readme.txt"
        existing.write_bytes(b"original")
        job = ArchiveCopy([path / "docs"], self.destination, archive=index, interactive=True)
        job.overwrite_policy = "all"
        job.run()

        self.assertEqual(job.status, "completed", job.error)
        self.assertEqual(job.bytes, len(data))
        self.assertEqual(existing.read_bytes(), data)
        self.assertTrue(existing.stat().st_mode & stat.S_IXUSR)
        self.assertEqual(existing.stat().st_mtime, 0)
        self.assertEqual((target / "empty.txt").read_bytes(), b"")
        self.assertFalse((target / "link").exists())

    def test_stale_index_and_copy_over_the_source_archive_are_rejected(self):
        path = self.folder / "sample.zip"
        with ZipFile(path, "w") as archive:
            archive.writestr(path.name, "nested namesake")
        index = Archive.load(path, archive_format(path))
        member = path / path.name
        job = ArchiveCopy([member], self.folder, archive=index, interactive=True).run()
        self.assertEqual(job.status, "failed")
        self.assertIn("source archive", job.error)
        with ZipFile(path, "w") as archive:
            archive.writestr(path.name, "replacement with different length")
        job = ArchiveCopy([member], self.destination, archive=index).run()
        self.assertEqual(job.status, "failed")
        self.assertIn("changed on disk", job.error)
        self.assertEqual(list(self.destination.iterdir()), [])
