"""Where wwft keeps its files: platformdirs defaults, or everything under $WWFT_HOME."""

import os
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import platformdirs

APP = "wwft"


@dataclass(frozen=True)
class Paths:
    config_dir: Path
    data_dir: Path
    cache_dir: Path

    @property
    def config_file(self) -> Path:
        return self.config_dir / "config.toml"

    @property
    def db_file(self) -> Path:
        return self.data_dir / "wwft.db"

    @property
    def resumes_dir(self) -> Path:
        return self.data_dir / "resumes"


def _only_owner(path: Path, mode: int) -> None:
    if os.name == "posix":  # on Windows a file inherits the user profile's ACL
        # Another user's file, a disk without permissions or a -wal just removed must not stop wwft.
        with suppress(OSError):
            path.chmod(mode)


def private_file(path: Path) -> None:
    """Create a file readable by its owner only, before anything is written to it, or make it so."""
    if not path.exists():
        path.touch(mode=0o600)
    _only_owner(path, 0o600)


def private_dir(path: Path, files: str) -> None:
    """The same for a folder and wwft's files already in it; a link may lead to someone else's file."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    _only_owner(path, 0o700)
    for entry in path.glob(files):
        if not entry.is_symlink():
            _only_owner(entry, 0o600)


def resolve_paths() -> Paths:
    home = os.environ.get("WWFT_HOME")
    if home:
        root = Path(home)
        return Paths(root / "config", root / "data", root / "cache")
    return Paths(
        platformdirs.user_config_path(APP, appauthor=False),
        platformdirs.user_data_path(APP, appauthor=False),
        platformdirs.user_cache_path(APP, appauthor=False),
    )
