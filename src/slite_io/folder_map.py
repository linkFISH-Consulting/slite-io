from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.constructor import DuplicateKeyError
from ruamel.yaml.error import YAMLError

from slite_io.errors import FolderMapError
from slite_io.selection import MARKDOWN_SUFFIXES

log = logging.getLogger("slite_io")

YAML_SUFFIXES = {".yml", ".yaml"}


@dataclass(frozen=True)
class FolderMap:
    """A validated mapping from resolved source files to target folder segments."""

    entries: dict[Path, tuple[str, ...]]

    def lookup(self, source: Path) -> tuple[str, ...] | None:
        """Return the mapped folder segments for a resolved source path."""
        return self.entries.get(source)


class FolderMapLoader:
    """Parse and validate a flat YAML or JSON source-to-folder map file."""

    def load(self, path: Path) -> FolderMap:
        """Load, decode, and validate one folder-map file."""
        suffix = path.suffix.lower()
        if suffix in YAML_SUFFIXES:
            raw = self._load_yaml(path)
        elif suffix == ".json":
            raw = self._load_json(path)
        else:
            raise FolderMapError(
                f"Unsupported folder-map suffix {path.suffix!r} in {path}; "
                "use .yml, .yaml, or .json."
            )

        if not isinstance(raw, dict):
            raise FolderMapError(f"Folder map {path} must be a flat object.")

        entries: dict[Path, tuple[str, ...]] = {}
        for source_text, target_text in raw.items():
            if not isinstance(source_text, str) or not isinstance(target_text, str):
                raise FolderMapError(
                    f"Folder map {path} must map string source paths to string "
                    f"folder paths; got {source_text!r} -> {target_text!r}."
                )
            resolved = self._resolve_source(source_text)
            if resolved in entries:
                raise FolderMapError(f"Folder map source listed twice: {source_text!r}")
            segments = self._parse_target(target_text, source_text=source_text)
            entries[resolved] = segments

        log.debug("Loaded folder map %s with %d entries", path, len(entries))
        return FolderMap(entries=entries)

    def _resolve_source(self, source_text: str) -> Path:
        """Resolve one cwd-relative or absolute source path and validate it."""
        source = Path(source_text).expanduser()
        if not source.is_absolute():
            source = Path.cwd() / source
        resolved = source.resolve()

        if not resolved.exists():
            raise FolderMapError(f"Folder map source does not exist: {source_text!r}")
        if resolved.suffix.lower() not in MARKDOWN_SUFFIXES:
            raise FolderMapError(
                f"Folder map source must be .md or .mdx: {source_text!r}"
            )
        return resolved

    def _parse_target(self, target: str, *, source_text: str) -> tuple[str, ...]:
        """Split, unescape, and validate one folder-map target path."""
        if not target.strip():
            raise FolderMapError(
                f"Folder map target is empty for source {source_text!r}."
            )
        raw_segments = _split_escaped(target, source_text=source_text)
        segments = tuple(segment.strip() for segment in raw_segments)
        if any(not segment for segment in segments):
            raise FolderMapError(
                f"Folder map target {target!r} for source {source_text!r} has an "
                "empty segment."
            )
        return segments

    def _load_yaml(self, path: Path) -> Any:
        """Read and parse one YAML folder-map file."""
        text = self._read_text(path)
        try:
            return YAML(typ="safe").load(text)
        except DuplicateKeyError as exc:
            raise FolderMapError(
                f"Folder map {path} has a duplicate key: {exc}"
            ) from exc
        except YAMLError as exc:
            raise FolderMapError(f"Could not parse folder map {path}: {exc}") from exc

    def _load_json(self, path: Path) -> Any:
        """Read and parse one JSON folder-map file, rejecting duplicate keys."""
        text = self._read_text(path)
        try:
            return json.loads(text, object_pairs_hook=_reject_duplicate_keys)
        except json.JSONDecodeError as exc:
            raise FolderMapError(f"Could not parse folder map {path}: {exc}") from exc

    @staticmethod
    def _read_text(path: Path) -> str:
        """Read a folder-map file as UTF-8 text."""
        try:
            return path.read_text(encoding="utf-8")
        except OSError as exc:
            raise FolderMapError(f"Could not read folder map {path}: {exc}") from exc


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Build a dict from JSON object pairs, raising on any duplicate key."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise FolderMapError(f"Folder map has a duplicate key: {key!r}")
        result[key] = value
    return result


def _split_escaped(value: str, *, source_text: str) -> list[str]:
    """Split a target path on ``/``, honoring ``\\/`` as a literal slash.

    Any other backslash use, including a trailing backslash, is a parse error.
    """
    segments: list[str] = []
    current: list[str] = []
    index = 0
    length = len(value)
    while index < length:
        char = value[index]
        if char == "\\":
            if index + 1 < length and value[index + 1] == "/":
                current.append("/")
                index += 2
                continue
            raise FolderMapError(
                f"Folder map target {value!r} for source {source_text!r} has an "
                "invalid backslash escape; only '\\/' is supported."
            )
        if char == "/":
            segments.append("".join(current))
            current = []
            index += 1
            continue
        current.append(char)
        index += 1
    segments.append("".join(current))
    return segments
