# FileCat

FileCat inventories local files in SQLite and classifies them with Ollama by default. It can also use ChatGPT through Codex when selected explicitly.

From PowerShell on Windows with Python 3.12 or later:

```powershell
.\INSTALL.BAT
.\GUI.BAT
# Edit filecat.local.json in the folder named by PROD_FOLDER in config.py.
.\RUN.BAT configure
.\RUN.BAT test --live-ollama
.\RUN.BAT run
.\RUN.BAT search --tag photos
```

The production JSON, SQLite catalog, logs, test reports, and Python environment live outside the checkout. See the [admin guide](docs/filecat_admin.md) for setup, models, and database creation, and the [user guide](docs/filecat_user_guide.md) for folder groups, categories, search, and command-line options.

Each `PROD_FOLDER` has its own Python environment. After switching folders, run `.\INSTALL.BAT` to install or refresh that folder's dependencies before starting `.\GUI.BAT`.

For the optional Codex backend, use `(Get-Command codex.exe -CommandType Application).Source` in PowerShell to find the executable. Save that path as `CODEX_EXE_PATH` in the production JSON, then select `--llm chatgpt` when you want to use it.
