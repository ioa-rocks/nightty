# SPDX-License-Identifier: MPL-2.0
"""`python3 -m workspace` entry point."""

import os
from pathlib import Path
import sys

data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
typelib_dir = data_home / "nightty" / "girepository-1.0"
if (typelib_dir / "Vte-3.91.typelib").is_file():
    import gi

    repository = gi.Repository.get_default()
    if "3.91" not in repository.enumerate_versions("Vte"):
        repository.prepend_search_path(str(typelib_dir))

if "--safe-mode" in sys.argv[1:]:
    from .recovery import main
else:
    from .cli import main

raise SystemExit(main())
