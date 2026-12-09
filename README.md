# FileCat

FileCat inventories local files in SQLite and classifies them with Ollama by default. It can also use ChatGPT through Codex when selected explicitly.

From PowerShell on Windows with Python 3.12 or later:

```powershell
.\INSTALL.BAT
.\GUI.BAT
# Add folders in Setup, then select Process new files in Home.
.\RUN.BAT test
.\RUN.BAT run
.\RUN.BAT search --tag photos
```

The SQLite catalogue owns live settings. `filecat.local.json` seeds a new catalogue. Import later JSON changes explicitly through **Setup → Import/Export** or `RUN.BAT import-config PATH --preview` followed by `--apply`. See the [admin guide](docs/filecat_admin.md) and [user guide](docs/filecat_user_guide.md).

Each `PROD_FOLDER` has its own Python environment. After switching folders, run `.\INSTALL.BAT` to install or refresh that folder's dependencies before starting `.\GUI.BAT`.

For the optional Codex backend, use `(Get-Command codex.exe -CommandType Application).Source` in PowerShell to find the executable. Save the path under **Setup → Providers**, then select that provider when you want to use it.
