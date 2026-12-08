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
.\RUN.BAT outputs --classifier gettext
.\RUN.BAT tag add "D:\Data\Inbox\notes.txt" reviewed
.\RUN.BAT runs
```

Repeated `--tag` filters require all listed tags. `search` with no filters lists all present files. The `image_description` classifier stores a short description of the visible content separately from the category and tags. It uses the vision model selected for the run. A manual `exclude` suppresses a tag; `clear` removes the manual override. For SQL queries in an SQLite client, use `effective_file_tag` and `current_classifier_output` for active results.

For each file, FileCat runs the initial tagger first, then the pending image description and eligible specialists before moving to another file. **Initial tags** in File Details reflects the tagging step. **Pending classifiers** counts eligible results still to be produced, including any awaiting retry.

## Add a classifier in the GUI

1. Start `.\GUI.BAT`, go to **Classifiers**, and click **New**. For a new version of an existing classifier, select it in the list instead.
2. Name the classifier and select its method. For a vision classifier choose **llm**, enter `image` in **File types**, and tick **Enabled**. Leave **Initial tagger** unticked for a specialist. An initial tagger assigns automatic tags and cannot have required tags.
3. In **Required tags**, enter the tag names separated by commas. A file must have **all** of those effective tags. Choose tags your initial tagger emits, or add them manually in **File Details**. For example, `photos, people` triggers a specialist only when both tags apply.
4. Write the **Prompt / handler** and paste a valid JSON Schema into **Output schema**. Tell the model what to return when it cannot tell. This example requires a list of ingredients and permits an empty list.

   ```json
   {
     "type": "object",
     "properties": {
       "ingredients": {"type": "array", "items": {"type": "string"}}
     },
     "required": ["ingredients"],
     "additionalProperties": false
   }
   ```

5. To try it, open sample files from **Browse** and note their **File Id** in **File Details**. Back in **Classifiers**, select **Test Draft**, enter up to five comma-separated file IDs, and choose a vision provider. The dialog shows raw and parsed results. Folder local-only rules still apply, and draft outputs do not appear in the catalogue.
6. Select **Save Version** to save an inactive version. Choose the new version in the **Version** list, click **Activate Version**, and confirm the pending-file count.
7. Use **Dashboard → Classify pending work** to process eligible files. In **File Details**, **Rerun This Classifier** runs only the classifier in that panel. Use **Rerun All Classifiers** at the top to rerun tags, description, and other eligible classifiers for that one file.

The GUI saves classifier changes in the current SQLite catalogue. If you also maintain a JSON configuration snapshot, copy the classifier definition and version into that snapshot before using `RUN.BAT configure`, which reapplies the snapshot.

### Example specialist results

In a catalogue set up with these specialists, `wow_screenshot_details` uses `screenshots` and `world of warcraft`, `food_ingredients` uses `food`, and `photo_people` uses `photos` and `people`. The people classifier stores a `people` array with one record per distinguishable person. To display one SQLite row per person, expand that array with `json_each`.

```sql
SELECT f.path,
       CAST(person.key AS INTEGER) + 1 AS person_number,
       json_extract(person.value, '$.gender_presentation') AS gender_presentation,
       json_extract(person.value, '$.apparent_age') AS apparent_age,
       json_extract(person.value, '$.expression') AS expression,
       json_extract(person.value, '$.clothing') AS clothing
FROM current_classifier_output AS output
JOIN file AS f USING (file_id)
CROSS JOIN json_each(output.output_json, '$.people') AS person
WHERE output.classifier_name = 'photo_people'
ORDER BY f.path, person_number;
```

## Image sizes, text detection, and thumbnails

Set `IMAGE_SIZE_INITIAL` (default `1024x1024`), `IMAGE_SIZE_DESCRIBE` (`512x512`), and `IMAGE_SIZE_THUMBNAIL` (`128x128`) in the production JSON. Classification and text detection use the initial size. Image descriptions use the smaller preview. Previews fit within the configured dimensions and preserve aspect ratio. The local thumbnails are padded to the exact configured size.

`scan` can populate thumbnails without Ollama, and `run --no-scan` can backfill thumbnails for already cataloged images. Changed files and thumbnail dimensions refresh their stored PNGs. For a new catalog, or after adding a classifier in the JSON, run `configure` before a normal run. Existing descriptions and tags are reused until their classifier versions or source files change. The `HAS_TEXT` classifier records `Y` or `N` for visible text and does not transcribe it. Select a vision model to run it.

`gettext` runs only for images with a current `HAS_TEXT = Y` result. It saves the readable text with line breaks in a separate result. In **File Details**, use **Rerun All Classifiers** to run detection and transcription together. An `N` or a missing or outdated detection makes `gettext` ineligible. It is separate from `image_description`.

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

When you add a classifier, use **Dashboard → Classify pending work**. It runs new eligible classifiers on existing files even when their initial tags are already complete.

To regenerate current results as well, choose **Dashboard → Force Reclassify All**. All enabled groups are selected by default. Review the scope and time limit, then click **Force Reclassify** to confirm. This reruns all eligible classifiers on the selected catalogued files, including initial tags and descriptions. Eligibility rules still apply, including `HAS_TEXT = Y` for `gettext`. Existing results are replaced as new results save, and manual tags are kept. If you stop the run or it reaches the time limit, completed updates are kept. Scan first if you also need to pick up new or changed files on disk.

To redo initial classification with the current model, pass `--reclassify`. It requeues completed files in the selected groups and preserves manual tags. Omit `--group` to redo all enabled groups:

```powershell
.\RUN.BAT run --reclassify --no-scan --group "Inbox"
```

When changing a classifier's prompt or output schema, increment its `version` in the production JSON and apply it with `configure`. A new initial classifier version requeues the affected files automatically:

```powershell
.\RUN.BAT configure
.\RUN.BAT run --no-scan
```

## Save and run jobs in the GUI

The status below the page title names the current action and shows a progress bar while it runs. You can switch tabs during a run. When it finishes, this area shows the result, including saved outputs and failures for classification runs. On **Dashboard**, select **Run local providers only**, review the folder selection and time limit, then click **Run** in the dialog to start.

**Dashboard → Current job** shows the run ID, Adelaide start time, elapsed time, and outcome. Use **Stop current work** to request a stop. The **Recent file activity** table keeps up to 100 classifier attempts from the current GUI session. Each row appears when the classifier starts and updates when it saves, fails, or stops. During the initial scan, the current job shows the file and count being indexed. Model response times vary by file and provider.

The GUI, CLI timestamp fields, and new application log entries use Adelaide local time. Adelaide observes ACST in winter and ACDT during daylight saving. Displayed modification-date filters use Adelaide calendar days.

1. Open **Jobs → New Job** and enter a name. **Classify Pending** is the default and processes files already in the catalogue. If you have newly added files, run **Scan** first.
2. Select the folder groups you want. Leave the list unselected to use all enabled groups. For classification jobs, set **Maximum minutes** and optionally select **Local providers only**. Folder local-only rules still apply.
3. Click **Save and Run** to start immediately. **Save** keeps the job for later. To rerun a saved job, select its row in **Saved jobs** and click **Run Selected Job**. For a disabled job, use **Edit → Enabled** first.
4. Watch the status below the job buttons. Use **Stop** to request cancellation. An in-progress provider call may take time to return. Classification runs appear in **Recent classification runs** with a run ID, saved outputs, failures, and stop reason. Double-click a run to open its log. Scans report file observations in the Jobs status and do not create a classification run.

**Run Classifier** runs one enabled classifier on matching files, including files with current results. Select the classifier in the job editor. For example, choose `food_ingredients` to process files tagged `food`. **Retry Review Items** processes outstanding issues. **Refresh Missing Files** rescans the selected folders to update which files are present.

A run that finishes with **no work** and zero outputs and failures had no work left to do under the selected command and scope. Check that the files have been scanned and have the required tags. **Copy CLI Command** copies a PowerShell command for running the saved job from a terminal.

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
| `job ID` | Runs an enabled saved job by ID. |
| `test` | `--live-ollama` and optional `--llm PROFILE` for the live vision test. |

Use `.\RUN.BAT --help` or `.\RUN.BAT run --help` to see usage in the terminal. When invoking Python directly, use `python -B -m filecat …` with the production venv's Python to keep bytecode out of the checkout.
