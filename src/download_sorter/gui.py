"""Cross-platform Tkinter desktop application for AutoSort."""

from __future__ import annotations

import datetime as dt
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Sequence

from . import APP_NAME, __version__
from .autostart import (
    AutostartStatus,
    disable_autostart,
    enable_autostart,
    get_autostart_status,
)
from .config import (
    DEFAULT_IGNORE_EXTENSIONS,
    DEFAULT_IGNORE_NAMES,
    DEFAULT_IGNORE_PATTERNS,
    DUPLICATE_MODES,
    DUPLICATE_MODE_LABELS,
    SORT_MODES,
    SORT_MODE_LABELS,
    FolderRule,
    SorterConfig,
    ensure_writable_rules_file,
    export_profile,
    get_quick_add_folders,
    import_profile,
    load_config,
    load_raw_rules,
    reset_rules_to_default,
    resolve_default_rules_path,
    save_rules,
    save_settings,
)
from .daemon import (
    configure_logging,
    read_pid,
    restart_background_process,
    start_background_process,
    stop_background_process,
)
from .history import (
    SortBatch,
    clean_empty_folders,
    load_history,
    load_stats,
    undo_batch,
)
from .organizer import SortReport, sort_all_folders
from .runtime import asset_path, open_path_with_default_app

POLL_INTERVAL_MS = 2000
AUTOSTART_CACHE_SECONDS = 30.0


def _import_tk() -> tuple[Any, Any, Any, Any, Any, Any]:
    """Import tkinter lazily so the CLI continues to work without Tk installed."""
    try:
        import tkinter as tk
        from tkinter import filedialog, messagebox, scrolledtext, simpledialog, ttk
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
    return tk, ttk, filedialog, messagebox, scrolledtext, simpledialog


def _format_timestamp(ts: float | None) -> str:
    if not ts:
        return "Never"
    when = dt.datetime.fromtimestamp(ts)
    today = dt.date.today()
    if when.date() == today:
        return f"Today {when.strftime('%H:%M')}"
    return when.strftime("%Y-%m-%d %H:%M")


def _format_countdown(next_ts: float | None) -> str:
    if not next_ts:
        return "Idle"
    remaining = int(round(next_ts - time.time()))
    if remaining <= 0:
        return "Due now"
    hours, rem = divmod(remaining, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours > 0:
        return f"in {hours}h {minutes:02d}m"
    if minutes > 0:
        return f"in {minutes}m {seconds:02d}s"
    return f"in {seconds}s"


def _parse_csv(text: str) -> list[str]:
    return [part.strip() for part in text.split(",") if part.strip()]


def _safe_int(tk_module: Any, var: Any, fallback: int, minimum: int = 1, maximum: int = 100000) -> int:
    try:
        value = int(var.get())
    except (tk_module.TclError, ValueError, TypeError):
        return fallback
    return max(minimum, min(maximum, value))


def _set_window_icon(tk_module: Any, root: Any) -> None:
    png_path = asset_path("autosort.png")
    if png_path.is_file():
        try:
            icon = tk_module.PhotoImage(file=str(png_path))
            root.iconphoto(True, icon)
            root._autosort_icon_ref = icon  # Keep reference alive
        except Exception:
            pass


def _open_folder_editor_dialog(
    tk: Any,
    ttk: Any,
    filedialog: Any,
    messagebox: Any,
    parent: Any,
    folder: FolderRule,
    title: str = "Folder Options",
) -> FolderRule | None:
    """Modal dialog to configure a single watched folder."""
    result: list[FolderRule | None] = [None]
    dialog = tk.Toplevel(parent)
    dialog.title(title)
    dialog.transient(parent)
    dialog.grab_set()
    dialog.resizable(True, False)
    dialog.geometry("540x330")

    frame = ttk.Frame(dialog, padding=14)
    frame.pack(fill=tk.BOTH, expand=True)
    frame.columnconfigure(1, weight=1)

    ttk.Label(frame, text="Folder Path:").grid(row=0, column=0, sticky=tk.W, pady=4, padx=(0, 8))
    path_var = tk.StringVar(value=str(folder.path))
    ttk.Entry(frame, textvariable=path_var, state="readonly").grid(row=0, column=1, columnspan=2, sticky=tk.EW, pady=4)

    ttk.Label(frame, text="Display Label:").grid(row=1, column=0, sticky=tk.W, pady=4, padx=(0, 8))
    label_var = tk.StringVar(value=folder.label or folder.path.name)
    ttk.Entry(frame, textvariable=label_var).grid(row=1, column=1, columnspan=2, sticky=tk.EW, pady=4)

    enabled_var = tk.BooleanVar(value=folder.enabled)
    ttk.Checkbutton(frame, text="Active (include when sorting & in daemon)", variable=enabled_var).grid(
        row=2, column=1, columnspan=2, sticky=tk.W, pady=4
    )

    ttk.Label(frame, text="Sort Mode:").grid(row=3, column=0, sticky=tk.W, pady=4, padx=(0, 8))
    mode_labels = [SORT_MODE_LABELS[m] for m in SORT_MODES]
    mode_var = tk.StringVar(value=SORT_MODE_LABELS.get(folder.sort_mode, mode_labels[0]))
    mode_combo = ttk.Combobox(frame, textvariable=mode_var, values=mode_labels, state="readonly")
    mode_combo.grid(row=3, column=1, columnspan=2, sticky=tk.EW, pady=4)

    ttk.Label(frame, text="Destination:").grid(row=4, column=0, sticky=tk.W, pady=4, padx=(0, 8))
    dest_var = tk.StringVar(value=str(folder.destination_dir) if folder.destination_dir else "")
    ttk.Entry(frame, textvariable=dest_var).grid(row=4, column=1, sticky=tk.EW, pady=4)

    def _browse_dest() -> None:
        chosen = filedialog.askdirectory(initialdir=dest_var.get() or str(folder.path))
        if chosen:
            dest_var.set(chosen)

    dest_btns = ttk.Frame(frame)
    dest_btns.grid(row=4, column=2, padx=(6, 0), pady=4)
    ttk.Button(dest_btns, text="Browse", width=7, command=_browse_dest).pack(side=tk.LEFT)
    ttk.Button(dest_btns, text="Clear", width=6, command=lambda: dest_var.set("")).pack(side=tk.LEFT, padx=(4, 0))

    ttk.Label(
        frame,
        text="(Leave destination empty to organize into subfolders inside this folder.)",
        style="Subtitle.TLabel",
    ).grid(row=5, column=1, columnspan=2, sticky=tk.W, pady=(0, 4))

    ttk.Label(frame, text="Ignore Patterns:").grid(row=6, column=0, sticky=tk.W, pady=4, padx=(0, 8))
    ignore_var = tk.StringVar(value=", ".join(folder.ignore_patterns))
    ttk.Entry(frame, textvariable=ignore_var).grid(row=6, column=1, columnspan=2, sticky=tk.EW, pady=4)

    ttk.Label(frame, text="Min Age (sec):").grid(row=7, column=0, sticky=tk.W, pady=4, padx=(0, 8))
    age_var = tk.StringVar(value="" if folder.min_file_age_seconds is None else str(folder.min_file_age_seconds))
    ttk.Entry(frame, textvariable=age_var, width=12).grid(row=7, column=1, sticky=tk.W, pady=4)
    ttk.Label(frame, text="(blank = use global rule)", style="Subtitle.TLabel").grid(row=7, column=1, sticky=tk.E, pady=4)

    btn_row = ttk.Frame(frame)
    btn_row.grid(row=8, column=0, columnspan=3, sticky=tk.E, pady=(14, 0))

    def _on_save() -> None:
        raw_age = age_var.get().strip()
        min_age: int | None = None
        if raw_age:
            try:
                min_age = max(0, int(raw_age))
            except ValueError:
                messagebox.showerror("Invalid Age", "Min Age must be a whole number or blank.", parent=dialog)
                return

        selected_label = mode_var.get()
        selected_mode = next(
            (m for m, lbl in SORT_MODE_LABELS.items() if lbl == selected_label),
            "category",
        )
        dest_text = dest_var.get().strip()
        result[0] = FolderRule(
            path=folder.path,
            enabled=enabled_var.get(),
            label=label_var.get().strip(),
            sort_mode=selected_mode,
            destination_dir=Path(dest_text) if dest_text else None,
            ignore_patterns=tuple(_parse_csv(ignore_var.get())),
            min_file_age_seconds=min_age,
        )
        dialog.destroy()

    ttk.Button(btn_row, text="Cancel", command=dialog.destroy).pack(side=tk.LEFT, padx=(0, 6))
    ttk.Button(btn_row, text="Save Folder", command=_on_save).pack(side=tk.LEFT)

    parent.wait_window(dialog)
    return result[0]


def _open_category_dialog(
    tk: Any,
    ttk: Any,
    messagebox: Any,
    parent: Any,
    title: str,
    name: str = "",
    extensions: Sequence[str] = (),
) -> tuple[str, list[str]] | None:
    """Modal dialog for adding or editing a category rule."""
    result: list[tuple[str, list[str]] | None] = [None]
    dialog = tk.Toplevel(parent)
    dialog.title(title)
    dialog.transient(parent)
    dialog.grab_set()
    dialog.geometry("460x200")

    frame = ttk.Frame(dialog, padding=14)
    frame.pack(fill=tk.BOTH, expand=True)
    frame.columnconfigure(1, weight=1)

    ttk.Label(frame, text="Subfolder Name:").grid(row=0, column=0, sticky=tk.W, pady=6, padx=(0, 8))
    name_var = tk.StringVar(value=name)
    name_entry = ttk.Entry(frame, textvariable=name_var)
    name_entry.grid(row=0, column=1, sticky=tk.EW, pady=6)

    ttk.Label(frame, text="Extensions:").grid(row=1, column=0, sticky=tk.NW, pady=6, padx=(0, 8))
    exts_var = tk.StringVar(value=", ".join(extensions))
    ttk.Entry(frame, textvariable=exts_var).grid(row=1, column=1, sticky=tk.EW, pady=6)
    ttk.Label(
        frame,
        text="Comma-separated, e.g. .pdf, .docx, .tar.gz",
        style="Subtitle.TLabel",
    ).grid(row=2, column=1, sticky=tk.W)

    btns = ttk.Frame(frame)
    btns.grid(row=3, column=0, columnspan=2, sticky=tk.E, pady=(16, 0))

    def _ok() -> None:
        cat_name = name_var.get().strip()
        if not cat_name:
            messagebox.showerror("Missing Name", "Please enter a subfolder/category name.", parent=dialog)
            return
        parsed_exts = _parse_csv(exts_var.get())
        if not parsed_exts:
            messagebox.showerror("Missing Extensions", "Please enter at least one file extension.", parent=dialog)
            return
        result[0] = (cat_name, parsed_exts)
        dialog.destroy()

    ttk.Button(btns, text="Cancel", command=dialog.destroy).pack(side=tk.LEFT, padx=(0, 6))
    ttk.Button(btns, text="OK", command=_ok).pack(side=tk.LEFT)

    name_entry.focus_set()
    parent.wait_window(dialog)
    return result[0]


def _open_preview_dialog(
    tk: Any,
    ttk: Any,
    parent: Any,
    report: SortReport,
    on_apply: Any,
) -> None:
    """Display a structured dry-run preview table with an Apply button."""
    dialog = tk.Toplevel(parent)
    dialog.title(f"{APP_NAME} — Preview Changes")
    dialog.transient(parent)
    dialog.geometry("820x480")
    dialog.minsize(640, 360)

    outer = ttk.Frame(dialog, padding=12)
    outer.pack(fill=tk.BOTH, expand=True)

    summary_text = (
        f"To move: {len(report.moved)}   •   "
        f"Duplicates: {len(report.duplicates)}   •   "
        f"New folders: {len(report.created_folders)}   •   "
        f"Skipped: {len(report.skipped)}   •   "
        f"Errors: {len(report.errors)}"
    )
    ttk.Label(outer, text=summary_text, font=("TkDefaultFont", 10, "bold")).pack(anchor=tk.W, pady=(0, 8))

    hide_skipped_var = tk.BooleanVar(value=True)
    ttk.Checkbutton(
        outer,
        text="Hide skipped files",
        variable=hide_skipped_var,
        command=lambda: _populate(),
    ).pack(anchor=tk.W, pady=(0, 6))

    tree_frame = ttk.Frame(outer)
    tree_frame.pack(fill=tk.BOTH, expand=True)

    cols = ("action", "folder", "file", "detail")
    tree = ttk.Treeview(tree_frame, columns=cols, show="headings")
    tree.heading("action", text="Action")
    tree.heading("folder", text="Source Folder")
    tree.heading("file", text="File")
    tree.heading("detail", text="Destination / Reason")
    tree.column("action", width=105, stretch=False)
    tree.column("folder", width=150, stretch=False)
    tree.column("file", width=210, stretch=True)
    tree.column("detail", width=310, stretch=True)

    scroll = ttk.Scrollbar(tree_frame, orient=tk.VERTICAL, command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    scroll.pack(side=tk.RIGHT, fill=tk.Y)

    def _populate() -> None:
        for row_id in tree.get_children():
            tree.delete(row_id)
        hide = hide_skipped_var.get()
        for item in report.items:
            if hide and item.action == "skip":
                continue
            action_label = {
                "move": "MOVE",
                "duplicate_move": "DUPLICATE",
                "duplicate_skip": "SKIP DUP",
                "skip": "SKIP",
                "error": "ERROR",
            }.get(item.action, item.action.upper())
            if item.action in ("move", "duplicate_move") and item.dst is not None:
                detail = f"{item.category}/{item.dst.name}"
                if item.will_create_folder:
                    detail += "  [new folder]"
            else:
                detail = item.reason
            tree.insert(
                "",
                tk.END,
                values=(action_label, item.source_folder.name, item.src.name, detail),
            )

    _populate()

    btn_row = ttk.Frame(outer)
    btn_row.pack(fill=tk.X, pady=(10, 0))
    has_changes = bool(report.moved or report.duplicates)

    def _apply_and_close() -> None:
        dialog.destroy()
        on_apply()

    if has_changes:
        ttk.Button(btn_row, text="Apply Changes Now", command=_apply_and_close).pack(side=tk.RIGHT)
    ttk.Button(btn_row, text="Close", command=dialog.destroy).pack(side=tk.RIGHT, padx=(0, 8))


def launch_gui(
    target_dir: Path | None = None,
    target_dirs: Sequence[Path] | None = None,
    config_path: Path | None = None,
    state_dir: Path | None = None,
    interval_seconds: int | None = None,
) -> int:
    """Create and run the AutoSort Tkinter desktop application."""
    tk, ttk, filedialog, messagebox, scrolledtext, _simpledialog = _import_tk()

    explicit_config_path = Path(config_path).expanduser().resolve() if config_path else None
    cli_dirs: list[Path] | None = None
    if target_dirs:
        cli_dirs = list(target_dirs)
    elif target_dir is not None:
        cli_dirs = [target_dir]

    initial_config = load_config(
        config_path=explicit_config_path,
        target_dirs=cli_dirs,
        interval_seconds=interval_seconds,
        state_dir=state_dir,
        use_saved_settings=True,
    )
    configure_logging(initial_config.log_file, to_console=False)

    root = tk.Tk()
    root.title(f"{APP_NAME} — Multi-Folder Organizer")
    root.geometry("900x650")
    root.minsize(740, 520)
    _set_window_icon(tk, root)

    style = ttk.Style(root)
    if "clam" in style.theme_names():
        style.theme_use("clam")

    style.configure("Title.TLabel", font=("TkDefaultFont", 16, "bold"), foreground="#0f172a")
    style.configure("Version.TLabel", font=("TkDefaultFont", 9), foreground="#64748b")
    style.configure("Subtitle.TLabel", foreground="#64748b", font=("TkDefaultFont", 9))
    style.configure("Running.TLabel", foreground="#15803d", font=("TkDefaultFont", 10, "bold"))
    style.configure("Stopped.TLabel", foreground="#64748b", font=("TkDefaultFont", 10, "bold"))
    style.configure("Card.TFrame", background="#f8fafc", relief="solid", borderwidth=1)
    style.configure("CardTitle.TLabel", background="#f8fafc", foreground="#64748b", font=("TkDefaultFont", 8, "bold"))
    style.configure("CardValue.TLabel", background="#f8fafc", foreground="#0f172a", font=("TkDefaultFont", 12, "bold"))

    # Mutable application state
    state_dir_resolved = initial_config.state_dir
    folders_state: list[FolderRule] = list(initial_config.folders or ())
    categories_state: dict[str, list[str]] = {}
    history_batches: list[SortBatch] = []
    busy = False
    cached_autostart = AutostartStatus(enabled=False, mechanism="unknown", location=None, detail="")
    last_autostart_check = 0.0

    # Tk variables
    interval_min_var = tk.IntVar(value=max(1, round(initial_config.interval_seconds / 60)))
    dup_label_var = tk.StringVar(
        value=DUPLICATE_MODE_LABELS.get(initial_config.duplicate_mode, DUPLICATE_MODE_LABELS["rename"])
    )
    notify_var = tk.BooleanVar(value=initial_config.notify_on_sort)
    dry_run_var = tk.BooleanVar(value=False)
    autostart_var = tk.BooleanVar(value=False)
    status_var = tk.StringVar(value="STOPPED")
    feedback_var = tk.StringVar(value="Ready.")
    folders_summary_var = tk.StringVar(value="")
    metric_folders_var = tk.StringVar(value="0 / 0")
    metric_sorted_var = tk.StringVar(value="0")
    metric_last_var = tk.StringVar(value="Never")
    metric_next_var = tk.StringVar(value="Idle")

    # Rules tab global variables
    fallback_var = tk.StringVar(value=initial_config.fallback_category)
    min_age_var = tk.IntVar(value=initial_config.min_file_age_seconds)
    ignore_exts_var = tk.StringVar(value=", ".join(initial_config.ignore_extensions))
    ignore_names_var = tk.StringVar(value=", ".join(initial_config.ignore_names))
    ignore_patterns_var = tk.StringVar(value=", ".join(initial_config.ignore_patterns))

    def active_rules_path_for_read() -> Path:
        return explicit_config_path if explicit_config_path is not None else resolve_default_rules_path(state_dir_resolved)

    def current_dup_mode() -> str:
        lbl = dup_label_var.get()
        return next((m for m, text in DUPLICATE_MODE_LABELS.items() if text == lbl), "rename")

    def build_current_config() -> SorterConfig:
        minutes = _safe_int(tk, interval_min_var, fallback=60, minimum=1, maximum=10080)
        return load_config(
            config_path=active_rules_path_for_read(),
            folders=folders_state,
            interval_seconds=minutes * 60,
            duplicate_mode=current_dup_mode(),
            notify_on_sort=notify_var.get(),
            state_dir=state_dir_resolved,
        )

    def persist_settings(show_feedback: bool = True) -> SorterConfig:
        cfg = build_current_config()
        save_settings(cfg, config_path=explicit_config_path, dry_run=dry_run_var.get())
        refresh_folder_views()
        if show_feedback:
            note = " (daemon reloads automatically)" if read_pid(cfg.pid_file) is not None else ""
            feedback_var.set(f"Settings saved{note}.")
        return cfg

    # --- Layout ---
    main = ttk.Frame(root, padding=14)
    main.pack(fill=tk.BOTH, expand=True)

    # Header
    header = ttk.Frame(main)
    header.pack(fill=tk.X, pady=(0, 10))
    title_box = ttk.Frame(header)
    title_box.pack(side=tk.LEFT, fill=tk.X, expand=True)

    title_row = ttk.Frame(title_box)
    title_row.pack(anchor=tk.W)
    ttk.Label(title_row, text=APP_NAME, style="Title.TLabel").pack(side=tk.LEFT)
    ttk.Label(title_row, text=f"  v{__version__}", style="Version.TLabel").pack(side=tk.LEFT, pady=(4, 0))
    ttk.Label(
        title_box,
        text="Automatically organize multiple selected folders into clean category or date subfolders.",
        style="Subtitle.TLabel",
    ).pack(anchor=tk.W)

    status_label = ttk.Label(header, textvariable=status_var, style="Stopped.TLabel")
    status_label.pack(side=tk.RIGHT, padx=(10, 0))

    # Metrics strip
    metrics = ttk.Frame(main)
    metrics.pack(fill=tk.X, pady=(0, 10))
    for col_idx, (label_text, var) in enumerate(
        (
            ("WATCHED FOLDERS", metric_folders_var),
            ("FILES ORGANIZED", metric_sorted_var),
            ("LAST SORT", metric_last_var),
            ("NEXT RUN", metric_next_var),
        )
    ):
        metrics.columnconfigure(col_idx, weight=1, uniform="metric")
        card = ttk.Frame(metrics, style="Card.TFrame", padding=(10, 6))
        card.grid(row=0, column=col_idx, sticky=tk.EW, padx=(0 if col_idx == 0 else 6, 0))
        ttk.Label(card, text=label_text, style="CardTitle.TLabel").pack(anchor=tk.W)
        ttk.Label(card, textvariable=var, style="CardValue.TLabel").pack(anchor=tk.W)

    # Tabs
    notebook = ttk.Notebook(main)
    notebook.pack(fill=tk.BOTH, expand=True)

    dash_tab = ttk.Frame(notebook, padding=10)
    folders_tab = ttk.Frame(notebook, padding=10)
    rules_tab = ttk.Frame(notebook, padding=10)
    history_tab = ttk.Frame(notebook, padding=10)

    notebook.add(dash_tab, text="  Dashboard  ")
    notebook.add(folders_tab, text="  Folders  ")
    notebook.add(rules_tab, text="  Sorting Rules  ")
    notebook.add(history_tab, text="  History & Undo  ")

    # ============================================================
    # TAB 1: DASHBOARD
    # ============================================================
    folders_card = ttk.LabelFrame(dash_tab, text="Selected Folders", padding=10)
    folders_card.pack(fill=tk.X, pady=(0, 8))
    folders_card.columnconfigure(0, weight=1)
    ttk.Label(folders_card, textvariable=folders_summary_var, wraplength=660, justify=tk.LEFT).grid(
        row=0, column=0, sticky=tk.W
    )
    ttk.Button(
        folders_card,
        text="Manage Folders...",
        command=lambda: notebook.select(folders_tab),
    ).grid(row=0, column=1, padx=(10, 0))

    sched_frame = ttk.LabelFrame(dash_tab, text="Schedule & Preferences", padding=10)
    sched_frame.pack(fill=tk.X, pady=(0, 8))
    sched_frame.columnconfigure(3, weight=1)

    ttk.Label(sched_frame, text="Run every (min):").grid(row=0, column=0, sticky=tk.W, padx=(0, 6), pady=3)
    interval_spin = ttk.Spinbox(sched_frame, from_=1, to=10080, textvariable=interval_min_var, width=8)
    interval_spin.grid(row=0, column=1, sticky=tk.W, pady=3)

    ttk.Label(sched_frame, text="Duplicates:").grid(row=0, column=2, sticky=tk.E, padx=(16, 6), pady=3)
    dup_combo = ttk.Combobox(
        sched_frame,
        textvariable=dup_label_var,
        values=[DUPLICATE_MODE_LABELS[m] for m in DUPLICATE_MODES],
        state="readonly",
        width=28,
    )
    dup_combo.grid(row=0, column=3, sticky=tk.W, pady=3)
    dup_combo.bind("<<ComboboxSelected>>", lambda _e: persist_settings())

    ttk.Button(sched_frame, text="Save Settings", command=lambda: persist_settings()).grid(
        row=0, column=4, padx=(8, 0), pady=3
    )

    opts_row = ttk.Frame(sched_frame)
    opts_row.grid(row=1, column=0, columnspan=5, sticky=tk.W, pady=(6, 0))

    def on_toggle_autostart() -> None:
        nonlocal cached_autostart, last_autostart_check
        want_enabled = autostart_var.get()
        try:
            if want_enabled:
                cfg = build_current_config()
                auto = enable_autostart(
                    cfg,
                    config_path=explicit_config_path,
                    dry_run=dry_run_var.get(),
                )
                cached_autostart = auto
                last_autostart_check = time.time()
                feedback_var.set(f"Auto-start ENABLED ({auto.mechanism}) — {auto.detail}")
            else:
                auto = disable_autostart(state_dir=state_dir_resolved)
                cached_autostart = auto
                last_autostart_check = time.time()
                feedback_var.set(f"Auto-start DISABLED — {auto.detail}")
        except Exception as exc:
            cached_autostart = get_autostart_status()
            last_autostart_check = time.time()
            autostart_var.set(cached_autostart.enabled)
            messagebox.showerror("Auto-Start Error", str(exc), parent=root)
            feedback_var.set(f"Auto-start update failed: {exc}")
        root.after(200, lambda: (refresh_status(), refresh_logs()))

    ttk.Checkbutton(
        opts_row,
        text="Auto-run on login / reboot",
        variable=autostart_var,
        command=on_toggle_autostart,
    ).pack(side=tk.LEFT, padx=(0, 16))
    ttk.Checkbutton(
        opts_row,
        text="Notify when files are sorted",
        variable=notify_var,
        command=lambda: persist_settings(),
    ).pack(side=tk.LEFT, padx=(0, 16))
    ttk.Checkbutton(
        opts_row,
        text="Dry run (preview only)",
        variable=dry_run_var,
    ).pack(side=tk.LEFT)

    # Action bar
    actions = ttk.Frame(dash_tab)
    actions.pack(fill=tk.X, pady=(0, 8))

    start_btn = ttk.Button(actions, text="Start Daemon")
    stop_btn = ttk.Button(actions, text="Stop Daemon")
    restart_btn = ttk.Button(actions, text="Restart Daemon")
    sort_btn = ttk.Button(actions, text="Sort All Now")
    preview_btn = ttk.Button(actions, text="Preview Changes")
    undo_btn = ttk.Button(actions, text="Undo Last")
    clean_btn = ttk.Button(actions, text="Clean Empty")

    start_btn.pack(side=tk.LEFT, padx=(0, 5))
    stop_btn.pack(side=tk.LEFT, padx=(0, 5))
    restart_btn.pack(side=tk.LEFT, padx=(0, 12))
    sort_btn.pack(side=tk.LEFT, padx=(0, 5))
    preview_btn.pack(side=tk.LEFT, padx=(0, 5))
    undo_btn.pack(side=tk.RIGHT, padx=(5, 0))
    clean_btn.pack(side=tk.RIGHT)

    # Activity Log
    log_frame = ttk.LabelFrame(dash_tab, text="Activity Log", padding=6)
    log_frame.pack(fill=tk.BOTH, expand=True)

    log_text = scrolledtext.ScrolledText(
        log_frame,
        wrap=tk.WORD,
        height=10,
        state=tk.DISABLED,
        font=("TkFixedFont", 9),
    )
    log_text.pack(fill=tk.BOTH, expand=True)

    log_tools = ttk.Frame(log_frame)
    log_tools.pack(fill=tk.X, pady=(4, 0))

    def on_copy_log() -> None:
        root.clipboard_clear()
        root.clipboard_append(log_text.get("1.0", tk.END))
        feedback_var.set("Log copied to clipboard.")

    def on_clear_log() -> None:
        log_file = initial_config.log_file
        if messagebox.askyesno("Clear Log", "Clear the activity log file?", parent=root):
            try:
                log_file.parent.mkdir(parents=True, exist_ok=True)
                log_file.write_text("", encoding="utf-8")
                refresh_logs()
                feedback_var.set("Activity log cleared.")
            except OSError as exc:
                messagebox.showerror("Clear Log Failed", str(exc), parent=root)

    ttk.Button(log_tools, text="Copy Log", command=on_copy_log).pack(side=tk.LEFT, padx=(0, 5))
    ttk.Button(log_tools, text="Clear Log", command=on_clear_log).pack(side=tk.LEFT, padx=(0, 5))
    ttk.Button(
        log_tools,
        text="Open Log Folder",
        command=lambda: _open_safe(state_dir_resolved),
    ).pack(side=tk.RIGHT)

    # ============================================================
    # TAB 2: FOLDERS
    # ============================================================
    folder_toolbar1 = ttk.Frame(folders_tab)
    folder_toolbar1.pack(fill=tk.X, pady=(0, 6))

    add_folder_btn = ttk.Button(folder_toolbar1, text="Add Folder...")
    quick_add_btn = ttk.Menubutton(folder_toolbar1, text="Quick Add")
    quick_menu = tk.Menu(quick_add_btn, tearoff=False)
    quick_add_btn.configure(menu=quick_menu)
    edit_folder_btn = ttk.Button(folder_toolbar1, text="Edit Options...")
    toggle_folder_btn = ttk.Button(folder_toolbar1, text="Toggle On/Off")
    remove_folder_btn = ttk.Button(folder_toolbar1, text="Remove")

    add_folder_btn.pack(side=tk.LEFT, padx=(0, 5))
    quick_add_btn.pack(side=tk.LEFT, padx=(0, 12))
    edit_folder_btn.pack(side=tk.LEFT, padx=(0, 5))
    toggle_folder_btn.pack(side=tk.LEFT, padx=(0, 5))
    remove_folder_btn.pack(side=tk.LEFT)

    ftree_frame = ttk.Frame(folders_tab)
    ftree_frame.pack(fill=tk.BOTH, expand=True)

    fcols = ("enabled", "label", "path", "mode", "dest", "status")
    folders_tree = ttk.Treeview(ftree_frame, columns=fcols, show="headings", selectmode="browse")
    folders_tree.heading("enabled", text="On")
    folders_tree.heading("label", text="Label")
    folders_tree.heading("path", text="Folder Path")
    folders_tree.heading("mode", text="Sort Mode")
    folders_tree.heading("dest", text="Destination")
    folders_tree.heading("status", text="Status")
    folders_tree.column("enabled", width=44, anchor=tk.CENTER, stretch=False)
    folders_tree.column("label", width=115, stretch=False)
    folders_tree.column("path", width=270, stretch=True)
    folders_tree.column("mode", width=140, stretch=False)
    folders_tree.column("dest", width=155, stretch=True)
    folders_tree.column("status", width=72, anchor=tk.CENTER, stretch=False)

    fscroll = ttk.Scrollbar(ftree_frame, orient=tk.VERTICAL, command=folders_tree.yview)
    folders_tree.configure(yscrollcommand=fscroll.set)
    folders_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    fscroll.pack(side=tk.RIGHT, fill=tk.Y)

    folder_toolbar2 = ttk.Frame(folders_tab)
    folder_toolbar2.pack(fill=tk.X, pady=(8, 0))
    sort_sel_btn = ttk.Button(folder_toolbar2, text="Sort Selected Folder")
    preview_sel_btn = ttk.Button(folder_toolbar2, text="Preview Selected")
    open_sel_btn = ttk.Button(folder_toolbar2, text="Open Selected Folder")
    sort_sel_btn.pack(side=tk.LEFT, padx=(0, 5))
    preview_sel_btn.pack(side=tk.LEFT, padx=(0, 5))
    open_sel_btn.pack(side=tk.RIGHT)

    ttk.Label(
        folders_tab,
        text="Tip: Double-click any folder to customize its sort mode, destination folder, ignore patterns, or minimum file age.",
        style="Subtitle.TLabel",
    ).pack(anchor=tk.W, pady=(6, 0))

    # ============================================================
    # TAB 3: SORTING RULES
    # ============================================================
    rtree_frame = ttk.Frame(rules_tab)
    rtree_frame.pack(fill=tk.BOTH, expand=True)

    rcols = ("category", "count", "extensions")
    rules_tree = ttk.Treeview(rtree_frame, columns=rcols, show="headings", selectmode="browse")
    rules_tree.heading("category", text="Subfolder Name")
    rules_tree.heading("count", text="#")
    rules_tree.heading("extensions", text="File Extensions")
    rules_tree.column("category", width=150, stretch=False)
    rules_tree.column("count", width=42, anchor=tk.CENTER, stretch=False)
    rules_tree.column("extensions", width=520, stretch=True)

    rscroll = ttk.Scrollbar(rtree_frame, orient=tk.VERTICAL, command=rules_tree.yview)
    rules_tree.configure(yscrollcommand=rscroll.set)
    rules_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    rscroll.pack(side=tk.RIGHT, fill=tk.Y)

    cat_btns = ttk.Frame(rules_tab)
    cat_btns.pack(fill=tk.X, pady=(6, 8))
    add_cat_btn = ttk.Button(cat_btns, text="Add Category...")
    edit_cat_btn = ttk.Button(cat_btns, text="Edit Category...")
    del_cat_btn = ttk.Button(cat_btns, text="Delete Category")
    add_cat_btn.pack(side=tk.LEFT, padx=(0, 5))
    edit_cat_btn.pack(side=tk.LEFT, padx=(0, 5))
    del_cat_btn.pack(side=tk.LEFT)

    global_rules_box = ttk.LabelFrame(rules_tab, text="Global Rule Options", padding=8)
    global_rules_box.pack(fill=tk.X, pady=(0, 8))
    global_rules_box.columnconfigure(1, weight=1)
    global_rules_box.columnconfigure(3, weight=1)

    ttk.Label(global_rules_box, text="Fallback folder:").grid(row=0, column=0, sticky=tk.W, padx=(0, 6), pady=3)
    ttk.Entry(global_rules_box, textvariable=fallback_var, width=18).grid(row=0, column=1, sticky=tk.EW, pady=3)
    ttk.Label(global_rules_box, text="Min age (sec):").grid(row=0, column=2, sticky=tk.E, padx=(12, 6), pady=3)
    ttk.Spinbox(global_rules_box, from_=0, to=86400, textvariable=min_age_var, width=8).grid(row=0, column=3, sticky=tk.W, pady=3)

    ttk.Label(global_rules_box, text="Ignore extensions:").grid(row=1, column=0, sticky=tk.W, padx=(0, 6), pady=3)
    ttk.Entry(global_rules_box, textvariable=ignore_exts_var).grid(row=1, column=1, columnspan=3, sticky=tk.EW, pady=3)

    ttk.Label(global_rules_box, text="Ignore filenames:").grid(row=2, column=0, sticky=tk.W, padx=(0, 6), pady=3)
    ttk.Entry(global_rules_box, textvariable=ignore_names_var).grid(row=2, column=1, columnspan=3, sticky=tk.EW, pady=3)

    ttk.Label(global_rules_box, text="Ignore glob patterns:").grid(row=3, column=0, sticky=tk.W, padx=(0, 6), pady=3)
    ttk.Entry(global_rules_box, textvariable=ignore_patterns_var).grid(row=3, column=1, columnspan=3, sticky=tk.EW, pady=3)

    rules_actions = ttk.Frame(rules_tab)
    rules_actions.pack(fill=tk.X)
    save_rules_btn = ttk.Button(rules_actions, text="Save Rules")
    reset_rules_btn = ttk.Button(rules_actions, text="Reset Defaults")
    open_rules_btn = ttk.Button(rules_actions, text="Open rules.json")
    export_btn = ttk.Button(rules_actions, text="Export Backup...")
    import_btn = ttk.Button(rules_actions, text="Import Backup...")
    save_rules_btn.pack(side=tk.LEFT, padx=(0, 5))
    reset_rules_btn.pack(side=tk.LEFT, padx=(0, 5))
    open_rules_btn.pack(side=tk.LEFT)
    import_btn.pack(side=tk.RIGHT)
    export_btn.pack(side=tk.RIGHT, padx=(0, 5))

    # ============================================================
    # TAB 4: HISTORY & UNDO
    # ============================================================
    h_pane = ttk.PanedWindow(history_tab, orient=tk.VERTICAL)
    h_pane.pack(fill=tk.BOTH, expand=True)

    h_top = ttk.Frame(h_pane)
    h_bottom = ttk.LabelFrame(h_pane, text="Batch Details", padding=6)
    h_pane.add(h_top, weight=1)
    h_pane.add(h_bottom, weight=1)

    hcols = ("time", "batch_id", "moved", "dups", "folders", "created")
    history_tree = ttk.Treeview(h_top, columns=hcols, show="headings", selectmode="browse", height=7)
    history_tree.heading("time", text="Date / Time")
    history_tree.heading("batch_id", text="Batch ID")
    history_tree.heading("moved", text="Moved")
    history_tree.heading("dups", text="Duplicates")
    history_tree.heading("folders", text="Folders")
    history_tree.heading("created", text="Created Dirs")
    history_tree.column("time", width=150, stretch=False)
    history_tree.column("batch_id", width=95, anchor=tk.CENTER, stretch=False)
    history_tree.column("moved", width=70, anchor=tk.CENTER, stretch=False)
    history_tree.column("dups", width=85, anchor=tk.CENTER, stretch=False)
    history_tree.column("folders", width=75, anchor=tk.CENTER, stretch=False)
    history_tree.column("created", width=100, anchor=tk.CENTER, stretch=False)

    hscroll = ttk.Scrollbar(h_top, orient=tk.VERTICAL, command=history_tree.yview)
    history_tree.configure(yscrollcommand=hscroll.set)
    history_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    hscroll.pack(side=tk.RIGHT, fill=tk.Y)

    history_detail = scrolledtext.ScrolledText(
        h_bottom,
        wrap=tk.WORD,
        height=6,
        state=tk.DISABLED,
        font=("TkFixedFont", 9),
    )
    history_detail.pack(fill=tk.BOTH, expand=True)

    history_actions = ttk.Frame(history_tab)
    history_actions.pack(fill=tk.X, pady=(8, 0))
    undo_sel_btn = ttk.Button(history_actions, text="Undo Selected Batch")
    undo_last_tab_btn = ttk.Button(history_actions, text="Undo Last Sort")
    refresh_hist_btn = ttk.Button(history_actions, text="Refresh")
    undo_sel_btn.pack(side=tk.LEFT, padx=(0, 5))
    undo_last_tab_btn.pack(side=tk.LEFT, padx=(0, 5))
    refresh_hist_btn.pack(side=tk.RIGHT)

    # Footer bar
    footer = ttk.Label(main, textvariable=feedback_var, style="Subtitle.TLabel")
    footer.pack(fill=tk.X, pady=(8, 0))

    # ============================================================
    # HELPERS & CALLBACKS
    # ============================================================
    def _open_safe(path: Path) -> None:
        if not path.exists():
            messagebox.showwarning("Path Not Found", f"Does not exist:\n{path}", parent=root)
            return
        try:
            open_path_with_default_app(path)
        except Exception as exc:
            messagebox.showerror("Open Failed", f"Could not open '{path}':\n{exc}", parent=root)

    def refresh_folder_views() -> None:
        active_count = sum(1 for f in folders_state if f.enabled)
        metric_folders_var.set(f"{active_count} / {len(folders_state)}")
        if not folders_state:
            folders_summary_var.set("No folders selected yet. Click 'Manage Folders...' to add folders.")
        else:
            labels = [
                f"{'✓' if f.enabled else '—'} {f.display_label} ({f.sort_mode})"
                for f in folders_state[:6]
            ]
            extra = f"  (+{len(folders_state) - 6} more)" if len(folders_state) > 6 else ""
            folders_summary_var.set("   •   ".join(labels) + extra)

        selected = folders_tree.selection()
        selected_key = selected[0] if selected else None
        for item_id in folders_tree.get_children():
            folders_tree.delete(item_id)
        for idx, folder in enumerate(folders_state):
            iid = str(idx)
            status_txt = "OK" if folder.path.exists() else "Missing"
            dest_txt = str(folder.destination_dir) if folder.destination_dir else "(in-place)"
            folders_tree.insert(
                "",
                tk.END,
                iid=iid,
                values=(
                    "✓" if folder.enabled else "—",
                    folder.display_label,
                    str(folder.path),
                    SORT_MODE_LABELS.get(folder.sort_mode, folder.sort_mode),
                    dest_txt,
                    status_txt,
                ),
            )
        if selected_key and folders_tree.exists(selected_key):
            folders_tree.selection_set(selected_key)

    def selected_folder_index() -> int | None:
        sel = folders_tree.selection()
        if not sel:
            return None
        try:
            idx = int(sel[0])
        except ValueError:
            return None
        return idx if 0 <= idx < len(folders_state) else None

    def add_folder_path(raw_path: Path, label: str = "") -> None:
        resolved = raw_path.expanduser().resolve()
        existing_idx = next((i for i, f in enumerate(folders_state) if f.path == resolved), None)
        if existing_idx is not None:
            folders_tree.selection_set(str(existing_idx))
            feedback_var.set(f"Folder already in list: {resolved}")
            return
        folders_state.append(FolderRule(path=resolved, enabled=True, label=label))
        persist_settings(show_feedback=False)
        folders_tree.selection_set(str(len(folders_state) - 1))
        feedback_var.set(f"Added folder: {resolved}")

    def populate_quick_menu() -> None:
        quick_menu.delete(0, tk.END)
        items = get_quick_add_folders()
        if not items:
            quick_menu.add_command(label="(No standard folders found)", state=tk.DISABLED)
            return
        for lbl, path in items:
            quick_menu.add_command(
                label=f"{lbl}  ({path})",
                command=lambda p=path, l=lbl: add_folder_path(p, label=l),
            )

    def on_add_folder() -> None:
        start_dir = str(folders_state[-1].path) if folders_state else str(Path.home())
        chosen = filedialog.askdirectory(initialdir=start_dir, parent=root)
        if chosen:
            add_folder_path(Path(chosen))

    def on_edit_folder() -> None:
        idx = selected_folder_index()
        if idx is None:
            messagebox.showinfo("Select Folder", "Please select a folder to edit.", parent=root)
            return
        updated = _open_folder_editor_dialog(
            tk, ttk, filedialog, messagebox, root, folders_state[idx]
        )
        if updated is not None:
            folders_state[idx] = updated
            persist_settings(show_feedback=False)
            feedback_var.set(f"Updated folder options: {updated.display_label}")

    def on_toggle_folder() -> None:
        idx = selected_folder_index()
        if idx is None:
            return
        f = folders_state[idx]
        folders_state[idx] = FolderRule(
            path=f.path,
            enabled=not f.enabled,
            label=f.label,
            sort_mode=f.sort_mode,
            destination_dir=f.destination_dir,
            ignore_patterns=f.ignore_patterns,
            min_file_age_seconds=f.min_file_age_seconds,
        )
        persist_settings(show_feedback=False)
        feedback_var.set(f"{'Enabled' if folders_state[idx].enabled else 'Paused'} folder: {f.display_label}")

    def on_remove_folder() -> None:
        idx = selected_folder_index()
        if idx is None:
            return
        folder = folders_state[idx]
        if not messagebox.askyesno(
            "Remove Folder",
            f"Stop watching '{folder.display_label}'?\n({folder.path})\n\nNo files on disk will be deleted.",
            parent=root,
        ):
            return
        folders_state.pop(idx)
        persist_settings(show_feedback=False)
        feedback_var.set(f"Removed folder: {folder.display_label}")

    def on_open_selected_folder() -> None:
        idx = selected_folder_index()
        if idx is None:
            return
        _open_safe(folders_state[idx].path)

    add_folder_btn.configure(command=on_add_folder)
    edit_folder_btn.configure(command=on_edit_folder)
    toggle_folder_btn.configure(command=on_toggle_folder)
    remove_folder_btn.configure(command=on_remove_folder)
    open_sel_btn.configure(command=on_open_selected_folder)
    folders_tree.bind("<Double-1>", lambda _e: on_edit_folder())

    # --- Rules editor ---
    def refresh_rules_tree() -> None:
        for item_id in rules_tree.get_children():
            rules_tree.delete(item_id)
        for cat, exts in categories_state.items():
            rules_tree.insert("", tk.END, iid=cat, values=(cat, len(exts), ", ".join(exts)))
        rules_tree.insert(
            "",
            tk.END,
            iid="__fallback__",
            values=(fallback_var.get().strip() or "Other", "—", "(all other extensions)"),
        )

    def load_rules_into_editor() -> None:
        nonlocal categories_state
        try:
            raw = load_raw_rules(active_rules_path_for_read())
        except Exception as exc:
            messagebox.showerror("Rules Error", str(exc), parent=root)
            return
        cats = raw.get("categories", {})
        categories_state = {
            str(k): [str(x) for x in v]
            for k, v in (cats.items() if isinstance(cats, dict) else [])
            if isinstance(v, list)
        }
        fallback_var.set(str(raw.get("fallback_category", "Other")))
        min_age_var.set(int(raw.get("min_file_age_seconds", 5)))  # type: ignore[arg-type]
        ie = raw.get("ignore_extensions", DEFAULT_IGNORE_EXTENSIONS)
        inames = raw.get("ignore_names", DEFAULT_IGNORE_NAMES)
        ipats = raw.get("ignore_patterns", DEFAULT_IGNORE_PATTERNS)
        ignore_exts_var.set(", ".join(str(x) for x in ie) if isinstance(ie, list) else "")
        ignore_names_var.set(", ".join(str(x) for x in inames) if isinstance(inames, list) else "")
        ignore_patterns_var.set(", ".join(str(x) for x in ipats) if isinstance(ipats, list) else "")
        refresh_rules_tree()

    def on_add_category() -> None:
        added = _open_category_dialog(tk, ttk, messagebox, root, "Add Category")
        if added is None:
            return
        cat_name, exts = added
        if cat_name in categories_state:
            if not messagebox.askyesno("Overwrite?", f"Category '{cat_name}' already exists. Replace it?", parent=root):
                return
        categories_state[cat_name] = exts
        refresh_rules_tree()
        feedback_var.set(f"Added category '{cat_name}' — click 'Save Rules' to persist.")

    def on_edit_category() -> None:
        sel = rules_tree.selection()
        if not sel or sel[0] == "__fallback__":
            return
        old_name = sel[0]
        edited = _open_category_dialog(
            tk, ttk, messagebox, root, f"Edit Category: {old_name}", old_name, categories_state.get(old_name, [])
        )
        if edited is None:
            return
        new_name, exts = edited
        if new_name != old_name:
            del categories_state[old_name]
        categories_state[new_name] = exts
        refresh_rules_tree()
        feedback_var.set(f"Updated category '{new_name}' — click 'Save Rules' to persist.")

    def on_delete_category() -> None:
        sel = rules_tree.selection()
        if not sel or sel[0] == "__fallback__":
            return
        cat = sel[0]
        if messagebox.askyesno("Delete Category", f"Delete category '{cat}'?", parent=root):
            categories_state.pop(cat, None)
            refresh_rules_tree()
            feedback_var.set(f"Deleted category '{cat}' — click 'Save Rules' to persist.")

    def on_save_rules() -> None:
        try:
            target = ensure_writable_rules_file(state_dir=state_dir_resolved, explicit_config=explicit_config_path)
            save_rules(
                target,
                categories=categories_state,
                fallback_category=fallback_var.get(),
                ignore_extensions=_parse_csv(ignore_exts_var.get()),
                ignore_names=_parse_csv(ignore_names_var.get()),
                ignore_patterns=_parse_csv(ignore_patterns_var.get()),
                min_file_age_seconds=_safe_int(tk, min_age_var, fallback=5, minimum=0, maximum=86400),
            )
            refresh_rules_tree()
            feedback_var.set(f"Rules saved to {target}")
        except Exception as exc:
            messagebox.showerror("Save Rules Failed", str(exc), parent=root)

    def on_reset_rules() -> None:
        if not messagebox.askyesno("Reset Rules", "Restore default categories and ignore rules?", parent=root):
            return
        try:
            target = ensure_writable_rules_file(state_dir=state_dir_resolved, explicit_config=explicit_config_path)
            reset_rules_to_default(target)
            load_rules_into_editor()
            feedback_var.set("Restored default sorting rules.")
        except Exception as exc:
            messagebox.showerror("Reset Failed", str(exc), parent=root)

    def on_open_rules_json() -> None:
        try:
            target = ensure_writable_rules_file(state_dir=state_dir_resolved, explicit_config=explicit_config_path)
            _open_safe(target)
        except Exception as exc:
            messagebox.showerror("Open Rules Failed", str(exc), parent=root)

    def on_export_backup() -> None:
        dest = filedialog.asksaveasfilename(
            parent=root,
            title="Export AutoSort Backup",
            defaultextension=".json",
            initialfile="autosort-backup.json",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if not dest:
            return
        try:
            cfg = build_current_config()
            out = export_profile(Path(dest), cfg, rules_path=active_rules_path_for_read())
            feedback_var.set(f"Exported backup to {out}")
        except Exception as exc:
            messagebox.showerror("Export Failed", str(exc), parent=root)

    def on_import_backup() -> None:
        src = filedialog.askopenfilename(
            parent=root,
            title="Import AutoSort Backup",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if not src:
            return
        try:
            cfg = import_profile(Path(src), state_dir=state_dir_resolved, rules_path=explicit_config_path)
            folders_state[:] = list(cfg.folders or ())
            interval_min_var.set(max(1, round(cfg.interval_seconds / 60)))
            dup_label_var.set(DUPLICATE_MODE_LABELS.get(cfg.duplicate_mode, DUPLICATE_MODE_LABELS["rename"]))
            notify_var.set(cfg.notify_on_sort)
            refresh_folder_views()
            load_rules_into_editor()
            feedback_var.set(f"Imported backup: {len(folders_state)} folder(s).")
        except Exception as exc:
            messagebox.showerror("Import Failed", str(exc), parent=root)

    add_cat_btn.configure(command=on_add_category)
    edit_cat_btn.configure(command=on_edit_category)
    del_cat_btn.configure(command=on_delete_category)
    rules_tree.bind("<Double-1>", lambda _e: on_edit_category())
    save_rules_btn.configure(command=on_save_rules)
    reset_rules_btn.configure(command=on_reset_rules)
    open_rules_btn.configure(command=on_open_rules_json)
    export_btn.configure(command=on_export_backup)
    import_btn.configure(command=on_import_backup)

    # --- History & Undo ---
    def refresh_history() -> None:
        nonlocal history_batches
        history_batches = load_history(initial_config.history_file)
        for item_id in history_tree.get_children():
            history_tree.delete(item_id)
        for batch in history_batches:
            history_tree.insert(
                "",
                tk.END,
                iid=batch.batch_id,
                values=(
                    _format_timestamp(batch.timestamp),
                    batch.batch_id,
                    batch.moved_count,
                    batch.duplicate_count,
                    len(batch.folder_paths),
                    len(batch.created_folders),
                ),
            )
        show_history_detail()

    def show_history_detail(_event: Any = None) -> None:
        sel = history_tree.selection()
        batch: SortBatch | None = None
        if sel:
            batch = next((b for b in history_batches if b.batch_id == sel[0]), None)
        elif history_batches:
            batch = history_batches[0]

        if batch is None:
            text = "No sort batches recorded yet.\nEvery real sort creates an undoable batch here.\n"
        else:
            lines = [
                f"Batch {batch.batch_id} — {_format_timestamp(batch.timestamp)}",
                f"Folders: {', '.join(batch.folder_paths)}",
                "",
            ]
            for rec in batch.records:
                tag = "DUP " if rec.action == "duplicate" else "MOVE"
                lines.append(f"[{tag}] {rec.src}  ->  {rec.dst}")
            text = "\n".join(lines) + "\n"

        history_detail.configure(state=tk.NORMAL)
        history_detail.delete("1.0", tk.END)
        history_detail.insert(tk.END, text)
        history_detail.configure(state=tk.DISABLED)

    history_tree.bind("<<TreeviewSelect>>", show_history_detail)

    def perform_undo(batch_id: str | None = None) -> None:
        nonlocal busy
        if busy:
            return
        batches = load_history(initial_config.history_file)
        if not batches:
            messagebox.showinfo("Nothing to Undo", "No sort history is available to undo yet.", parent=root)
            return
        target_label = f"batch '{batch_id}'" if batch_id else f"the most recent sort ({batches[0].moved_count + batches[0].duplicate_count} file(s))"
        if not messagebox.askyesno("Undo Sort", f"Restore files from {target_label}?", parent=root):
            return

        busy = True
        feedback_var.set("Undoing sort batch...")

        def _worker() -> None:
            report = undo_batch(initial_config.history_file, batch_id=batch_id)

            def _done() -> None:
                nonlocal busy
                busy = False
                feedback_var.set(f"Undo complete — {report.summary()}")
                refresh_history()
                refresh_logs()
                if report.errors:
                    messagebox.showwarning("Undo Warnings", report.summary(), parent=root)

            root.after(0, _done)

        threading.Thread(target=_worker, name="GUIUndo", daemon=True).start()

    undo_btn.configure(command=lambda: perform_undo(None))
    undo_last_tab_btn.configure(command=lambda: perform_undo(None))
    undo_sel_btn.configure(
        command=lambda: perform_undo(history_tree.selection()[0] if history_tree.selection() else None)
    )
    refresh_hist_btn.configure(command=refresh_history)

    # --- Logs, status & metrics ---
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

    def refresh_status(force_autostart: bool = False) -> None:
        nonlocal cached_autostart, last_autostart_check
        pid = read_pid(initial_config.pid_file)
        now = time.time()
        if force_autostart or (now - last_autostart_check) >= AUTOSTART_CACHE_SECONDS:
            cached_autostart = get_autostart_status()
            last_autostart_check = now
        autostart_var.set(cached_autostart.enabled)

        stats = load_stats(initial_config.stats_file)
        total_display = str(stats.total_moved)
        if stats.total_duplicates:
            total_display += f" (+{stats.total_duplicates} dup)"
        metric_sorted_var.set(total_display)
        metric_last_var.set(_format_timestamp(stats.last_sort_timestamp))

        if pid is not None:
            status_var.set(f"RUNNING (PID {pid})" + (" • AUTO" if cached_autostart.enabled else ""))
            status_label.configure(style="Running.TLabel")
            metric_next_var.set(_format_countdown(stats.next_run_timestamp))
            start_btn.configure(state=tk.DISABLED)
            stop_btn.configure(state=tk.NORMAL)
            restart_btn.configure(state=tk.NORMAL)
        elif cached_autostart.enabled:
            status_var.set("AUTO-START ON")
            status_label.configure(style="Running.TLabel")
            metric_next_var.set("On login")
            start_btn.configure(state=tk.NORMAL)
            stop_btn.configure(state=tk.DISABLED)
            restart_btn.configure(state=tk.DISABLED)
        else:
            status_var.set("STOPPED")
            status_label.configure(style="Stopped.TLabel")
            metric_next_var.set("Idle")
            start_btn.configure(state=tk.NORMAL)
            stop_btn.configure(state=tk.DISABLED)
            restart_btn.configure(state=tk.DISABLED)

    # --- Daemon & Sort actions ---
    def on_start() -> None:
        try:
            cfg = persist_settings(show_feedback=False)
            pid = start_background_process(
                cfg,
                config_path=explicit_config_path,
                dry_run=dry_run_var.get(),
                use_saved_settings=True,
            )
            feedback_var.set(
                f"Daemon started (PID {pid}) — watching {len(cfg.enabled_folders())} folder(s) every {cfg.interval_seconds // 60} min."
            )
        except Exception as exc:
            messagebox.showerror("Start Failed", str(exc), parent=root)
            feedback_var.set(f"Failed to start daemon: {exc}")
        refresh_status()
        refresh_logs()

    def on_stop() -> None:
        try:
            stopped = stop_background_process(initial_config.pid_file)
            feedback_var.set("Daemon stopped." if stopped else "Daemon was not running.")
        except Exception as exc:
            messagebox.showerror("Stop Failed", str(exc), parent=root)
        root.after(200, lambda: (refresh_status(), refresh_logs()))

    def on_restart() -> None:
        try:
            cfg = persist_settings(show_feedback=False)
            pid = restart_background_process(
                cfg,
                config_path=explicit_config_path,
                dry_run=dry_run_var.get(),
                use_saved_settings=True,
            )
            feedback_var.set(f"Daemon restarted (PID {pid}) with updated settings.")
        except Exception as exc:
            messagebox.showerror("Restart Failed", str(exc), parent=root)
        root.after(250, lambda: (refresh_status(), refresh_logs()))

    def run_sort_async(dry_run: bool, single_folder: FolderRule | None = None, open_preview: bool = False) -> None:
        nonlocal busy
        if busy:
            return
        try:
            cfg = persist_settings(show_feedback=False)
        except Exception as exc:
            messagebox.showerror("Config Error", str(exc), parent=root)
            return

        if single_folder is None and not cfg.enabled_folders():
            messagebox.showinfo(
                "No Active Folders",
                "Add or enable at least one folder in the 'Folders' tab first.",
                parent=root,
            )
            return

        busy = True
        sort_btn.configure(state=tk.DISABLED)
        preview_btn.configure(state=tk.DISABLED)
        feedback_var.set("Analyzing files..." if dry_run else "Sorting files...")

        def _worker() -> None:
            err_msg: str | None = None
            report: SortReport | None = None
            try:
                if single_folder is not None:
                    single_cfg = load_config(
                        config_path=active_rules_path_for_read(),
                        folders=(FolderRule(
                            path=single_folder.path,
                            enabled=True,
                            label=single_folder.label,
                            sort_mode=single_folder.sort_mode,
                            destination_dir=single_folder.destination_dir,
                            ignore_patterns=single_folder.ignore_patterns,
                            min_file_age_seconds=single_folder.min_file_age_seconds,
                        ),),
                        duplicate_mode=cfg.duplicate_mode,
                        notify_on_sort=cfg.notify_on_sort,
                        state_dir=state_dir_resolved,
                    )
                    report = sort_all_folders(single_cfg, dry_run=dry_run)
                else:
                    report = sort_all_folders(cfg, dry_run=dry_run)
            except Exception as exc:
                err_msg = str(exc)

            def _done() -> None:
                nonlocal busy
                busy = False
                sort_btn.configure(state=tk.NORMAL)
                preview_btn.configure(state=tk.NORMAL)
                if err_msg is not None or report is None:
                    feedback_var.set(f"Error: {err_msg}")
                    messagebox.showerror("Sort Error", str(err_msg), parent=root)
                    return
                feedback_var.set(f"Done — {report.summary(dry_run=dry_run)}")
                refresh_status()
                refresh_logs()
                if not dry_run:
                    refresh_history()
                if open_preview:
                    _open_preview_dialog(
                        tk,
                        ttk,
                        root,
                        report,
                        on_apply=lambda: run_sort_async(dry_run=False, single_folder=single_folder, open_preview=False),
                    )

            root.after(0, _done)

        threading.Thread(target=_worker, name="GUISortWorker", daemon=True).start()

    def on_sort_selected_folder() -> None:
        idx = selected_folder_index()
        if idx is None:
            messagebox.showinfo("Select Folder", "Please select a folder first.", parent=root)
            return
        run_sort_async(dry_run=dry_run_var.get(), single_folder=folders_state[idx], open_preview=False)

    def on_preview_selected_folder() -> None:
        idx = selected_folder_index()
        if idx is None:
            messagebox.showinfo("Select Folder", "Please select a folder first.", parent=root)
            return
        run_sort_async(dry_run=True, single_folder=folders_state[idx], open_preview=True)

    def on_clean_empty() -> None:
        roots = [f.effective_destination for f in folders_state]
        if not roots:
            return
        predicted = clean_empty_folders(roots, dry_run=True)
        if not predicted:
            messagebox.showinfo("Clean Empty Folders", "No empty subfolders found.", parent=root)
            return
        preview_list = "\n".join(str(p) for p in predicted[:10])
        if len(predicted) > 10:
            preview_list += f"\n... and {len(predicted) - 10} more"
        if not messagebox.askyesno(
            "Clean Empty Folders",
            f"Remove {len(predicted)} empty subfolder(s)?\n\n{preview_list}",
            parent=root,
        ):
            return
        removed = clean_empty_folders(roots, dry_run=False)
        feedback_var.set(f"Removed {len(removed)} empty subfolder(s).")

    start_btn.configure(command=on_start)
    stop_btn.configure(command=on_stop)
    restart_btn.configure(command=on_restart)
    sort_btn.configure(command=lambda: run_sort_async(dry_run=dry_run_var.get(), open_preview=False))
    preview_btn.configure(command=lambda: run_sort_async(dry_run=True, open_preview=True))
    clean_btn.configure(command=on_clean_empty)
    sort_sel_btn.configure(command=on_sort_selected_folder)
    preview_sel_btn.configure(command=on_preview_selected_folder)

    def poll() -> None:
        refresh_status()
        refresh_logs()
        root.after(POLL_INTERVAL_MS, poll)

    populate_quick_menu()
    refresh_folder_views()
    load_rules_into_editor()
    refresh_history()
    refresh_status(force_autostart=True)
    refresh_logs()
    root.after(POLL_INTERVAL_MS, poll)
    root.mainloop()
    return 0
