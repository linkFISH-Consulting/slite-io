"""Folder-map parsing and validation tests."""

from pathlib import Path

import pytest

from slite_io.errors import FolderMapError
from slite_io.folder_map import FolderMapLoader


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# Doc\n", encoding="utf-8")
    return path


class TestFolderMapLoaderYaml:
    def test_loads_flat_yaml_map(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        _touch(tmp_path / "docs" / "auth.md")
        _touch(tmp_path / "docs" / "intro.mdx")
        map_file = tmp_path / "map.yml"
        map_file.write_text(
            "docs/auth.md: Root Channel/API\ndocs/intro.mdx: Root Channel/Top\n",
            encoding="utf-8",
        )

        folder_map = FolderMapLoader().load(map_file)

        assert folder_map.lookup((tmp_path / "docs" / "auth.md").resolve()) == (
            "Root Channel",
            "API",
        )
        assert folder_map.lookup((tmp_path / "docs" / "intro.mdx").resolve()) == (
            "Root Channel",
            "Top",
        )

    def test_loads_yaml_suffix(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        _touch(tmp_path / "docs" / "auth.md")
        map_file = tmp_path / "map.yaml"
        map_file.write_text("docs/auth.md: Root/API\n", encoding="utf-8")

        folder_map = FolderMapLoader().load(map_file)

        assert folder_map.lookup((tmp_path / "docs" / "auth.md").resolve()) == (
            "Root",
            "API",
        )

    def test_rejects_duplicate_yaml_keys(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        _touch(tmp_path / "docs" / "auth.md")
        map_file = tmp_path / "map.yml"
        map_file.write_text(
            "docs/auth.md: Root/API\ndocs/auth.md: Root/Other\n",
            encoding="utf-8",
        )

        with pytest.raises(FolderMapError, match="duplicate key"):
            FolderMapLoader().load(map_file)

    def test_escaped_slash_stays_in_one_segment(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        _touch(tmp_path / "docs" / "auth.md")
        map_file = tmp_path / "map.yml"
        map_file.write_text(
            r"docs/auth.md: 'Root/API/Level with \/ slash'" + "\n",
            encoding="utf-8",
        )

        folder_map = FolderMapLoader().load(map_file)

        assert folder_map.lookup((tmp_path / "docs" / "auth.md").resolve()) == (
            "Root",
            "API",
            "Level with / slash",
        )

    def test_invalid_backslash_escape_is_an_error(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        _touch(tmp_path / "docs" / "auth.md")
        map_file = tmp_path / "map.yml"
        map_file.write_text(
            r"docs/auth.md: 'Root/API\x'" + "\n",
            encoding="utf-8",
        )

        with pytest.raises(FolderMapError, match="invalid backslash escape"):
            FolderMapLoader().load(map_file)

    def test_trailing_backslash_is_an_error(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        _touch(tmp_path / "docs" / "auth.md")
        map_file = tmp_path / "map.yml"
        map_file.write_text(
            r"docs/auth.md: 'Root/API\'" + "\n",
            encoding="utf-8",
        )

        with pytest.raises(FolderMapError, match="invalid backslash escape"):
            FolderMapLoader().load(map_file)

    def test_empty_segment_is_rejected(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        _touch(tmp_path / "docs" / "auth.md")
        map_file = tmp_path / "map.yml"
        map_file.write_text("docs/auth.md: Root//API\n", encoding="utf-8")

        with pytest.raises(FolderMapError, match="empty segment"):
            FolderMapLoader().load(map_file)

    def test_empty_target_is_rejected(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        _touch(tmp_path / "docs" / "auth.md")
        map_file = tmp_path / "map.yml"
        map_file.write_text('docs/auth.md: ""\n', encoding="utf-8")

        with pytest.raises(FolderMapError, match="target is empty"):
            FolderMapLoader().load(map_file)

    @pytest.mark.parametrize(
        "value",
        [
            "",  # null value
            "\n  - Root\n  - API",  # list value
            "\n  folder: Root/API",  # nested mapping value
        ],
        ids=["null", "list", "mapping"],
    )
    def test_non_string_target_is_rejected(
        self, tmp_path: Path, monkeypatch, value: str
    ):
        monkeypatch.chdir(tmp_path)
        _touch(tmp_path / "docs" / "auth.md")
        map_file = tmp_path / "map.yml"
        map_file.write_text(f"docs/auth.md:{value}\n", encoding="utf-8")

        with pytest.raises(FolderMapError, match="must map string source paths"):
            FolderMapLoader().load(map_file)

    def test_non_string_key_is_rejected(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        _touch(tmp_path / "docs" / "auth.md")
        map_file = tmp_path / "map.yml"
        map_file.write_text("123: Root/API\n", encoding="utf-8")

        with pytest.raises(FolderMapError, match="must map string source paths"):
            FolderMapLoader().load(map_file)

    def test_empty_document_is_rejected(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        map_file = tmp_path / "map.yml"
        map_file.write_text("", encoding="utf-8")

        with pytest.raises(FolderMapError, match="must be a flat object"):
            FolderMapLoader().load(map_file)

    def test_missing_source_is_rejected(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        map_file = tmp_path / "map.yml"
        map_file.write_text("docs/missing.md: Root/API\n", encoding="utf-8")

        with pytest.raises(FolderMapError, match="does not exist"):
            FolderMapLoader().load(map_file)

    def test_non_markdown_source_is_rejected(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        _touch(tmp_path / "docs" / "notes.txt")
        map_file = tmp_path / "map.yml"
        map_file.write_text("docs/notes.txt: Root/API\n", encoding="utf-8")

        with pytest.raises(FolderMapError, match=r"must be \.md or \.mdx"):
            FolderMapLoader().load(map_file)

    def test_duplicate_source_listed_twice_is_rejected(
        self, tmp_path: Path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        _touch(tmp_path / "docs" / "auth.md")
        map_file = tmp_path / "map.yml"
        # Two distinct keys that resolve to the same file (relative vs. absolute).
        absolute = (tmp_path / "docs" / "auth.md").resolve().as_posix()
        map_file.write_text(
            f"docs/auth.md: Root/API\n{absolute}: Root/Other\n",
            encoding="utf-8",
        )

        with pytest.raises(FolderMapError, match="listed twice"):
            FolderMapLoader().load(map_file)


class TestFolderMapLoaderJson:
    def test_loads_flat_json_map(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        _touch(tmp_path / "docs" / "auth.md")
        map_file = tmp_path / "map.json"
        map_file.write_text(
            '{"docs/auth.md": "Root Channel/API"}',
            encoding="utf-8",
        )

        folder_map = FolderMapLoader().load(map_file)

        assert folder_map.lookup((tmp_path / "docs" / "auth.md").resolve()) == (
            "Root Channel",
            "API",
        )

    def test_non_string_json_value_is_rejected(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        _touch(tmp_path / "docs" / "auth.md")
        map_file = tmp_path / "map.json"
        map_file.write_text('{"docs/auth.md": null}', encoding="utf-8")

        with pytest.raises(FolderMapError, match="must map string source paths"):
            FolderMapLoader().load(map_file)

    def test_rejects_duplicate_json_keys(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        _touch(tmp_path / "docs" / "auth.md")
        map_file = tmp_path / "map.json"
        map_file.write_text(
            '{"docs/auth.md": "Root/API", "docs/auth.md": "Root/Other"}',
            encoding="utf-8",
        )

        with pytest.raises(FolderMapError, match="duplicate key"):
            FolderMapLoader().load(map_file)

    def test_escaped_slash_needs_doubled_backslash_in_json(
        self, tmp_path: Path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        _touch(tmp_path / "docs" / "auth.md")
        map_file = tmp_path / "map.json"
        # JSON's own escaping already turns a single "\/" into "/"; writing
        # "\\/" in the JSON source yields the two characters "\" and "/" for
        # our own escaping to decode.
        map_file.write_text(
            r'{"docs/auth.md": "Root/API/Level with \\/ slash"}',
            encoding="utf-8",
        )

        folder_map = FolderMapLoader().load(map_file)

        assert folder_map.lookup((tmp_path / "docs" / "auth.md").resolve()) == (
            "Root",
            "API",
            "Level with / slash",
        )

    def test_bad_json_suffix_is_rejected(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        _touch(tmp_path / "docs" / "auth.md")
        map_file = tmp_path / "map.txt"
        map_file.write_text('{"docs/auth.md": "Root/API"}', encoding="utf-8")

        with pytest.raises(FolderMapError, match="Unsupported folder-map suffix"):
            FolderMapLoader().load(map_file)
