"""Upload planning and execution tests."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from slite_io.errors import NoteNotFoundError, SelectionError
from slite_io.folder_map import FolderMap
from slite_io.models import FolderAction, Note, UploadFormat
from slite_io.upload import UploadExecutor, UploadPlanner


@pytest.fixture(autouse=True)
def _chdir_to_tmp(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)


def _doc(tmp_path: Path, name: str, title: str) -> Path:
    path = tmp_path / "docs" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntitle: {title}\n---\n\n# {title}\n\nBody\n",
        encoding="utf-8",
    )
    return path


class TestUploadPlanner:
    def test_single_creates_when_missing(self, tmp_path: Path):
        client = Mock()
        client.notes.resolve_parent_and_title.return_value = (
            Note(id="folder-1", title="Folder", parent_note_id="root"),
            "Authentication",
        )
        client.notes.find_child_optional.return_value = None
        source = _doc(tmp_path, "auth.md", "Source title")

        planned = UploadPlanner(client).plan_single(
            source,
            target_note="Root/Folder/Authentication",
            overwrite=False,
            include_header=True,
            header_edit_url="https://git.example.com/org/docs/edit/main/{filename}",
        )

        assert planned[0].action == "create"
        assert planned[0].title == "Authentication"
        assert "Read-only mirror" in (planned[0].body or "")
        assert planned[0].source == source.resolve().as_posix()
        assert "edit/main/docs/auth.md" in (planned[0].body or "")

    def test_single_uses_custom_header_template(self, tmp_path: Path):
        client = Mock()
        client.notes.resolve_parent_and_title.return_value = (
            Note(id="folder-1", title="Folder", parent_note_id="root"),
            "Authentication",
        )
        client.notes.find_child_optional.return_value = None
        source = _doc(tmp_path, "auth.md", "Authentication")

        planned = UploadPlanner(client).plan_single(
            source,
            target_note="Root/Folder/Authentication",
            overwrite=False,
            include_header=True,
            header_edit_url="https://git.example.com/edit/{filename}",
            header_template=("> Spiegelung: {filename}\n> Bearbeiten: {edit_url}"),
        )

        body = planned[0].body or ""
        assert body.startswith("> Spiegelung: docs/auth.md")
        assert "https://git.example.com/edit/docs/auth.md" in body

    def test_single_header_uses_relative_source_path(self, tmp_path: Path):
        client = Mock()
        client.notes.resolve_parent_and_title.return_value = (
            Note(id="folder-1", title="Folder", parent_note_id="root"),
            "Authentication",
        )
        client.notes.find_child_optional.return_value = None
        source = _doc(tmp_path, "auth.md", "Authentication")

        planned = UploadPlanner(client).plan_single(
            source,
            target_note="Root/Folder/Authentication",
            overwrite=False,
            include_header=True,
            header_edit_url=None,
        )

        body = planned[0].body or ""
        assert "Source: `docs/auth.md`" in body
        assert str(tmp_path) not in body

    def test_single_skips_existing_without_overwrite(self, tmp_path: Path):
        client = Mock()
        client.notes.resolve_parent_and_title.return_value = (
            Note(id="folder-1", title="Folder", parent_note_id="root"),
            "Authentication",
        )
        client.notes.find_child_optional.return_value = Note(
            id="note-1", title="Authentication", parent_note_id="folder-1"
        )
        source = _doc(tmp_path, "auth.md", "Authentication")

        planned = UploadPlanner(client).plan_single(
            source,
            target_note="Root/Folder/Authentication",
            overwrite=False,
            include_header=True,
            header_edit_url=None,
        )

        assert planned[0].action == "skip"
        assert planned[0].note_id == "note-1"

    def test_single_updates_existing_with_overwrite(self, tmp_path: Path):
        client = Mock()
        client.notes.resolve_parent_and_title.return_value = (
            Note(id="folder-1", title="Folder", parent_note_id="root"),
            "Authentication",
        )
        client.notes.find_child_optional.return_value = Note(
            id="note-1", title="Authentication", parent_note_id="folder-1"
        )
        source = _doc(tmp_path, "auth.md", "Authentication")

        planned = UploadPlanner(client).plan_single(
            source,
            target_note="Root/Folder/Authentication",
            overwrite=True,
            include_header=True,
            header_edit_url=None,
        )

        assert planned[0].action == "update"
        assert planned[0].note_id == "note-1"
        assert planned[0].reason == "overwriting existing note"

    def test_batch_marks_duplicate_titles_as_failed(self, tmp_path: Path):
        client = Mock()
        client.notes.resolve_folder.return_value = Note(
            id="folder-1", title="Folder", parent_note_id="root"
        )
        client.notes.list_children.return_value = []
        _doc(tmp_path, "one.md", "Same")
        _doc(tmp_path, "two.md", "Same")

        planned = (
            UploadPlanner(client)
            .plan_batch(
                target_folder="Root/Folder",
                includes=None,
                excludes=None,
                overwrite=False,
                include_header=True,
                header_edit_url=None,
            )
            .uploads
        )

        assert [item.action for item in planned] == ["fail", "fail"]
        assert all("duplicate title" in (item.reason or "") for item in planned)

    def test_batch_skips_drafts(self, tmp_path: Path):
        client = Mock()
        client.notes.resolve_folder.return_value = Note(
            id="folder-1", title="Folder", parent_note_id="root"
        )
        client.notes.list_children.return_value = []
        path = tmp_path / "docs" / "draft.md"
        path.parent.mkdir(parents=True)
        path.write_text(
            "---\ntitle: Draft\ndraft: true\n---\n\nBody\n",
            encoding="utf-8",
        )

        planned = (
            UploadPlanner(client)
            .plan_batch(
                target_folder="Root/Folder",
                includes=None,
                excludes=None,
                overwrite=False,
                include_header=True,
                header_edit_url=None,
            )
            .uploads
        )

        assert planned[0].action == "skip"
        assert planned[0].reason == "draft: true"


class TestUploadExecutor:
    def test_preview_does_not_write(self, tmp_path: Path):
        client = Mock()
        client.notes.resolve_parent_and_title.return_value = (
            Note(id="folder-1", title="Folder", parent_note_id="root"),
            "Authentication",
        )
        client.notes.find_child_optional.return_value = None
        source = _doc(tmp_path, "auth.md", "Authentication")
        planned = UploadPlanner(client).plan_single(
            source,
            target_note="Root/Folder/Authentication",
            overwrite=False,
            include_header=True,
            header_edit_url=None,
        )

        actions = UploadExecutor(client).execute(planned, apply=False)

        assert actions[0].action == "create"
        client.notes.create_note.assert_not_called()

    def test_apply_creates_note(self, tmp_path: Path):
        client = Mock()
        client.notes.resolve_parent_and_title.return_value = (
            Note(id="folder-1", title="Folder", parent_note_id="root"),
            "Authentication",
        )
        client.notes.find_child_optional.return_value = None
        client.notes.create_note.return_value = Note(
            id="note-1",
            title="Authentication",
            parent_note_id="folder-1",
            url="https://slite.example/note-1",
        )
        source = _doc(tmp_path, "auth.md", "Authentication")
        planned = UploadPlanner(client).plan_single(
            source,
            target_note="Root/Folder/Authentication",
            overwrite=False,
            include_header=True,
            header_edit_url=None,
        )

        actions = UploadExecutor(client).execute(
            planned,
            apply=True,
            upload_format=UploadFormat.sliteml,
        )

        assert actions[0].action == "create"
        assert actions[0].note_id == "note-1"
        client.notes.create_note.assert_called_once()
        assert (
            client.notes.create_note.call_args.kwargs["body_format"]
            == UploadFormat.sliteml
        )


class TestFolderMapPlanning:
    def test_mapped_file_goes_to_its_mapped_folder(self, tmp_path: Path):
        client = Mock()

        def ensure_folder(path, *, create_parents, dry_run=False):
            assert path == ("Root", "API")
            return Note(id="api-1", title="API", parent_note_id="root"), []

        client.notes.ensure_folder.side_effect = ensure_folder
        client.notes.list_children.return_value = []
        source = _doc(tmp_path, "auth.md", "Authentication")
        folder_map = FolderMap(entries={source.resolve(): ("Root", "API")})

        plan = UploadPlanner(client).plan_batch(
            target_folder=None,
            folder_map=folder_map,
            create_parents=False,
            includes=["docs/**/*.md"],
            excludes=None,
            overwrite=False,
            include_header=True,
            header_edit_url=None,
        )

        assert [item.action for item in plan.uploads] == ["create"]
        assert plan.uploads[0].folder == "Root/API"
        assert plan.uploads[0].parent_note_id == "api-1"
        assert plan.folder_actions == [
            FolderAction(path="Root/API", action="skip", reason="already exists")
        ]

        # An existing folder is resolved once while planning; writing reuses the
        # planned parent id instead of re-resolving the folder.
        client.notes.create_note.return_value = Note(
            id="note-1", title="Authentication", parent_note_id="api-1"
        )
        actions = UploadExecutor(client).execute(plan.uploads, apply=True)

        assert actions[0].action == "create"
        assert client.notes.create_note.call_args.kwargs["parent_note_id"] == "api-1"
        assert client.notes.ensure_folder.call_count == 1

    def test_unmapped_file_falls_back_to_target_folder(self, tmp_path: Path):
        client = Mock()
        client.notes.ensure_folder.return_value = (
            Note(id="flat-1", title="Flat", parent_note_id="root"),
            [],
        )
        client.notes.list_children.return_value = []
        mapped_source = _doc(tmp_path, "auth.md", "Authentication")
        unmapped_source = _doc(tmp_path, "intro.md", "Intro")
        folder_map = FolderMap(entries={mapped_source.resolve(): ("Root", "API")})
        client.notes.ensure_folder.side_effect = [
            (Note(id="api-1", title="API", parent_note_id="root"), []),
            (Note(id="flat-1", title="Flat", parent_note_id="root"), []),
        ]

        plan = UploadPlanner(client).plan_batch(
            target_folder="Root/Flat",
            folder_map=folder_map,
            create_parents=False,
            includes=["docs/**/*.md"],
            excludes=None,
            overwrite=False,
            include_header=True,
            header_edit_url=None,
        )

        by_source = {item.source: item for item in plan.uploads}
        assert by_source[mapped_source.resolve().as_posix()].folder == "Root/API"
        assert by_source[unmapped_source.resolve().as_posix()].folder == "Root/Flat"
        assert all(item.action == "create" for item in plan.uploads)

    def test_unmapped_file_without_target_folder_is_skipped_with_warning(
        self, tmp_path: Path, caplog
    ):
        client = Mock()
        client.notes.ensure_folder.return_value = (
            Note(id="api-1", title="API", parent_note_id="root"),
            [],
        )
        client.notes.list_children.return_value = []
        mapped_source = _doc(tmp_path, "auth.md", "Authentication")
        orphan_source = _doc(tmp_path, "orphan.md", "Orphan")
        folder_map = FolderMap(entries={mapped_source.resolve(): ("Root", "API")})

        with caplog.at_level("WARNING", logger="slite_io"):
            plan = UploadPlanner(client).plan_batch(
                target_folder=None,
                folder_map=folder_map,
                create_parents=False,
                includes=["docs/**/*.md"],
                excludes=None,
                overwrite=False,
                include_header=True,
                header_edit_url=None,
            )

        by_source = {item.source: item for item in plan.uploads}
        orphan_item = by_source[orphan_source.resolve().as_posix()]
        assert orphan_item.action == "skip"
        assert "no --target-folder" in (orphan_item.reason or "")
        assert any(
            "No folder mapping or --target-folder" in record.message
            for record in caplog.records
        )

    def test_mapped_file_not_selected_logs_warning_and_is_not_uploaded(
        self, tmp_path: Path, caplog
    ):
        client = Mock()
        client.notes.ensure_folder.return_value = (
            Note(id="api-1", title="API", parent_note_id="root"),
            [],
        )
        client.notes.list_children.return_value = []
        selected_source = _doc(tmp_path, "auth.md", "Authentication")
        excluded_source = _doc(tmp_path, "drafts" + "/skip.md", "Skip")
        folder_map = FolderMap(
            entries={
                selected_source.resolve(): ("Root", "API"),
                excluded_source.resolve(): ("Root", "Drafts"),
            }
        )

        with caplog.at_level("WARNING", logger="slite_io"):
            plan = UploadPlanner(client).plan_batch(
                target_folder=None,
                folder_map=folder_map,
                create_parents=False,
                includes=["docs/**/*.md"],
                excludes=["docs/drafts/**"],
                overwrite=False,
                include_header=True,
                header_edit_url=None,
            )

        sources = {item.source for item in plan.uploads}
        assert excluded_source.resolve().as_posix() not in sources
        assert any(
            "is not selected by the include/exclude globs" in record.message
            for record in caplog.records
        )

    def test_preview_reports_missing_folder_as_create_without_writing(
        self, tmp_path: Path
    ):
        client = Mock()
        client.notes.ensure_folder.return_value = (
            Note(id="(pending) Root/New", title="New", parent_note_id="root"),
            ["New"],
        )
        source = _doc(tmp_path, "auth.md", "Authentication")
        folder_map = FolderMap(entries={source.resolve(): ("Root", "New")})

        plan = UploadPlanner(client).plan_batch(
            target_folder=None,
            folder_map=folder_map,
            create_parents=True,
            includes=["docs/**/*.md"],
            excludes=None,
            overwrite=False,
            include_header=True,
            header_edit_url=None,
        )

        assert plan.folder_actions == [
            FolderAction(path="Root/New", action="create", reason="would create: New")
        ]
        client.notes.list_children.assert_not_called()
        assert plan.uploads[0].action == "create"

        actions = UploadExecutor(client).execute(plan.uploads, apply=False)

        assert actions[0].action == "create"
        client.notes.create_note.assert_not_called()

    def test_apply_with_nothing_to_write_still_says_would_create(self, tmp_path: Path):
        client = Mock()
        client.notes.ensure_folder.return_value = (
            Note(id="(pending) Root/New", title="New", parent_note_id="root"),
            ["New"],
        )
        source = tmp_path / "docs" / "draft.md"
        source.parent.mkdir(parents=True)
        source.write_text(
            "---\ntitle: Draft\ndraft: true\n---\n\nBody\n",
            encoding="utf-8",
        )
        folder_map = FolderMap(entries={source.resolve(): ("Root", "New")})

        plan = UploadPlanner(client).plan_batch(
            target_folder=None,
            folder_map=folder_map,
            create_parents=True,
            apply=True,
            includes=["docs/**/*.md"],
            excludes=None,
            overwrite=False,
            include_header=True,
            header_edit_url=None,
        )

        assert plan.uploads[0].action == "skip"
        assert plan.folder_actions == [
            FolderAction(path="Root/New", action="create", reason="would create: New")
        ]

    def test_missing_folder_without_create_parents_still_raises(self, tmp_path: Path):
        client = Mock()
        client.notes.ensure_folder.side_effect = NoteNotFoundError(
            "Slite note not found: 'New' under 'Root'"
        )
        source = _doc(tmp_path, "auth.md", "Authentication")
        folder_map = FolderMap(entries={source.resolve(): ("Root", "New")})

        with pytest.raises(NoteNotFoundError):
            UploadPlanner(client).plan_batch(
                target_folder=None,
                folder_map=folder_map,
                create_parents=False,
                includes=["docs/**/*.md"],
                excludes=None,
                overwrite=False,
                include_header=True,
                header_edit_url=None,
            )

    def test_duplicate_titles_across_folders_are_allowed(self, tmp_path: Path):
        client = Mock()
        client.notes.ensure_folder.side_effect = [
            (Note(id="a-1", title="A", parent_note_id="root"), []),
            (Note(id="b-1", title="B", parent_note_id="root"), []),
        ]
        client.notes.list_children.return_value = []
        one = _doc(tmp_path, "a/one.md", "Same")
        two = _doc(tmp_path, "b/two.md", "Same")
        folder_map = FolderMap(
            entries={one.resolve(): ("Root", "A"), two.resolve(): ("Root", "B")}
        )

        plan = UploadPlanner(client).plan_batch(
            target_folder=None,
            folder_map=folder_map,
            create_parents=False,
            includes=["docs/**/*.md"],
            excludes=None,
            overwrite=False,
            include_header=True,
            header_edit_url=None,
        )

        assert [item.action for item in plan.uploads] == ["create", "create"]

    def test_folder_spellings_matching_slite_resolve_to_one_group(self, tmp_path: Path):
        client = Mock()
        client.notes.ensure_folder.return_value = (
            Note(id="api-1", title="API", parent_note_id="root"),
            [],
        )
        client.notes.list_children.return_value = []
        one = _doc(tmp_path, "a/one.md", "Same")
        two = _doc(tmp_path, "a/two.md", "Same")
        folder_map = FolderMap(
            entries={one.resolve(): ("Root", "API"), two.resolve(): ("root", "api")}
        )

        plan = UploadPlanner(client).plan_batch(
            target_folder=None,
            folder_map=folder_map,
            create_parents=False,
            includes=["docs/**/*.md"],
            excludes=None,
            overwrite=False,
            include_header=True,
            header_edit_url=None,
        )

        assert [item.action for item in plan.uploads] == ["fail", "fail"]
        assert client.notes.ensure_folder.call_count == 1
        assert plan.folder_actions == [
            FolderAction(path="Root/API", action="skip", reason="already exists")
        ]

    def test_duplicate_titles_in_same_mapped_folder_fail(self, tmp_path: Path):
        client = Mock()
        client.notes.ensure_folder.return_value = (
            Note(id="a-1", title="A", parent_note_id="root"),
            [],
        )
        client.notes.list_children.return_value = []
        one = _doc(tmp_path, "a/one.md", "Same")
        two = _doc(tmp_path, "a/two.md", "Same")
        folder_map = FolderMap(
            entries={one.resolve(): ("Root", "A"), two.resolve(): ("Root", "A")}
        )

        plan = UploadPlanner(client).plan_batch(
            target_folder=None,
            folder_map=folder_map,
            create_parents=False,
            includes=["docs/**/*.md"],
            excludes=None,
            overwrite=False,
            include_header=True,
            header_edit_url=None,
        )

        assert [item.action for item in plan.uploads] == ["fail", "fail"]
        assert all("duplicate title" in (item.reason or "") for item in plan.uploads)

    def test_neither_target_folder_nor_folder_map_is_a_usage_error(
        self, tmp_path: Path
    ):
        client = Mock()
        _doc(tmp_path, "auth.md", "Authentication")

        with pytest.raises(SelectionError):
            UploadPlanner(client).plan_batch(
                target_folder=None,
                folder_map=None,
                create_parents=False,
                includes=["docs/**/*.md"],
                excludes=None,
                overwrite=False,
                include_header=True,
                header_edit_url=None,
            )

    def test_apply_creates_real_folder_for_mapped_file(self, tmp_path: Path):
        client = Mock()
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
        source = _doc(tmp_path, "auth.md", "Authentication")
        folder_map = FolderMap(entries={source.resolve(): ("Root", "New")})

        plan = UploadPlanner(client).plan_batch(
            target_folder=None,
            folder_map=folder_map,
            create_parents=True,
            apply=True,
            includes=["docs/**/*.md"],
            excludes=None,
            overwrite=False,
            include_header=True,
            header_edit_url=None,
        )

        assert plan.folder_actions == [
            FolderAction(path="Root/New", action="create", reason="created: New")
        ]

        actions = UploadExecutor(client).execute(plan.uploads, apply=True)

        assert actions[0].action == "create"
        assert client.notes.create_note.call_args.kwargs["parent_note_id"] == "new-1"
        # The second call creates the folder for real at write time.
        assert client.notes.ensure_folder.call_args_list[1].kwargs == {
            "create_parents": True,
            "dry_run": False,
        }
