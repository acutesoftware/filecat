# FileCat remediation specification v05

## Purpose

Improve the current FileCat application by addressing review findings 1 through 6, with one deliberate exception. Keep the existing separate classifier calls. The local model may need focused prompts and sufficient compute for each individual classification, so classifier consolidation is deferred.

This change must:

1. Enforce local-only privacy rules even when a private folder group is disabled.
2. Generate image previews once per file revision during scanning.
3. Remove filesystem image work and cache maintenance from the GUI thread.
4. Preserve separate LLM calls and classifier outputs.
5. Make SQLite the live configuration authority and make JSON import explicit.
6. Retain useful, sanitised provider errors for review.
7. Simplify the everyday GUI without removing the advanced administration pages.

Preserve the existing CLI, database contents, manual tags, classifier versions, run history and provider-routing behaviour except where this specification explicitly changes it.


## 1. Privacy routing must include disabled folder rules

### Required behaviour

Folder-group `enabled` controls whether FileCat schedules and scans that group. It must not disable the group's privacy boundary.

For every LLM call, routing must evaluate all matching folder roots, including roots in disabled groups. If any matching root is local-only, the file is local-only.

Example:

```text
N:\docs                  enabled, default cloud provider
N:\docs\medical         disabled, local-only provider
```

A file under `N:\docs\medical` may be discovered through `N:\docs`, but it must never be sent to a cloud provider. If an appropriate local provider is unavailable, record the work as blocked and leave it pending.

### Implementation

Split folder information used by routing into two concepts:

- `scheduled_roots` contains enabled groups and is used for scans and job selection.
- `policy_roots` contains every configured group and is used for local-only and provider-policy resolution.

Update `Router` to load every folder root for policy matching. Do not filter the router's policy query with `WHERE g.enabled`.

Routing order remains:

1. Find every matching policy root using component-safe path matching.
2. If any match is local-only, the effective route is local-only.
3. Among matching local-only roots, the most specific explicit local provider wins.
4. Otherwise use the most specific matching explicit provider.
5. Equal-specificity conflicting providers block the call.
6. With no explicit provider, use the default provider, except that a local-only file may select an enabled compatible local provider.
7. Never fall back from a local-only route to Codex or another cloud backend.

An explicit one-off provider selected in the GUI must still obey local-only policy.

### Tests

Cover:

- disabled nested local-only group inside an enabled cloud group;
- disabled private group with no local provider;
- nested provider specificity;
- equal-specificity conflicts;
- one-off cloud override rejected for a local-only file;
- ordinary disabled non-private group does not schedule files by itself;
- private input never reaches the fake cloud adapter.

## 2. Generate two previews once per image revision

### Desired files

For every decodable image FileCat needs two derived assets:

| Asset | Location | Purpose |
|---|---|---|
| Small thumbnail | SQLite `file.thumbnail` BLOB | Browse grid and compact GUI display |
| LLM preview | Disk under the FileCat production/output folder | Input for all LLM image classifiers |

Generate both assets from one opening of the original image. Do this once when an image is first scanned and again only when its `file_revision` changes or the configured preview dimensions change.

The original image remains read-only and is never altered.

### Preview location

Use this fixed directory under `output_folder`:

```text
<output_folder>\previews\llm\
```

Use deterministic names:

```text
<file_id>-<file_revision>.jpg
```

Store the path relative to `output_folder`, using forward slashes, so moving the whole FileCat production folder does not invalidate every preview.

The preview directory is output data and must always be excluded from scanning, even if a broad source root contains the production folder.

### Schema migration

Increment `PRAGMA user_version` and add these nullable columns to `file`:

```sql
llm_preview_path       TEXT,
llm_preview_width      INTEGER,
llm_preview_height     INTEGER,
llm_preview_revision   INTEGER,
preview_error          TEXT,
preview_error_revision INTEGER
```

The existing thumbnail columns remain:

```sql
thumbnail
thumbnail_width
thumbnail_height
thumbnail_revision
```

A current preview requires:

```text
llm_preview_revision = file_revision
configured dimensions match llm_preview_width/height
resolved preview path exists
```

A current thumbnail requires the equivalent thumbnail revision and dimensions.

### Image processing

Replace `refresh_thumbnails` with a function named along the lines of `refresh_image_assets`.

For each new, changed or incomplete image:

1. Check cancellation and the scan deadline.
2. Open the original once with Pillow.
3. Apply EXIF orientation.
4. Enforce Pillow decompression-bomb protection.
5. Produce the small thumbnail using the configured thumbnail bounds, encoded as PNG.
6. Produce the larger LLM preview using `IMAGE_SIZE_INITIAL`, encoded as JPEG with a documented quality such as 85.
7. Flatten transparency onto a neutral background before JPEG conversion.
8. Write the LLM preview to a temporary sibling file and atomically replace the final path.
9. Re-stat the original and confirm size and modified time still match the scanned row.
10. Commit the thumbnail BLOB, preview metadata and current revisions in one short SQLite transaction.

If the original changes during generation, discard the derived assets and leave the file eligible for the next scan.

Once a new preview commits, remove the previous revision's disk preview. Cleanup failure is logged and does not invalidate the new preview.

### Failures

When Pillow cannot decode an image, save a short sanitised `preview_error` and the current `preview_error_revision`. Do not retry that image on every ordinary run.

Retry preview generation when:

- the file revision changes;
- preview dimensions change;
- the user selects **Retry image preview**;
- the preview file is missing from disk;
- an explicit maintenance command requests failed previews.

Do not classify an image through an LLM without a current LLM preview. Record a `blocked` classification issue explaining that preview generation failed or is incomplete.

### Existing catalogues

After migration, existing images have no LLM preview. The next scan backfills both assets for those images without changing `file_revision` or invalidating current classifier outputs.

Provide a CLI maintenance command:

```text
filecat previews [--group NAME] [--retry-failed]
```

The normal Scan command also generates missing assets as part of the scan. Classification commands do not generate previews.

## 3. LLM calls must use the stored disk preview

### Required behaviour

Every image classifier sends the current disk LLM preview. The backend must not open or resize the original image.

Change the image input preparation so it:

1. Resolves `llm_preview_path` safely beneath `<output_folder>\previews\llm`.
2. Rejects path traversal or a path outside the configured preview root.
3. Verifies `llm_preview_revision == file_revision`.
4. Reads the preview bytes.
5. Optionally verifies the JPEG header or opens the preview for validation only when necessary.
6. Sends those bytes to Ollama or passes that preview path to Codex.

Remove `image_size` and runtime resizing from ordinary provider execution. Classifiers such as `image_description`, `file_category`, `HAS_TEXT` and `gettext` reuse the same stored LLM preview.

The separate classifier calls remain unchanged. Do not combine prompts or outputs in this work.

### Detail preview

The File Detail page may use the disk LLM preview for its large display. It should not decode the original merely to show the page. **Open Original** continues to open the original file through Windows.

## 4. Remove image filesystem work from GUI painting

`CatalogueModel.data()` and its thumbnail helper must perform no original-file access, image resizing, cache-directory enumeration, cache pruning or cache writes.

### Browse query

Extend the paged Browse query with an `include_thumbnail` option. In thumbnail mode, select the current small thumbnail BLOB alongside the existing row metadata:

```sql
CASE WHEN thumbnail_revision = file_revision
     THEN thumbnail END AS thumbnail
```

In table mode, omit the BLOB to keep queries small.

The model may decode the already-small BLOB into a `QPixmap`. Cache the resulting pixmap in a bounded in-memory cache keyed by `(file_id, file_revision)`. Clear or evict entries when the model resets. Return a placeholder when no current thumbnail exists.

Remove the on-disk small-thumbnail GUI cache and its cache-pruning code. The small thumbnail's authoritative cache is SQLite.

### Pagination

Keep the existing 200-row paging initially. The SQL query may remain synchronous for this remediation, but image I/O and cache scanning must be gone from the GUI thread. Record query duration in debug logging so later work can identify when SQL itself needs moving to a worker.

### File detail

Do not resize the original image inside `FileDetail.refresh()`. Load the current LLM preview from disk in a short background image-loader worker, or use the database thumbnail immediately and replace it with the LLM preview when loading completes.

## 5. SQLite owns live configuration

### Rule

After initial catalogue creation, SQLite is the authoritative source for:

- folder groups and roots;
- enabled state;
- folder routes and local-only policy;
- provider profiles and default provider;
- tag aliases;
- classifiers, mappings, requirements and active versions;
- GUI and processing settings.

`filecat.local.json` becomes a seed and import/export format. Starting the GUI must never silently overwrite database configuration from JSON.

### Initial startup

For an empty catalogue:

1. Create the schema.
2. Import the JSON seed once when it is present.
3. Set `catalog_configuration` to indicate successful initial import.
4. Seed providers once.

For an existing configured catalogue, load live settings exclusively from SQLite.

### CLI changes

Add explicit commands:

```text
filecat export-config --output PATH
filecat import-config PATH --preview
filecat import-config PATH --apply
```

`--preview` reports additions, updates, disabling and removals without changing the database.

`--apply` requires an explicit flag because importing may replace folder roots, aliases and classifier mappings. Run the import in one transaction and preserve files, outputs, manual tags and run history.

Keep `configure` temporarily as a deprecated alias that prints a clear message and performs preview only unless the explicit apply flag is provided. Update `README.md`, admin documentation and batch-file examples.

### GUI changes

Add **Export configuration** and **Import configuration** to Setup. GUI import always shows the preview before enabling Apply.

Every settings page writes SQLite through the shared database functions. Do not write `filecat.local.json` automatically.

Provider execution must read the selected provider profile from SQLite. Retain only genuinely installation-level values outside SQLite, such as an optional environment override for an executable path or secret.

### Tests

Prove that:

- GUI-created folder roots survive restart;
- GUI-created roots survive ordinary classification and scanning;
- opening the GUI after editing JSON does not modify SQLite;
- import preview makes no writes;
- import apply produces exactly the previewed changes;
- import rollback preserves the previous configuration after any error;
- file outputs and manual tags survive configuration import;
- export and re-import round-trip the live configuration.

## 6. Preserve useful provider errors safely

### Classification issue messages

The current issue record must retain a useful sanitised error message. Do not replace every failure with only `provider error (BackendError)`.

Examples of acceptable messages:

```text
Ollama qwen3.5:9b returned HTTP 404: model not found
Could not connect to Ollama at 127.0.0.1:11434
Provider timed out after 180 seconds
Codex usage limit reached
Provider returned invalid structured output
Image preview is unavailable for this file revision
```

Create a plain function such as `safe_issue_message(exc)` that:

- maps known exceptions to concise messages;
- limits stored text to a documented length, for example 500 characters;
- removes line breaks and control characters;
- removes temporary paths where practical;
- never includes image bytes, base64 data, extracted document content, full prompts, authentication values or environment variables;
- retains provider name/model, HTTP status, timeout and connection reason when safe;
- uses a generic type-based message only when no safe detail exists.

Use the sanitised message for `classification_issue.message`, warning progress events and ordinary logs. Detailed tracebacks may remain in the private application log, but provider response bodies and file contents must not be logged.

The Logs/Review page should show the stored message in a readable column and tooltip. Provide Copy Error, Retry, Retry With Provider and Open File actions.

Maintain the existing retry policy:

- explicit refusal is not retried automatically against the same file revision, classifier version and provider;
- invalid structured output is not repeatedly retried against that same combination unless explicitly requested;
- temporary provider errors may retry on a later nightly run;
- a successful output resolves matching issues.

## 7. Simplify the GUI structure

The application currently exposes too many implementation concepts at the top level. Reorganise the left navigation to:

1. **Home**
2. **Browse**
3. **Review**
4. **History**
5. **Setup**

Reuse the existing pages internally.

### Home

Make **Process new files** the primary action. It:

1. scans enabled folders;
2. creates missing image previews;
3. runs pending initial classifiers;
4. runs currently eligible specialist classifiers;
5. stops at the selected duration.

Show a short explanation beneath the button. Keep the duration field visible and default it from settings.

Put these secondary actions under an **Advanced** menu or expandable panel:

- Scan folders only
- Process pending classifications without scanning
- Retry reviewable failures
- Run local providers only
- Force reclassify all
- Rebuild missing previews

Require confirmation for Force reclassify all. Ordinary Process and Scan actions need no additional confirmation once folder groups are configured.

### Browse

Remove the duplicate Files navigation item.

Replace the modal filter form with a persistent collapsible filter panel. Use tag selectors with autocomplete for:

- All these tags
- Any of these tags
- Exclude these tags

Keep saved searches, table mode and thumbnail mode.

Use user-facing states:

| Internal state | Display text |
|---|---|
| `llm_tags_done='Y'` | Analysed |
| pending initial tags | Needs analysis |
| partly classified | More analysis available |
| review required | Needs attention |
| missing | Original missing |

### Review

Use the existing Logs/current-issues work as the Review page. Lead with unresolved issues and their useful error messages. Put application log browsing in a secondary tab.

### History

Show classification runs and saved jobs. Rename Jobs to History in everyday navigation. Saved reusable jobs may remain on a second tab.

### Setup

Use tabs for:

- Folders
- Providers
- Classifiers
- Tags
- Settings
- Import/Export

Advanced classifier details remain available here. They should not compete with Browse or Process new files in normal navigation.

### Status and terminology

The status bar should show:

- Idle, Scanning, Creating previews, or Classifying;
- current file and classifier when working;
- effective provider;
- Stop action while working;
- latest concise error.

Use plain labels in the everyday pages. Keep database terms such as `initial tagger`, `provider override`, `classifier version` and raw JSON within Setup and File Details.

## 8. Processing sequence

The normal **Process new files** flow is:

```text
Acquire run lock
  → scan enabled roots and update file revisions
  → generate missing/current image assets once per file revision
  → classify pending work using stored LLM previews
  → commit each successful result immediately
  → finish run summary
```

The classify-only flow is:

```text
Acquire run lock
  → select pending work
  → block image jobs with missing/stale previews
  → classify using existing preview files
  → finish run summary
```

Classification must never generate, resize or repair an image preview implicitly.

## 9. Migration and cleanup

- Increment the schema version through the existing idempotent migration mechanism.
- Preserve existing database thumbnails.
- Backfill disk LLM previews on the next scan.
- Remove obsolete small-thumbnail cache settings and files only through an explicit maintenance action. Do not recursively delete an unknown user path during migration.
- Add `previews/` to the generated-output exclusions and `.gitignore` where appropriate.
- Orphan preview cleanup must enumerate only the managed preview directory and delete only files matching the exact FileCat preview naming pattern.
- Never delete an original file.

## 10. Required tests

Add or update tests for:

- all privacy-routing cases described above;
- one Pillow open produces both image assets;
- unchanged images do not regenerate assets on repeated scans;
- changed files generate a new preview revision;
- changed dimensions regenerate the appropriate assets;
- interrupted generation leaves no partial final preview;
- corrupt images record one current preview error and are not retried every run;
- missing preview files are detected and rebuilt by Scan or Previews;
- classification sends the stored LLM preview and never calls original-image resizing;
- Codex receives the preview path and Ollama receives preview bytes;
- Browse thumbnail rendering performs no original-file access or disk-cache enumeration;
- File Detail does not resize the original;
- SQLite configuration ownership and import/export behaviour;
- sanitised error messages contain useful causes and no prompt, base64 or secret data;
- simplified navigation and primary Process action instantiate offscreen;
- all existing classifier, manual-tag, restart, cancellation and Adelaide-time tests continue to pass.

Add a regression test that processes two separate classifiers for the same image and asserts both use the same existing disk preview without regenerating it.

## 11. Acceptance criteria

The remediation is complete when:

1. A disabled nested local-only rule still prevents cloud classification.
2. Scanning a new image creates one SQLite thumbnail and one disk LLM preview.
3. Repeated classifier calls reuse that disk preview without opening the original.
4. An unchanged second scan performs no image conversion.
5. Thumbnail browsing performs no network/original-file I/O during painting.
6. Normal classification begins after scan asset generation and never performs hidden thumbnail maintenance.
7. GUI configuration survives restart and is not silently replaced from JSON.
8. JSON import shows a preview and requires an explicit Apply action.
9. Review issues explain provider failures well enough to act on them.
10. The main GUI offers an understandable Home → Browse → Review → History → Setup workflow.
11. Existing separate classifier calls continue working exactly as independent classifiers.
12. The complete automated suite passes without a live model or personal files.

## Suggested implementation order

1. Privacy-routing query and tests.
2. Schema migration and dual image-asset generator.
3. Backend use of stored disk previews.
4. Remove thumbnail work from classification runs.
5. Simplify the thumbnail model and File Detail loading.
6. Make SQLite configuration authoritative and implement import/export.
7. Preserve sanitised provider errors.
8. Reorganise GUI navigation and wording.
9. Run the full regression suite and perform a Windows smoke test with one local Ollama image classification.

Do not combine classifier prompts in this change. Performance work should focus on eliminating repeated image decoding/resizing, removing thumbnail maintenance from classification, and keeping GUI image I/O out of paint operations.
