"""Native Tk/Aqua desktop interface for VideoVault on macOS."""

from __future__ import annotations

import csv
import io
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox
import tkinter as tk
from tkinter import ttk
from typing import Callable

from . import __version__
from .benchmark import benchmark_file
from .codec import decode_video, encode_file, inspect_video
from .constants import PROFILE_NAME
from .video import configure_bundled_tools, require_ffmpeg
from .youtube import download_youtube_video, require_ytdlp, validate_youtube_url
from .ytdlp_update import YtDlpUpdateResult, check_for_ytdlp_update


VIDEO_TYPES = [
    ("Video files", "*.mp4 *.mov *.mkv *.webm"),
    ("All files", "*"),
]
ALL_TYPES = [("All files", "*")]
PRESETS = (
    "ultrafast", "superfast", "veryfast", "faster", "fast", "medium",
    "slow", "slower", "veryslow",
)
DEFAULT_CRFS = "18, 23, 28, 32, 36, 40, 42, 44"
APP_NAME = "YouTube Data"


def parse_crfs(value: str) -> list[int]:
    """Parse a comma/space-separated CRF list while preserving order."""
    tokens = [token for token in re.split(r"[\s,]+", value.strip()) if token]
    if not tokens:
        raise ValueError("enter at least one benchmark CRF")
    crfs: list[int] = []
    for token in tokens:
        try:
            crf = int(token)
        except ValueError as exc:
            raise ValueError(f"invalid CRF: {token}") from exc
        if not 0 <= crf <= 51:
            raise ValueError(f"CRF must be between 0 and 51: {crf}")
        if crf not in crfs:
            crfs.append(crf)
    return crfs


def benchmark_csv(report: dict) -> str:
    fields = (
        "codec", "crf", "output_bytes", "success", "corrected_symbols",
        "corrected_codewords", "error",
    )
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    writer.writerows(report["results"])
    return output.getvalue()


class VideoVaultApp(tk.Tk):
    """VideoVault's single-window macOS desktop application."""

    def __init__(self) -> None:
        super().__init__()
        self.title(APP_NAME)
        self.geometry("1040x780")
        self.minsize(880, 660)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self._events: queue.Queue[tuple] = queue.Queue()
        self._busy = False
        self._task_started = 0.0
        self._run_buttons: list[ttk.Button] = []
        self._last_output: Path | None = None
        self._ytdlp_update_running = False

        self._configure_style()
        self._build_menu()
        self._build_ui()
        self.after(80, self._poll_events)
        self.after(250, self._tick_elapsed)
        self._append_log("INFO", f"{APP_NAME} {__version__} GUI ready")
        self._append_log("INFO", f"VideoVault profile: {PROFILE_NAME}; Python: {sys.version.split()[0]}")
        try:
            ffmpeg, ffprobe = require_ffmpeg()
            self._append_log("INFO", f"FFmpeg: {ffmpeg}")
            self._append_log("INFO", f"FFprobe: {ffprobe}")
        except RuntimeError as exc:
            self._append_log("ERROR", str(exc))
        try:
            self._append_log("INFO", f"yt-dlp: {require_ytdlp()}")
        except RuntimeError as exc:
            self._append_log("DEBUG", f"YouTube URL retrieval unavailable: {exc}")
        self.after(1000, lambda: self._check_ytdlp_update(manual=False))

    def _configure_style(self) -> None:
        style = ttk.Style(self)
        if "aqua" in style.theme_names():
            style.theme_use("aqua")
        style.configure("Title.TLabel", font=("Helvetica Neue", 22, "bold"))
        style.configure("Subtitle.TLabel", foreground="#606060")
        style.configure("Status.TLabel", padding=(8, 4))
        style.configure("Primary.TButton", padding=(14, 7))

    def _build_menu(self) -> None:
        menu = tk.Menu(self)
        app_menu = tk.Menu(menu, tearoff=False)
        app_menu.add_command(label=f"About {APP_NAME}", command=self._show_about)
        app_menu.add_command(label="Check for yt-dlp Updates…", command=lambda: self._check_ytdlp_update(manual=True))
        app_menu.add_separator()
        app_menu.add_command(label=f"Quit {APP_NAME}", command=self._on_close, accelerator="⌘Q")
        menu.add_cascade(label=APP_NAME, menu=app_menu)

        file_menu = tk.Menu(menu, tearoff=False)
        file_menu.add_command(label="Save Log…", command=self._save_log, accelerator="⌘S")
        file_menu.add_command(label="Reveal Last Output", command=self._reveal_last_output)
        menu.add_cascade(label="File", menu=file_menu)

        edit_menu = tk.Menu(menu, tearoff=False)
        edit_menu.add_command(label="Copy Log", command=self._copy_log, accelerator="⌘C")
        edit_menu.add_command(label="Clear Log", command=self._clear_log)
        menu.add_cascade(label="Edit", menu=edit_menu)
        self.config(menu=menu)
        self.bind_all("<Command-s>", lambda _event: self._save_log())

    def _build_ui(self) -> None:
        outer = ttk.Frame(self, padding=(18, 16, 18, 10))
        outer.pack(fill="both", expand=True)

        header = ttk.Frame(outer)
        header.pack(fill="x", pady=(0, 12))
        ttk.Label(header, text=APP_NAME, style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            header,
            text="Encode, recover, inspect, and stress-test resilient binary video containers.",
            style="Subtitle.TLabel",
        ).pack(anchor="w", pady=(2, 0))

        panes = ttk.Panedwindow(outer, orient="vertical")
        panes.pack(fill="both", expand=True)

        task_frame = ttk.Frame(panes)
        log_frame = ttk.LabelFrame(panes, text="Live Log", padding=(8, 6))
        panes.add(task_frame, weight=3)
        panes.add(log_frame, weight=2)

        self.notebook = ttk.Notebook(task_frame)
        self.notebook.pack(fill="both", expand=True)
        self._build_encode_tab()
        self._build_decode_tab()
        self._build_verify_tab()
        self._build_inspect_tab()
        self._build_benchmark_tab()
        self._build_log(log_frame)

        status = ttk.Frame(outer)
        status.pack(fill="x", pady=(8, 0))
        self.status_text = tk.StringVar(value="Ready")
        self.elapsed_text = tk.StringVar(value="")
        self.status_label = ttk.Label(status, textvariable=self.status_text, style="Status.TLabel")
        self.status_label.pack(side="left")
        self.progress = ttk.Progressbar(status, mode="indeterminate", length=250)
        self.progress.pack(side="left", fill="x", expand=True, padx=10)
        ttk.Label(status, textvariable=self.elapsed_text, style="Status.TLabel").pack(side="right")

    def _tab(self, title: str, description: str) -> ttk.Frame:
        tab = ttk.Frame(self.notebook, padding=18)
        self.notebook.add(tab, text=title)
        ttk.Label(tab, text=title, font=("Helvetica Neue", 16, "bold")).pack(anchor="w")
        ttk.Label(tab, text=description, style="Subtitle.TLabel", wraplength=850).pack(
            anchor="w", pady=(3, 16)
        )
        return tab

    def _form(self, tab: ttk.Frame) -> ttk.Frame:
        form = ttk.Frame(tab)
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)
        return form

    def _file_row(
        self,
        form: ttk.Frame,
        row: int,
        label: str,
        variable: tk.StringVar,
        *,
        save: bool = False,
        video: bool = False,
        command: Callable[[], None] | None = None,
    ) -> tuple[ttk.Label, ttk.Entry, ttk.Button]:
        label_widget = ttk.Label(form, text=label)
        label_widget.grid(row=row, column=0, sticky="e", padx=(0, 10), pady=6)
        entry = ttk.Entry(form, textvariable=variable)
        entry.grid(row=row, column=1, sticky="ew", pady=6)
        browse = command or (
            lambda: self._choose_save(variable, video=video)
            if save
            else lambda: None
        )
        if command is None and not save:
            browse = lambda: self._choose_open(variable, video=video)
        button = ttk.Button(form, text="Browse…", command=browse)
        button.grid(row=row, column=2, padx=(10, 0), pady=6)
        return label_widget, entry, button

    def _run_button(self, parent: tk.Misc, text: str, command: Callable[[], None]) -> ttk.Button:
        button = ttk.Button(parent, text=text, command=command, style="Primary.TButton")
        button.pack(anchor="e", pady=(18, 0))
        self._run_buttons.append(button)
        return button

    def _build_encode_tab(self) -> None:
        tab = self._tab("Encode", "Convert any file into a self-describing VV1-BALANCED H.264 MP4.")
        form = self._form(tab)
        self.encode_input = tk.StringVar()
        self.encode_output = tk.StringVar()
        self.encode_crf = tk.IntVar(value=18)
        self.encode_preset = tk.StringVar(value="medium")
        self.encode_force = tk.BooleanVar(value=False)
        self._file_row(form, 0, "Input file", self.encode_input, command=self._choose_encode_input)
        self._file_row(form, 1, "Output video", self.encode_output, save=True, video=True)
        ttk.Label(form, text="H.264 CRF").grid(row=2, column=0, sticky="e", padx=(0, 10), pady=6)
        ttk.Spinbox(form, from_=0, to=51, textvariable=self.encode_crf, width=8).grid(
            row=2, column=1, sticky="w", pady=6
        )
        ttk.Label(form, text="x264 preset").grid(row=3, column=0, sticky="e", padx=(0, 10), pady=6)
        ttk.Combobox(form, values=PRESETS, textvariable=self.encode_preset, state="readonly", width=18).grid(
            row=3, column=1, sticky="w", pady=6
        )
        ttk.Checkbutton(form, text="Overwrite an existing output", variable=self.encode_force).grid(
            row=4, column=1, sticky="w", pady=6
        )
        self._run_button(tab, "Encode File", self._run_encode)

    def _build_decode_tab(self) -> None:
        tab = self._tab(
            "Decode",
            "Recover from a local video or fetch an authorized YouTube playback rendition automatically.",
        )
        form = self._form(tab)
        self.decode_source_mode = tk.StringVar(value="local")
        self.decode_input = tk.StringVar()
        self.decode_url = tk.StringVar()
        self.decode_output = tk.StringVar()
        self.decode_folder = tk.StringVar(value=str(Path.home() / "Downloads"))
        self.decode_force = tk.BooleanVar(value=False)

        source_choice = ttk.Frame(form)
        source_choice.grid(row=0, column=1, sticky="w", pady=(0, 8))
        ttk.Radiobutton(
            source_choice, text="Local video", variable=self.decode_source_mode,
            value="local", command=self._update_decode_mode,
        ).pack(side="left")
        ttk.Radiobutton(
            source_choice, text="YouTube URL", variable=self.decode_source_mode,
            value="youtube", command=self._update_decode_mode,
        ).pack(side="left", padx=(18, 0))

        _label, self.decode_local_entry, self.decode_local_button = self._file_row(
            form, 1, "Local video", self.decode_input, video=True
        )
        ttk.Label(form, text="YouTube URL").grid(row=2, column=0, sticky="e", padx=(0, 10), pady=6)
        self.decode_url_entry = ttk.Entry(form, textvariable=self.decode_url)
        self.decode_url_entry.grid(row=2, column=1, columnspan=2, sticky="ew", pady=6)

        _label, self.decode_output_entry, self.decode_output_button = self._file_row(
            form, 3, "Recovered file", self.decode_output, save=True
        )
        ttk.Label(form, text="Destination folder").grid(row=4, column=0, sticky="e", padx=(0, 10), pady=6)
        self.decode_folder_entry = ttk.Entry(form, textvariable=self.decode_folder)
        self.decode_folder_entry.grid(row=4, column=1, sticky="ew", pady=6)
        self.decode_folder_button = ttk.Button(
            form, text="Browse…", command=lambda: self._choose_directory(self.decode_folder)
        )
        self.decode_folder_button.grid(row=4, column=2, padx=(10, 0), pady=6)

        self.decode_hint = tk.StringVar()
        ttk.Label(
            form,
            textvariable=self.decode_hint,
            style="Subtitle.TLabel",
            wraplength=720,
        ).grid(row=5, column=1, columnspan=2, sticky="w", pady=(0, 6))
        ttk.Checkbutton(form, text="Overwrite an existing output", variable=self.decode_force).grid(
            row=6, column=1, sticky="w", pady=6
        )
        self.decode_run_button = self._run_button(tab, "Decode and Verify", self._run_decode)
        ttk.Label(
            tab,
            text="Only retrieve videos you own or are authorized to download.",
            style="Subtitle.TLabel",
        ).pack(anchor="e", pady=(6, 0))
        self._update_decode_mode()

    def _build_verify_tab(self) -> None:
        tab = self._tab("Verify", "Fully decode and validate a video without writing the recovered file.")
        form = self._form(tab)
        self.verify_input = tk.StringVar()
        self._file_row(form, 0, "VideoVault video", self.verify_input, video=True)
        self._run_button(tab, "Verify Video", self._run_verify)

    def _build_inspect_tab(self) -> None:
        tab = self._tab("Inspect", "Read container properties and robust visual headers without decoding payload ECC.")
        form = self._form(tab)
        self.inspect_input = tk.StringVar()
        self._file_row(form, 0, "Video file", self.inspect_input, video=True)
        self._run_button(tab, "Inspect Video", self._run_inspect)

    def _build_benchmark_tab(self) -> None:
        tab = self._tab(
            "Benchmark",
            "Encode a source file once, re-encode it at multiple H.264 CRFs, and measure verified recovery.",
        )
        form = self._form(tab)
        self.benchmark_input = tk.StringVar()
        self.benchmark_crfs = tk.StringVar(value=DEFAULT_CRFS)
        self.benchmark_format = tk.StringVar(value="json")
        self.benchmark_output = tk.StringVar()
        self.benchmark_force = tk.BooleanVar(value=False)
        self._file_row(form, 0, "Input file", self.benchmark_input)
        ttk.Label(form, text="CRF values").grid(row=1, column=0, sticky="e", padx=(0, 10), pady=6)
        ttk.Entry(form, textvariable=self.benchmark_crfs).grid(row=1, column=1, sticky="ew", pady=6)
        ttk.Label(form, text="Report format").grid(row=2, column=0, sticky="e", padx=(0, 10), pady=6)
        ttk.Combobox(
            form, values=("json", "csv"), textvariable=self.benchmark_format,
            state="readonly", width=10,
        ).grid(row=2, column=1, sticky="w", pady=6)
        self._file_row(form, 3, "Save report", self.benchmark_output, command=self._choose_benchmark_output)
        ttk.Label(form, text="Saving is optional; the complete report always appears in the log.", style="Subtitle.TLabel").grid(
            row=4, column=1, sticky="w", pady=(0, 6)
        )
        ttk.Checkbutton(form, text="Overwrite an existing report", variable=self.benchmark_force).grid(
            row=5, column=1, sticky="w", pady=6
        )
        self._run_button(tab, "Run Benchmark", self._run_benchmark)

    def _build_log(self, parent: ttk.LabelFrame) -> None:
        toolbar = ttk.Frame(parent)
        toolbar.pack(fill="x", pady=(0, 5))
        ttk.Button(toolbar, text="Clear", command=self._clear_log).pack(side="left")
        ttk.Button(toolbar, text="Copy", command=self._copy_log).pack(side="left", padx=5)
        ttk.Button(toolbar, text="Save…", command=self._save_log).pack(side="left")
        ttk.Button(toolbar, text="Reveal Output", command=self._reveal_last_output).pack(side="right")

        text_frame = ttk.Frame(parent)
        text_frame.pack(fill="both", expand=True)
        self.log = tk.Text(
            text_frame,
            height=12,
            wrap="word",
            state="disabled",
            font=("Menlo", 11),
            background="#111418",
            foreground="#e7e7e7",
            insertbackground="white",
            padx=8,
            pady=7,
        )
        scrollbar = ttk.Scrollbar(text_frame, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=scrollbar.set)
        self.log.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self.log.tag_configure("INFO", foreground="#d8dee9")
        self.log.tag_configure("SUCCESS", foreground="#7bd88f")
        self.log.tag_configure("ERROR", foreground="#ff6b6b")
        self.log.tag_configure("DEBUG", foreground="#8fbcbb")

    def _choose_open(self, variable: tk.StringVar, *, video: bool = False) -> None:
        selected = filedialog.askopenfilename(filetypes=VIDEO_TYPES if video else ALL_TYPES)
        if selected:
            variable.set(selected)

    def _choose_save(self, variable: tk.StringVar, *, video: bool = False) -> None:
        kwargs = {"filetypes": VIDEO_TYPES if video else ALL_TYPES}
        if video:
            kwargs["defaultextension"] = ".mp4"
        selected = filedialog.asksaveasfilename(**kwargs)
        if selected:
            variable.set(selected)

    def _choose_directory(self, variable: tk.StringVar) -> None:
        selected = filedialog.askdirectory(mustexist=False)
        if selected:
            variable.set(selected)

    def _update_decode_mode(self) -> None:
        youtube = self.decode_source_mode.get() == "youtube"
        local_state = "disabled" if youtube else "normal"
        youtube_state = "normal" if youtube else "disabled"
        self.decode_local_entry.configure(state=local_state)
        self.decode_local_button.configure(state=local_state)
        self.decode_output_entry.configure(state=local_state)
        self.decode_output_button.configure(state=local_state)
        self.decode_url_entry.configure(state=youtube_state)
        self.decode_folder_entry.configure(state=youtube_state)
        self.decode_folder_button.configure(state=youtube_state)
        if youtube:
            self.decode_run_button.configure(text="Download, Decode and Verify")
            self.decode_hint.set(
                "VideoVault selects the 1920×1080 H.264 video-only rendition, "
                "uses a temporary download, and saves the verified embedded filename in this folder."
            )
        else:
            self.decode_run_button.configure(text="Decode and Verify")
            self.decode_hint.set(
                "Leave the recovered file blank to restore the embedded filename beside the local video."
            )

    def _choose_encode_input(self) -> None:
        selected = filedialog.askopenfilename(filetypes=ALL_TYPES)
        if selected:
            self.encode_input.set(selected)
            self.encode_output.set(selected + ".vv.mp4")

    def _choose_benchmark_output(self) -> None:
        extension = ".json" if self.benchmark_format.get() == "json" else ".csv"
        selected = filedialog.asksaveasfilename(
            defaultextension=extension,
            filetypes=[(f"{self.benchmark_format.get().upper()} report", f"*{extension}"), ("All files", "*")],
        )
        if selected:
            self.benchmark_output.set(selected)

    def _required_path(self, value: str, label: str) -> Path:
        if not value.strip():
            raise ValueError(f"choose a {label}")
        return Path(value).expanduser()

    def _preflight_output(self, path: Path, force: bool) -> None:
        if path.exists() and not force:
            raise FileExistsError(f"output exists; enable overwrite to replace it: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)

    def _run_encode(self) -> None:
        try:
            source = self._required_path(self.encode_input.get(), "source file")
            output = self._required_path(self.encode_output.get(), "output video")
            crf = int(self.encode_crf.get())
            if not 0 <= crf <= 51:
                raise ValueError("CRF must be between 0 and 51")
            preset = self.encode_preset.get()
            force = self.encode_force.get()
            self._preflight_output(output, force)
        except (OSError, RuntimeError, ValueError) as exc:
            self._show_input_error(exc)
            return

        def work() -> None:
            result = encode_file(source, output, crf=crf, preset=preset, progress=self._worker_progress)
            self._last_output = result.output
            self._worker_log("SUCCESS", f"Encoded {result.output}")
            self._worker_log("INFO", f"Frames: {result.frames}; logical stream: {result.stream_bytes:,} bytes")
            self._worker_log("SUCCESS", f"Original SHA-256: {result.manifest.original_sha256.hex()}")

        self._start_task("Encoding", work)

    def _run_decode(self) -> None:
        youtube_mode = self.decode_source_mode.get() == "youtube"
        try:
            force = self.decode_force.get()
            if youtube_mode:
                url = validate_youtube_url(self.decode_url.get())
                destination = self._required_path(self.decode_folder.get(), "destination folder")
                if destination.exists() and not destination.is_dir():
                    raise ValueError(f"destination is not a folder: {destination}")
                destination.mkdir(parents=True, exist_ok=True)
                source = None
                output = None
            else:
                source = self._required_path(self.decode_input.get(), "VideoVault video")
                url = ""
                destination = None
                output_value = self.decode_output.get().strip()
                output = Path(output_value).expanduser() if output_value else None
                if output is not None:
                    self._preflight_output(output, force)
        except (OSError, RuntimeError, ValueError) as exc:
            self._show_input_error(exc)
            return

        def work() -> None:
            if youtube_mode:
                assert destination is not None
                with tempfile.TemporaryDirectory(prefix="videovault-youtube-") as directory:
                    temporary = Path(directory)
                    downloaded = download_youtube_video(url, temporary, progress=self._worker_progress)
                    result = decode_video(
                        downloaded,
                        None,
                        output_directory=destination,
                        force=force,
                        progress=self._worker_progress,
                    )
                    self._worker_log("INFO", "Removed temporary YouTube rendition after verification")
            else:
                assert source is not None
                result = decode_video(
                    source, output, use_manifest_name=output is None, force=force,
                    progress=self._worker_progress,
                )
            self._last_output = result.output
            self._log_decode_result(result, wrote_file=True)

        label = "Downloading, decoding, and verifying" if youtube_mode else "Decoding and verifying"
        self._start_task(label, work)

    def _run_verify(self) -> None:
        try:
            source = self._required_path(self.verify_input.get(), "VideoVault video")
        except ValueError as exc:
            self._show_input_error(exc)
            return

        def work() -> None:
            result = decode_video(source, None, progress=self._worker_progress)
            self._log_decode_result(result, wrote_file=False)

        self._start_task("Verifying", work)

    def _run_inspect(self) -> None:
        try:
            source = self._required_path(self.inspect_input.get(), "video file")
        except ValueError as exc:
            self._show_input_error(exc)
            return

        def work() -> None:
            report = inspect_video(source)
            self._worker_log("SUCCESS", "Inspection completed")
            self._worker_log("INFO", json.dumps(report, indent=2, sort_keys=True))

        self._start_task("Inspecting", work)

    def _run_benchmark(self) -> None:
        try:
            source = self._required_path(self.benchmark_input.get(), "benchmark source file")
            crfs = parse_crfs(self.benchmark_crfs.get())
            report_format = self.benchmark_format.get()
            output_value = self.benchmark_output.get().strip()
            output = Path(output_value).expanduser() if output_value else None
            force = self.benchmark_force.get()
            if output is not None:
                self._preflight_output(output, force)
        except (OSError, ValueError) as exc:
            self._show_input_error(exc)
            return

        def work() -> None:
            report = benchmark_file(source, crfs, progress=self._worker_progress)
            rendered = json.dumps(report, indent=2, sort_keys=True) if report_format == "json" else benchmark_csv(report)
            if output is not None:
                output.write_text(rendered, encoding="utf-8")
                self._last_output = output
                self._worker_log("SUCCESS", f"Saved benchmark report to {output}")
            passed = sum(1 for row in report["results"] if row["success"])
            self._worker_log("SUCCESS", f"Benchmark completed: {passed}/{len(report['results'])} renditions recovered")
            self._worker_log("INFO", rendered)

        self._start_task("Benchmarking", work)

    def _log_decode_result(self, result, *, wrote_file: bool) -> None:
        if wrote_file:
            self._worker_log("SUCCESS", f"Recovered and verified {result.output}")
        else:
            self._worker_log("SUCCESS", "Recovery verification successful; no file written")
        self._worker_log(
            "INFO",
            f"Frames: {result.unique_frames} unique, {result.duplicate_frames} duplicate, "
            f"{result.frames_seen} examined",
        )
        self._worker_log(
            "INFO",
            f"Payload work: {result.payload_frames_decoded} decoded, "
            f"{result.payload_frames_skipped} duplicate payloads skipped, "
            f"{result.invalid_frames} invalid frames",
        )
        self._worker_log(
            "INFO",
            f"ECC: {result.corrected_symbols} corrected symbols in "
            f"{result.corrected_codewords} codewords",
        )
        self._worker_log("SUCCESS", f"SHA-256 MATCH: {result.manifest.original_sha256.hex()}")

    def _start_task(self, label: str, work: Callable[[], None]) -> None:
        if self._busy:
            messagebox.showinfo(f"{APP_NAME} is busy", "Wait for the current task to finish.", parent=self)
            return
        self._busy = True
        self._task_started = time.monotonic()
        self.status_text.set(label)
        self.progress.configure(mode="indeterminate", value=0)
        self.progress.start(12)
        for button in self._run_buttons:
            button.configure(state="disabled")
        self._append_log("INFO", f"--- {label} started ---")

        def runner() -> None:
            try:
                work()
            except Exception as exc:  # Worker boundary deliberately records full diagnostics.
                self._events.put(("error", str(exc), traceback.format_exc()))
            else:
                self._events.put(("done", label))

        threading.Thread(target=runner, name=f"VideoVault-{label}", daemon=True).start()

    def _worker_progress(self, message: str) -> None:
        self._events.put(("progress", message))

    def _worker_log(self, level: str, message: str) -> None:
        self._events.put(("log", level, message))

    def _poll_events(self) -> None:
        try:
            while True:
                event = self._events.get_nowait()
                kind = event[0]
                if kind == "log":
                    self._append_log(event[1], event[2])
                elif kind == "progress":
                    self._handle_progress(event[1])
                elif kind == "done":
                    self._finish_task(success=True, message=f"{event[1]} completed")
                elif kind == "error":
                    self._append_log("ERROR", event[2].rstrip())
                    self._finish_task(success=False, message=f"Failed: {event[1]}")
                    messagebox.showerror(
                        "VideoVault task failed",
                        f"{event[1]}\n\nThe full traceback is available in the live log.",
                        parent=self,
                    )
                elif kind == "ytdlp-update":
                    self._handle_ytdlp_update(event[1], event[2])
                elif kind == "ytdlp-update-error":
                    self._handle_ytdlp_update_error(event[1], event[2], event[3])
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(80, self._poll_events)

    def _handle_progress(self, message: str) -> None:
        self._append_log("INFO", message)
        self.status_text.set(message)
        match = re.search(r"(\d+)\s*/\s*(\d+)", message)
        if match and int(match.group(2)):
            current, total = map(int, match.groups())
            self.progress.stop()
            self.progress.configure(mode="determinate", maximum=total, value=current)
        elif percent := re.search(r"(\d+(?:\.\d+)?)%", message):
            self.progress.stop()
            self.progress.configure(mode="determinate", maximum=100, value=float(percent.group(1)))
        elif str(self.progress.cget("mode")) != "indeterminate":
            self.progress.configure(mode="indeterminate", value=0)
            self.progress.start(12)

    def _check_ytdlp_update(self, *, manual: bool) -> None:
        if self._ytdlp_update_running:
            if manual:
                messagebox.showinfo(
                    "yt-dlp update",
                    "An update check is already running.",
                    parent=self,
                )
            return
        self._ytdlp_update_running = True
        if manual:
            self._append_log("INFO", "Checking for yt-dlp updates…")

        def runner() -> None:
            try:
                result = check_for_ytdlp_update(force=manual)
            except Exception as exc:
                self._events.put(("ytdlp-update-error", manual, str(exc), traceback.format_exc()))
            else:
                self._events.put(("ytdlp-update", manual, result))

        threading.Thread(target=runner, name="YouTubeData-yt-dlp-update", daemon=True).start()

    def _handle_ytdlp_update(self, manual: bool, result: YtDlpUpdateResult) -> None:
        self._ytdlp_update_running = False
        if result.status == "updated":
            self._append_log("SUCCESS", result.message)
            if result.path is not None:
                self._append_log("INFO", f"Managed yt-dlp: {result.path}")
        elif manual:
            self._append_log("INFO", result.message)
        else:
            self._append_log("DEBUG", result.message)
        if manual:
            messagebox.showinfo("yt-dlp update", result.message, parent=self)

    def _handle_ytdlp_update_error(self, manual: bool, message: str, details: str) -> None:
        self._ytdlp_update_running = False
        self._append_log("WARNING", message)
        self._append_log("DEBUG", details.rstrip())
        if manual:
            messagebox.showwarning(
                "yt-dlp update failed",
                f"{message}\n\nThe existing yt-dlp remains available.",
                parent=self,
            )

    def _finish_task(self, *, success: bool, message: str) -> None:
        elapsed = time.monotonic() - self._task_started
        self._busy = False
        self.progress.stop()
        self.progress.configure(mode="determinate", maximum=100, value=100 if success else 0)
        self.status_text.set(message)
        self.elapsed_text.set(f"{elapsed:.1f}s")
        for button in self._run_buttons:
            button.configure(state="normal")
        self._append_log("SUCCESS" if success else "ERROR", f"--- {message} in {elapsed:.1f}s ---")

    def _tick_elapsed(self) -> None:
        if self._busy:
            self.elapsed_text.set(f"{time.monotonic() - self._task_started:.1f}s")
        if self.winfo_exists():
            self.after(250, self._tick_elapsed)

    def _append_log(self, level: str, message: str) -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        lines = message.rstrip().splitlines() or [""]
        self.log.configure(state="normal")
        for index, line in enumerate(lines):
            prefix = f"[{timestamp}] {level:<7} " if index == 0 else " " * 18
            self.log.insert("end", prefix + line + "\n", level)
        self.log.configure(state="disabled")
        self.log.see("end")

    def _clear_log(self) -> None:
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def _copy_log(self) -> None:
        text = self.log.get("1.0", "end-1c")
        self.clipboard_clear()
        self.clipboard_append(text)

    def _save_log(self) -> None:
        selected = filedialog.asksaveasfilename(
            defaultextension=".log", filetypes=[("Log file", "*.log"), ("Text file", "*.txt")]
        )
        if selected:
            Path(selected).write_text(self.log.get("1.0", "end-1c"), encoding="utf-8")
            self._append_log("SUCCESS", f"Saved log to {selected}")

    def _reveal_last_output(self) -> None:
        if self._last_output is None or not self._last_output.exists():
            messagebox.showinfo("No output", "No completed output is available yet.", parent=self)
            return
        subprocess.run(["open", "-R", str(self._last_output)], check=False)

    def _show_input_error(self, exc: Exception) -> None:
        self._append_log("ERROR", str(exc))
        messagebox.showerror("Invalid settings", str(exc), parent=self)

    def _show_about(self) -> None:
        messagebox.showinfo(
            f"About {APP_NAME}",
            f"{APP_NAME} {__version__}\nVideoVault {PROFILE_NAME}\n\n"
            "Experimental resilient binary-over-video codec.\n"
            "Recovery is reported only after SHA-256 verification.",
            parent=self,
        )

    def _on_close(self) -> None:
        if self._busy and not messagebox.askyesno(
            "Quit while busy?",
            "A VideoVault task is still running. Quitting may leave its FFmpeg process running. Quit anyway?",
            parent=self,
        ):
            return
        self.destroy()


def main() -> int:
    if sys.platform != "darwin":
        print("VideoVault GUI is designed for macOS but may run on other Tk platforms.", file=sys.stderr)
    configure_bundled_tools()
    app = VideoVaultApp()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
