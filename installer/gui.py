"""tkinter shell. Widgets only -- every decision lives in installer.runner.

Nothing here knows how to patch anything. The window collects a folder and
four options, hands them to `runner.install`, and displays what comes back.
That is deliberate: the install path this drives is the same one
`tests/test_install_fidelity.py` proves byte-for-byte, and a GUI with its own
copy of the sequence would not be covered by that proof.

The work runs on a background thread so the window stays responsive, and it
talks back through a queue rather than touching widgets from that thread --
tkinter is not thread-safe, and a progress bar updated from a worker is a
classic way to hang a Windows app.
"""
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from installer import backup, cli, preflight, runner, steps

TITLE = "Beach Life Remaster"
SUBTITLE = ("Installs into your own copy of the game. Your original files are "
            "backed up first, and can be restored at any time.")

# Where the game usually ends up. Only used to open the folder picker
# somewhere useful -- nothing is touched without the player choosing it.
LIKELY_DIRS = [
    r"C:\Program Files (x86)\Deep Red Games\Beach Life",
    r"C:\Program Files (x86)\Eidos Interactive\Beach Life",
    r"C:\Games\Beach Life",
    r"C:\Beach Life",
]


class InstallerWindow:
    def __init__(self, root, initial_dir=""):
        self.root = root
        self.messages = queue.Queue()
        self.busy = False

        root.title(TITLE)
        root.geometry("780x600")
        root.minsize(640, 480)

        frame = ttk.Frame(root, padding=12)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text=TITLE, font=("Segoe UI", 14, "bold")).grid(
            row=0, column=0, columnspan=3, sticky="w")
        ttk.Label(frame, text=SUBTITLE, foreground="grey30", wraplength=740,
                  justify="left").grid(row=1, column=0, columnspan=3,
                                       sticky="w", pady=(2, 12))

        ttk.Label(frame, text="Game folder").grid(row=2, column=0, sticky="w")
        self.dir_var = tk.StringVar(value=initial_dir)
        entry = ttk.Entry(frame, textvariable=self.dir_var, width=64)
        entry.grid(row=2, column=1, sticky="ew", padx=6)
        entry.bind("<Return>", lambda _e: self.run_preflight())
        ttk.Button(frame, text="Browse...", command=self.browse).grid(
            row=2, column=2)

        self.status = ttk.Label(
            frame, text="Choose the folder BeachLife.exe is in.",
            foreground="grey30", wraplength=740, justify="left")
        self.status.grid(row=3, column=0, columnspan=3, sticky="w", pady=(6, 10))

        options = ttk.LabelFrame(frame, text="Options", padding=8)
        options.grid(row=4, column=0, columnspan=3, sticky="ew")
        options.columnconfigure(2, weight=1)

        ttk.Label(options, text="In-game resolution").grid(
            row=0, column=0, sticky="w")
        self.res_var = tk.StringVar(value="1920x1080")
        ttk.Combobox(options, textvariable=self.res_var, values=steps.SLOTS,
                     state="readonly", width=14).grid(
            row=0, column=1, sticky="w", padx=6)
        ttk.Label(options, foreground="grey30",
                  text="The menus are always 1920x1080.").grid(
            row=0, column=2, sticky="w")

        self.controls_var = tk.BooleanVar(value=True)
        self.cursors_var = tk.BooleanVar(value=True)
        self.wrapper_var = tk.BooleanVar(value=True)
        for row, (var, text) in enumerate((
            (self.controls_var,
             "Modern controls \u2014 WASD scrolls, Q/E zoom, 1/2/3 set speed, "
             "scenery moves to V"),
            (self.cursors_var,
             "Higher-resolution mouse cursors (48 px instead of 32)"),
            (self.wrapper_var,
             "Install DDrawCompat \u2014 uncheck if you already use dgVoodoo2"),
        ), start=1):
            ttk.Checkbutton(options, variable=var, text=text).grid(
                row=row, column=0, columnspan=3, sticky="w", pady=2)

        buttons = ttk.Frame(frame)
        buttons.grid(row=5, column=0, columnspan=3, sticky="ew", pady=10)
        self.install_btn = ttk.Button(buttons, text="Install",
                                      command=self.install, state="disabled")
        self.install_btn.pack(side="left")
        self.restore_btn = ttk.Button(buttons, text="Restore original",
                                      command=self.restore, state="disabled")
        self.restore_btn.pack(side="right")

        self.log_widget = tk.Text(frame, height=16, wrap="word",
                                  state="disabled", font=("Consolas", 9))
        self.log_widget.grid(row=6, column=0, columnspan=3, sticky="nsew")
        scroll = ttk.Scrollbar(frame, command=self.log_widget.yview)
        scroll.grid(row=6, column=3, sticky="ns")
        self.log_widget.configure(yscrollcommand=scroll.set)

        self.progress = ttk.Progressbar(frame, mode="determinate")
        self.progress.grid(row=7, column=0, columnspan=3, sticky="ew",
                           pady=(8, 0))

        frame.columnconfigure(1, weight=1)
        frame.rowconfigure(6, weight=1)

        root.after(100, self.drain)
        if initial_dir:
            self.run_preflight()

    # --- talking to the worker thread -------------------------------------

    def log(self, message):
        """Thread-safe: the worker calls this, the main loop drains it."""
        self.messages.put(("log", message))

    def drain(self):
        while not self.messages.empty():
            kind, payload = self.messages.get()
            if kind == "log":
                self.log_widget.configure(state="normal")
                self.log_widget.insert("end", payload + "\n")
                self.log_widget.see("end")
                self.log_widget.configure(state="disabled")
            elif kind == "progress":
                i, total, label = payload
                self.progress.configure(maximum=total, value=i)
                self.status.configure(text=f"{label}  ({i}/{total})",
                                      foreground="grey30")
            elif kind == "done":
                self.busy = False
                self.finish(*payload)
        self.root.after(100, self.drain)

    def finish(self, ok, what):
        self.progress.configure(value=self.progress["maximum"] if ok else 0)
        if ok:
            self.status.configure(
                text=f"{what} finished. You can close this window.",
                foreground="dark green")
        else:
            self.status.configure(
                text=f"{what} failed \u2014 see the log above. Your game was "
                     f"put back as it was.",
                foreground="dark red")
        self.run_preflight(quiet=True)

    # --- actions -----------------------------------------------------------

    def browse(self):
        start = self.dir_var.get() or next(
            (d for d in LIKELY_DIRS if Path(d).is_dir()), "")
        chosen = filedialog.askdirectory(
            title="Where is Beach Life installed?", initialdir=start or None)
        if chosen:
            self.dir_var.set(chosen)
            self.run_preflight()

    def run_preflight(self, quiet=False):
        game = self.dir_var.get().strip()
        if not game:
            return
        report = preflight.check(game)
        if not quiet:
            for message in report.messages:
                self.log(message)
        self.status.configure(
            text=report.messages[0] if report.messages else "",
            foreground="dark green" if report.ok else "dark red")
        self.install_btn.configure(
            state="normal" if report.ok and not self.busy else "disabled")
        self.restore_btn.configure(
            state="normal" if backup.exists(game) and not self.busy
            else "disabled")

    def _start(self, work, what):
        if self.busy:
            return
        self.busy = True
        self.install_btn.configure(state="disabled")
        self.restore_btn.configure(state="disabled")

        def wrapped():
            try:
                ok = work()
            except Exception as exc:                       # noqa: BLE001
                self.log(f"Unexpected error: {exc}")
                ok = False
            self.messages.put(("done", (ok, what)))

        threading.Thread(target=wrapped, daemon=True).start()

    def install(self):
        options = steps.Options(
            resolution=self.res_var.get(),
            controls=self.controls_var.get(),
            cursors=self.cursors_var.get(),
            wrapper=self.wrapper_var.get())
        game = self.dir_var.get().strip()
        payload = cli.default_payload_dir()

        def work():
            return runner.install(
                game, payload, options, self.log,
                lambda i, n, label: self.messages.put(
                    ("progress", (i, n, label))))

        self._start(work, "Install")

    def restore(self):
        game = self.dir_var.get().strip()
        if not messagebox.askyesno(
                TITLE,
                "This puts the game back exactly as it was before the "
                "remaster was installed.\n\nContinue?"):
            return

        def work():
            return runner.restore(game, self.log)

        self._start(work, "Restore")


def main(initial_dir="") -> int:
    root = tk.Tk()
    InstallerWindow(root, initial_dir)
    root.mainloop()
    return 0


if __name__ == "__main__":
    # The frozen build has this module as its entry point. Any argument means
    # the headless path -- which is what the packaging test drives, and what a
    # player can fall back to if the window will not open.
    import sys

    if sys.argv[1:]:
        raise SystemExit(cli.main())
    raise SystemExit(main())
