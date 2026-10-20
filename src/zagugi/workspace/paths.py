"""Conservative cross-platform paths; no links, devices, ADS, or secret files."""

import os
import re
import stat
from pathlib import Path


class WorkspaceError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


IGNORED = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".installers",
    ".pytest_cache",
    ".ruff_cache",
    "dist",
    "build",
}
PROTECTED = {
    ".ssh",
    ".aws",
    ".azure",
    ".gnupg",
    ".npmrc",
    ".pypirc",
    "credentials",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    ".netrc",
    ".git-credentials",
}


def check_part(part: str) -> None:
    name = part.casefold()
    if (
        not part
        or part in (".", "..")
        or part[-1:] in (".", " ")
        or any(ord(c) < 32 or c in '<>:"|?*' for c in part)
        or re.fullmatch(r"(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", name)
    ):
        raise WorkspaceError("unsafe_path")
    if (
        name in IGNORED
        or name in PROTECTED
        or (name.startswith(".env") and name != ".env.example")
        or name.endswith((".pem", ".key", ".p12", ".pfx"))
    ):
        raise WorkspaceError("protected_path")


def check_node(path: Path) -> None:
    if not os.path.lexists(path):
        return
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise WorkspaceError("linked_path")
    if not stat.S_ISDIR(info.st_mode) and not stat.S_ISREG(info.st_mode):
        raise WorkspaceError("special_file")
    if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
        raise WorkspaceError("hardlinked_file")


def safe_path(root: Path, relative: str, *, allow_root: bool = False) -> Path:
    if allow_root and relative in ("", "."):
        relative = ""
    elif not relative or relative.startswith(("/", "\\")):
        raise WorkspaceError("unsafe_path")
    parts = relative.replace("\\", "/").split("/") if relative else []
    # Inspect the full root ancestry, not only its final component.
    for ancestor in reversed((root, *root.parents)):
        check_node(ancestor)
    current = root
    for part in parts:
        check_part(part)
        current = current / part
        check_node(current)
    if not current.resolve().is_relative_to(root.resolve()):
        raise WorkspaceError("outside_workspace")
    return current
