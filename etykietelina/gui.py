"""Minimalist Tkinter GUI for Etykietelina."""

from __future__ import annotations

import ctypes
import datetime
import os
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable, Sequence

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD

    _HAS_TKDND = True
except Exception:
    DND_FILES = None
    TkinterDnD = None
    _HAS_TKDND = False

from etykietelina.engine import (
    FileInspection,
    LabelItem,
    MergeOptions,
    MergeResult,
    classify_and_size_label,
    inspect_pdf_file,
    pack_labels,
    render_merged_pdf,
)
from etykietelina.win_dnd import enable_windows_file_drop

# Clean, minimalist palette
BG_WINDOW = "#F5F7FA"
BG_CARD = "#FFFFFF"
BG_DROP_HOVER = "#EFF6FF"
BORDER_COLOR = "#DCE3EC"
TEXT_PRIMARY = "#1E293B"
TEXT_SECONDARY = "#64748B"
ACCENT = "#2563EB"
ACCENT_HOVER = "#1D4ED8"
ACCENT_DISABLED = "#93C5FD"
ERROR_TEXT = "#DC2626"

LARGE_MODE_CHOICES = [
    ("1/2 strony (A5)", "half"),
    ("1/4 strony (A6)", "quarter"),
]


def _enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _describe_inspection(
    insp: FileInspection,
    options: MergeOptions,
    size_override: str | None = None,
) -> str:
    if insp.error:
        return f"Błąd: {insp.error}"
    if not insp.labels:
        return "Brak etykiet (puste strony)"

    counts: dict[str, int] = {}
    for lb in insp.labels:
        cls, _, _, _ = classify_and_size_label(
            lb.content_w_mm,
            lb.content_h_mm,
            options,
            is_double_label=lb.is_double_label,
            size_override=size_override,
        )
        counts[cls] = counts.get(cls, 0) + 1

    parts: list[str] = []
    if size_override == "half":
        parts.append(f"{len(insp.labels)}× 1/2 str. (ręcznie)")
    elif size_override == "quarter":
        parts.append(f"{len(insp.labels)}× 1/4 str. (ręcznie)")
    else:
        if counts.get("full_a4"):
            target = "1/2" if options.large_label_mode == "half" else "1/4"
            parts.append(f"{counts['full_a4']}× A4 → {target}")
        if counts.get("double_label"):
            target = "1/2" if options.large_label_mode == "half" else "1/4"
            parts.append(f"{counts['double_label']}× podwójna → {target}")
        if counts.get("half_a4"):
            parts.append(f"{counts['half_a4']}× 1/2 str.")
        if counts.get("quarter_a4"):
            parts.append(f"{counts['quarter_a4']}× 1/4 str.")
        if counts.get("small"):
            parts.append(f"{counts['small']}× mała")

    text = ", ".join(parts)
    if insp.blank_pages:
        text += f" (pominięto {insp.blank_pages} pust.)"
    return text


def _polish_plural(n: int, one: str, few: str, many: str) -> str:
    if n == 1:
        return f"{n} {one}"
    if 12 <= (n % 100) <= 14:
        return f"{n} {many}"
    if 2 <= (n % 10) <= 4:
        return f"{n} {few}"
    return f"{n} {many}"


class EtykietelinaApp:
    """Main minimalist desktop application."""

    def __init__(self, initial_files: Sequence[str] = ()) -> None:
        _enable_dpi_awareness()

        self._use_tkdnd = False
        if _HAS_TKDND and TkinterDnD is not None:
            try:
                self.root = TkinterDnD.Tk()
                self._use_tkdnd = True
            except Exception:
                self.root = tk.Tk()
        else:
            self.root = tk.Tk()

        self.root.title("Etykietelina — Łączenie etykiet PDF")
        self.root.configure(bg=BG_WINDOW)
        self.root.minsize(560, 420)
        self._center_window(640, 480)

        self._entries: list[FileInspection] = []
        self._overrides: list[str | None] = []
        self._pending_paths: list[str] = []
        self._ui_queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self._closing = False
        self._busy = False
        self._dnd_cleanup = lambda: None

        self.large_mode_var = tk.StringVar(value=LARGE_MODE_CHOICES[0][0])
        self.cut_lines_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(
            value="Dodaj pliki PDF lub przeciągnij je do okna"
        )

        self._setup_styles()
        self._build_ui()
        self._bind_events()
        self.root.after(40, self._poll_ui_queue)

        if initial_files:
            self.root.after(50, lambda: self.add_paths(list(initial_files)))

    def _center_window(self, width: int, height: int) -> None:
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(0, (sw - width) // 2)
        y = max(0, (sh - height) // 2 - 20)
        self.root.geometry(f"{width}x{height}+{x}+{y}")

    def _setup_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("vista")
        except tk.TclError:
            try:
                style.theme_use("clam")
            except tk.TclError:
                pass

        style.configure(
            "Treeview",
            background=BG_CARD,
            fieldbackground=BG_CARD,
            foreground=TEXT_PRIMARY,
            rowheight=28,
            borderwidth=0,
            font=("Segoe UI", 9),
        )
        style.configure(
            "Treeview.Heading",
            background="#F1F5F9",
            foreground=TEXT_SECONDARY,
            font=("Segoe UI", 9, "bold"),
            relief="flat",
        )
        style.map(
            "Treeview",
            background=[("selected", "#DBEAFE")],
            foreground=[("selected", TEXT_PRIMARY)],
        )

    def _build_ui(self) -> None:
        outer = tk.Frame(self.root, bg=BG_WINDOW, padx=18, pady=16)
        outer.pack(fill=tk.BOTH, expand=True)

        # Header
        header = tk.Frame(outer, bg=BG_WINDOW)
        header.pack(fill=tk.X, pady=(0, 12))
        tk.Label(
            header,
            text="Etykietelina",
            font=("Segoe UI", 16, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_WINDOW,
        ).pack(side=tk.LEFT)
        tk.Label(
            header,
            text="Optymalne łączenie etykiet przewoźników (A4)",
            font=("Segoe UI", 9),
            fg=TEXT_SECONDARY,
            bg=BG_WINDOW,
        ).pack(side=tk.LEFT, padx=(10, 0), pady=(5, 0))

        # Toolbar
        toolbar = tk.Frame(outer, bg=BG_WINDOW)
        toolbar.pack(fill=tk.X, pady=(0, 8))

        self.btn_add = tk.Button(
            toolbar,
            text="+ Dodaj pliki PDF",
            command=self._on_add_clicked,
            font=("Segoe UI", 9, "bold"),
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            activebackground="#E2E8F0",
            relief="solid",
            bd=1,
            highlightthickness=0,
            padx=12,
            pady=5,
            cursor="hand2",
        )
        self.btn_add.pack(side=tk.LEFT)

        self.btn_remove = tk.Button(
            toolbar,
            text="Usuń zaznaczone",
            command=self._on_remove_selected,
            font=("Segoe UI", 9),
            bg=BG_CARD,
            fg=TEXT_SECONDARY,
            activebackground="#E2E8F0",
            relief="solid",
            bd=1,
            highlightthickness=0,
            padx=10,
            pady=5,
            cursor="hand2",
            state=tk.DISABLED,
        )
        self.btn_remove.pack(side=tk.LEFT, padx=(8, 0))

        self.btn_clear = tk.Button(
            toolbar,
            text="Wyczyść",
            command=self._on_clear,
            font=("Segoe UI", 9),
            bg=BG_CARD,
            fg=TEXT_SECONDARY,
            activebackground="#E2E8F0",
            relief="solid",
            bd=1,
            highlightthickness=0,
            padx=10,
            pady=5,
            cursor="hand2",
            state=tk.DISABLED,
        )
        self.btn_clear.pack(side=tk.LEFT, padx=(8, 0))

        # Main card containing either empty drop-zone or file list
        self.card = tk.Frame(
            outer,
            bg=BG_CARD,
            highlightbackground=BORDER_COLOR,
            highlightthickness=1,
        )
        self.card.pack(fill=tk.BOTH, expand=True)

        # Empty state drop-zone
        self.empty_frame = tk.Frame(self.card, bg=BG_CARD, cursor="hand2")
        self.empty_frame.pack(fill=tk.BOTH, expand=True)
        empty_inner = tk.Frame(self.empty_frame, bg=BG_CARD)
        empty_inner.place(relx=0.5, rely=0.5, anchor=tk.CENTER)

        self._lbl_drop_icon = tk.Label(
            empty_inner,
            text="PDF",
            font=("Segoe UI", 14, "bold"),
            fg=ACCENT,
            bg="#EFF6FF",
            padx=14,
            pady=6,
        )
        self._lbl_drop_icon.pack(pady=(0, 10))
        self._lbl_drop_main = tk.Label(
            empty_inner,
            text="Przeciągnij tutaj pliki PDF z etykietami",
            font=("Segoe UI", 11, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
        )
        self._lbl_drop_main.pack()
        self._lbl_drop_sub = tk.Label(
            empty_inner,
            text="lub kliknij tutaj, aby wybrać pliki z dysku",
            font=("Segoe UI", 9),
            fg=TEXT_SECONDARY,
            bg=BG_CARD,
        )
        self._lbl_drop_sub.pack(pady=(4, 0))

        for w in (
            self.empty_frame,
            empty_inner,
            self._lbl_drop_icon,
            self._lbl_drop_main,
            self._lbl_drop_sub,
        ):
            w.bind("<Button-1>", lambda _e: self._on_add_clicked())

        # File list view (hidden until files are added)
        self.list_frame = tk.Frame(self.card, bg=BG_CARD)
        cols = ("file", "details")
        self.tree = ttk.Treeview(
            self.list_frame,
            columns=cols,
            show="headings",
            selectmode="extended",
        )
        self.tree.heading("file", text="Plik PDF", anchor=tk.W)
        self.tree.heading("details", text="Wykryte etykiety", anchor=tk.W)
        self.tree.column("file", width=340, minwidth=180, anchor=tk.W)
        self.tree.column("details", width=210, minwidth=140, anchor=tk.W)

        scrollbar = ttk.Scrollbar(
            self.list_frame, orient=tk.VERTICAL, command=self.tree.yview
        )
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        # Compact options bar
        opts_bar = tk.Frame(outer, bg=BG_WINDOW)
        opts_bar.pack(fill=tk.X, pady=(10, 8))

        tk.Label(
            opts_bar,
            text="Duże etykiety (A4):",
            font=("Segoe UI", 9),
            fg=TEXT_SECONDARY,
            bg=BG_WINDOW,
        ).pack(side=tk.LEFT)

        self.combo_large = ttk.Combobox(
            opts_bar,
            textvariable=self.large_mode_var,
            values=[label for label, _ in LARGE_MODE_CHOICES],
            state="readonly",
            width=16,
            font=("Segoe UI", 9),
        )
        self.combo_large.pack(side=tk.LEFT, padx=(6, 16))
        self.combo_large.bind("<<ComboboxSelected>>", lambda _e: self._refresh_summary())

        self.chk_cut = tk.Checkbutton(
            opts_bar,
            text="Linie cięcia",
            variable=self.cut_lines_var,
            font=("Segoe UI", 9),
            fg=TEXT_SECONDARY,
            bg=BG_WINDOW,
            activebackground=BG_WINDOW,
            selectcolor=BG_CARD,
            cursor="hand2",
        )
        self.chk_cut.pack(side=tk.LEFT)

        # Bottom status & primary action button
        footer = tk.Frame(outer, bg=BG_WINDOW)
        footer.pack(fill=tk.X, pady=(4, 0))

        self.lbl_status = tk.Label(
            footer,
            textvariable=self.status_var,
            font=("Segoe UI", 9, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_WINDOW,
            anchor=tk.W,
        )
        self.lbl_status.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.btn_merge = tk.Button(
            footer,
            text="Połącz i zapisz PDF",
            command=self._on_merge_clicked,
            font=("Segoe UI", 10, "bold"),
            bg=ACCENT_DISABLED,
            fg="#FFFFFF",
            activebackground=ACCENT_HOVER,
            activeforeground="#FFFFFF",
            disabledforeground="#FFFFFF",
            relief="flat",
            bd=0,
            padx=18,
            pady=8,
            cursor="hand2",
            state=tk.DISABLED,
        )
        self.btn_merge.pack(side=tk.RIGHT)

    def _bind_events(self) -> None:
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._update_button_states())
        self.tree.bind("<Double-1>", self._on_tree_double_click)
        self.tree.bind("<Button-3>", self._on_tree_right_click)
        self.root.bind("<Delete>", lambda _e: self._on_remove_selected())
        self.root.bind("<Control-o>", lambda _e: self._on_add_clicked())

        if self._use_tkdnd and DND_FILES is not None:
            # Native COM/OLE IDropTarget (tkdnd) — full multi-file drag-and-drop on Windows
            self.root.drop_target_register(DND_FILES)
            self.root.dnd_bind("<<Drop>>", self._on_tkdnd_drop)
            self.root.dnd_bind("<<DropEnter>>", self._on_drop_enter)
            self.root.dnd_bind("<<DropLeave>>", self._on_drop_leave)
        else:
            self._dnd_cleanup = enable_windows_file_drop(
                self.root, self._on_files_dropped
            )
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _poll_ui_queue(self) -> None:
        if self._closing:
            return
        try:
            while True:
                fn = self._ui_queue.get_nowait()
                fn()
        except queue.Empty:
            pass
        if not self._closing:
            self.root.after(40, self._poll_ui_queue)

    def _on_drop_enter(self, event) -> str:
        self.card.configure(highlightbackground=ACCENT, highlightthickness=2)
        return getattr(event, "action", "copy")

    def _on_drop_leave(self, _event) -> None:
        self.card.configure(highlightbackground=BORDER_COLOR, highlightthickness=1)

    def _on_tkdnd_drop(self, event) -> str:
        self.card.configure(highlightbackground=BORDER_COLOR, highlightthickness=1)
        data = getattr(event, "data", "")
        if data:
            paths = list(self.root.tk.splitlist(data))
            if paths:
                self._on_files_dropped(paths)
        return getattr(event, "action", "copy")

    def _on_tree_double_click(self, event: tk.Event) -> None:
        if self._busy:
            return
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        idx = int(iid)
        if not (0 <= idx < len(self._overrides)):
            return
        cycle = {None: "half", "half": "quarter", "quarter": None}
        self._overrides[idx] = cycle[self._overrides[idx]]
        self._refresh_summary()

    def _on_tree_right_click(self, event: tk.Event) -> None:
        if self._busy:
            return
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        if iid not in self.tree.selection():
            self.tree.selection_set(iid)
        indices = [int(i) for i in self.tree.selection()]
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(
            label="Rozmiar: Automatyczny",
            command=lambda: self._set_overrides(indices, None),
        )
        menu.add_command(
            label="Rozmiar: 1/2 strony (A5)",
            command=lambda: self._set_overrides(indices, "half"),
        )
        menu.add_command(
            label="Rozmiar: 1/4 strony (A6)",
            command=lambda: self._set_overrides(indices, "quarter"),
        )
        menu.add_separator()
        menu.add_command(label="Usuń zaznaczone", command=self._on_remove_selected)
        menu.tk_popup(event.x_root, event.y_root)

    def _set_overrides(self, indices: list[int], mode: str | None) -> None:
        for idx in indices:
            if 0 <= idx < len(self._overrides):
                self._overrides[idx] = mode
        self._refresh_summary()

    def _on_close(self) -> None:
        self._closing = True
        self._dnd_cleanup()
        self.root.destroy()

    def _current_options(self) -> MergeOptions:
        selected_label = self.large_mode_var.get()
        mode = "half"
        for lbl, key in LARGE_MODE_CHOICES:
            if lbl == selected_label:
                mode = key
                break
        return MergeOptions(
            large_label_mode=mode,
            draw_cut_lines=bool(self.cut_lines_var.get()),
        )

    def _collect_pdf_paths(self, raw_paths: Sequence[str]) -> tuple[list[Path], int]:
        pdfs: list[Path] = []
        skipped = 0
        for raw in raw_paths:
            p = Path(raw)
            if p.is_dir():
                found = sorted(
                    f for f in p.iterdir() if f.is_file() and f.suffix.lower() == ".pdf"
                )
                pdfs.extend(found)
            elif p.is_file() and p.suffix.lower() == ".pdf":
                pdfs.append(p)
            else:
                skipped += 1
        return pdfs, skipped

    def _on_files_dropped(self, raw_paths: list[str]) -> None:
        if self._busy:
            self._pending_paths.extend(raw_paths)
            return
        self.add_paths(raw_paths)

    def _on_add_clicked(self) -> None:
        if self._busy:
            return
        files = filedialog.askopenfilenames(
            parent=self.root,
            title="Wybierz pliki PDF z etykietami",
            filetypes=[("Pliki PDF", "*.pdf"), ("Wszystkie pliki", "*.*")],
        )
        if files:
            self.add_paths(list(files))

    def add_paths(self, raw_paths: Sequence[str]) -> None:
        pdfs, skipped = self._collect_pdf_paths(raw_paths)
        if not pdfs:
            if skipped:
                self.status_var.set("Obsługiwane są wyłącznie pliki PDF.")
            return

        self._set_busy(True, f"Analizowanie ({len(pdfs)})...")
        opts = self._current_options()

        def worker() -> None:
            inspected: list[FileInspection] = []
            for p in pdfs:
                inspected.append(inspect_pdf_file(p, opts))
            self._ui_queue.put(lambda: self._on_inspection_done(inspected, skipped))

        threading.Thread(target=worker, daemon=True).start()

    def _on_inspection_done(
        self, inspected: list[FileInspection], skipped_non_pdf: int
    ) -> None:
        self._entries.extend(inspected)
        self._overrides.extend([None] * len(inspected))
        self._set_busy(False)
        self._refresh_list()
        if skipped_non_pdf:
            self.status_var.set(
                self.status_var.get() + f" (pominięto {skipped_non_pdf} nie-PDF)"
            )
        if self._pending_paths:
            queued = self._pending_paths[:]
            self._pending_paths.clear()
            self.add_paths(queued)

    def _on_remove_selected(self) -> None:
        if self._busy:
            return
        selected = self.tree.selection()
        if not selected:
            return
        indices = sorted((int(iid) for iid in selected), reverse=True)
        for idx in indices:
            if 0 <= idx < len(self._entries):
                self._entries.pop(idx)
                self._overrides.pop(idx)
        self._refresh_list()

    def _on_clear(self) -> None:
        if self._busy:
            return
        self._entries.clear()
        self._overrides.clear()
        self._refresh_list()

    def _recompute_labels(self, opts: MergeOptions) -> list[LabelItem]:
        recomputed: list[LabelItem] = []
        for idx, entry in enumerate(self._entries):
            if entry.error:
                continue
            override = self._overrides[idx] if idx < len(self._overrides) else None
            for lb in entry.labels:
                cls, tw, th, scale = classify_and_size_label(
                    lb.content_w_mm,
                    lb.content_h_mm,
                    opts,
                    is_double_label=lb.is_double_label,
                    size_override=override,
                )
                recomputed.append(
                    LabelItem(
                        source_path=lb.source_path,
                        page_index=lb.page_index,
                        source_page_size_mm=lb.source_page_size_mm,
                        visual_crop_pt=lb.visual_crop_pt,
                        raw_crop_pt=lb.raw_crop_pt,
                        page_rotation=lb.page_rotation,
                        content_w_mm=lb.content_w_mm,
                        content_h_mm=lb.content_h_mm,
                        size_class=cls,
                        target_w_mm=tw,
                        target_h_mm=th,
                        scale=scale,
                        is_double_label=lb.is_double_label,
                    )
                )
        return recomputed

    def _refresh_list(self) -> None:
        opts = self._current_options()
        self.tree.delete(*self.tree.get_children())

        if not self._entries:
            self.list_frame.pack_forget()
            self.empty_frame.pack(fill=tk.BOTH, expand=True)
        else:
            self.empty_frame.pack_forget()
            self.list_frame.pack(fill=tk.BOTH, expand=True)
            for idx, entry in enumerate(self._entries):
                override = self._overrides[idx] if idx < len(self._overrides) else None
                desc = _describe_inspection(entry, opts, override)
                self.tree.insert("", tk.END, iid=str(idx), values=(entry.path.name, desc))

        self._refresh_summary()

    def _refresh_summary(self) -> None:
        opts = self._current_options()
        # Update descriptions in tree if mode changed
        for idx, entry in enumerate(self._entries):
            iid = str(idx)
            if self.tree.exists(iid):
                override = self._overrides[idx] if idx < len(self._overrides) else None
                self.tree.item(
                    iid,
                    values=(entry.path.name, _describe_inspection(entry, opts, override)),
                )

        labels = self._recompute_labels(opts)
        if not self._entries:
            self.status_var.set("Dodaj pliki PDF lub przeciągnij je do okna")
        elif not labels:
            self.status_var.set("Brak poprawnych etykiet do połączenia")
        else:
            num_pages, _ = pack_labels(labels, opts)
            files_txt = _polish_plural(len(self._entries), "plik", "pliki", "plików")
            labels_txt = _polish_plural(len(labels), "etykieta", "etykiety", "etykiet")
            pages_txt = _polish_plural(num_pages, "strona A4", "strony A4", "stron A4")
            self.status_var.set(f"{files_txt} ({labels_txt})  →  {pages_txt}")

        self._update_button_states()

    def _update_button_states(self) -> None:
        if self._busy:
            return
        has_entries = bool(self._entries)
        has_labels = any(e.labels for e in self._entries if not e.error)
        has_selection = bool(self.tree.selection())

        self.btn_add.configure(state=tk.NORMAL)
        self.btn_clear.configure(state=tk.NORMAL if has_entries else tk.DISABLED)
        self.btn_remove.configure(state=tk.NORMAL if has_selection else tk.DISABLED)
        self.combo_large.configure(state="readonly")
        self.chk_cut.configure(state=tk.NORMAL)

        if has_labels:
            self.btn_merge.configure(state=tk.NORMAL, bg=ACCENT)
        else:
            self.btn_merge.configure(state=tk.DISABLED, bg=ACCENT_DISABLED)

    def _set_busy(self, busy: bool, status_text: str | None = None) -> None:
        self._busy = busy
        if status_text is not None:
            self.status_var.set(status_text)
        if busy:
            self.btn_add.configure(state=tk.DISABLED)
            self.btn_remove.configure(state=tk.DISABLED)
            self.btn_clear.configure(state=tk.DISABLED)
            self.btn_merge.configure(state=tk.DISABLED, bg=ACCENT_DISABLED)
            self.combo_large.configure(state=tk.DISABLED)
            self.chk_cut.configure(state=tk.DISABLED)
            self.root.configure(cursor="watch")
        else:
            self.root.configure(cursor="")
            self._update_button_states()

    def _on_merge_clicked(self) -> None:
        if self._busy:
            return
        opts = self._current_options()
        labels = self._recompute_labels(opts)
        if not labels:
            messagebox.showwarning(
                "Brak etykiet",
                "Dodaj co najmniej jeden plik PDF zawierający etykietę.",
                parent=self.root,
            )
            return

        initial_dir = str(self._entries[0].path.parent) if self._entries else ""
        default_name = f"etykiety_{datetime.date.today().isoformat()}.pdf"
        out_file = filedialog.asksaveasfilename(
            parent=self.root,
            title="Zapisz połączony plik PDF",
            initialdir=initial_dir,
            initialfile=default_name,
            defaultextension=".pdf",
            filetypes=[("Plik PDF", "*.pdf")],
        )
        if not out_file:
            return

        out_path = Path(out_file)
        self._set_busy(True, "Łączenie etykiet i zapisywanie PDF...")

        def worker() -> None:
            try:
                num_pages, placements = pack_labels(labels, opts)
                saved = render_merged_pdf(placements, num_pages, out_path, opts)
                result = MergeResult(
                    output_path=saved,
                    input_files=len(self._entries),
                    input_pages=sum(e.page_count for e in self._entries),
                    labels_placed=len(labels),
                    blank_pages_skipped=sum(e.blank_pages for e in self._entries),
                    output_pages=num_pages,
                    large_labels_scaled=sum(1 for lb in labels if lb.size_class == "full_a4"),
                    placements=placements,
                )
                self._ui_queue.put(lambda: self._on_merge_success(result))
            except Exception as exc:
                err_msg = str(exc)
                self._ui_queue.put(lambda: self._on_merge_error(err_msg))

        threading.Thread(target=worker, daemon=True).start()

    def _on_merge_success(self, result: MergeResult) -> None:
        self._set_busy(False)
        self._refresh_summary()
        pages_txt = _polish_plural(result.output_pages, "strona", "strony", "stron")
        labels_txt = _polish_plural(result.labels_placed, "etykieta", "etykiety", "etykiet")

        open_now = messagebox.askyesno(
            "Gotowe",
            f"Zapisano plik:\n{result.output_path}\n\n"
            f"Połączono {labels_txt} na {pages_txt} A4.\n\n"
            f"Czy otworzyć utworzony plik PDF?",
            parent=self.root,
        )
        if open_now:
            try:
                if sys.platform == "win32":
                    os.startfile(str(result.output_path))
            except Exception as exc:
                messagebox.showerror(
                    "Błąd otwierania",
                    f"Plik został zapisany, ale nie udało się go otworzyć:\n{exc}",
                    parent=self.root,
                )

    def _on_merge_error(self, err_msg: str) -> None:
        self._set_busy(False)
        self._refresh_summary()
        messagebox.showerror(
            "Błąd podczas łączenia",
            f"Nie udało się zapisać pliku PDF:\n\n{err_msg}",
            parent=self.root,
        )

    def run(self) -> None:
        self.root.mainloop()


def launch_gui(initial_files: Sequence[str] = ()) -> None:
    app = EtykietelinaApp(initial_files=initial_files)
    app.run()
