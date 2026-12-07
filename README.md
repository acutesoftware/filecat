# FileCat

FileCat inventories local folders in SQLite, tags files, and runs specialist classifiers when all of their required tags are present. Run it from PowerShell or schedule it with Windows Task Scheduler.

## Get started

From the repository root with Python 3.12 or later:

```powershell
Copy-Item filecat.example.json filecat.local.json
$output = (Get-Content -Raw filecat.local.json | ConvertFrom-Json).output_folder
$venv = Join-Path $output '.venv'
python -m venv $venv
$python = Join-Path $venv 'Scripts\python.exe'
& $python -m pip install -r requirements.txt
```

Edit `filecat.local.json` to point to folders you want to scan. Paths are relative to the configuration file unless absolute. Folder groups can overlap and recursion defaults to `true`. `enabled` defaults to `true` and `sort_order` defaults to the group's position in the file. For LLM classifiers, install and authenticate the Codex CLI, then set `CODEX_EXE_PATH` as described below. LLM jobs send file images or a UTF-8 file prefix and filename metadata to Codex. Choose the folders accordingly.

```powershell
& $python -B -m filecat configure filecat.local.json
& $python -B -m filecat scan
& $python -B -m filecat run --group "Food photos"
& $python -B -m filecat search --tag hamburger
& $python -B -m filecat outputs --classifier hamburger_ingredients
& $python -B -m filecat runs
& $python -B -m filecat test
```

Set `output_folder` at the top of the JSON config before creating the virtual environment. The example defaults to `D:\DATA_LLM\SAMPLE_DATA\filecat`. Relative output paths are resolved from the config file and must point outside the checkout. FileCat creates the folder and stores `filecat.sqlite3`, `filecat.log`, temporary classifier files, and `tests\` reports there. Scans skip the output folder. Search and classifier results still print JSON to the terminal. Python handlers run from the output folder, so they can write CSVs and other artifacts using relative paths. Use `-B` when invoking FileCat to keep Python bytecode caches out of the checkout.

Commands read `filecat.local.json` by default. If you configure a different JSON file, pass `--config PATH` before subsequent subcommands to use the same output location. To select a different SQLite file within that folder, pass `--db PATH` before the subcommand. To reuse an existing catalog, close FileCat and move the SQLite database to the new location before running configure. If SQLite sidecar files are still present, use SQLite's backup facility to copy the catalog.

`run` scans all enabled groups by default and supports repeated `--group` arguments and `--no-scan`. It rotates through groups in batches of five, with a one-hour budget and a three-minute timeout per attempt by default. A failed attempt can retry on the next run. Use `--seconds`, `--attempt-timeout`, and `--batch-size` to override the defaults. To schedule a nightly run in Task Scheduler, use the full path to the virtual environment's Python as the program, `-B -m filecat run` as the arguments, and the repository directory as **Start in**. Use the account that authenticated the Codex CLI.

## Configure the Codex executable

In a PowerShell session that can see `codex.exe`, run:

```powershell
(Get-Command codex.exe -CommandType Application).Source
```

Set `CODEX_EXE_PATH` near the top of `filecat.local.json` to that full path. Use doubled backslashes in a JSON string, or use forward slashes. FileCat reads this setting on each run, including when launched by Task Scheduler. The setting takes precedence over executable discovery when it contains a path. With `null`, FileCat falls back to the legacy `FILECAT_CODEX` setting and then `PATH`. A copy bundled with VS Code can live in a versioned extension directory, so refresh the saved path if an extension update moves the executable.

To write the setting from an `INSTALL.BAT` beside `filecat.local.json`, run this fragment from a terminal that can find `codex.exe`. PowerShell handles escaping the path in JSON.

```bat
pushd "%~dp0" || exit /b 1
powershell.exe -NoProfile -Command "$ErrorActionPreference='Stop'; $path=(Get-Command codex.exe -CommandType Application).Source; $config=Get-Content -Raw -LiteralPath 'filecat.local.json' | ConvertFrom-Json; $config | Add-Member -NotePropertyName CODEX_EXE_PATH -NotePropertyValue $path -Force; $config | ConvertTo-Json -Depth 100 | Set-Content -LiteralPath 'filecat.local.json' -Encoding UTF8"
set "FILECAT_INSTALL_STATUS=%ERRORLEVEL%"
popd
if not "%FILECAT_INSTALL_STATUS%"=="0" exit /b %FILECAT_INSTALL_STATUS%
```

## Tags and classifiers

Use `tag add PATH NAME` to assign a manual tag, `tag exclude PATH NAME` to suppress it, and `tag clear PATH NAME` to restore automatic behavior. Searches and specialist classifiers use effective tags. Manual edits apply immediately. A scan detects revisions using file size and modification time, and tags from the previous revision are hidden until retagging succeeds. If a root is inaccessible, the scanner keeps its existing inventory until it can complete a scan.

`configure` applies a complete configuration snapshot. Omitting a group or classifier disables it while its historical data stays in SQLite. Increment a classifier's `version` when its prompt, handler, or output schema changes. Activating a different initial tagging version resets tagging for its mapped file types. A configured initial tagger must return an array of tag names or an object containing a `tags` array. An empty array is valid. Image extensions map to `image`, other files use their lowercased extension, and extensionless files map to `file`.

Classifier methods are `llm` for a Codex prompt, `python` for an importable `module:function` that takes a `pathlib.Path` and returns a JSON value, and `rule` for a literal JSON value emitted whenever the classifier's file type and tag conditions match. All results are checked against the configured JSON Schema. For SQLite consumers such as LifePIM, query `effective_file_tag` and `current_classifier_output` for current data. `file_classifier_output` retains the latest successful output even when it is no longer current.
