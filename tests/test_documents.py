# SPDX-License-Identifier: MPL-2.0
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from workspace.documents import (
    EDIT_MAX_BYTES,
    VIEW_PAGE_BYTES,
    read_editable,
    read_page,
)
from workspace.highlighting import (
    HIGHLIGHT_MAX_BYTES,
    get_lexer_for_filename,
    syntax_colors,
)


class DocumentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_viewer_reads_contiguous_pages_and_prefers_line_boundaries(self):
        path = self.root / "large.log"
        original = "one line with 日本語\n" * 20000 + "end of file"
        path.write_text(original)
        first = read_page(path)
        pages = [first] + [read_page(path, number) for number in range(1, first.last + 1)]
        self.assertGreater(len(pages), 2)
        self.assertEqual("".join(page.text for page in pages), original)
        self.assertTrue(all(page.end - page.start <= VIEW_PAGE_BYTES + 4096 for page in pages))
        self.assertTrue(all(page.text.endswith("\n") for page in pages[:-1]))

    def test_viewer_keeps_split_utf8_together_on_a_long_line(self):
        path = self.root / "line.txt"
        original = "x" * (VIEW_PAGE_BYTES - 3) + "𐍈"
        path.write_text(original)
        first, last = read_page(path), read_page(path, 1)
        self.assertEqual(first.end, last.start)
        self.assertEqual(last.text, "𐍈")
        self.assertEqual(first.text + last.text, original)

    def test_size_limit_applies_to_editor_only(self):
        path = self.root / "oversize.txt"
        path.write_text("x" * EDIT_MAX_BYTES + "END")
        with self.assertRaisesRegex(ValueError, "too large to edit"):
            read_editable(path, path.stat())
        first = read_page(path)
        self.assertEqual(read_page(path, first.last).text, "END")

    def test_save_preserves_symlink_utf8_bom_crlf_and_permissions(self):
        path = self.root / "file.txt"
        link = self.root / "link.txt"
        path.write_bytes(b"\xef\xbb\xbfline one\r\nline two\r\n")
        path.chmod(0o640)
        link.symlink_to(path.name)
        content, edit = read_editable(link, link.stat())
        self.assertEqual(content, "line one\nline two\n")
        edit.etag, edit.version = edit.save(content + "three\n")
        self.assertTrue(link.is_symlink())
        self.assertEqual(path.read_bytes(), b"\xef\xbb\xbfline one\r\nline two\r\nthree\r\n")
        self.assertEqual(path.stat().st_mode & 0o777, 0o640)
        path.write_text("a newer version")
        with self.assertRaisesRegex(ValueError, "changed on disk"):
            edit.save("local changes")
        self.assertEqual(path.read_text(), "a newer version")

    def test_concurrent_editors_cannot_both_save_the_same_version(self):
        path = self.root / "shared.txt"
        path.write_text("first version")
        _, first = read_editable(path, path.stat())
        _, second = read_editable(path, path.stat())
        start = Barrier(2)

        def save(editor, content):
            start.wait(timeout=5)
            try:
                editor.save(content)
            except ValueError as exc:
                self.assertIn("changed on disk", str(exc))
                return None
            return content

        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = [pool.submit(save, editor, line * 20000)
                       for editor, line in ((first, "first draft\n"), (second, "second draft\n"))]
            results = [result.result() for result in pending]

        self.assertEqual(results.count(None), 1)
        self.assertIn(path.read_text(), results)

    @unittest.skipIf(get_lexer_for_filename is None, "Pygments is not installed")
    def test_highlights_embedded_code_and_skips_large_text(self):
        source = "Prose\r\n\r\n```python\r\ndef greet():\r\n    return 6\r\n```"
        spans = syntax_colors("file.md", source)
        colors = {source[start:end]: color for start, end, color in spans}
        self.assertIn("def", colors)
        self.assertIn("greet", colors)
        self.assertNotIn("Prose", colors)
        self.assertEqual(spans[-1][1], len(source))
        self.assertEqual(syntax_colors("file.py", "x" * (HIGHLIGHT_MAX_BYTES + 1)), [])

    @unittest.skipIf(get_lexer_for_filename is None, "Pygments is not installed")
    def test_highlights_markdown_headings_and_emphasis(self):
        source = "# 日本語\r\n\r\nProse with **bold**, *italics* and `code`.\r\n\r\n## Last heading"
        for filename in ("file.md", "file.MD", "file.markdown"):
            with self.subTest(filename=filename):
                spans = syntax_colors(filename, source)
                self.assertEqual([source[start:end] for start, end, _ in spans],
                                 ["# 日本語", "**bold**", "*italics*", "`code`", "## Last heading"])
                self.assertEqual(spans[-1][1], len(source))

    @unittest.skipIf(get_lexer_for_filename is None, "Pygments is not installed")
    def test_uses_filename_to_keep_plain_text_uncolored(self):
        source = "def greet():\n    return 'hello'\n"
        self.assertEqual(syntax_colors("greeting.txt", source), [])
        self.assertEqual(syntax_colors("greeting", "#!/usr/bin/env python3\n" + source), [])
        self.assertTrue(syntax_colors("greeting.py", source))
