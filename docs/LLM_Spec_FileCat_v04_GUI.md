# FileCat PySide6 GUI — Codex implementation spec

## Purpose

Add a usable Windows desktop GUI to the existing FileCat project. FileCat remains a standalone catalogue and classification tool. The GUI is used to configure it, run and stop work, browse the catalogue, inspect individual files, correct results, edit classifiers, and review errors. LifePIM may later consume FileCat's read views and saved searches, but LifePIM integration is outside this change.

Preserve the existing CLI, database, provider routing, classifier execution, and restart behaviour. Refactor shared behaviour into plain functions where necessary so both CLI and GUI use the same implementation. Do not duplicate classification logic in GUI classes and do not make the GUI launch `RUN.BAT` for normal work.

## Technical preferences

- Python 3.12 or later.
- PySide6 for the desktop interface.
- SQLite remains the source of truth.
- Keep processing, database and provider code as plain functions and simple modules.
- Use small Qt classes only where Qt requires widgets, models, signals or workers.
- Prefer standard Qt widgets and layouts. Do not add a web frontend or embedded browser.
- Extend `INSTALL.BAT` and `requirements.txt` to install PySide6 and any existing dependencies.
- Add `GUI.BAT` to start the GUI through the project virtual environment from any caller directory.
- Keep `RUN.BAT` and all existing CLI arguments working.
- Use automated tests with `unittest`. GUI tests must run with `QT_QPA_PLATFORM=offscreen` and must never call a live model.

## Deliverables

```text
GUI.BAT
filecat_gui.py
ui/
    __init__.py
    main_window.py
    dashboard_page.py
    browse_page.py
    file_detail_page.py
    jobs_page.py
    classifiers_page.py
    tags_page.py
    folders_page.py
    providers_page.py
    settings_page.py
    logs_page.py
    models.py
    workers.py
    widgets.py
tests/
    test_gui_models.py
    test_gui_workers.py
    test_gui_pages.py
    test_saved_searches.py
```

The exact split may follow the current repository where appropriate. Avoid a large `filecat_gui.py`. It should initialise the application, open the database, construct the main window, and return an exit code.

## Main window and navigation

Use a conventional desktop layout:

- Fixed-width navigation list on the left.
- Page title and page-specific actions at the top.
- `QStackedWidget` for the main pages.
- Compact status bar at the bottom showing database path, active provider, current operation and last error.
- Remember window size, position, splitter positions, last page, browse view mode and useful filter state through `QSettings`.

Navigation order:

1. Dashboard
2. Browse
3. Files
4. Jobs
5. Classifiers
6. Tags
7. Folders
8. Providers
9. Settings
10. Logs

`Files` may initially open the Browse page in table mode rather than introduce a duplicate implementation. Keep the navigation item because it is a useful direct entry point for catalogue administration.

The interface must remain usable at 1280×720 and scale correctly with Windows display scaling. Use the system palette and provide light/dark compatibility. Avoid fixed pixel sizes except sensible sidebar and thumbnail bounds.

## Shared application services

Create a small application context passed to pages containing only the database path, read/query functions, command service and event signals. Do not put business rules into this context.

The GUI must use the same public functions as the CLI for:

- scanning folders;
- selecting pending work;
- resolving providers;
- running classifiers;
- validating and saving output;
- stopping on a deadline or provider limit;
- calculating run summaries.

Add structured progress events to the processing layer if they do not already exist. A progress callback receives dictionaries with stable event types such as:

```json
{"type":"scan_started","root":"P:\\screenshots"}
{"type":"file_started","file_id":42,"classifier":"image_tags"}
{"type":"output_saved","file_id":42,"classifier":"image_tags"}
{"type":"warning","message":"Local model unavailable"}
{"type":"run_finished","run_id":18,"stop_reason":"time_limit"}
```

The CLI may render these as text. The GUI turns them into status changes, counters and log rows.

## Background execution and cancellation

Never scan folders or call a model on the GUI thread.

Implement one background command runner using `QThread` or `QThreadPool`. It runs a plain Python command function and exposes signals for progress, completion and failure. Only one mutating FileCat operation may run at a time. Disable incompatible Run buttons while it is active.

Use a shared cancellation token based on `threading.Event`. The Stop button requests cooperative cancellation. Existing processing functions must check it between files and classifiers. Provider calls retain their normal timeout. A Codex subprocess must be terminated using the existing safe process-tree logic when cancellation or the run deadline requires it.

Closing the GUI while work is active must show a confirmation with these choices:

- Keep FileCat open
- Stop and exit

Do not abandon a live worker or close the database underneath it. On normal completion or cancellation, finish the `classification_run` summary using the existing processing rules.

SQLite connections must not be shared across threads. Each worker and the GUI query layer opens its own connection, enables foreign keys, and closes it promptly. Use WAL mode and a reasonable busy timeout. Refresh visible data only after committed events.

## Dashboard page

Show a compact overview using database queries rather than cached counters:

- present files;
- fully tagged files;
- files awaiting initial tags;
- current specialist work pending;
- current outputs;
- failed, refused or invalid work requiring review, if such state exists;
- files blocked by provider configuration;
- last run start, duration, stop reason and output count;
- output totals grouped by provider and model;
- reported token totals where available.

Provide these actions:

- Scan all enabled folders
- Classify for 60 minutes
- Classify pending work
- Run local providers only
- Retry reviewable failures
- Stop current work

The duration control defaults to 60 minutes and may be changed before a run. Run buttons open a small confirmation/options dialog showing selected folder groups, provider restriction and duration. The dialog must make clear that folder local-only rules still apply.

During work, display the current folder, filename, classifier, elapsed time, completed outputs, failures and latest message. A determinate progress bar is optional only when a finite work count is known. Otherwise use a busy indicator plus counters.

## Browse and Files page

Create one reusable catalogue result model based on `QAbstractTableModel`. Query SQLite in pages, initially 200 records at a time. Do not load the full catalogue into memory. Sorting and filtering must happen in SQL with a strict allow-list for sortable columns.

Support table and thumbnail modes. The table is the default for mixed documents. Thumbnail mode is the default when the filter is images only. Generate thumbnails lazily and cache them by file ID and file revision in a local cache directory. Bound the cache and never alter the original file.

Filters required in the first version:

- text across path, filename, current summary/description and tag names;
- folder group;
- file type;
- include all tags;
- include any tags;
- exclude tags;
- classification state: current, pending initial tags, partly classified, missing, or review required;
- provider/model used for current outputs;
- modified date range;
- present files only, enabled by default.

Show active filters as removable chips or a clear filter summary. Include Clear and Save Search actions. A saved search stores its name and structured filter JSON, never raw SQL.

Add this database table through the normal schema migration:

```sql
CREATE TABLE saved_search (
    saved_search_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    filters_json TEXT NOT NULL,
    view_mode TEXT NOT NULL DEFAULT 'table'
        CHECK (view_mode IN ('table', 'thumbnails')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
```

Double-clicking a result opens the File Detail page. The context menu provides Open File, Open Containing Folder, Copy Path, Add Manual Tag, Run Classifier, and Show File Details. Pass paths as arguments without shell interpolation.

## File Detail page

Use a horizontal splitter:

- left side shows an image preview or extracted document text preview;
- right side shows identity, file metadata, tags and classifier panels.

The preview must be bounded. Resize images for display and limit document preview length. Clearly label truncated document text. Provide Open Original and Open Containing Folder actions.

Show tags in three visibly distinct states:

- automatic current tags;
- manual additions;
- manual exclusions.

Allow adding a canonical tag, removing a manual addition, and excluding or restoring an automatic tag. Use existing alias resolution and manual-precedence rules.

Each applicable classifier appears in an expandable panel containing:

- state: current, pending, outdated, ineligible, refused or invalid;
- current structured result rendered readably;
- classifier and prompt version;
- provider and model used;
- completion time;
- required tags and missing requirements;
- Rerun action;
- Run With Provider action for a one-off explicit choice, subject to local-only routing;
- View Raw JSON action.

Rerunning a classifier must preserve the old result until a valid replacement commits. Manual tag corrections must survive all reruns. Previous/Next controls traverse the current Browse result set.

## Jobs page

For the first GUI, a job is a reusable command configuration. Add the following migration:

```sql
CREATE TABLE saved_job (
    saved_job_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    command_name TEXT NOT NULL,
    parameters_json TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
```

Support saved configurations for Scan, Classify Pending, Run Classifier, Retry Review Items and Refresh Missing Files. Parameters may include folder group IDs, classifier ID, local-only execution and maximum minutes. Provider overrides must still pass the existing routing checks.

The page shows saved jobs above recent `classification_run` rows. Actions are New, Edit, Run, Duplicate and Disable. Display recent run duration, stop reason, outputs, failures, tokens and provider breakdown. Selecting a run opens its aggregated log view.

The GUI does not create Windows Task Scheduler entries in this version. Include a Copy CLI Command action for a saved job, using safely quoted Windows arguments, so scheduling can remain explicit.

## Classifiers page

Use a master/detail layout. The list shows classifier name, method, active version, file types, required tags, enabled state and eligible-file count.

The editor supports:

- name and enabled state;
- method;
- applicable file types;
- initial-tagger flag;
- required tags;
- prompt or fixed Python handler;
- JSON output schema;
- current and previous versions.

Prompt and schema changes are edited as a draft in memory. Validate JSON before enabling Save Version. Saving creates a new inactive version. Activation is a separate action and shows how many current files would become eligible again. Require confirmation before activation. Never update a previous version in place.

Add a Test Draft panel. The user selects up to five catalogue files and a provider. Run the draft without saving outputs to the normal classification tables. Display the raw and parsed results side by side. Enforce folder local-only rules during tests. Test results may remain in memory for this initial version.

## Tags page

Show tag name, category if present, number of current files, aliases, manual count, automatic count and classifiers triggered by the tag.

Support:

- rename display name;
- add or remove aliases;
- open matching files in Browse;
- merge tags;
- delete an unused tag.

Merging tags must run in one transaction, repoint aliases, file tags and classifier requirements, resolve uniqueness conflicts, and retain manual exclusions. Show counts and require confirmation before committing the merge. Add automated database tests for the merge function.

Tag categories are useful but optional in the initial implementation. If added, use a simple nullable `category` column with values managed as text. Do not introduce a tag hierarchy.

## Folders page

Show folder groups and their roots in a master/detail layout. Permit editing all existing group and path fields, including provider override, local-only setting, recursion, enabled state and sort order.

Display the effective route beside each root and warn about:

- missing or inaccessible paths;
- conflicting equally specific providers;
- local-only groups with no valid local provider;
- a selected provider without the required text or image capability;
- overlapping roots.

Provide Browse for Folder, Validate, Scan This Group and View Files. Validation is read-only and must never send a file to a provider.

## Providers page

Permit editing all non-secret provider fields already stored in `llm_provider`. Keep credentials in the provider's existing authentication mechanism or environment. Never display or store tokens in SQLite.

Provide Test Text and Test Image actions. Tests use built-in harmless sample content and verify connection, model availability, capability and structured JSON. They do not create catalogue outputs. Show response time and returned model ID. Respect loopback-only requirements for local Ollama providers.

The global default provider is selected on Settings. Clearly mark local providers and cloud providers throughout the interface.

## Settings page

Include:

- default provider;
- default run duration, initially 60 minutes;
- thumbnail cache location and maximum size;
- document preview character limit;
- document model-input character limit if already configurable;
- image preview/model-input maximum dimensions if already configurable;
- default Browse view;
- database path as read-only for the current session.

Persist operational settings in the existing `setting` table through an additive migration. Validate changes before commit. Changing a provider setting affects future calls and must not invalidate completed output.

## Logs and review page

Display application log entries and reviewable classification outcomes without exposing extracted document content or image data. Filters include run, severity, folder group, provider and classifier.

If the current schema has no persistent review state, add a compact table rather than a full per-file attempt log:

```sql
CREATE TABLE classification_issue (
    issue_id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL REFERENCES file(file_id),
    classifier_id INTEGER NOT NULL REFERENCES classifier(classifier_id),
    file_revision INTEGER NOT NULL,
    classifier_version_id INTEGER NOT NULL REFERENCES classifier_version(classifier_version_id),
    provider_id INTEGER REFERENCES llm_provider(provider_id),
    issue_type TEXT NOT NULL CHECK (
        issue_type IN ('refused', 'invalid_output', 'provider_error', 'blocked')
    ),
    message TEXT,
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    UNIQUE(file_id, classifier_id, file_revision,
           classifier_version_id, provider_id, issue_type)
);
```

This table records the current actionable issue, not every attempt. Resolve or replace it when a valid output is saved, the file changes, or the user dismisses it. Explicit refusals should not be automatically retried against the same file revision, classifier version and provider every night. Provide Retry, Retry With Provider, Open File and Dismiss actions. Local-only routing always wins over a manual provider choice.

## Database migrations

Do not edit a live database schema opportunistically from page code. Extend the existing idempotent initialisation/migration mechanism and increment `PRAGMA user_version`. Add `saved_search`, `saved_job`, operational settings and `classification_issue` only when absent at the expected prior schema version.

Back up or copy migration test databases in tests. Verify upgrade from the current FileCat schema with existing files, tags, outputs, providers and run history intact. A GUI launch against an older supported schema may run the migration after a confirmation. A newer unknown schema must be rejected with a clear message.

## Error handling and usability

- Show concise errors in the page and preserve detailed tracebacks in the local application log.
- Never include image bytes, extracted medical text, prompts containing document text, or provider credentials in logs.
- Missing originals show a placeholder while retaining catalogue metadata.
- Provider failure leaves work pending and shows the recorded issue.
- Invalid output never replaces a valid current output.
- A database-busy error should retry briefly and then report which operation could not complete.
- Confirmation is required for tag merge, activating a classifier version that triggers reprocessing, and closing during active work.
- Routine actions such as scans, classifier runs and manual tag edits do not need repeated confirmation.

## Tests

All tests use temporary databases, temporary files, fake providers and a controllable clock. No test may depend on `P:` or `N:` being mounted.

Required coverage:

- main window and every page instantiate offscreen;
- navigation changes the displayed page and survives restart through `QSettings`;
- table model pagination, sorting allow-list and all required filters;
- tag AND, OR and exclusion queries;
- saved-search JSON round-trip and rejection of malformed filters;
- thumbnail generation, cache invalidation on file revision and missing-image placeholder;
- file details render current and outdated classifier outputs correctly;
- manual tags and exclusions survive reruns;
- background scan/classification keeps the UI responsive, emits progress, honours Stop and finishes the run summary;
- no SQLite connection crosses worker threads;
- only one mutating command runs at once;
- provider and folder configuration validation, including local-only enforcement;
- draft classifier test does not modify normal outputs;
- activation creates/uses immutable versions and reports affected file count;
- tag merge preserves links and manual decisions;
- refusal/invalid-output issues are displayed and not retried automatically against the same combination;
- two GUI runs resume pending work without repeating current outputs;
- `GUI.BAT` locates the virtual environment and forwards arguments from another working directory.

## Acceptance criteria

The implementation is complete when a user can:

1. Run `INSTALL.BAT`, initialise an existing or new FileCat database, and start `GUI.BAT`.
2. Configure and test local and cloud providers and assign provider rules to folders.
3. Scan a folder and run or stop classification without freezing the interface.
4. Browse thousands of catalogue rows with paged SQL filters and thumbnail or table views.
5. Open one file, inspect every applicable classifier, correct tags and rerun one classifier.
6. Create and activate a tested classifier version without modifying its previous version.
7. Save a Browse filter and a reusable job, then run that job again.
8. Review refusals, invalid outputs and provider failures without automatic nightly resubmission loops.
9. Close and reopen the GUI with its useful layout and filter state retained.
10. Run the full automated suite without a model, cloud account, personal file or mapped drive.

## Initial implementation order

Implement this in small, working stages:

1. Shared progress/cancellation interface, migrations and query functions.
2. Main window, background command runner and Dashboard Run/Stop flow.
3. Browse table, filtering, paging and File Detail.
4. Folder, Provider and Settings editors.
5. Classifier version editor and draft testing.
6. Tags, saved jobs, saved searches and review issues.
7. Thumbnail mode, usability polish, batch-script smoke test and full regression suite.

At every stage, preserve the CLI behaviour and run its existing tests as well as the new GUI tests.
