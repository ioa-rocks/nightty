# Nightty — native Surface prototype

A keyboard-first terminal workspace with a commander inside it, plus Gallery,
project context and optional agents. This is a new independent Surface component,
with the Aethera workspace vision as orientation and Second Brain as an
optional agent backend. The existing browser AgentConsole remains independent.

## First slice

- Each top-bar tab owns a persistent shell and starts in Shell view. Keyboard
  shortcuts switch that tab to MC-style files, Gallery, or Project; switching
  tabs restores its view and browser folders. An open viewer or editor stays
  with its tab, including unsaved edits. Tabs use available space for longer
  titles and shorten them when the bar is crowded. Shell tabs show titles sent
  by terminal programs (OSC 0 or 2). An empty title or the local shell's
  `user@host:directory` title displays the current folder. Tab labels and pane
  paths use `~` for home and `~/…` for its children. Hover over a tab to see the
  full title and folder path.
  File panes are created on first use, and Gallery controls and thumbnails are
  created only when requested. Shell tabs do not scan folders for unopened browser views.
  Ctrl+PageUp / Ctrl+PageDown cycle tabs. The compact ⇄ button opens background
  transfers. Exiting a shell closes its tab.
- Files mode: two independent directory panes in a compact Midnight Commander
  style, each with two filename columns and no permanent sidebar. The panes
  share the width evenly by default; dragging the divider keeps the chosen
  proportion when the window is resized. Entries fill
  the left column to the bottom of the pane, then continue at the top of the
  right column; Down and Up follow that order, while Left and Right continue
  through columns on later screenfuls. At the outer edges, Left goes to the first
  entry and Right to the last. Scrolling keeps complete rows aligned and shifts
  the visible range so the last screen fills both columns when enough files exist.
  File rows use a fixed height based on the configured font, including for names
  rendered with Japanese or other fallback fonts.
  A draggable single line separates the panes, and a subtler line separates
  filename columns. The active pane has a lighter path field. Clicking blank
  pane space focuses the nearest entry. Each pane header starts with a flat
  one-letter sort control and a monochrome list/gallery control. A location star
  sits beside them, and the Find magnifier sits inside the editable path field.
  Lowercase sort letters mean ascending, uppercase descending:
  n/N for name, e/E for extension, s/S for size, m/M for modified time, and c/C
  for available creation time. Ascending name sort is case-sensitive, with A–Z
  before a–z within each group of directories and files. Locations include Home,
  the filesystem root, mounts that expose a local path, favourites and recent
  folders.
  Ctrl+5 turns
  the right pane into a large preview of the selected item on the left; the
  right folder remains the copy destination. A fixed slot before each name shows
  `/` for directories, `@` for symbolic links, `*` for executables, or a space.
  Going to a parent selects the
  directory just left. Large folders render their first screen before later rows;
  slow directory scans show partial results while the rest arrive.
  Quick navigation, filename search and file operations remain available with
  explicit choices when destination files already exist.
- Ctrl+I switches the active pane between Files and Gallery; the other pane
  keeps its own view. Tab changes the active pane without changing either view.
  Compact horizontal cards fill the left column before the right and show a
  thumbnail, text excerpt or file type icon, plus filename, type, size and
  image dimensions or modification time. The details line up beside a
  fixed-width preview area. Image and PDF previews use more of the card while
  folder icons stay compact. The parent directory appears as a
  large `..` instead of a folder card. Select
  several items and use F5 to copy or F6 to move them to the other pane. F3 expands a selected
  file or folder with type, size, modified and available creation time,
  permissions, owner, location and filesystem space; Escape
  returns from that single-file preview to the gallery or file list. F4 opens a
  built-in text editor with the same layout. Left and
  Right follow the same sliding columns and screenfuls as the file list. Gallery
  scrolling lands on complete card rows, and the pane hides any partial row below
  the last complete card. Resizing recalculates each column's height while
  keeping the selected card.
- Project mode: the selected folder's inherited context, readable documents,
  images and linked work, using the full window.
- A real embedded VTE terminal in every tab. Files and Gallery share an MC-style
  command line: typing from either browser pane enters it. The idle shell
  changes directory as you navigate or activate a pane. Enter submits your
  command from that pane's folder, and a simple `cd` changes the pane's folder.
  Commands show the shell while they run. Bare `cdd` opens
  your shell's directory picker and returns to Commander when it closes
  successfully, applying the selected folder to the pane that launched it.
  This return uses VTE 0.78 or newer. At a shell prompt,
  Ctrl+O switches between shell and the tab's previous view. When the shell
  changes directory, opening Commander follows it in the active pane.
  Returning from the shell refreshes both panes. From
  Files or Gallery, Ctrl+O brings an idle shell to the active pane's folder.
  While a foreground program owns the terminal, Commander stays unavailable
  and Ctrl+O goes to that program, including through SSH. Background jobs
  leave the shell available at its prompt.
  Closing the last tab or typing `exit` in the final shell asks Nightty to quit.
  Hiding the window preserves terminal processes. Ctrl+click opens
  terminal URLs and simple file paths with the desktop's default application.
- Native access to existing Second Brain agent profiles and sessions. Only an
  explicit Send starts inference. No folder text is silently sent to an agent.
- One application instance, with a desktop shortcut to show, raise, or hide it.
  On Wayland the compositor controls placement; this initial
  window does not claim a shell-level anchored drop-down animation.

This is an operator desktop application. Its terminals and file operations have
the operator's host authority. Project discovery and metadata provide orientation,
not containment or new backend permissions. Existing native-agent grants remain
enforced by Second Brain. Metadata cannot supply executable commands or credentials.

## Run

Uses the system Python and installed PyGObject, GTK 4, VTE 3.91 and GdkPixbuf.
The VTE 3.91 introspection namespace is the GTK 4 binding. On Debian and Ubuntu,
it is supplied by `gir1.2-vte-3.91`. The launcher also accepts a matching user
copy of `Vte-3.91.typelib` in
`${XDG_DATA_HOME:-$HOME/.local/share}/nightty/girepository-1.0` when the system
binding is missing. BIV also uses GTK 4;
its viewing logic and service interfaces are future reuse candidates, not
embedded by this slice.
PDF previews use `pdftocairo` when it is installed; other file views continue
to work without it.
Source highlighting uses Pygments when installed (the `python3-pygments` system
package on Debian and Ubuntu).

The Files pane still uses `Gtk.IconView`, and agent selectors use
`Gtk.ComboBoxText`. GTK 4 supports these widgets but deprecated them in 4.10;
replacing them is follow-up work for GTK 5 readiness.

```sh
./run.sh --left /path/to/work --right /path/to/another/folder
./run.sh /path/to/work
```

`./run.sh` starts Nightty maximized by passing `--maximized`; direct
`python3 -m workspace` launches at the default size unless given that option.
On Wayland, Nightty defaults to GTK's OpenGL renderer because the default
Vulkan renderer causes a dma-buf import error on the development desktop.
Set `GSK_RENDERER` explicitly to override this choice.

If the normal window will not open, launch `./run.sh --safe-mode` or
`nightty --safe-mode`. The installed application menu also has **Nightty
Recovery Terminal**. Recovery mode uses GTK's Cairo software renderer and a
minimal VTE window running `/bin/sh`; it starts independently of the normal
Nightty instance and does not load the file browser, agents, or appearance
configuration. A failed normal launch also opens it automatically. Close the
recovery shell with `exit`.

Colors, font sizes and file name weight live in [appearance.json](appearance.json).
The Commander address and command-line focus underlines use `palette.focus`.
The terminal uses the configured font family, pixel size and weight. The file
list, viewer and editor use the same font with a quarter-pixel raster adjustment
that preserves capital strokes. The default
font is DejaVu Sans Mono at 26 pixels, regular weight, close to the font resolved
from the operator's Kitty `monospace` setting at 20 points on a 96 DPI display.
The palette matches the operator's MC skin through Kitty's Solarized colors:
directories use Kitty's normal white (`#eee8d5`), unknown files are gray, and
recognized types get distinct colors, including the document color for `.md`
and `.markdown` filenames. The embedded terminal uses the same
16-color palette, with separate normal text and background colors matching
Kitty. Edit the JSON and restart Nightty, or pass
`--appearance /path/to/appearance.json` to try another palette.

State (favourites, recent folders and last directories) lives under
`~/.local/state/surface-workspace/`, or the explicit `--state` directory. Project
files never receive private UI state. Launches begin in Shell view; views and
folder positions stay with their tabs while the app is running. An optional
global shortcut can run the installed launcher to show/hide the existing window.
The existing state location is retained so settings survive the rename.

Install with `python3 install.py --shortcut '<Super>F12'` to add the
`nightty` command, application entry, and global GNOME shortcut. The installer
preserves other custom shortcuts and checks that any existing `nightty`
launcher belongs to Nightty. The launcher uses
`assets/nightty-icon-constellation.png`; the previous icon remains at
`assets/nightty-icon.png`. Running `nightty .` opens the caller's directory.
Super+F12 brings Nightty forward when it is behind another app, restores it
when hidden, and hides it when focused.

On GNOME Shell 45–50 with Wayland, the installer enables the Nightty Shortcut
extension so GNOME Shell can raise the window. Sign out and back in after
the first installation to load the extension. It takes over the previous
Nightty custom shortcut when it loads.
The application is single-instance: `./run.sh` presents the existing window,
while the installed `nightty` shortcut toggles it. The running process keeps
the code loaded when it started. After changing source, quit with Ctrl+Q before
running `./run.sh` again.

## Project recognition

Normal directories always work. Existing `README.md` files with `type: project`
frontmatter are recognized. An optional `.surface.json` supplies view metadata:

```json
{
  "type": "project",
  "title": "An article",
  "description": "What this work is for",
  "work": ["work/check-claim.md"],
  "agent": "japanese-cli"
}
```

The nearest marked ancestor is the current project. Nested projects appear in a
breadcrumb; descriptions, work references and the suggested agent are inherited
with their source location retained. Child metadata may replace the suggested
agent. Folder metadata only suggests a profile already exposed by the backend;
it cannot change scopes or mount the folder into that profile. Work references
open their original documents; this Surface creates no task database or lifecycle.

The tab's MC/Project view change is explicit, and preserves both directory positions.
Project mode enhances the same files rather than replacing navigation with a
separate data store. Full task/pocket permissions and inheritance remain future
Second Brain work.

## File operations

In Commander and Gallery, press Enter or double-click an executable shell
script to run it in the current tab's shell, with the script's folder as the
working directory. Nightty recognizes shell interpreter lines such as
`#!/bin/sh` and `#!/usr/bin/env bash`, including in files without an extension.
Executable `.sh` files also work without an interpreter line. Use F3 to read
a script or F4 to edit it without running it.

In Commander's Files view, press Enter or double-click a ZIP or tar archive to
browse it in the pane. Supported tar compression formats are gzip, bzip2 and xz.
Open subfolders as usual. At the archive root, `..` or Alt+Up returns to the
containing folder and selects the archive. Enter or F3 previews a member.
Use F5 to copy selected files or folders out, with the usual overwrite choices
and background progress. Archives are read-only. Browsing reads the member
index and opens file contents on demand. Archive links and special files are
skipped. Shell commands run in the folder containing the archive.

F3 opens the built-in viewer with properties in a narrow right sidebar. Images
and PDFs keep their visual previews. Large text and binary files are read in
sections of approximately 128 KiB. Scroll or press Page Up or Page Down at a
section boundary to continue, or use Ctrl+Home and Ctrl+End to jump.

F4 opens the built-in editor for UTF-8 text files up to 1 MiB. Save with F2 or
Ctrl+S. The editor asks before discarding unsaved changes and reports if the
file changed on disk before a save. Both modes select syntax highlighting by
filename for files up to 128 KiB. Markdown highlighting covers headings,
emphasis, links, inline code and language-tagged code blocks. HTML highlighting
includes embedded scripts. Plain text uses the configured foreground color.

In Files, Insert or Ctrl+T marks a file and advances the cursor; Shift+Up/Down
marks the current file and moves in that direction. Right-click toggles a mark
without moving. A line closes each file list. Each pane's two-row footer shows one
selected file's details or the selected count and size, then that pane's folder,
entry count and available filesystem space. The command line below mirrors the
last line of the tab's idle shell prompt, including colors, Git status and other
customizations. It updates when the shell redraws its prompt. While the shell
is busy, has unfinished input or is changing folders, Commander shows
`user@host:path$` for the active pane. F5 copies marked entries, or the current entry when
nothing is marked, and advances the Files cursor past the copied entries. F6
moves the entries. In Gallery, Insert and Ctrl+T also toggle a mark and move
down. Gallery file operations use marks when present and the card selection
otherwise. Both dialogs
show the source and an editable destination, with Yes, Background and Cancel.
Yes shows progress with Switch to Background and Cancel, then closes on success.
Shift+F5 suggests the
current file's own path and focuses its selected filename for a copy in the same folder;
Shift+F6 does the same for rename. Transfers run in a worker. They preserve
symbolic links and merge existing destination directories. For existing files,
the overwrite dialog shows both sizes and dates and offers Yes, No, All, None,
If older, If smaller, Size differs and Abort. Background conflicts alert on the
Transfers button until resolved. Each regular file is
written to a temporary sibling and published atomically, replacing an existing
destination only after an overwrite choice allows it.
Directory transfers can leave already completed entries on cancellation/failure;
directory moves leave skipped source entries in place. The transfer panel reports
skipped counts. Same-filesystem moves use an atomic rename;
cross-filesystem moves copy first, then remove the source. Cancellation is
cooperative. Background failures ring the desktop bell and leave an alert on the
transfer button until the transfer panel is opened. Transfer progress is desktop
operation state, separate from project tasks.

F7 creates a new directory in the active pane. Folder refreshes keep the cursor
on the current item or the nearest surviving item after a move or deletion.
F8 permanently deletes marked entries, or the current entry when nothing is
marked. Its red confirmation states that selected directories are removed
recursively. Deletion starts without scanning the tree for totals; the progress
dialog counts items as they are removed and offers Abort. Symbolic links are
removed without following them. Aborting or encountering an error can leave a
directory partially deleted, and the operation panel records the result.

## Finding files

Alt+F7 or Ctrl+Shift+F opens Find Files; the magnifier inside each pane's path
does the same. **Current tree (live)** walks the active folder and finds new files
immediately without following directory symlinks. **All indexed files
(plocate)** searches the system index by filename; its freshness depends on
`updatedb`. Results stream into the active file pane and stop at 5,000 matches,
with a limit notice when a query needs narrowing. Hidden entries are included
in the live search when the pane's hidden-file setting is enabled.

The result pane keeps the usual keyboard navigation and marks. F3 previews a
result, F4 edits it in the built-in editor, and F5/F6/F8 act on selected or
marked result paths. Enter opens a selected directory. Refresh runs the same
search again; Escape or Close returns to the original folder. This search finds
**filenames**.

## Controls

- Ctrl+PageUp and Ctrl+PageDown move between workspace tabs. Click the plus
  icon or press Ctrl+Shift+T to open a new shell tab.
  Right-click a tab and choose **Move Left** or **Move Right** to
  change its position. All tabs have the same shell controls.
- **Detach for SSH…** in the tab menu keeps the shell and its programs running.
  SSH into the same machine as the same user. Run `nightty --attach` to resume
  the only detached session. If there are several, use `nightty --list` to
  see their IDs, foreground programs and directories, then run
  `nightty --attach ID`. The same flags work with `./run.sh`.
  Normal tab close ends the session. Disconnecting an SSH attachment leaves
  the session running, and exiting its shell ends it.
- The tinted dropdown in the top bar shows a terminal for Shell, two panes
  for Commander or a folder for Project. Hover to see the current mode or
  click to see all three modes and their shortcuts.
  The dropdown is disabled while a foreground program owns the current
  tab's terminal and becomes available when the shell takes it back. An amber
  dot on a tab indicates that a nested Bash shell owns the terminal. To open
  the file panes while the terminal is busy, right-click its tab and choose
  **Show Commander**. The terminal session keeps running. Each pane header
  exposes Sort, View and Locations, with Find inside the path.
- Ctrl+O: switch the current tab between its shell and previous view at the
  shell prompt, syncing an idle shell to the active pane's folder. During a
  foreground program, it goes to that program instead;
  Ctrl+Shift+O always sends a literal Ctrl+O to the terminal.
- Ctrl+Insert copies selected terminal text to the clipboard. When an app such
  as fullscreen Codex handles its own selection, Nightty forwards Ctrl+Insert
  to the app. Hold Shift while dragging to select text in Nightty instead.
- Ctrl+Enter or Shift+Enter sends a newline (the same byte as Ctrl+J) to the
  terminal, including Codex's composer. In Codex, Ctrl+V requests an image
  from the local clipboard.
  Ctrl+Shift+V, Shift+Insert, or the terminal's Paste menu pastes text, or
  sends Ctrl+V to a foreground program when the clipboard contains an image.
  Image attachment depends on that program's clipboard support and access to
  the local clipboard. Ctrl+click opens terminal links and simple file paths.
- Ctrl+P opens Project from Files, Gallery, or an idle shell; pressing it again
  returns to that view. Foreground terminal programs receive Ctrl+P, and
  Ctrl+Shift+P sends a literal Ctrl+P to the idle shell for command history.
  Ctrl+O switches to Shell; Ctrl+I switches Gallery and Files in native views.
- Ctrl+1 / Ctrl+2 / Ctrl+3 / Ctrl+4 select Files / Project / Shell / Gallery
  from native views or an idle shell. Foreground terminal programs receive
  their own keys.
- Escape closes an expanded single-file preview, inline search, or find results; it leaves
  Gallery, Files and Project open.
- Type in a Files or Gallery pane to use the command line; Enter runs the command
  and opens its output, while `cd`, `cd ..`, `cd -`, and `cd /path` change the
  active pane. Backspace removes the last command character while focus is on a
  browser pane.
  Up / Down in the command line recall commands and keep focus there when
  history is empty. An unavailable history step briefly brightens the command
  entry; Escape returns to the pane.
- Ctrl+5: toggle a large quick view in the right pane while browsing the left;
  View > Preview and info expands its details
- Ctrl+F1 / Ctrl+F2: open Places for the left / right pane. Inside a pane menu,
  Left and Right switch Sort, View, and Locations/Favourites in header order;
  Up and Down move through choices;
  Enter chooses one and Escape returns to the file list. Long menus scroll to
  keep the focused choice visible. Each popup points to its header control.
- Alt+1 / Alt+2 also open Places for the left / right pane. Alt+F1 / Alt+F2
  work when the desktop passes them through (GNOME normally reserves both).
- Alt+S: quick goto by filename in the active pane's footer. Enter or Escape
  returns to the file list. Names starting with the query take priority in
  case-insensitive alphabetical order. If none starts with the query, the
  cursor goes to the first name containing it in pane order. The GTK floating
  type-ahead box is disabled.
- Alt+F7 / Ctrl+Shift+F or the pane magnifier: search the current tree live or
  search indexed filenames everywhere through plocate
- Tab / Shift+Tab: switch browser panes and keep keyboard focus in the selected
  pane; Enter: enter a directory or archive, run an executable shell script,
  or open another file with GNOME's default application; F3: embedded preview;
  Home / End: first / last item
- Insert / Ctrl+T: mark or unmark the cursor file and move down;
  Shift+Up / Shift+Down: mark or unmark and move that way; right-click: toggle
  a mark without moving. F5 copies and F6 moves marked files, or the cursor file.
- Alt+Up: parent; Ctrl+L: edit the active path; Ctrl+H: hidden files
- Ctrl+D: star or unstar the active directory
- The star beside either path: choose Home, a usable mount, favourite or recent
  folder, or type a path. Its menu toggles the current folder's favourite status.
- F3: inspect a selected file or folder; F4: edit in Nightty; F2 / Ctrl+S: save;
  Shift+F5: copy with a same-folder filename; Shift+F6: rename in place;
  F7: create a directory in the active pane; F8: delete selected or marked items
- ⇄ in the top bar: file operation progress and cancellation
- Super+F12 shows or raises Nightty, or hides it when focused, when configured as
  the global GNOME shortcut.
- Closing the window, Alt+F4 and Ctrl+Q quit Nightty immediately when idle.
  If transfers or commands are running, or there are unsaved edits, **Cancel**
  (also Escape) keeps the window open. **Move to Background** hides Nightty
  and keeps work running. Open Nightty again to return to the same session.
  **Close Anyway** ends terminal sessions, cancels unfinished file operations
  and discards unsaved edits. Completed file changes are kept.

To start a detachable session directly on a server, copy `workspace/session.py`
to the server and run `python3 session.py new` in SSH. To launch a specific
program, use `python3 session.py new -- command arg`. Find and resume sessions
with `python3 session.py list` and `python3 session.py attach [ID]`. The helper
needs Python 3.11 or newer and a Linux PTY.

An attachment carries live terminal input and output. The helper asks foreground
apps to redraw on attach. Previous screen contents and scrollback stay in the
original terminal, and output produced while detached is discarded. For
Ctrl+Enter, the attaching terminal must send a newline or a sequence the
foreground app recognizes. Nightty sends a newline, including through SSH.

## Code layout

`workspace/` is the package; `python3 -m workspace` runs `cli.py`.

- `cli.py` — argument parser, the single-instance `Gtk.Application` and `main()`.
- `app.py` — the `Window`: mode switching between Shell, Commander, Gallery,
  Project and the inspector, key routing, the MC-style command line, the
  project context view, pane menus, quick view and the find dialog.
- `pane.py` — `Pane`, one directory pane: two-column file list, sort and
  location controls, filename search results, marks and cursor logic.
- `gallery.py` — `Gallery`, the card view each pane owns: sliding columns,
  selection sync with the file list, keyboard navigation and lazy thumbnails.
- `shells.py` — `ShellTabs`: the terminal records, notebook and header tab
  buttons, per-tab browser state, spawning, closing and terminal shortcuts.
- `session.py` — the standalone PTY owner and attach client used by shell tabs.
- `transfers.py` — `FileOperations`: copy, move, delete and create-directory
  dialogs, background jobs, conflicts and the ⇄ header button.
- `agent_panel.py` — `AgentPanel`, the Agents tab; `agents.py` is the
  loopback HTTP client it talks to.
- `model.py` — file-system work without GTK: directory listing, metadata and
  project context, transfer and deletion jobs, persisted state.
- `archives.py` — read-only archive index and format registry.
  `archive_transfers.py` streams archive members through the existing copy job.
- `search.py` — live and plocate filename search.
- `previews.py` — size formatting, PDF rendering and inspector content.
- `inspector.py` — shared viewer and editor, with file I/O in `documents.py`
  and Pygments integration in `highlighting.py`.
- `widgets.py` — small GTK 4 helpers: the packing-order `Box`, event
  controller adapters, dialog builders.
- `appearance.py` — `appearance.json` loading and the stylesheet.

`tests/` holds the unittest suites for the GTK-free modules and `tests/smoke/`,
the native scenario described under Verification.

## Verification

`python3 -m unittest discover -s tests -v` verifies metadata inheritance,
navigation state, copy and move cancellation/no-clobber, deletion abort and
symlink handling, live and indexed filename search, and the loopback-only agent client.
`python3 -m tests.smoke.close` checks the native close dialog with an idle shell,
a running command and a transfer waiting for an overwrite decision.
`python3 -m tests.smoke --state /tmp/workspace-smoke-state`, run from the
repository root,
uses disposable files and fake agents, exercises native navigation, preview,
copying and terminal output, and saves screenshots under `/tmp/`.

For a repeatable Commander screenshot, run this from the repository root in a
desktop session:

```sh
env -u DISPLAY -u XAUTHORITY GDK_BACKEND=wayland python3 -m tests.smoke --capture
```

The command opens a disposable native window, waits for both file panes to
settle, saves `/tmp/workspace-commander.png`,
`/tmp/workspace-address-focused.png`, `/tmp/workspace-command-focused.png` and
`/tmp/workspace-command-no-action.png`,
and exits. Inspect those files with an
image viewer or `view_image`; their pixel values can also be checked with
Pillow. In a sandboxed Codex session, run the command with desktop access
outside the sandbox: the workspace sandbox blocks the Wayland and session-bus
sockets, so GTK cannot open a display there. Clearing the X11 variables keeps
the capture on Wayland and avoids a stale X11 authentication cookie.

## License

Nightty's code, documentation, configuration and bundled artwork are licensed
under the Mozilla Public License, version 2.0. See [LICENSE](LICENSE).
