# AutoSort

A **cross-platform** (Windows, macOS, Linux) desktop application, background daemon, and CLI that automatically organizes **multiple selected folders** into clean category or date subfolders—no manual cleanup required.

## Download & Run (No Python Required)

AutoSort ships as a standalone downloadable application for every major OS:

| OS | Downloadable File | How to Run |
| --- | --- | --- |
| **Windows (x64)** | `AutoSort-windows-x86_64.exe` | Double-click to open the app (no Python or console needed). |
| **macOS (Apple Silicon)** | `AutoSort-macos-arm64.dmg` or `.zip` | Open the `.dmg` and drag `AutoSort.app` to `Applications` (or unzip `.zip`). |
| **Linux (x64)** | `AutoSort-linux-x86_64` or `.tar.gz` | `chmod +x AutoSort-linux-x86_64 && ./AutoSort-linux-x86_64` (or run `./install-desktop.sh` from the `.tar.gz` to add it to your app launcher). |

> **Where to get downloads:** Open the repository's **Releases** page on GitHub (or run the **Build & Release Standalone Apps** workflow from the **Actions** tab to download fresh builds for all 3 OSes immediately).
>
> **Creating a new release (maintainers):**
> ```bash
> git tag v2.0.0
> git push origin v2.0.0
> ```
> GitHub Actions (`.github/workflows/release.yml`) automatically runs tests, builds native standalone executables on **Ubuntu, Windows, and macOS**, smoke-tests each binary, generates `SHA256SUMS.txt`, and publishes them to the GitHub Release.
>
> **Building locally for your current OS:**
> ```bash
> python3 -m pip install pyinstaller pillow
> python3 scripts/build_app.py
> ```
> Outputs are written to `release-dist/` alongside a SHA-256 checksum file.

*Note on unsigned binaries:* Because builds are not code-signed with paid developer certificates yet, Windows SmartScreen may show *"More info -> Run anyway"*, and macOS Gatekeeper may require right-click -> **Open** on first launch.

---

## Features

- **Multi-Folder Selection:** Watch and organize as many folders as you want (`Downloads`, `Desktop`, `Documents`, `Pictures`, or any custom path). Enable/pause individual folders anytime without losing their settings.
- **Per-Folder Sort Modes & Options:**
  - `Category folders` (`Images/`, `Documents/`, `Archives/`, ...)
  - `Date (YYYY/MM)` (`2026/12/`)
  - `Category / YYYY-MM` (`Images/2026-12/`)
  - Optional custom **destination folder** (sort files from Folder A into Folder B)
  - Per-folder extra **ignore glob patterns** and **minimum file age** override
- **Interactive Dry-Run Preview:** Inspect every proposed move, new folder, duplicate, and skipped file (with reasons) in a structured preview dialog—then click **Apply Changes Now** when satisfied.
- **Undo & Move History:** Every real sort pass creates an undoable batch in `history.json`. Restore files safely (never overwriting newer files) and automatically remove empty subfolders created by that batch.
- **Visual Sorting Rules Editor:** Add, edit, or delete categories, extensions, fallback folder, minimum file age, ignored filenames, and ignore glob patterns directly in the desktop UI (no manual JSON editing needed).
- **Duplicate Detection:** Choose between:
  - `Rename with (1), (2)...` (default)
  - `Skip identical files` (SHA-256 verified)
  - `Move identical to Duplicates/` (SHA-256 verified)
- **Smart Safety Guards:**
  - Only processes top-level regular files; existing subfolders and symlinks are never touched.
  - Skips hidden files, incomplete downloads (`.crdownload`, `.part`, `.tmp`, `.download`, `.partial`, `.opdownload`), Office/LibreOffice lock files (`~$*`, `.~lock.*#`), system files (`.DS_Store`, `Thumbs.db`, `desktop.ini`), and recently modified files.
  - Supports compound extensions (`.tar.gz`, `.tar.bz2`, `.tar.xz`).
  - Isolates errors per folder so one unplugged drive never stops sorting other folders.
  - Atomic JSON writes protect `settings.json`, `history.json`, `stats.json`, and `rules.json`.
- **Clean Empty Folders:** One-click tool to remove empty category/date subfolders without touching hidden directories or your root folders.
- **Export / Import Backups:** Save and restore your entire folder list, schedule, preferences, and custom rules as a single JSON backup file.
- **Live Dashboard & Optional Notifications:** Track active folders, total files organized, last run time, next scheduled run countdown, and opt-in native OS notifications (`notify-send`, `osascript`, Windows toast).
- **One-Time Auto-Start on Login / Reboot:** Works for **both standalone downloaded executables and Python source installs** (`systemd --user` / XDG autostart on Linux, `launchd` on macOS, Task Scheduler on Windows).
- **Zero External Runtime Dependencies:** Uses only the Python standard library and Tkinter (PyInstaller + Pillow are build-time only).

---

## Running from Source (Optional)

Requires Python 3.10+ (and system Tk package for the desktop GUI: `sudo pacman -S tk`, `sudo apt install python3-tk`, `sudo dnf install python3-tkinter`, or `brew install python-tk`).

```bash
# Desktop GUI
./scripts/run_gui.sh          # Linux / macOS
scripts\run_gui.bat           # Windows
```

### CLI Commands

Both the standalone executable (`AutoSort`) and source launcher (`./scripts/run_sorter.sh` / `scripts\run_sorter.bat`) support the full CLI (launching with **no arguments** opens the desktop GUI):

```bash
# Manage selected folders
autosort folders add ~/Downloads
autosort folders add ~/Desktop --mode date
autosort folders add ~/Work/Inbox --mode category_date --dest ~/Work/Sorted
autosort folders list
autosort folders disable ~/Desktop
autosort folders enable ~/Desktop
autosort folders remove ~/Desktop

# Preview & sort all enabled folders
autosort run-once --dry-run
autosort run-once

# Or pass folders ad-hoc (repeatable)
autosort run-once --dir ~/Downloads --dir ~/Desktop

# Background daemon & one-time auto-start on login/reboot
autosort start --background
autosort enable               # persist across reboots and start now
autosort status
autosort logs
autosort stop
autosort disable

# Undo, history, cleanup, and backups
autosort history
autosort undo --dry-run
autosort undo
autosort clean-empty --dry-run
autosort export-config ~/autosort-backup.json
autosort import-config ~/autosort-backup.json
```

Default state, rules, history, and log locations:
- **Linux:** `~/.local/state/download-sorter/` (or `$XDG_STATE_HOME/download-sorter/`)
- **macOS:** `~/Library/Application Support/download-sorter/`
- **Windows:** `%LOCALAPPDATA%\download-sorter\`

---

## Project Structure

```text
.
├── .github/workflows/
│   ├── release.yml               # Builds standalone Windows, macOS & Linux apps
│   └── tests.yml                 # CI tests on Ubuntu, macOS, Windows
├── assets/
│   ├── autosort.icns             # macOS app icon
│   ├── autosort.ico              # Windows app icon
│   └── autosort.png              # Linux / Tk window icon
├── config/
│   └── rules.json                # Default extension -> category rules
├── packaging/
│   ├── autosort.spec             # Cross-platform PyInstaller spec
│   └── entry.py                  # Standalone executable entry point
├── scripts/
│   ├── build_app.py              # Build, smoke-test & package OS release files
│   ├── generate_icons.py         # Regenerate PNG / ICO / ICNS icons
│   ├── install_macos_launchd.sh
│   ├── install_systemd_service.sh
│   ├── install_windows_task.ps1
│   ├── run_gui.bat / run_gui.sh
│   └── run_sorter.bat / run_sorter.sh
├── src/download_sorter/
│   ├── __init__.py
│   ├── __main__.py
│   ├── autostart.py              # Login/reboot persistence (source & frozen)
│   ├── cli.py                    # CLI + no-arg GUI launch
│   ├── config.py                 # Multi-folder rules, migration & backups
│   ├── daemon.py                 # Hourly daemon thread & PID control
│   ├── gui.py                    # Tkinter 4-tab desktop application
│   ├── history.py                # Undo batches, empty-folder cleanup & stats
│   ├── organizer.py              # Safe multi-folder sorting & duplicate engine
│   └── runtime.py                # Frozen-app paths, env cleanup & notifications
└── tests/
    └── test_organizer.py         # Unit test suite
```

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
