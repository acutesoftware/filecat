# FileCat administration

## Fresh install on Windows

1. Install Python 3.12 or later and make sure `python --version` works in PowerShell.
2. Open `config.py` in the checkout. Set its single setting, `PROD_FOLDER`, to an absolute path outside the checkout. The supplied value is `D:\DATA_LLM\SAMPLE_DATA\filecat`.
3. Run `.\INSTALL.BAT` from the checkout. It creates the production folder, copies `filecat.example.json` to `filecat.local.json` if needed, creates `.venv` there, and installs the dependencies. Rerunning setup preserves the existing JSON and catalog.
4. Install and start [Ollama for Windows](https://docs.ollama.com/windows). From a shell with Ollama on PATH, list installed models and pull any missing ones you want to use:

   ```powershell
   ollama list
   ollama pull qwen3.5:9b
   ```

5. Set folders in `PROD_FOLDER\filecat.local.json` before first startup, or use **Setup → Folders** after opening the GUI. The template uses the local [Qwen 3.5 9B vision model](https://ollama.com/library/qwen3.5:9b). Install any alternative model you plan to select. FileCat connects to `http://127.0.0.1:11434` by default and accepts only loopback URLs for Ollama.
6. Check the local model and initialize the catalog:

   ```powershell
   .\RUN.BAT test --live-ollama
   .\GUI.BAT
   .\RUN.BAT scan
   ```

The live test classifies a generated image with the default vision profile. Use `test --live-ollama --llm qwen3.5:9b` to check that profile explicitly. The normal `test` command works without Ollama running. Reports are saved under `PROD_FOLDER\tests`.

FileCat requests an 8,192-token context window for `qwen3.5:9b` by default. To tune a local model, edit its context size under **Setup → Providers**. Larger windows require more memory.

## How the database is created

FileCat creates `PROD_FOLDER\filecat.sqlite3` when it is missing, creates the schema, and imports the JSON seed once. SQLite is the live source for folders, providers, aliases, classifiers, and operational settings. SQLite uses WAL journaling, so `filecat.sqlite3-wal` and `filecat.sqlite3-shm` may appear beside the database. Existing catalogues receive schema migrations. Scan records the inventory and prepares image assets. Run writes classifier results and the run summary.

Before upgrading, take a consistent SQLite backup. If the database is open or has WAL files, use SQLite's backup facility. Place the backup outside scan sources. The next scan backfills disk previews under `previews/llm` and keeps existing thumbnails and classification results.

Use **Setup → Import/Export** for configuration snapshots, or use the CLI:

```powershell
.\RUN.BAT export-config --output "D:\Backups\filecat-settings.json"
.\RUN.BAT import-config "D:\Backups\filecat-settings.json" --preview
.\RUN.BAT import-config "D:\Backups\filecat-settings.json" --apply
```

Export requires a new file path. Import can disable omitted groups, classifiers, and providers and replace roots, routes, aliases, and mappings. Historical outputs and manual tags stay in the catalogue. Only files whose initial classifier changes are requeued for tagging. The deprecated `configure` command previews unless passed `--apply`.

Use `--db PATH` before a subcommand to work with a separate catalogue in the same installation. Alternate databases get separate managed preview directories under `catalog-assets`, since their file IDs can overlap. With `--config PATH`, the selected JSON's directory is the default output folder. A seed can specify `output_folder`. Keep the output folder outside the checkout.

## Optional ChatGPT via Codex

Install and authenticate the Codex CLI under the account that will run FileCat. To get the full executable path, run this from a PowerShell session that can find it:

```powershell
(Get-Command codex.exe -CommandType Application).Source
```

Paste the path into the Codex executable field under **Setup → Providers**. Refresh it if a VS Code extension update moves the executable. Select the `chatgpt` profile explicitly when you want to send supported file content to Codex. An Ollama failure leaves work pending. Local-only policies apply even when their folder groups are disabled.

For a scheduled run, point Windows Task Scheduler at `RUN.BAT` in the checkout, or launch the production venv's Python with `-B -m filecat run` and set **Start in** to the checkout. Use the account that can access the source folders, the production folder, and the running Ollama server.

See the [user guide](filecat_user_guide.md) for day-to-day commands.
