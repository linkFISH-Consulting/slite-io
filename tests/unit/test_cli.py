"""CLI smoke tests and API key resolution tests."""

import logging
from pathlib import Path
from unittest.mock import Mock

from typer.testing import CliRunner

import slite_io.cli as cli_module
from slite_io.cli import app
from slite_io.cli.utils import ApiKeyResolver
from slite_io.errors import NoteNotFoundError
from slite_io.models import Note

runner = CliRunner()


class TestCli:
    def test_version_option(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("SLITE_API_KEY", raising=False)
        monkeypatch.delenv("SLITE_API_KEY_FILE", raising=False)

        result = runner.invoke(app, ["--version"])

        assert result.exit_code == 0
        assert "slite-io version" in result.output

    def test_verbose_option_enables_debug_logging(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "auth.md").write_text("# Auth\n", encoding="utf-8")
        logger = logging.getLogger("slite_io")
        previous_level = logger.level
        try:
            result = runner.invoke(
                app,
                ["-v", "validate", "--include-files", "auth.md"],
            )
            assert result.exit_code == 0
            assert logger.level == logging.DEBUG
        finally:
            logger.setLevel(previous_level)

    def test_upload_format_choices_are_exposed(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("SLITE_API_KEY", raising=False)
        monkeypatch.delenv("SLITE_API_KEY_FILE", raising=False)

        result = runner.invoke(app, ["upload-single", "--help"])

        assert result.exit_code == 0
        assert "markdown" in result.output
        assert "sliteml" in result.output

    def test_header_template_option_is_exposed(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("SLITE_API_KEY", raising=False)
        monkeypatch.delenv("SLITE_API_KEY_FILE", raising=False)

        result = runner.invoke(app, ["upload-single", "--help"])

        assert result.exit_code == 0
        assert "Full header" in result.output
        assert "{synced_at}" in result.output

    def test_validate_offline(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        docs = tmp_path / "docs"
        docs.mkdir()
        (docs / "auth.md").write_text("# Auth\n\nBody\n", encoding="utf-8")

        result = runner.invoke(
            app,
            [
                "validate",
                "--include-files",
                "docs/**/*.md",
            ],
        )

        assert result.exit_code == 0
        assert "Validation summary" in result.output
        assert "valid" in result.output
        assert "Counts: valid=1" in result.output


class TestUploadBatchCli:
    def _fake_client(self):
        client = Mock()
        client.notes.resolve_folder.return_value = Note(
            id="folder-1", title="Folder", parent_note_id="root"
        )
        client.notes.list_children.return_value = []
        client.notes.ensure_folder.return_value = (
            Note(id="folder-1", title="Folder", parent_note_id="root"),
            [],
        )
        return client

    def test_flat_batch_regression_without_folder_map(
        self, tmp_path: Path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        docs = tmp_path / "docs"
        docs.mkdir()
        (docs / "auth.md").write_text(
            "---\ntitle: Authentication\n---\n\nBody\n", encoding="utf-8"
        )
        client = self._fake_client()
        monkeypatch.setattr(cli_module, "_client", lambda ctx: client)

        result = runner.invoke(
            app,
            [
                "upload-batch",
                "--target-folder",
                "Root/Folder",
                "--include-files",
                "docs/**/*.md",
            ],
        )

        assert result.exit_code == 0, result.output
        client.notes.resolve_folder.assert_called_once_with("Root/Folder")
        client.notes.ensure_folder.assert_not_called()
        assert "Upload summary" in result.output
        assert "Folder actions" not in result.output

    def test_neither_target_folder_nor_folder_map_fails_with_usage_error(
        self, tmp_path: Path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "auth.md").write_text("# Auth\n", encoding="utf-8")
        client = self._fake_client()
        monkeypatch.setattr(cli_module, "_client", lambda ctx: client)

        result = runner.invoke(
            app,
            ["upload-batch", "--include-files", "auth.md"],
        )

        assert result.exit_code == 2
        assert "Provide --target-folder, --folder-map, or both." in result.output

    def test_malformed_folder_map_is_a_usage_error(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        docs = tmp_path / "docs"
        docs.mkdir()
        (docs / "auth.md").write_text("# Auth\n", encoding="utf-8")
        map_file = tmp_path / "map.yml"
        map_file.write_text("docs/auth.md: Root//API\n", encoding="utf-8")
        client = self._fake_client()
        monkeypatch.setattr(cli_module, "_client", lambda ctx: client)

        result = runner.invoke(
            app,
            [
                "upload-batch",
                "--folder-map",
                str(map_file),
                "--include-files",
                "docs/**/*.md",
            ],
        )

        assert result.exit_code == 2
        assert "empty segment" in result.output

    def test_runtime_slite_error_still_exits_one(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        docs = tmp_path / "docs"
        docs.mkdir()
        source = docs / "auth.md"
        source.write_text("# Auth\n", encoding="utf-8")
        map_file = tmp_path / "map.yml"
        map_file.write_text(f"{source.as_posix()}: Root/API\n", encoding="utf-8")
        client = self._fake_client()
        client.notes.ensure_folder.side_effect = NoteNotFoundError(
            "Slite root channel not found: 'Root'"
        )
        monkeypatch.setattr(cli_module, "_client", lambda ctx: client)

        result = runner.invoke(
            app,
            [
                "upload-batch",
                "--folder-map",
                str(map_file),
                "--include-files",
                "docs/**/*.md",
            ],
        )

        assert result.exit_code == 1
        assert "Slite root channel not found" in result.output

    def test_folder_map_routes_files_to_mapped_folders(
        self, tmp_path: Path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        docs = tmp_path / "docs"
        docs.mkdir()
        source = docs / "auth.md"
        source.write_text("---\ntitle: Authentication\n---\n\nBody\n", encoding="utf-8")
        map_file = tmp_path / "map.yml"
        map_file.write_text(f"{source.as_posix()}: Root/API\n", encoding="utf-8")
        client = self._fake_client()
        client.notes.ensure_folder.return_value = (
            Note(id="api-1", title="API", parent_note_id="root"),
            [],
        )
        monkeypatch.setattr(cli_module, "_client", lambda ctx: client)

        result = runner.invoke(
            app,
            [
                "upload-batch",
                "--folder-map",
                str(map_file),
                "--include-files",
                "docs/**/*.md",
            ],
        )

        assert result.exit_code == 0, result.output
        client.notes.ensure_folder.assert_called_once_with(
            ("Root", "API"), create_parents=False, dry_run=True
        )
        assert "Root/API" in result.output

    def test_create_parents_creates_missing_folder_on_apply(
        self, tmp_path: Path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        docs = tmp_path / "docs"
        docs.mkdir()
        source = docs / "auth.md"
        source.write_text("---\ntitle: Authentication\n---\n\nBody\n", encoding="utf-8")
        map_file = tmp_path / "map.yml"
        map_file.write_text(f"{source.as_posix()}: Root/New\n", encoding="utf-8")
        client = self._fake_client()
        client.notes.ensure_folder.side_effect = [
            (
                Note(id="(pending) Root/New", title="New", parent_note_id="root"),
                ["New"],
            ),
            (Note(id="new-1", title="New", parent_note_id="root"), ["New"]),
        ]
        client.notes.create_note.return_value = Note(
            id="note-1", title="Authentication", parent_note_id="new-1"
        )
        monkeypatch.setattr(cli_module, "_client", lambda ctx: client)

        result = runner.invoke(
            app,
            [
                "upload-batch",
                "--folder-map",
                str(map_file),
                "--create-parents",
                "--include-files",
                "docs/**/*.md",
                "--apply",
            ],
        )

        assert result.exit_code == 0, result.output
        client.notes.create_note.assert_called_once()
        assert client.notes.create_note.call_args.kwargs["parent_note_id"] == "new-1"
        assert "created: New" in result.output


class TestApiKeyResolver:
    def test_cli_wins(self, monkeypatch):
        monkeypatch.setenv("SLITE_API_KEY", "env-key")

        assert ApiKeyResolver().resolve("cli-key") == "cli-key"

    def test_environment_wins_over_file(self, monkeypatch, tmp_path: Path):
        key_file = tmp_path / "key"
        key_file.write_text("file-key", encoding="utf-8")
        monkeypatch.setenv("SLITE_API_KEY", "env-key")
        monkeypatch.setenv("SLITE_API_KEY_FILE", str(key_file))

        assert ApiKeyResolver().resolve(None) == "env-key"

    def test_file_is_used_as_fallback(self, monkeypatch, tmp_path: Path):
        key_file = tmp_path / "key"
        key_file.write_text("file-key", encoding="utf-8")
        monkeypatch.delenv("SLITE_API_KEY", raising=False)
        monkeypatch.setenv("SLITE_API_KEY_FILE", str(key_file))

        assert ApiKeyResolver().resolve(None) == "file-key"
