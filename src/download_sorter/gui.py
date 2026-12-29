"""Tkinter desktop UI for Download Sorter."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from collections import deque
from pathlib import Path
from typing import Any

from .autostart import disable_autostart, enable_autostart, get_autostart_status
from .config import DEFAULT_CONFIG_PATH, DEFAULT_INTERVAL_SECONDS, SorterConfig, load_config, save_settings
from .daemon import configure_logging, read_pid, start_background_process, stop_background_process
from .organizer import sort_downloads

POLL_INTERVAL_MS = 2000


def _import_tk() -> tuple[Any, Any, Any, Any, Any]:
    """Import tkinter lazily so the CLI continues to work without Tk installed."""
    try:
        import tkinter as tk
        from tkinter import filedialog, messagebox, scrolledtext, ttk
    except ImportError as exc:
        raise RuntimeError(
            "Tkinter is not available (missing system Tk library).\n"
            "Install Tk for your OS:\n"
            "  Linux (CachyOS / Arch):  sudo pacman -S tk\n"
            "  Linux (Debian / Ubuntu): sudo apt install python3-tk\n"
            "  Linux (Fedora):          sudo dnf install python3-tkinter\n"
            "  macOS (Homebrew):        brew install python-tk\n"
            "  Windows:                 Reinstall Python from python.org with 'tcl/tk and IDLE' checked."
        ) from exc
    return tk, ttk, filedialog, messagebox, scrolledtext


def launch_gui(
    target_dir: Path | None = None,
    config_path: Path | None = None,
    state_dir: Path | None = None,
    interval_seconds: int | None = None,
) -> int:
    """Create and run the Download Sorter Tkinter desktop application."""
    tk, ttk, filedialog, messagebox, scrolledtext = _import_tk()

    resolved_config_path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    initial_config = load_config(
        config_path=resolved_config_path,
        target_dir=target_dir,
        interval_seconds=interval_seconds,
        state_dir=state_dir,
        use_saved_settings=True,
    )
    configure_logging(initial_config.log_file, to_console=False)

    root = tk.Tk()
    root.title("Download Sorter")
    root.geometry("760x540")
    root.minsize(640, 440)

    style = ttk.Style(root)
    if "clam" in style.theme_names():
        style.theme_use("clam")

    style.configure("Title.TLabel", font=("Sans", 15, "bold"))
    style.configure("Subtitle.TLabel", foreground="#555555")
    style.configure("Running.TLabel", foreground="#1b7f3a", font=("Sans", 10, "bold"))
    style.configure("Stopped.TLabel", foreground="#7a7a7a", font=("Sans", 10, "bold"))

    # State variables
    dir_var = tk.StringVar(value=str(initial_config.target_dir))
    interval_min_var = tk.IntVar(value=max(1, round(initial_config.interval_seconds / 60)))
    dry_run_var = tk.BooleanVar(value=False)
    autostart_var = tk.BooleanVar(value=get_autostart_status().enabled)
    status_var = tk.StringVar(value="STOPPED")
    feedback_var = tk.StringVar(value="Ready.")
    sorting_busy = False

    def current_config() -> SorterConfig:
        minutes = max(1, int(interval_min_var.get() or 60))
        return load_config(
            config_path=resolved_config_path,
            target_dir=Path(dir_var.get().strip() or str(initial_config.target_dir)),
            interval_seconds=minutes * 60,
            state_dir=initial_config.state_dir,
        )

    # Outer container
    main = ttk.Frame(root, padding=14)
    main.pack(fill=tk.BOTH, expand=True)

    # Header
    header = ttk.Frame(main)
    header.pack(fill=tk.X, pady=(0, 10))

    title_box = ttk.Frame(header)
    title_box.pack(side=tk.LEFT, fill=tk.X, expand=True)
    ttk.Label(title_box, text="Download Sorter", style="Title.TLabel").pack(anchor=tk.W)
    ttk.Label(
        title_box,
        text="Automatically organizes downloaded files into subfolders every hour.",
        style="Subtitle.TLabel",
    ).pack(anchor=tk.W)

    status_label = ttk.Label(header, textvariable=status_var, style="Stopped.TLabel")
    status_label.pack(side=tk.RIGHT, padx=(10, 0))

    # Notebook tabs
    notebook = ttk.Notebook(main)
    notebook.pack(fill=tk.BOTH, expand=True)

    dash_tab = ttk.Frame(notebook, padding=10)
    rules_tab = ttk.Frame(notebook, padding=10)
    notebook.add(dash_tab, text="Dashboard & Logs")
    notebook.add(rules_tab, text="Sorting Rules")

    # --- Dashboard tab ---
    settings_frame = ttk.LabelFrame(dash_tab, text="Settings", padding=10)
    settings_frame.pack(fill=tk.X, pady=(0, 10))
    settings_frame.columnconfigure(1, weight=1)

    ttk.Label(settings_frame, text="Downloads Folder:").grid(row=0, column=0, sticky=tk.W, padx=(0, 8), pady=4)
    dir_entry = ttk.Entry(settings_frame, textvariable=dir_var)
    dir_entry.grid(row=0, column=1, sticky=tk.EW, pady=4)

    def on_browse() -> None:
        chosen = filedialog.askdirectory(initialdir=dir_var.get() or str(Path.home()))
        if chosen:
            dir_var.set(chosen)

    ttk.Button(settings_frame, text="Browse...", command=on_browse).grid(row=0, column=2, padx=(8, 0), pady=4)

    ttk.Label(settings_frame, text="Run Every (minutes):").grid(row=1, column=0, sticky=tk.W, padx=(0, 8), pady=4)
    interval_spin = ttk.Spinbox(settings_frame, from_=1, to=1440, textvariable=interval_min_var, width=8)
    interval_spin.grid(row=1, column=1, sticky=tk.W, pady=4)

    ttk.Checkbutton(
        settings_frame,
        text="Dry run (preview without moving files)",
        variable=dry_run_var,
    ).grid(row=1, column=1, sticky=tk.E, pady=4)

    def on_toggle_autostart() -> None:
        want_enabled = autostart_var.get()
        try:
            if want_enabled:
                cfg = current_config()
                auto = enable_autostart(
                    cfg,
                    config_path=resolved_config_path,
                    dry_run=dry_run_var.get(),
                )
                feedback_var.set(f"Auto-start ENABLED ({auto.mechanism}) — {auto.detail}")
            else:
                auto = disable_autostart(state_dir=initial_config.state_dir)
                feedback_var.set(f"Auto-start DISABLED — {auto.detail}")
        except Exception as exc:
            autostart_var.set(get_autostart_status().enabled)
            messagebox.showerror("Auto-Start Error", str(exc))
            feedback_var.set(f"Auto-start update failed: {exc}")
        root.after(200, lambda: (refresh_status(), refresh_logs()))

    autostart_check = ttk.Checkbutton(
        settings_frame,
        text="Auto-run on login / reboot (one-time setup)",
        variable=autostart_var,
        command=on_toggle_autostart,
    )
    autostart_check.grid(row=2, column=0, columnspan=3, sticky=tk.W, pady=(6, 0))

    # Action buttons
    actions = ttk.Frame(dash_tab)
    actions.pack(fill=tk.X, pady=(0, 10))

    start_btn = ttk.Button(actions, text="Start Background Daemon")
    stop_btn = ttk.Button(actions, text="Stop Daemon")
    sort_btn = ttk.Button(actions, text="Sort Now")
    open_btn = ttk.Button(actions, text="Open Folder")

    start_btn.pack(side=tk.LEFT, padx=(0, 6))
    stop_btn.pack(side=tk.LEFT, padx=(0, 6))
    sort_btn.pack(side=tk.LEFT, padx=(0, 6))
    open_btn.pack(side=tk.RIGHT)

    # Log viewer
    log_frame = ttk.LabelFrame(dash_tab, text="Activity Log", padding=6)
    log_frame.pack(fill=tk.BOTH, expand=True)

    log_text = scrolledtext.ScrolledText(log_frame, wrap=tk.WORD, height=12, state=tk.DISABLED, font=("Monospace", 9))
    log_text.pack(fill=tk.BOTH, expand=True)

    # Footer status bar
    footer = ttk.Label(main, textvariable=feedback_var, style="Subtitle.TLabel")
    footer.pack(fill=tk.X, pady=(8, 0))

    # --- Rules tab ---
    tree_frame = ttk.Frame(rules_tab)
    tree_frame.pack(fill=tk.BOTH, expand=True)

    columns = ("category", "extensions")
    rules_tree = ttk.Treeview(tree_frame, columns=columns, show="headings", height=12)
    rules_tree.heading("category", text="Subfolder Name")
    rules_tree.heading("extensions", text="File Extensions")
    rules_tree.column("category", width=160, stretch=False)
    rules_tree.column("extensions", width=500, stretch=True)

    rules_scroll = ttk.Scrollbar(tree_frame, orient=tk.VERTICAL, command=rules_tree.yview)
    rules_tree.configure(yscrollcommand=rules_scroll.set)
    rules_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    rules_scroll.pack(side=tk.RIGHT, fill=tk.Y)

    rules_actions = ttk.Frame(rules_tab)
    rules_actions.pack(fill=tk.X, pady=(8, 0))

    def load_rules_table() -> None:
        for item in rules_tree.get_children():
            rules_tree.delete(item)
        try:
            cfg = load_config(config_path=resolved_config_path, state_dir=initial_config.state_dir)
        except Exception as exc:
            messagebox.showerror("Rules Error", str(exc))
            return
        for category, exts in cfg.categories.items():
            rules_tree.insert("", tk.END, values=(category, ", ".join(exts)))
        rules_tree.insert("", tk.END, values=(cfg.fallback_category, "(all other extensions)"))

    def open_path_with_default_app(path: Path) -> None:
        try:
            if sys.platform.startswith("linux"):
                subprocess.Popen(["xdg-open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            elif os.name == "nt":
                os.startfile(str(path))  # type: ignore[attr-defined]
        except Exception as exc:
            messagebox.showerror("Open Failed", f"Could not open '{path}':\n{exc}")

    ttk.Button(
        rules_actions,
        text="Open rules.json",
        command=lambda: open_path_with_default_app(resolved_config_path),
    ).pack(side=tk.LEFT, padx=(0, 6))
    ttk.Button(rules_actions, text="Reload Rules", command=load_rules_table).pack(side=tk.LEFT)

    # --- Helpers & callbacks ---
    def refresh_logs() -> None:
        log_file = initial_config.log_file
        if not log_file.is_file():
            content = f"No log entries yet.\nLog path: {log_file}\n"
        else:
            try:
                with log_file.open("r", encoding="utf-8") as fh:
                    content = "".join(deque(fh, maxlen=150))
            except OSError as exc:
                content = f"Could not read log file: {exc}\n"

        log_text.configure(state=tk.NORMAL)
        current = log_text.get("1.0", tk.END)
        if current != content + "\n" and current != content:
            log_text.delete("1.0", tk.END)
            log_text.insert(tk.END, content)
            log_text.see(tk.END)
        log_text.configure(state=tk.DISABLED)

    def refresh_status() -> None:
        pid = read_pid(initial_config.pid_file)
        auto = get_autostart_status()
        autostart_var.set(auto.enabled)
        if pid is not None:
            status_var.set(f"RUNNING (PID {pid})" + (" • AUTO" if auto.enabled else ""))
            status_label.configure(style="Running.TLabel")
            start_btn.configure(state=tk.DISABLED)
            stop_btn.configure(state=tk.NORMAL)
        elif auto.enabled:
            status_var.set("AUTO-START ON")
            status_label.configure(style="Running.TLabel")
            start_btn.configure(state=tk.NORMAL)
            stop_btn.configure(state=tk.DISABLED)
        else:
            status_var.set("STOPPED")
            status_label.configure(style="Stopped.TLabel")
            start_btn.configure(state=tk.NORMAL)
            stop_btn.configure(state=tk.DISABLED)

    def on_start() -> None:
        try:
            cfg = current_config()
            save_settings(cfg, config_path=resolved_config_path, dry_run=dry_run_var.get())
            pid = start_background_process(
                cfg,
                config_path=resolved_config_path,
                dry_run=dry_run_var.get(),
            )
            feedback_var.set(f"Daemon started (PID {pid}) — running every {cfg.interval_seconds // 60} min.")
        except Exception as exc:
            messagebox.showerror("Start Failed", str(exc))
            feedback_var.set(f"Failed to start daemon: {exc}")
        refresh_status()
        refresh_logs()

    def on_stop() -> None:
        try:
            stopped = stop_background_process(initial_config.pid_file)
            feedback_var.set("Daemon stopped." if stopped else "Daemon was not running.")
        except Exception as exc:
            messagebox.showerror("Stop Failed", str(exc))
        root.after(200, lambda: (refresh_status(), refresh_logs()))

    def on_sort_now() -> None:
        nonlocal sorting_busy
        if sorting_busy:
            return
        try:
            cfg = current_config()
        except Exception as exc:
            messagebox.showerror("Config Error", str(exc))
            return

        sorting_busy = True
        dry_run = dry_run_var.get()
        sort_btn.configure(state=tk.DISABLED)
        feedback_var.set("Sorting..." if not dry_run else "Running dry-run preview...")

        def _worker() -> None:
            try:
                report = sort_downloads(cfg, dry_run=dry_run)
                msg = f"Done — {report.summary(dry_run=dry_run)}"
            except Exception as exc:
                msg = f"Error: {exc}"

            def _done() -> None:
                nonlocal sorting_busy
                sorting_busy = False
                sort_btn.configure(state=tk.NORMAL)
                feedback_var.set(msg)
                refresh_logs()

            root.after(0, _done)

        threading.Thread(target=_worker, name="GUISortOnce", daemon=True).start()

    def on_open_folder() -> None:
        folder = Path(dir_var.get().strip() or str(initial_config.target_dir))
        if not folder.exists():
            messagebox.showwarning("Folder Not Found", f"Folder does not exist:\n{folder}")
            return
        open_path_with_default_app(folder)

    start_btn.configure(command=on_start)
    stop_btn.configure(command=on_stop)
    sort_btn.configure(command=on_sort_now)
    open_btn.configure(command=on_open_folder)

    def poll() -> None:
        refresh_status()
        refresh_logs()
        root.after(POLL_INTERVAL_MS, poll)

    load_rules_table()
    poll()
    root.mainloop()
    return 0
