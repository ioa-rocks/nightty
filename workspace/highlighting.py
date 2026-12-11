# SPDX-License-Identifier: MPL-2.0
"""Use Pygments for syntax colors while keeping it an optional dependency."""

import re
from bisect import bisect_left

try:
    from pygments.lexers import get_lexer_for_filename
    from pygments.styles import get_style_by_name
    from pygments.token import Token
except ImportError:
    get_lexer_for_filename = None


HIGHLIGHT_MAX_BYTES = 128 * 1024


def syntax_colors(filename, text):
    lowercase_name = filename.lower()
    if get_lexer_for_filename is None or not text or lowercase_name.endswith(".txt"):
        return []
    if len(text) > HIGHLIGHT_MAX_BYTES or len(text.encode("utf-8")) > HIGHLIGHT_MAX_BYTES:
        return []
    markdown = lowercase_name.endswith((".md", ".markdown"))
    try:
        lexer = get_lexer_for_filename(lowercase_name if markdown else filename,
                                       stripnl=False, ensurenl=False)
        style = get_style_by_name("solarized-dark")
        return _token_colors(lexer, style, text, markdown=markdown)
    except Exception:  # noqa: BLE001 - Lexer failures should leave the file readable.
        return []


def _token_colors(lexer, style, text, *, markdown=False):
    default = style.style_for_token(Token)["color"]
    # Solarized Dark gives these tokens font styling. The inspector uses color tags.
    overrides = {
        Token.Generic.Heading: "268bd2",
        Token.Generic.Subheading: "268bd2",
        Token.Generic.Strong: "b58900",
        Token.Generic.Emph: "2aa198",
    } if markdown else {}
    # Pygments emits normalized newlines. Count each extra CR character when
    # mapping token positions back into the GTK buffer.
    crlf = [match.start() - index for index, match in enumerate(re.finditer("\r\n", text))]
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    # Markdown rules for headings and closing code fences expect a final LF.
    lexer_text = normalized + "\n" if markdown and not normalized.endswith("\n") else normalized
    spans, offset = [], 0
    for token, value in lexer.get_tokens(lexer_text):
        end = offset + len(value)
        if not lexer_text.startswith(value, offset):
            return []
        color = overrides.get(token) or style.style_for_token(token)["color"]
        if color and color != default and not value.isspace():
            start_in_buffer = offset + bisect_left(crlf, offset)
            end_in_buffer = min(end + bisect_left(crlf, end), len(text))
            if spans and spans[-1][1:] == (start_in_buffer, color):
                start_in_buffer = spans.pop()[0]
            spans.append((start_in_buffer, end_in_buffer, color))
        offset = end
    return spans
