from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from slite_io.api import SliteApiClient
from slite_io.api.notes import check_body_size, normalize_title, split_path
from slite_io.documents import (
    DocumentRenderer,
    ReadOnlyHeader,
    SourceDocumentLoader,
    relative_source_path,
    utc_now_string,
)
from slite_io.errors import DocumentError, SelectionError, SliteError
from slite_io.folder_map import FolderMap
from slite_io.models import (
    ActionName,
    FolderAction,
    Note,
    SourceDocument,
    UploadAction,
    UploadFormat,
)
from slite_io.selection import FileSelector

log = logging.getLogger("slite_io")


@dataclass
class PlannedUpload:
    """One upload decision plus the formatted body that would be written."""

    source: str
    title: str
    action: ActionName
    folder: str = ""
    target_folder_segments: tuple[str, ...] | None = None
    parent_note_id: str | None = None
    note_id: str | None = None
    note_url: str | None = None
    body: str | None = None
    reason: str | None = None
    warnings: tuple[str, ...] = ()


@dataclass
class BatchPlan:
    """The result of planning a batch: note uploads plus folder resolutions."""

    uploads: list[PlannedUpload]
    folder_actions: list[FolderAction]


class UploadPlanner:
    """Resolve targets and turn source files into create/update/skip decisions."""

    def __init__(
        self,
        client: SliteApiClient,
        *,
        loader: SourceDocumentLoader | None = None,
        selector: FileSelector | None = None,
        renderer: DocumentRenderer | None = None,
        header: ReadOnlyHeader | None = None,
    ):
        """Store dependencies and allow lightweight test doubles."""
        self.client = client
        self.loader = loader or SourceDocumentLoader()
        self.selector = selector or FileSelector()
        self.header = header or ReadOnlyHeader()
        self.renderer = renderer or DocumentRenderer(self.header)

    def plan_single(
        self,
        source_file: Path,
        *,
        target_note: str,
        overwrite: bool,
        include_header: bool,
        header_edit_url: str | None,
        header_template: str | None = None,
        synced_at: str | None = None,
    ) -> list[PlannedUpload]:
        """Plan one explicit source file and target note path."""
        log.debug(
            "Planning single upload: source=%s target=%r overwrite=%s header=%s",
            source_file,
            target_note,
            overwrite,
            include_header,
        )
        parent, title = self.client.notes.resolve_parent_and_title(target_note)
        document = self.loader.load(source_file, title_override=title)
        existing = self.client.notes.find_child_optional(parent.id, title)
        action: ActionName
        if existing is None:
            action = "create"
        elif overwrite:
            action = "update"
        else:
            action = "skip"

        return [
            self._planned(
                document,
                action=action,
                parent_note_id=parent.id,
                existing=existing,
                include_header=include_header,
                header_edit_url=header_edit_url,
                header_template=header_template,
                synced_at=synced_at or utc_now_string(),
            )
        ]

    def plan_batch(
        self,
        *,
        target_folder: str | None = None,
        folder_map: FolderMap | None = None,
        create_parents: bool = False,
        apply: bool = False,
        includes: list[str] | None,
        excludes: list[str] | None,
        overwrite: bool,
        include_header: bool,
        header_edit_url: str | None,
        header_template: str | None = None,
        synced_at: str | None = None,
    ) -> BatchPlan:
        """Plan a batch from the current working directory.

        Without a folder map, every selected file goes flat under
        ``target_folder``, exactly as before. With a folder map, mapped files
        go to their mapped folder; unmapped files fall back to
        ``target_folder`` when given, or are skipped with a warning when not.
        Without ``--folder-map`` and without ``--create-parents``, this method
        is byte-for-byte the original flat batch: it still resolves the
        target folder with a single ``resolve_folder`` call.

        ``apply`` only changes how folder actions are worded: planning always
        dry-runs, so a folder that does not exist yet is reported as "would
        create" in preview and as "created" when the batch will write.
        """
        log.debug(
            "Planning batch upload: target=%r includes=%s excludes=%s "
            "overwrite=%s folder_map=%s create_parents=%s",
            target_folder,
            includes,
            excludes,
            overwrite,
            folder_map is not None,
            create_parents,
        )
        if target_folder is None and folder_map is None:
            raise SelectionError("Provide --target-folder, --folder-map, or both.")

        files = self.selector.select(
            includes=includes,
            excludes=excludes,
        )
        if not files:
            raise SelectionError("No Markdown/MDX files matched the selection.")

        use_ensure = folder_map is not None or create_parents
        selected = set(files)

        if folder_map is not None:
            for source in folder_map.entries:
                if source not in selected:
                    log.warning(
                        "Folder map entry for %s is not selected by the "
                        "include/exclude globs; it will not be uploaded.",
                        source,
                    )

        target_segments: tuple[str, ...] | None = None
        if target_folder is not None:
            target_segments = tuple(split_path(target_folder))

        assignments: dict[Path, tuple[str, ...]] = {}
        for path in files:
            mapped = folder_map.lookup(path) if folder_map is not None else None
            if mapped is not None:
                assignments[path] = mapped
                log.debug("Mapped %s -> %s", path, "/".join(mapped))
            elif target_segments is not None:
                assignments[path] = target_segments
            else:
                log.warning(
                    "No folder mapping or --target-folder for %s; skipping.", path
                )

        # Group by the key Slite matches on, keeping the first mapped spelling
        # for display. Two spellings of the same folder must share one group,
        # or duplicate-title detection would miss collisions between them.
        groups: dict[tuple[str, ...], list[Path]] = {}
        spellings: dict[tuple[str, ...], tuple[str, ...]] = {}
        for path in files:
            folder = assignments.get(path)
            if folder is None:
                continue
            key = tuple(normalize_title(segment) for segment in folder)
            spellings.setdefault(key, folder)
            groups.setdefault(key, []).append(path)

        synced_at = synced_at or utc_now_string()
        folder_actions: list[FolderAction] = []
        path_to_planned: dict[Path, PlannedUpload] = {}

        for key in sorted(groups):
            folder_segments = spellings[key]
            display = "/".join(folder_segments)
            if use_ensure:
                note, created = self.client.notes.ensure_folder(
                    folder_segments, create_parents=create_parents, dry_run=True
                )
            else:
                assert target_folder is not None
                note = self.client.notes.resolve_folder(target_folder)
                created = []

            if created:
                existing_by_title: dict[str, list[Note]] = {}
            else:
                children = self.client.notes.list_children(note.id)
                existing_by_title = {}
                for child in children:
                    existing_by_title.setdefault(
                        normalize_title(child.title), []
                    ).append(child)

            group_planned = self._plan_group(
                groups[key],
                note=note,
                existing_by_title=existing_by_title,
                folder_display=display,
                target_folder_segments=folder_segments if created else None,
                overwrite=overwrite,
                include_header=include_header,
                header_template=header_template,
                header_edit_url=header_edit_url,
                synced_at=synced_at,
            )

            if use_ensure:
                if created:
                    was_created = apply and any(
                        item.action == "create" for item in group_planned
                    )
                    verb = "created" if was_created else "would create"
                    folder_actions.append(
                        FolderAction(
                            path=display,
                            action="create",
                            reason=f"{verb}: " + ", ".join(created),
                        )
                    )
                else:
                    folder_actions.append(
                        FolderAction(
                            path=display, action="skip", reason="already exists"
                        )
                    )

            for file_path, item in zip(groups[key], group_planned, strict=True):
                path_to_planned[file_path] = item

        planned: list[PlannedUpload] = []
        for path in files:
            item = path_to_planned.get(path)
            if item is None:
                item = PlannedUpload(
                    source=path.as_posix(),
                    title=path.stem,
                    action="skip",
                    reason="no folder mapping and no --target-folder",
                )
            planned.append(item)

        return BatchPlan(uploads=planned, folder_actions=folder_actions)

    def _plan_group(
        self,
        files: list[Path],
        *,
        note: Note,
        existing_by_title: dict[str, list[Note]],
        folder_display: str,
        target_folder_segments: tuple[str, ...] | None,
        overwrite: bool,
        include_header: bool,
        header_edit_url: str | None,
        header_template: str | None,
        synced_at: str,
    ) -> list[PlannedUpload]:
        """Plan every selected file assigned to one resolved target folder."""
        documents: list[tuple[SourceDocument | None, PlannedUpload | None]] = []
        for path in files:
            try:
                document = self.loader.load(path)
            except DocumentError as exc:
                documents.append(
                    (
                        None,
                        PlannedUpload(
                            source=path.as_posix(),
                            title=path.stem,
                            action="fail",
                            folder=folder_display,
                            reason=str(exc),
                        ),
                    )
                )
                continue
            if document.draft:
                documents.append(
                    (
                        document,
                        PlannedUpload(
                            source=document.path.as_posix(),
                            title=document.title,
                            action="skip",
                            folder=folder_display,
                            reason="draft: true",
                            warnings=tuple(document.warnings),
                        ),
                    )
                )
                continue
            documents.append((document, None))

        title_counts: dict[str, int] = {}
        for document, explicit in documents:
            if explicit is not None:
                continue
            assert document is not None
            title_counts[normalize_title(document.title)] = (
                title_counts.get(normalize_title(document.title), 0) + 1
            )

        planned: list[PlannedUpload] = []
        for document, explicit in documents:
            if explicit is not None:
                planned.append(explicit)
                continue

            assert document is not None
            key = normalize_title(document.title)
            if title_counts[key] > 1:
                planned.append(
                    PlannedUpload(
                        source=document.path.as_posix(),
                        title=document.title,
                        action="fail",
                        folder=folder_display,
                        reason="duplicate title in this batch",
                        warnings=tuple(document.warnings),
                    )
                )
                continue

            matches = existing_by_title.get(key, [])
            if len(matches) > 1:
                planned.append(
                    PlannedUpload(
                        source=document.path.as_posix(),
                        title=document.title,
                        action="fail",
                        folder=folder_display,
                        reason="multiple existing Slite notes share this title",
                        warnings=tuple(document.warnings),
                    )
                )
                continue

            existing = matches[0] if matches else None
            if existing is None:
                action: ActionName = "create"
            elif overwrite:
                action = "update"
            else:
                action = "skip"

            planned.append(
                self._planned(
                    document,
                    action=action,
                    parent_note_id=note.id,
                    existing=existing,
                    include_header=include_header,
                    header_edit_url=header_edit_url,
                    header_template=header_template,
                    synced_at=synced_at,
                    folder=folder_display,
                    target_folder_segments=target_folder_segments,
                )
            )

        return planned

    def _planned(
        self,
        document: SourceDocument,
        *,
        action: ActionName,
        parent_note_id: str,
        existing: Note | None,
        include_header: bool,
        header_edit_url: str | None,
        header_template: str | None,
        synced_at: str,
        folder: str = "",
        target_folder_segments: tuple[str, ...] | None = None,
    ) -> PlannedUpload:
        """Build one plan item, including the rendered body payload."""
        log.debug(
            "Planned action %s for %r (%s)",
            action,
            document.title,
            document.path,
        )
        if action == "skip":
            return PlannedUpload(
                source=document.path.as_posix(),
                title=document.title,
                action=action,
                folder=folder,
                note_id=existing.id if existing else None,
                note_url=existing.url if existing else None,
                reason="already exists",
                warnings=tuple(document.warnings),
            )

        header = ReadOnlyHeader()
        edit_url = header.build_edit_url(
            template=header_edit_url,
            filename=relative_source_path(document.path),
            file_basename=document.path.stem,
        )
        body = DocumentRenderer(header).render(
            document,
            synced_at=synced_at,
            edit_url=edit_url,
            include_header=include_header,
            header_template=header_template,
        )
        try:
            check_body_size(body)
        except SliteError as exc:
            return PlannedUpload(
                source=document.path.as_posix(),
                title=document.title,
                action="fail",
                folder=folder,
                reason=str(exc),
                warnings=tuple(document.warnings),
            )

        reason = "overwriting existing note" if action == "update" else None
        return PlannedUpload(
            source=document.path.as_posix(),
            title=document.title,
            action=action,
            folder=folder,
            target_folder_segments=target_folder_segments,
            parent_note_id=parent_note_id,
            note_id=existing.id if existing else None,
            note_url=existing.url if existing else None,
            body=body,
            reason=reason,
            warnings=tuple(document.warnings),
        )


class UploadExecutor:
    """Apply planned uploads, or return them unchanged in preview mode."""

    def __init__(self, client: SliteApiClient):
        """Store the API client used for writes."""
        self.client = client

    def execute(
        self,
        planned: list[PlannedUpload],
        *,
        apply: bool,
        upload_format: UploadFormat = UploadFormat.markdown,
    ) -> list[UploadAction]:
        """Execute plans with the selected API content field."""
        log.debug(
            "Executing %d planned actions (apply=%s format=%s)",
            len(planned),
            apply,
            upload_format.value,
        )
        actions: list[UploadAction] = []
        for item in planned:
            if not apply or item.action in {"skip", "fail"}:
                log.debug("Not writing %r: action=%s", item.title, item.action)
                actions.append(self._to_action(item))
                continue
            try:
                if item.action == "create":
                    parent_note_id = item.parent_note_id
                    if item.target_folder_segments is not None:
                        # Only planned-created folders carry segments: their
                        # plan-time parent id is a dry-run placeholder.
                        folder_note, _ = self.client.notes.ensure_folder(
                            item.target_folder_segments,
                            create_parents=True,
                            dry_run=False,
                        )
                        parent_note_id = folder_note.id
                    assert parent_note_id is not None
                    note = self.client.notes.create_note(
                        parent_note_id=parent_note_id,
                        title=item.title,
                        body=item.body or "",
                        body_format=upload_format,
                    )
                elif item.action == "update":
                    assert item.note_id is not None
                    note = self.client.notes.update_note(
                        note_id=item.note_id,
                        title=item.title,
                        body=item.body or "",
                        body_format=upload_format,
                    )
                else:
                    actions.append(self._to_action(item))
                    continue
            except SliteError as exc:
                log.debug("Upload failed for %r: %s", item.title, exc)
                actions.append(
                    UploadAction(
                        source=item.source,
                        title=item.title,
                        action="fail",
                        folder=item.folder,
                        reason=str(exc),
                        warnings=item.warnings,
                    )
                )
                continue

            log.debug(
                "Completed %s for %r -> note %s",
                item.action,
                item.title,
                note.id,
            )
            actions.append(
                UploadAction(
                    source=item.source,
                    title=item.title,
                    action=item.action,
                    folder=item.folder,
                    note_id=note.id,
                    url=note.url,
                    reason=item.reason,
                    warnings=item.warnings,
                )
            )

        return actions

    @staticmethod
    def _to_action(item: PlannedUpload) -> UploadAction:
        """Convert a plan item to a non-writing result action."""
        return UploadAction(
            source=item.source,
            title=item.title,
            action=item.action,
            folder=item.folder,
            note_id=item.note_id,
            url=item.note_url,
            reason=item.reason,
            warnings=item.warnings,
        )
