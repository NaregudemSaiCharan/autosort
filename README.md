# AutoSort (Download Sorter)

A **cross-platform** (Linux, macOS, Windows), zero-dependency Python application that automatically organizes your `Downloads` folder into category subfolders and runs in the background every **1 hour** using a daemon thread. Includes both a **CLI** and a **Tkinter desktop UI**.

## Features

- **Cross-platform:** Works on **Linux**, **macOS**, and **Windows** with OS-appropriate state/log directories, detached daemon launching, and PID checks.
- **Zero external dependencies:** Uses only the Python standard library (Python 3.10+).
- **Automatic subfolder creation:** Creates category folders inside `Downloads` (`Images`, `Documents`, `Spreadsheets`, `Presentations`, `Videos`, `Audio`, `Archives`, `Code`, `Executables`, `DiskImages`, `Fonts`, `Data`, and `Other`) only when needed.
- **Safe sorting:**
  - Processes only top-level files—existing subfolders are never touched.
  - Skips hidden files, symlinks, incomplete downloads (`.crdownload`, `.part`, `.tmp`, `.download`, etc.), and files modified within the last 5 seconds.
  - Supports compound extensions like `.tar.gz` and `.tar.bz2`.
  - Avoids overwriting files by appending ` (1)`, ` (2)`, etc. on filename collisions.
- **Hourly daemon thread:** Runs immediately on start, then repeats every `3600` seconds on a Python daemon thread (`threading.Thread(..., daemon=True)`).
- **Desktop GUI (Tkinter):** Browse folder, set interval, preview with dry run, Start/Stop the background daemon, trigger **Sort Now**, inspect live logs, and open `config/rules.json`.

## Project Structure

```text
.
├── .github/workflows/
│   └── tests.yml                   # CI matrix: Ubuntu, macOS, Windows
├── config/
│   └── rules.json                  # Editable extension -> folder rules
├── scripts/
│   ├── install_macos_launchd.sh    # macOS LaunchAgent installer
│   ├── install_systemd_service.sh  # Linux systemd user service installer
│   ├── install_windows_task.ps1    # Windows Task Scheduler installer
│   ├── run_gui.bat                 # Windows GUI launcher
│   ├── run_gui.sh                  # Linux/macOS GUI launcher
│   ├── run_sorter.bat              # Windows CLI launcher
│   └── run_sorter.sh               # Linux/macOS CLI launcher
├── src/download_sorter/
│   ├── __init__.py
│   ├── __main__.py                 # Enables `python -m download_sorter`
│   ├── cli.py                      # CLI commands (run-once, start, stop, status, logs, gui)
│   ├── config.py                   # Cross-platform paths & rules loader
│   ├── daemon.py                   # Daemon thread scheduler & cross-platform PID control
│   ├── gui.py                      # Tkinter desktop UI
│   └── organizer.py                # Safe file-sorting engine
├── tests/
│   └── test_organizer.py           # Unit tests
├── .gitignore
├── LICENSE                         # MIT License
└── pyproject.toml
```

## Desktop UI (Tkinter)

Tkinter is part of Python, though some platforms need the system Tk package:
- **Linux (CachyOS / Arch):** `sudo pacman -S tk`
- **Linux (Debian / Ubuntu):** `sudo apt install python3-tk`
- **Linux (Fedora):** `sudo dnf install python3-tkinter`
- **macOS (Homebrew):** `brew install python-tk`
- **Windows:** Included with the official `python.org` installer (check *"tcl/tk and IDLE"*).

Launch the GUI:
- **Linux / macOS:** `./scripts/run_gui.sh`
- **Windows:** `scripts\run_gui.bat`

Closing the window does **not** stop the background daemon once started.

## Quick Start (CLI)

**Linux / macOS:**
```bash
# Preview what would be moved
./scripts/run_sorter.sh run-once --dry-run

# Sort once right now
./scripts/run_sorter.sh run-once

# Start in the background (runs immediately, then every 1 hour)
./scripts/run_sorter.sh start --background

# Check status, view logs, or stop
./scripts/run_sorter.sh status
./scripts/run_sorter.sh logs
./scripts/run_sorter.sh stop
```

**Windows (PowerShell / CMD):**
```bat
scripts\run_sorter.bat run-once --dry-run
scripts\run_sorter.bat run-once
scripts\run_sorter.bat start --background
scripts\run_sorter.bat status
scripts\run_sorter.bat logs
scripts\run_sorter.bat stop
```

Default state & log locations:
- **Linux:** `~/.local/state/download-sorter/` (or `$XDG_STATE_HOME/download-sorter/`)
- **macOS:** `~/Library/Application Support/download-sorter/`
- **Windows:** `%LOCALAPPDATA%\download-sorter\`

## Auto-Start on Login / Reboot (One-Time Setup)

Enable once and it persists across reboots (Linux `systemd --user` with XDG autostart fallback, macOS `launchd`, Windows Task Scheduler). Your chosen folder and interval are saved in `settings.json`.

**Linux / macOS:**
```bash
# One-time enable (auto-runs now and after every reboot)
./scripts/run_sorter.sh enable

# Optional: custom folder and interval (e.g. every 30 min)
./scripts/run_sorter.sh enable --dir ~/Downloads --interval 1800

# Check status (shows running PID and auto-start state)
./scripts/run_sorter.sh status

# Disable auto-start and stop
./scripts/run_sorter.sh disable
```

**Windows (PowerShell / CMD):**
```bat
scripts\run_sorter.bat enable
scripts\run_sorter.bat status
scripts\run_sorter.bat disable
```

You can also toggle **"Auto-run on login / reboot (one-time setup)"** directly in the desktop GUI (`./scripts/run_gui.sh` or `scripts\run_gui.bat`).

The helper scripts (`./scripts/install_systemd_service.sh`, `./scripts/install_macos_launchd.sh`, `.\scripts\install_windows_task.ps1`) are also available.

## Customizing Categories

Edit [config/rules.json](config/rules.json) to add or change extensions, ignored files, `fallback_category`, or `min_file_age_seconds`.

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

GitHub Actions automatically runs this test suite on **Ubuntu, macOS, and Windows** (Python 3.10, 3.12, and 3.13).

## Pushing to GitHub

```bash
git init
git add .
git commit -m "Initial commit: cross-platform Download Sorter"
git branch -M main
git remote add origin https://github.com/<your-username>/<your-repo>.git
git push -u origin main
```

## License

[MIT](LICENSE)
