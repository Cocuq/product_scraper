"""
Product Scraper — graphical user interface.

A tkinter front-end for the marketplace scrapers. It lets you enter a search
keyword, pick which marketplaces to query, run the scrape in a background
thread (so the window stays responsive), watch a live log, and browse the
results in a table. Results can be re-exported to CSV at any time.

Run with:
    python gui.py
"""

import queue
import sys
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from typing import List

from src.models import ProductListing
from scraper import ProductScraper, export_listings_to_csv

# Marketplaces offered as checkboxes, mapped to the names ProductScraper expects.
MARKETS = ["OLXbg", "Bazarbg", "Facebook"]

# Default CSV output location (project root), used by the scraper automatically.
DEFAULT_OUTPUT = "listings_output.csv"


class QueueLogStream:
    """A writeable text stream that forwards completed lines to a queue.

    The scrapers communicate progress with ``print()``. By swapping ``sys.stdout``
    for an instance of this class inside the worker thread, every printed line is
    captured and handed to the GUI's log queue without blocking the UI.
    """

    def __init__(self, log_queue: queue.Queue):
        self._queue = log_queue
        self._buffer = ""

    def write(self, text: str) -> int:
        if not text:
            return 0
        self._buffer += text
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            self._queue.put(line)
        return len(text)

    def flush(self) -> None:
        # Push any trailing partial line so nothing is left behind.
        if self._buffer:
            self._queue.put(self._buffer)
            self._buffer = ""


class ScraperGUI:
    """Main application window."""

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Product Scraper — Bulgarian Marketplaces")
        self.root.geometry("980x680")
        self.root.minsize(820, 560)

        # Cross-thread communication.
        self.log_queue: queue.Queue = queue.Queue()
        self.results_queue: queue.Queue = queue.Queue()

        # State.
        self.current_results: List[ProductListing] = []
        self._scraping = False

        # tk variables.
        self.keyword_var = tk.StringVar(value="graphics cards")
        self.desc_kw_var = tk.StringVar(value="")
        self.market_vars = {name: tk.BooleanVar(value=True) for name in MARKETS}
        # Facebook is a placeholder; default it off so the first run is quick.
        self.market_vars["Facebook"].set(False)

        self._build_ui()
        self._set_status("Ready. Enter a keyword and click Scrape.")
        # Start polling the queues from the main thread.
        self.root.after(100, self._poll_queues)

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        # --- Top control panel ---
        control = ttk.LabelFrame(self.root, text="Search", padding=10)
        control.pack(fill="x", padx=10, pady=(10, 5))

        control.columnconfigure(1, weight=1)

        ttk.Label(control, text="Keyword:").grid(row=0, column=0, sticky="w", padx=(0, 8))
        keyword_entry = ttk.Entry(control, textvariable=self.keyword_var, width=40)
        keyword_entry.grid(row=0, column=1, sticky="we", padx=(0, 8))
        keyword_entry.bind("<Return>", lambda _e: self._on_scrape())

        ttk.Label(control, text="Markets:").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=(8, 0))
        markets_frame = ttk.Frame(control)
        markets_frame.grid(row=1, column=1, sticky="w", padx=(0, 8), pady=(8, 0))
        for i, name in enumerate(MARKETS):
            cb = ttk.Checkbutton(
                markets_frame,
                text=name,
                variable=self.market_vars[name],
            )
            cb.grid(row=0, column=i, padx=(0, 14))

        # Description keywords (comma-separated) used to filter results.
        ttk.Label(control, text="Description keywords:").grid(
            row=2, column=0, sticky="w", padx=(0, 8), pady=(8, 0)
        )
        desc_entry = ttk.Entry(control, textvariable=self.desc_kw_var, width=40)
        desc_entry.grid(row=2, column=1, sticky="we", padx=(0, 8), pady=(8, 0))
        ttk.Label(
            control,
            text="(comma-separated; a listing matches if its description contains any of them)",
        ).grid(row=3, column=1, sticky="w", pady=(2, 0))

        buttons_frame = ttk.Frame(control)
        buttons_frame.grid(row=0, column=2, rowspan=4, sticky="e")
        self.scrape_btn = ttk.Button(buttons_frame, text="Scrape", command=self._on_scrape)
        self.scrape_btn.pack(fill="x", pady=(0, 4))
        self.export_btn = ttk.Button(buttons_frame, text="Export CSV…", command=self._on_export)
        self.export_btn.pack(fill="x", pady=(0, 4))
        self.clear_btn = ttk.Button(buttons_frame, text="Clear", command=self._on_clear)
        self.clear_btn.pack(fill="x")

        # Allow the keyword entry to expand.
        control.columnconfigure(1, weight=1)

        # --- Results table ---
        results_frame = ttk.LabelFrame(self.root, text="Results", padding=5)
        results_frame.pack(fill="both", expand=True, padx=10, pady=5)

        columns = ("source", "title", "price", "description", "url")
        self.tree = ttk.Treeview(results_frame, columns=columns, show="headings", height=10)
        self.tree.heading("source", text="Source")
        self.tree.heading("title", text="Title")
        self.tree.heading("price", text="Price")
        self.tree.heading("description", text="Description")
        self.tree.heading("url", text="URL")

        self.tree.column("source", width=90, anchor="w", stretch=False)
        self.tree.column("title", width=280, anchor="w", stretch=True)
        self.tree.column("price", width=90, anchor="e", stretch=False)
        self.tree.column("description", width=240, anchor="w", stretch=True)
        self.tree.column("url", width=240, anchor="w", stretch=True)

        vsb = ttk.Scrollbar(results_frame, orient="vertical", command=self.tree.yview)
        hsb = ttk.Scrollbar(results_frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)

        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        results_frame.rowconfigure(0, weight=1)
        results_frame.columnconfigure(0, weight=1)

        self.count_label = ttk.Label(results_frame, text="0 listings", anchor="e")
        self.count_label.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(4, 0))

        # --- Log panel ---
        log_frame = ttk.LabelFrame(self.root, text="Activity Log", padding=5)
        log_frame.pack(fill="both", expand=False, padx=10, pady=(5, 5))

        self.log_text = tk.Text(log_frame, height=8, wrap="word", state="disabled",
                                font=("TkDefaultFont", 9))
        log_vsb = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_vsb.set)
        self.log_text.grid(row=0, column=0, sticky="nsew")
        log_vsb.grid(row=0, column=1, sticky="ns")
        log_frame.rowconfigure(0, weight=1)
        log_frame.columnconfigure(0, weight=1)

        # --- Status bar ---
        self.status_var = tk.StringVar(value="Ready")
        status_bar = ttk.Label(self.root, textvariable=self.status_var, anchor="w",
                               relief="sunken", padding=(6, 3))
        status_bar.pack(fill="x", side="bottom", padx=10, pady=(0, 8))

    # ---------------------------------------------------------- UI helpers

    def _set_status(self, text: str) -> None:
        self.status_var.set(text)

    def _append_log(self, line: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _set_buttons_running(self, running: bool) -> None:
        state = "disabled" if running else "normal"
        self.scrape_btn.configure(state=state)
        self.export_btn.configure(state=state if self.current_results else "disabled")
        self.clear_btn.configure(state=state)

    def _populate_table(self, results: List[ProductListing]) -> None:
        self.tree.delete(*self.tree.get_children())
        for listing in results:
            price_str = f"{listing.price:,.2f}" if listing.price else "—"
            self.tree.insert(
                "",
                "end",
                values=(
                    listing.source,
                    listing.title,
                    price_str,
                    listing.description,
                    listing.url,
                ),
            )
        self.count_label.configure(text=f"{len(results)} listings")

    # ------------------------------------------------------- scrape actions

    def _on_scrape(self) -> None:
        if self._scraping:
            return
        keyword = self.keyword_var.get().strip()
        if not keyword:
            messagebox.showwarning("Missing keyword", "Please enter a search keyword.")
            return
        markets = {name for name, var in self.market_vars.items() if var.get()}
        if not markets:
            messagebox.showwarning("No markets", "Please select at least one marketplace.")
            return
        # Parse comma-separated description keywords.
        desc_keywords = [k.strip() for k in self.desc_kw_var.get().split(",") if k.strip()]

        self._scraping = True
        self._set_buttons_running(True)
        status = f"Scraping '{keyword}' from: {', '.join(sorted(markets))}"
        if desc_keywords:
            status += f" (desc: {', '.join(desc_keywords)})"
        self._set_status(status + "…")
        self._append_log(f"=== Starting scrape for '{keyword}' ({', '.join(sorted(markets))}) ===")
        if desc_keywords:
            self._append_log(f"=== Description keywords: {', '.join(desc_keywords)} ===")

        # Clear previous results.
        self.current_results = []
        self._populate_table([])

        worker = threading.Thread(
            target=self._scrape_worker,
            args=(keyword, markets, desc_keywords),
            daemon=True,
        )
        worker.start()

    def _scrape_worker(self, keyword: str, markets: set, description_keywords=None) -> None:
        """Runs in a background thread. Captures scraper output and reports back."""
        original_stdout = sys.stdout
        sys.stdout = QueueLogStream(self.log_queue)
        try:
            scraper = ProductScraper(
                keyword=keyword,
                search_markets=markets,
                output_file=DEFAULT_OUTPUT,
                description_keywords=description_keywords,
            )
            results = scraper.run()
            self.results_queue.put(("done", results, scraper.output_file))
        except Exception as e:  # noqa: BLE001 — surface any failure to the UI
            self.results_queue.put(("error", f"{type(e).__name__}: {e}"))
        finally:
            try:
                sys.stdout.flush()
            finally:
                sys.stdout = original_stdout

    def _on_export(self) -> None:
        if not self.current_results:
            messagebox.showinfo("Nothing to export", "Run a scrape first.")
            return
        path = filedialog.asksaveasfilename(
            title="Export listings to CSV",
            defaultextension=".csv",
            initialfile="listings_output.csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            export_listings_to_csv(self.current_results, path)
        except OSError as e:
            messagebox.showerror("Export failed", str(e))
            return
        self._set_status(f"Exported {len(self.current_results)} listings to {path}")
        self._append_log(f"Exported {len(self.current_results)} listings to {path}")

    def _on_clear(self) -> None:
        self.current_results = []
        self._populate_table([])
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")
        self._set_status("Cleared. Ready for a new scrape.")

    # ------------------------------------------------------------- polling

    def _poll_queues(self) -> None:
        """Drain the worker queues and update the UI. Runs on the main thread.

        The whole body is guarded so that a single bad update can never stop the
        polling loop (which would otherwise leave the window stuck); rescheduling
        always happens in ``finally``.
        """
        try:
            # Log lines.
            while not self.log_queue.empty():
                self._append_log(self.log_queue.get_nowait())

            # Scrape completion / error.
            try:
                msg = self.results_queue.get_nowait()
            except queue.Empty:
                msg = None

            if msg is not None:
                kind = msg[0]
                if kind == "done":
                    _, results, output_file = msg
                    self.current_results = results
                    self._populate_table(results)
                    self._set_status(
                        f"Done — {len(results)} listings. Auto-saved to {output_file}."
                    )
                elif kind == "error":
                    message = msg[1]
                    self._append_log(f"ERROR: {message}")
                    self._set_status(f"Error: {message}")
                self._scraping = False
                self._set_buttons_running(False)
        except Exception as e:  # noqa: BLE001 — keep the loop alive on any UI error
            try:
                self._append_log(f"[poll error] {type(e).__name__}: {e}")
            except Exception:
                pass
        finally:
            # Keep polling regardless of what happened above.
            self.root.after(100, self._poll_queues)


def main() -> None:
    root = tk.Tk()
    try:
        # Use a modern theme where available.
        style = ttk.Style(root)
        available = style.theme_names()
        for theme in ("clam", "arc", "ubuntu", "default"):
            if theme in available:
                style.theme_use(theme)
                break
    except tk.TclError:
        pass
    ScraperGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()