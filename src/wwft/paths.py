"""Where wwft keeps its files: platformdirs defaults, or everything under $WWFT_HOME."""

import os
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
