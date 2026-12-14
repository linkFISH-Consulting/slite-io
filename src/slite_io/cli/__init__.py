from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table
from rich.text import Text

from slite_io.api import DEFAULT_API_URL, SliteApiClient
from slite_io.documents import SourceDocumentLoader
from slite_io.errors import DocumentError, SliteIOError, UsageError
from slite_io.folder_map import FolderMapLoader
from slite_io.logger import console_width, setup_logging_handler
from slite_io.models import UploadAction, UploadFormat, UploadResult
from slite_io.selection import FileSelector
from slite_io.upload import UploadExecutor, UploadPlanner
from slite_io.utils import get_version

from .utils import ApiKeyResolver, catch_exception

load_dotenv()

log = logging.getLogger("slite_io")

app = typer.Typer(
    no_args_is_help=True,
    pretty_exceptions_show_locals=False,
    add_completion=False,
)


@dataclass
class CliState:
    """Options needed to create the Slite client on first use."""

    api_key: str | None
    base_url: str
    client: SliteApiClient | None = None


class SliteContext(typer.Context):
    """Typed Typer context carrying the lazy CLI state."""

    obj: CliState | None


def _version_callback(value: bool) -> None:
    """Print the version for the eager --version option."""
    if value:
        typer.echo(f"slite-io version {get_version()}")
        raise typer.Exit()


@app.callback()
def main(
    ctx: typer.Context,
    api_key: Annotated[
        str | None,
        typer.Option(
            help="Slite API key. Prefer SLITE_API_KEY or SLITE_API_KEY_FILE.",
            hide_input=True,
            envvar="SLITE_API_KEY",
        ),
    ] = None,
    base_url: Annotated[
        str,
        typer.Option(help="Slite API base URL.", envvar="SLITE_API_URL"),
    ] = DEFAULT_API_URL,
    verbose: Annotated[
        int,
        typer.Option(
            "--verbose",
            "-v",
            count=True,
            help="Increase verbosity (-v, -vv, -vvv).",
        ),
    ] = 0,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            help="Show version and exit.",
            callback=_version_callback,
            is_eager=True,
        ),
    ] = False,
) -> None:
    """Mirror Markdown/MDX documentation into Slite notes."""
    setup_logging_handler(verbose)
    if version:
        return
    ctx.obj = CliState(api_key=api_key, base_url=base_url)


def _client(ctx: typer.Context) -> SliteApiClient:
    """Return the initialized Slite client or fail clearly."""
    state = ctx.obj
    if not isinstance(state, CliState):
        raise SliteIOError("CLI context is not initialized.")
    if state.client is None:
        key = ApiKeyResolver().resolve(state.api_key)
        state.client = SliteApiClient.from_api_key(key, state.base_url)
    return state.client


def _highlight_last(path: str) -> Text:
    """Render a path in gray with its final element highlighted."""
    text = Text(style="grey62")
    if not path or path == "-":
        text.append("-")
        return text
    parent, _, final = path.rstrip("/").rpartition("/")
    if parent:
        text.append(f"{parent}/")
    text.append(final, style="bold white")
    return text


def _print_result(result: UploadResult) -> None:
    """Print an aligned summary table for all actions."""
    title = "Validation summary" if result.command == "validate" else "Upload summary"

    if result.folder_actions:
        folder_table = Table(title="Folder actions", show_lines=True)
        folder_table.add_column("Action", no_wrap=True)
        folder_table.add_column("Folder", overflow="fold")
        folder_styles = {"create": "green", "skip": "yellow"}
        for folder_action in result.folder_actions:
            folder_table.add_row(
                Text(
                    folder_action.action,
                    style=folder_styles.get(folder_action.action, "white"),
                ),
                Text(f"{folder_action.path} — {folder_action.reason or '-'}"),
            )
        Console(width=console_width()).print(folder_table)

    table = Table(title=title, show_lines=True)
    table.add_column("Action", no_wrap=True)
    table.add_column("Note", overflow="fold")

    styles = {
        "create": "green",
        "update": "cyan",
        "skip": "yellow",
        "fail": "red",
        "valid": "green",
    }

    for action in result.actions:
        details = [action.reason] if action.reason else []
        details.extend(f"warning: {warning}" for warning in action.warnings)
        if result.command == "upload-batch":
            folder = action.folder or result.target
            slite_path = f"{folder.rstrip('/')}/{action.title}"
        elif result.command == "upload-single":
            slite_path = result.target
        else:
            slite_path = "-"

        note = Table.grid(padding=(0, 2))
        note.add_column(no_wrap=True)
        note.add_column(overflow="fold")
        note.add_row(Text("Source", style="grey62"), _highlight_last(action.source))
        note.add_row(Text("Slite", style="grey62"), _highlight_last(slite_path))
        note.add_row(
            Text("URL", style="grey62"),
            Text(action.url or action.note_id or "-", style="grey62"),
        )
        note.add_row(
            Text("Details", style="grey62"),
            Text("\n".join(details) or "-", style="grey62"),
        )

        table.add_row(
            Text(action.action, style=styles.get(action.action, "white")),
            note,
        )

    console = Console(width=console_width())
    console.print(table)

    summary = result.summary()
    log.info(
        "Counts: %s",
        ", ".join(f"{key}={value}" for key, value in summary.items() if value),
    )
    if result.command.startswith("upload-") and not result.apply:
        log.info("Preview only; rerun with --apply to write.")


@app.command("upload-single")
@catch_exception(exception=SliteIOError, exit_code=1)
def upload_single(
    ctx: typer.Context,
    source_file: Annotated[
        Path,
        typer.Argument(
            exists=True,
            file_okay=True,
            dir_okay=False,
            readable=True,
            resolve_path=True,
            help="Markdown/MDX file to upload.",
        ),
    ],
    target_note: Annotated[
        str,
        typer.Option(
            help=(
                "Absolute root-channel path, e.g. "
                '"My private channel/Level 1/Level 2/Auth".'
            )
        ),
    ],
    apply: Annotated[
        bool,
        typer.Option("--apply", help="Write to Slite. Without this, preview only."),
    ] = False,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite/--no-overwrite",
            help="Update an existing note. Default: skip it.",
        ),
    ] = False,
    upload_format: Annotated[
        UploadFormat,
        typer.Option(
            "--upload-format",
            help="Slite API content field: markdown or sliteml.",
        ),
    ] = UploadFormat.markdown,
    header: Annotated[
        bool,
        typer.Option(
            "--header/--no-header",
            help="Prepend the generated read-only header.",
        ),
    ] = True,
    header_edit_url: Annotated[
        str | None,
        typer.Option(
            "--header-edit-url",
            help="Edit URL with {filename} and {file_basename} placeholders.",
        ),
    ] = None,
    header_template: Annotated[
        str | None,
        typer.Option(
            "--header-template",
            help=(
                "Full header template with {filename}, {file_basename}, "
                "{synced_at}, and {edit_url}; overrides the built-in header."
            ),
        ),
    ] = None,
) -> None:
    """Upload one Markdown/MDX file to an explicit Slite note."""
    log.debug(
        "Command upload-single: source=%s target=%r apply=%s overwrite=%s format=%s",
        source_file,
        target_note,
        apply,
        overwrite,
        upload_format.value,
    )
    client = _client(ctx)
    planned = UploadPlanner(client).plan_single(
        source_file,
        target_note=target_note,
        overwrite=overwrite,
        include_header=header,
        header_edit_url=header_edit_url,
        header_template=header_template,
    )
    actions = UploadExecutor(client).execute(
        planned,
        apply=apply,
        upload_format=upload_format,
    )
    result = UploadResult(
        command="upload-single",
        apply=apply,
        target=target_note,
        actions=actions,
    )
    _print_result(result)
    raise typer.Exit(code=result.exit_code())


@app.command("upload-batch")
@catch_exception(exception=SliteIOError, exit_code=1)
@catch_exception(exception=UsageError, exit_code=2)
def upload_batch(
    ctx: typer.Context,
    target_folder: Annotated[
        str | None,
        typer.Option(
            help=(
                "Existing absolute root-channel folder, e.g. "
                '"My private channel/Level 1/Level 2". Used for files with no '
                "--folder-map entry. Required unless --folder-map is given."
            )
        ),
    ] = None,
    folder_map_file: Annotated[
        Path | None,
        typer.Option(
            "--folder-map",
            exists=True,
            file_okay=True,
            dir_okay=False,
            readable=True,
            resolve_path=True,
            help="YAML or JSON file mapping source paths to target Slite folders.",
        ),
    ] = None,
    create_parents: Annotated[
        bool,
        typer.Option(
            "--create-parents",
            help="Create missing target folder segments instead of failing.",
        ),
    ] = False,
    include_files: Annotated[
        list[str] | None,
        typer.Option(
            "--include-files",
            help="Include glob; repeatable. Defaults to **/*.md and **/*.mdx.",
        ),
    ] = None,
    exclude_files: Annotated[
        list[str] | None,
        typer.Option(
            "--exclude-files",
            help="Exclude glob applied after includes; repeatable.",
        ),
    ] = None,
    apply: Annotated[
        bool,
        typer.Option("--apply", help="Write to Slite. Without this, preview only."),
    ] = False,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite/--no-overwrite",
            help="Update existing notes. Default: skip them.",
        ),
    ] = False,
    upload_format: Annotated[
        UploadFormat,
        typer.Option(
            "--upload-format",
            help="Slite API content field: markdown or sliteml.",
        ),
    ] = UploadFormat.markdown,
    header: Annotated[
        bool,
        typer.Option(
            "--header/--no-header",
            help="Prepend the generated read-only header.",
        ),
    ] = True,
    header_edit_url: Annotated[
        str | None,
        typer.Option(
            "--header-edit-url",
            help="Edit URL with {filename} and {file_basename} placeholders.",
        ),
    ] = None,
    header_template: Annotated[
        str | None,
        typer.Option(
            "--header-template",
            help=(
                "Full header template with {filename}, {file_basename}, "
                "{synced_at}, and {edit_url}; overrides the built-in header."
            ),
        ),
    ] = None,
) -> None:
    """Upload many files to one flat folder, or per-file with a folder map."""
    log.debug(
        "Command upload-batch: target=%r folder_map=%s create_parents=%s "
        "includes=%s excludes=%s apply=%s overwrite=%s format=%s",
        target_folder,
        folder_map_file,
        create_parents,
        include_files,
        exclude_files,
        apply,
        overwrite,
        upload_format.value,
    )
    if target_folder is None and folder_map_file is None:
        raise UsageError("Provide --target-folder, --folder-map, or both.")

    folder_map = None
    if folder_map_file is not None:
        log.debug("Loading folder map %s", folder_map_file)
        folder_map = FolderMapLoader().load(folder_map_file)
        log.info(
            "Loaded folder map %s with %d entries",
            folder_map_file,
            len(folder_map.entries),
        )

    client = _client(ctx)
    batch_plan = UploadPlanner(client).plan_batch(
        target_folder=target_folder,
        folder_map=folder_map,
        create_parents=create_parents,
        apply=apply,
        includes=include_files,
        excludes=exclude_files,
        overwrite=overwrite,
        include_header=header,
        header_edit_url=header_edit_url,
        header_template=header_template,
    )
    actions = UploadExecutor(client).execute(
        batch_plan.uploads,
        apply=apply,
        upload_format=upload_format,
    )
    result = UploadResult(
        command="upload-batch",
        apply=apply,
        target=target_folder or "",
        actions=actions,
        folder_actions=batch_plan.folder_actions,
    )
    _print_result(result)
    raise typer.Exit(code=result.exit_code())


@app.command("validate")
@catch_exception(exception=SliteIOError, exit_code=1)
def validate(
    include_files: Annotated[
        list[str] | None,
        typer.Option(
            "--include-files",
            help="Include glob; repeatable. Defaults to **/*.md and **/*.mdx.",
        ),
    ] = None,
    exclude_files: Annotated[
        list[str] | None,
        typer.Option(
            "--exclude-files",
            help="Exclude glob applied after includes; repeatable.",
        ),
    ] = None,
) -> None:
    """Parse files and report problems without contacting Slite."""
    log.debug(
        "Command validate: includes=%s excludes=%s",
        include_files,
        exclude_files,
    )
    selector = FileSelector()
    loader = SourceDocumentLoader()
    files = selector.select(
        includes=include_files,
        excludes=exclude_files,
    )
    actions: list[UploadAction] = []
    for path in files:
        try:
            document = loader.load(path)
        except DocumentError as exc:
            actions.append(
                UploadAction(
                    source=path.as_posix(),
                    title=path.stem,
                    action="fail",
                    reason=str(exc),
                )
            )
            continue
        actions.append(
            UploadAction(
                source=document.path.as_posix(),
                title=document.title,
                action="skip" if document.draft else "valid",
                reason="draft: true" if document.draft else None,
                warnings=tuple(document.warnings),
            )
        )

    result = UploadResult(
        command="validate",
        apply=False,
        target="",
        actions=actions,
    )
    _print_result(result)
    raise typer.Exit(code=result.exit_code())


@app.command("doctor")
@catch_exception(exception=SliteIOError, exit_code=1)
def doctor(
    ctx: typer.Context,
    target_folder: Annotated[
        str | None,
        typer.Option(help="Optional target folder path to resolve."),
    ] = None,
) -> None:
    """Check API access and optionally resolve a target folder."""
    log.debug("Command doctor: target_folder=%r", target_folder)
    client = _client(ctx)
    me = client.test_connection()
    payload: dict[str, object] = {
        "display_name": me.get("displayName"),
        "email": me.get("email"),
        "organization": me.get("organizationName"),
        "domain": me.get("organizationDomain"),
    }
    if target_folder:
        note = client.notes.resolve_folder(target_folder)
        payload["target"] = {"id": note.id, "title": note.title}

    log.info("Connected as %s <%s>", payload["display_name"], payload["email"])
    log.info(
        "Organization: %s (%s)",
        payload["organization"],
        payload["domain"],
    )
    if "target" in payload:
        target = payload["target"]
        assert isinstance(target, dict)
        log.info("Target: %s (%s)", target["title"], target["id"])
