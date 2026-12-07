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

5. Edit `PROD_FOLDER\filecat.local.json` to set the folders to inventory. The template uses the local [Qwen 3.5 9B vision model](https://ollama.com/library/qwen3.5:9b). Install any alternative model you plan to select. FileCat connects to `http://127.0.0.1:11434` by default and accepts only loopback URLs for Ollama.
6. Check the local model and initialize the catalog:

   ```powershell
   .\RUN.BAT test --live-ollama
   .\RUN.BAT configure
   .\RUN.BAT scan
   ```

The live test classifies a generated image with the default vision profile. Use `test --live-ollama --llm qwen3.5:9b` to check that profile explicitly. The normal `test` command works without Ollama running. Reports are saved under `PROD_FOLDER\tests`.

FileCat requests an 8,192-token context window for `qwen3.5:9b`. To tune a local model, set `num_ctx` in its JSON profile. Larger windows require more memory. For prompts sent directly through the Ollama app, set the context length separately in [Ollama's app settings](https://docs.ollama.com/context-length).

## How the database is created

FileCat creates `PROD_FOLDER\filecat.sqlite3` when it is missing and applies `filecat/schema.sql` to initialize the tables, indexes, and views. SQLite uses WAL journaling, so `filecat.sqlite3-wal` and `filecat.sqlite3-shm` may appear beside the database. Existing catalogs receive schema migrations automatically. The first `run` or `scan` on an unconfigured catalog applies the JSON snapshot in a transaction before looking up folder groups. This also works when an earlier invocation created the schema without loading a snapshot. After setup, use `configure` to apply edits to groups, tags, or classifiers. `scan` records file paths, types, sizes, and modification times. `run` writes tags, classifier results, and a run summary. A rebuild recreates the inventory and automatic tags from the sources. Restore a backup if you need to recover manual tags or run history from a deleted catalog.

Before upgrading an existing installation, back up the JSON and take a consistent SQLite backup. If the database is open or has WAL files, use SQLite's backup facility instead of copying just the main file. Place the backup outside any scan source. Keep the existing catalog in `PROD_FOLDER` and run `configure` with the updated JSON. Omitted folder groups and classifiers are disabled. Historical classifier outputs and manual tags remain in the catalog. Files affected by the new initial classifier are queued for tagging again.

Use `--db PATH` before a subcommand to work with a separate catalog in the same output folder. With `--config PATH`, the selected JSON's directory is the default output folder. Legacy configs can still specify `output_folder`. The output folder must be outside the checkout.

## Optional ChatGPT via Codex

Install and authenticate the Codex CLI under the account that will run FileCat. To get the full executable path, run this from a PowerShell session that can find it:

```powershell
(Get-Command codex.exe -CommandType Application).Source
```

Paste the result into `CODEX_EXE_PATH` in the production JSON. JSON accepts forward slashes or doubled backslashes. Refresh the saved path if a VS Code extension update moves the executable. Select the `chatgpt` profile explicitly when you want to send supported file content to Codex. An Ollama failure leaves work pending and never selects ChatGPT.

For a scheduled run, point Windows Task Scheduler at `RUN.BAT` in the checkout, or launch the production venv's Python with `-B -m filecat run` and set **Start in** to the checkout. Use the account that can access the source folders, the production folder, and the running Ollama server.

See the [user guide](filecat_user_guide.md) for day-to-day commands.
