# FileCat user guide

Start with the [installation guide](filecat_admin.md). Run the examples below in PowerShell from the checkout. `RUN.BAT` uses the production Python environment and accepts the FileCat command and its arguments. With no arguments, it scans and classifies using `run`.

## Add source folders

Edit `filecat.local.json` in `PROD_FOLDER`. Add named entries to `folder_groups`:

```json
{
  "name": "Inbox",
  "paths": [{"path": "D:/Data/Inbox", "recursive": true}]
}
```

Relative paths start at the JSON file's directory. Recursion and group visibility default to on. Set `recursive` or `enabled` to `false` to turn them off. Set `sort_order` to change processing order. Explicit source subfolders inside the production folder are supported. Point them at input folders such as `PROD_FOLDER\inbox`, while keeping the database, test, and log folders out of your sources.

```powershell
.\RUN.BAT configure
.\RUN.BAT scan --group "Inbox"
.\RUN.BAT run --group "Inbox" --no-scan
```

`configure` applies folder, tag, and classifier edits. `scan` updates the inventory. `run` scans first unless you pass `--no-scan`. You can omit `--group` to process all enabled groups.

## Classify and search

The default classifier assigns one category per file from `photos`, `screenshots`, `medical`, `docs`, and `misc`, plus descriptive tags when the content supports them. Search and the `u_file_tags` view include both the category and descriptive tags. The wildcard `*` lets the classifier handle any extension, including extensionless files. FileCat sends resized previews for images it can decode. Originals stay untouched. For non-image files it sends the name, size, and up to 2 KiB of UTF-8 text when available. Binary documents such as PDFs and Office files are classified from metadata. FileCat does not extract their text or run OCR.

For a new category, add the name under `tags`, add the same value to the enum at `classifiers[0].output_schema.properties.category.enum`, and describe the category in `file_category`'s prompt. Increment that classifier's `version`, then run `configure` and `run`. You can also add a specialist classifier with `required_tags` to run additional work on matching files. Use `file_types` to limit a classifier to `image`, `file` (extensionless), an extension such as `pdf`, or `*`. An initial tagger for an exact type takes precedence over the wildcard initial tagger.

```powershell
.\RUN.BAT search --tag screenshots
.\RUN.BAT search --tag docs --tag reviewed
.\RUN.BAT outputs --classifier file_category
.\RUN.BAT outputs --classifier image_description
.\RUN.BAT outputs --classifier HAS_TEXT
.\RUN.BAT tag add "D:\Data\Inbox\notes.txt" reviewed
.\RUN.BAT runs
```

Repeated `--tag` filters require all listed tags. `search` with no filters lists all present files. The `image_description` classifier stores a short description of the visible content separately from the category and tags. It uses the vision model selected for the run. A manual `exclude` suppresses a tag; `clear` removes the manual override. For SQL queries in an SQLite client, use `effective_file_tag` and `current_classifier_output` for active results.

## Image sizes, text detection, and thumbnails

Set `IMAGE_SIZE_INITIAL` (default `1024x1024`), `IMAGE_SIZE_DESCRIBE` (`512x512`), and `IMAGE_SIZE_THUMBNAIL` (`128x128`) in the production JSON. Classification and text detection use the initial size. Image descriptions use the smaller preview. Previews fit within the configured dimensions and preserve aspect ratio. The local thumbnails are padded to the exact configured size.

`scan` can populate thumbnails without Ollama, and `run --no-scan` can backfill thumbnails for already cataloged images. Changed files and thumbnail dimensions refresh their stored PNGs. For a new catalog, or after adding a classifier in the JSON, run `configure` before a normal run. Existing descriptions and tags are reused until their classifier versions or source files change. The `HAS_TEXT` classifier records `Y` or `N` for visible text and does not transcribe it. Select a vision model to run it.

Thumbnails are stored in the `file.thumbnail` BLOB column. In a SQLite browser with an image BLOB viewer, open the `thumbnail` cell from `u_file_tags` or `u_image_thumbnails`. The latter view's `has_text` column is `NULL` until a text detection result is saved.

```sql
SELECT path, width, height, mime_type, thumbnail, has_text
FROM u_image_thumbnails;
```

## Choose a model

Set `llm.default` in the JSON for routine runs, or pass `--llm PROFILE` for one run. The default is `qwen3.5:9b`. Other profiles are `llama3.2-vision`, `llama2-uncensored` (metadata/text only), `qwen3-vl:8b`, and `chatgpt` (Codex). Use [the admin guide](filecat_admin.md#optional-chatgpt-via-codex) to set up the cloud option. Model selection affects pending work.

```powershell
.\RUN.BAT run --llm qwen3.5:9b --seconds 300
.\RUN.BAT test --live-ollama --llm qwen3.5:9b
```

## Reclassify files

To redo initial classification with the current model, pass `--reclassify`. It requeues completed files in the selected groups and preserves manual tags. Omit `--group` to redo all enabled groups:

```powershell
.\RUN.BAT run --reclassify --no-scan --group "Inbox"
```

When changing a classifier's prompt or output schema, increment its `version` in the production JSON and apply it with `configure`. A new initial classifier version requeues the affected files automatically:

```powershell
.\RUN.BAT configure
.\RUN.BAT run --no-scan
```

## Command reference

| Command | Arguments and switches |
| --- | --- |
| `INSTALL.BAT` | Installs the venv and creates a starter config. |
| `RUN.BAT` | With no arguments, runs `filecat run`. Otherwise passes arguments through. |
| Global options | `--config PATH`, `--db PATH`, and `-h` / `--help`. Put global options before the subcommand. |
| `configure [SNAPSHOT]` | Applies the selected JSON. An optional positional snapshot takes precedence over `--config`. |
| `scan` | `--group NAME` (repeatable). |
| `run` | `--group NAME` (repeatable), `--no-scan`, `--reclassify`, `--seconds N` (default 3600), `--attempt-timeout N` (180 seconds), `--batch-size N` (5), `--llm PROFILE`, `--model NAME` (overrides the selected profile's model for this run). |
| `search` | `--tag NAME` (repeatable). |
| `tag ACTION PATH NAME` | Actions `add`, `exclude`, or `clear`. |
| `outputs` | `--path PATH`, `--classifier NAME`. |
| `runs` | Lists run summaries. |
| `test` | `--live-ollama` and optional `--llm PROFILE` for the live vision test. |

Use `.\RUN.BAT --help` or `.\RUN.BAT run --help` to see usage in the terminal. When invoking Python directly, use `python -B -m filecat …` with the production venv's Python to keep bytecode out of the checkout.
