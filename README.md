# slite-io

Mirror Markdown/MDX documentation from a Git repository into Slite notes.

`slite-io` is intended for documentation that lives in Git and is published to
Slite as a **read-only, clearly labelled mirror**. The Slite copy is generated
from the repository; manual edits in Slite are overwritten by the next sync.

**Status:** Phase 0 CLI implemented. See [`specs.md`](specs.md) for the full
design and future phases.

## Install and run

```bash
uv sync
uv run slite-io --help
uv run slite-io --version
```

For an isolated global command:

```bash
uv tool install .
slite-io --help
```

## Usage

- Upload one Markdown/MDX file to a specific Slite note.
- Upload a batch of files flat into an existing Slite folder.
- Resolve targets by title path, starting at a root channel:
  - `My private channel/Level 1/Level 2/Authentication`
- Find existing notes by title; skip by default, update with `--overwrite`.
- Preview by default; write only with `--apply`.
- Prepend a generated header with a read-only warning, an edit link to the Git
  repository, and the last sync timestamp.

CLI:

```bash
# Preview (default)
slite-io upload-single docs/api/auth.mdx \
  --target-note "My private channel/Level 1/Level 2/Authentication"

# Write
slite-io upload-single docs/api/auth.mdx \
  --target-note "My private channel/Level 1/Level 2/Authentication" \
  --header-edit-url "https://github.com/org/docs/edit/main/{filename}" --apply

slite-io upload-batch \
  --target-folder "My private channel/Level 1/Level 2" \
  --include-files "docs/**/*.md" --include-files "docs/**/*.mdx"

slite-io validate --include-files "docs/**/*.md"
slite-io doctor
```

`--upload-format markdown|sliteml` selects which Slite API content field receives
the body. Default is `markdown`. `sliteml` does not convert Markdown yet; it only
sends the existing body through the `sliteml` field.

`--header-template TEMPLATE` replaces the built-in read-only header and takes
precedence over it. Supported placeholders:

- `{filename}`: cwd-relative source path, for example `docs/api/auth.mdx`
- `{file_basename}`: file name without extension, for example `auth`
- `{file_path_stem}`: cwd-relative path without extension, for example `docs/api/auth`
- `{synced_at}`: sync timestamp, for example `2026-11-03 14:05 UTC`
- `{edit_url}`: expanded `--header-edit-url`, empty when it is not set

Literal braces must be escaped as `{{` and `}}`. Unknown placeholders are an
error. `--no-header` still disables the header entirely.

### Per-file target folders with `--folder-map`

`upload-batch` can place each file in a different Slite folder instead of one
flat target. Pass `--folder-map FILE` with a flat YAML or JSON object mapping
each source file (cwd-relative, or absolute) to its **target folder** — never
a full note path. The note title still comes from the document itself
(`frontmatter.title` → `sidebar_label` → first H1 → filename), exactly as
without a folder map.

YAML (`folder-map.yml`):

```yaml
docs/intro.md: My private channel/Level 1/Introduction
docs/api/auth.mdx: My private channel/Level 1/API
```

JSON (`folder-map.json`):

```json
{
  "docs/intro.md": "My private channel/Level 1/Introduction",
  "docs/api/auth.mdx": "My private channel/Level 1/API"
}
```

```bash
slite-io upload-batch \
  --folder-map folder-map.yml \
  --include-files "docs/**/*.md" --include-files "docs/**/*.mdx" \
  --create-parents --apply
```

- `--folder-map` keys are source paths; values are **folder** paths, not note
  paths. The first segment of every target must be an existing root channel.
- `--create-parents` creates any missing folder segments (including the
  target of a plain `--target-folder`) instead of failing. Without it, a
  missing folder is a hard error, exactly like today.
- A file with no `--folder-map` entry falls back to `--target-folder` when one
  is given; otherwise it is skipped with a logged warning, not an error.
- A `--folder-map` entry for a file that the include/exclude globs did not
  select is logged as a warning and is never uploaded.
- Duplicate keys are a hard error in both YAML and JSON — never last-wins — and
  both keys and values must be strings; a non-string or empty value is a load
  error.
- `--target-folder` becomes optional once `--folder-map` is given, but at
  least one of the two is required. A missing option or a malformed map is a
  usage/config error (exit code `2`), not a runtime failure.
- Duplicate note titles inside the *same* target folder still fail the file;
  the same title in two different target folders is allowed.
- **Escaping a literal `/` in a folder title:** write a backslash before the
  slash, `\/`, inside that segment. Any other backslash use is a parse error.
  In YAML, prefer a plain or single-quoted scalar (`'Level \/ Two'`) so the
  backslash reaches `slite-io` unchanged; a double-quoted YAML scalar needs
  `\\/` because YAML's own quoting already consumes a single `\/`. In JSON,
  write `\\/` for the same reason (JSON also treats `\/` as an escape for
  `/`).

Use `-v`, `-vv`, or `-vvv` for progressively more verbose logging:

```bash
slite-io -v upload-batch --include-files "docs/**/*.md" --target-folder "Channel/Docs"
```

- `-v`: debug logs with source paths, folder-map loading, and skip reasons.
- `-vv`: adds level, time, and local tracebacks.
- `-vvv`: includes third-party modules and logger names.

## Use as a Forgejo action

The repository root contains a composite `action.yml`. A consuming repository
only needs a workflow that checks out its own files and invokes this action.

```yaml
# .forgejo/workflows/sync-slite.yml
name: Sync Slite

on:
  workflow_dispatch:
  push:
    branches: [main]
    paths:
      - "docs/**"

jobs:
  sync:
    runs-on: docker
    steps:
      - name: Check out documentation
        uses: https://data.forgejo.org/actions/checkout@v7

      - name: Sync documentation
        uses: https://github.com/linkFISH-Consulting/slite-io@v1
        with:
          target-folder: "My private channel/Level 1/Level 2"
          # *.md* matches both .md and .mdx files.
          include-files: "docs/**/*.md*"
          exclude-files: "docs/drafts/**"
          header-edit-url: "${{ forgejo.server_url }}/${{ forgejo.repository }}/_edit/main/{filename}"
          slite-api-key: ${{ secrets.SLITE_API_KEY }}
```

The action accepts one include pattern and one exclude pattern per invocation.
Call it again for additional patterns. It always runs `upload-batch --apply`;
use the CLI directly for previews or single-note uploads.

| Input | Required | Default | Purpose |
|---|---|---|---|
| `target-folder` | no¹ | — | Absolute Slite folder path for files with no `folder-map` entry |
| `folder-map` | no¹ | — | Path to a YAML/JSON file mapping source files to target folders |
| `create-parents` | no | `false` | Create missing target folder segments instead of failing |
| `include-files` | yes | — | Single cwd-relative include glob |
| `exclude-files` | no | — | Single cwd-relative exclude glob |
| `header-edit-url` | no | — | Edit URL template; `{filename}` is the cwd-relative path, `{file_basename}` the file name without extension |
| `header-template` | no | — | Full header template with `{filename}`, `{file_basename}`, `{file_path_stem}`, `{synced_at}`, and `{edit_url}`; overrides the built-in header |
| `upload-format` | no | `markdown` | `markdown` or `sliteml` |
| `overwrite` | no | `true` | Update existing notes instead of skipping |
| `slite-api-key` | yes | — | Slite API key |

¹ At least one of `target-folder` or `folder-map` is required.

Pin the action to a tag or commit for stable behavior. Pull requests from forks
do not receive repository secrets, so PR-triggered uploads only work for trusted
branches unless a separate secret broker is used.

## Limitations

Slite’s public API has no endpoint for per-note permissions, sharing, or
“protect editing”. “Read-only” is therefore a **convention**, not an enforced
Slite permission:

- every mirrored note starts with a generated warning header,
- the sync overwrites manual edits,
- the tool never claims to lock the note.

See the feature support matrix in [`specs.md`](specs.md#111-feature-support-matrix).

## Repository layout

```text
README.md
LICENSE                   # MIT
action.yml                # reusable Forgejo composite action
specs.md                  # full specification
open-questions.md         # questions for the Slite API team
src/slite_io/             # implementation
tests/unit/               # unit tests
examples/                 # feature-tour fixture
```


## Architecture

```mermaid
flowchart TB
    CLI["Typer CLI<br/>upload-single · upload-batch · validate · doctor"]
    CTX["SliteContext<br/>lazily creates the client"]
    PLAN["UploadPlanner<br/>target resolution · create/update/skip"]
    SEL["FileSelector<br/>expand paths · include/exclude"]
    LOAD["SourceDocumentLoader"]
    FM["FrontmatterParser<br/>ruamel.yaml"]
    TITLE["TitleResolver<br/>precedence · H1 stripping"]
    HEAD["ReadOnlyHeader / DocumentRenderer"]
    EXEC["UploadExecutor<br/>preview or write"]
    API["SliteApiClient"]
    NOTES["NotesApiClient<br/>roots · children · create/update"]
    SESS["SliteApiSession<br/>auth · retries · base URL"]
    SLITE[("Slite API")]
    RESULT["UploadResult / UploadAction"]

    CLI --> CTX
    CLI --> PLAN
    CTX --> API
    PLAN --> SEL
    PLAN --> LOAD
    PLAN --> HEAD
    PLAN --> API
    LOAD --> FM
    LOAD --> TITLE
    EXEC --> API
    API --> NOTES
    NOTES --> SESS
    SESS --> SLITE
    PLAN --> RESULT
    EXEC --> RESULT
```

## Progress

- [x] Class-based API, document, selection, planning, and execution layers
- [x] `upload-single` with explicit target note path
- [x] `upload-batch` with cwd-relative include/exclude globs
- [x] Preview by default; `--apply` writes
- [x] Skip existing notes by default; `--overwrite` updates them
- [x] Resolve targets from personal or organization root channels
- [x] Generated read-only header with Git edit URL and sync timestamp
- [x] `--upload-format markdown|sliteml` API field selection
- [x] `validate` and `doctor` commands
- [x] Rich summary tables and `-v` / `-vv` / `-vvv` logging
- [x] Unit tests, linting, and type checks
- [ ] Markdown → SliteML translation (callouts, TOC, note links, diagrams)
- [ ] Image/asset upload and relative image rewriting
- [ ] Frontmatter and custom source metadata
- [ ] Note locking / API-only edit protection (blocked by public API)
- [ ] Interactive user mentions
- [x] Per-file target folders via `--folder-map` and `--create-parents`
- [ ] Directory-tree mirroring and folder notes
- [ ] Internal link rewriting
- [ ] Manifest-based identity, moves, and pruning
- [x] Forgejo reusable composite action and usage example
- [ ] PR-triggered sync workflow
- [ ] Integration tests against a test workspace
- [ ] Release packaging and changelog

Open API questions are tracked in [`open-questions.md`](open-questions.md).

## License

MIT. See [`LICENSE`](LICENSE).
