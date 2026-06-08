"""High-level API for reading Kobo/Nebo ``.nebo`` notebook containers."""
from __future__ import annotations

import json
import zipfile
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any

from .bink import Bink, parse_bink_bytes


@dataclass(frozen=True, slots=True)
class NeboPage:
    """A page entry inside a ``.nebo`` document."""

    _document: "NeboDocument"
    id: str
    removed: bool = False
    version: int | None = None

    @property
    def ink_path(self) -> str:
        return f"pages/{self.id}/ink.bink"

    @property
    def has_ink(self) -> bool:
        return self.ink_path in self._document._names

    @property
    def ink_size_bytes(self) -> int | None:
        info = self._document._zip.getinfo(self.ink_path) if self.has_ink else None
        return info.file_size if info is not None else None

    def read_ink_bytes(self) -> bytes:
        return self._document._zip.read(self.ink_path)

    def parse_ink(self) -> Bink:
        return parse_bink_bytes(self.read_ink_bytes())


class NeboDocument:
    """Reader for the ZIP-based ``.nebo`` container format."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._zip = zipfile.ZipFile(self.path)
        self._names = set(self._zip.namelist())
        self._metadata = self._read_json("meta.json")
        self._all_pages = self._read_pages()
        self._pages = tuple(page for page in self._all_pages if not page.removed)

    @classmethod
    def open(cls, path: str | Path) -> "NeboDocument":
        return cls(path)

    @property
    def pages(self) -> tuple[NeboPage, ...]:
        """Visible/non-removed pages, in document order."""
        return self._pages

    @property
    def all_pages(self) -> tuple[NeboPage, ...]:
        """All pages listed in the container, including removed pages."""
        return self._all_pages

    @property
    def metadata(self) -> dict[str, Any]:
        """Top-level document metadata from ``meta.json``."""
        return self._metadata

    def close(self) -> None:
        self._zip.close()

    def __enter__(self) -> "NeboDocument":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def _read_pages(self) -> tuple[NeboPage, ...]:
        rel = self._read_rel_json()
        pages = rel.get("pages")
        if isinstance(pages, dict):
            return tuple(
                NeboPage(
                    self,
                    page_id,
                    removed=bool(info.get("removed")) if isinstance(info, dict) else False,
                    version=info.get("version") if isinstance(info, dict) else None,
                )
                for page_id, info in pages.items()
            )

        # Fallback for malformed/minimal archives: infer pages from ink paths.
        ids: list[str] = []
        for name in self._zip.namelist():
            parts = name.split("/")
            if len(parts) == 3 and parts[0] == "pages" and parts[2] == "ink.bink":
                ids.append(parts[1])
        return tuple(NeboPage(self, page_id) for page_id in ids)

    def _read_rel_json(self) -> dict[str, Any]:
        return self._read_json("rel.json")

    def _read_json(self, path: str) -> dict[str, Any]:
        if path not in self._names:
            return {}
        data = json.loads(self._zip.read(path))
        return data if isinstance(data, dict) else {}


def is_nebo_file(path: str | Path) -> bool:
    """Return true when *path* looks like a ``.nebo`` notebook archive."""
    p = Path(path)
    if p.suffix.lower() == ".nebo":
        return True
    if not zipfile.is_zipfile(p):
        return False
    with zipfile.ZipFile(p) as z:
        return any(
            name.startswith("pages/") and name.endswith("/ink.bink")
            for name in z.namelist()
        )
