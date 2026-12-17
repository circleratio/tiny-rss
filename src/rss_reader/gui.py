"""tkinter main window."""

from __future__ import annotations

import logging
import queue
import threading
import tkinter as tk
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from tkinter import font as tkfont
from tkinter import ttk

from .config import FEEDS_FILENAME, load_categories, unique_urls
from .fetcher import fetch_all
from .filtering import articles_by_category, filter_articles
from .models import Article, Category, ConfigError, FeedResult
from .readstate import READ_FILENAME, ReadStore

logger = logging.getLogger(__name__)

POLL_MS = 100
MAX_FAILED_URLS_SHOWN = 3

FONT_SIZE = 16  # points
FONT_NAMES = ("TkDefaultFont", "TkTextFont", "TkHeadingFont", "TkMenuFont")
ROW_PADDING = 8  # extra pixels per Treeview row
CELL_PADDING = 12  # horizontal margin per column, in pixels

# Dark palette: the white Windows pointer stands out against it
BG = "#1E2228"
FG = "#E3E5E8"
READ_FG = "#8B929C"
SELECT_BG = "#2D4F7C"
SURFACE = "#2A2F37"  # headings, buttons, entry, scrollbar
BORDER = "#3A414B"
ACTIVE = "#353B45"  # hovered buttons and headings


@dataclass
class _Tab:
    """One category page of the notebook."""

    name: str
    tree: ttk.Treeview
    articles: list[Article]
    visible: dict[str, Article] = field(default_factory=dict)  # iid -> shown article


class App:
    def __init__(self, root: tk.Tk, data_dir: Path) -> None:
        self.root = root
        self.data_dir = Path(data_dir)
        self.store = ReadStore(self.data_dir / READ_FILENAME)
        self.tabs: list[_Tab] = []
        self._results: queue.Queue[
            tuple[list[Category], list[FeedResult]] | ConfigError
        ] = queue.Queue()

        root.title("RSS Reader")
        root.geometry("1200x750")
        root.report_callback_exception = self._report_exception
        # Theme first: style settings are stored per theme
        self._configure_colors()
        self._configure_fonts()
        self._build_widgets()

        # Shown together with the first fetch result so it is not overwritten
        self._startup_notice = self.store.load_warning
        self.refresh_feeds()

    # ---- layout -----------------------------------------------------------

    def _configure_fonts(self) -> None:
        # Enlarge Tk's standard named fonts so every widget (incl. menus) follows
        for name in FONT_NAMES:
            tkfont.nametofont(name).configure(size=FONT_SIZE)
        self.font = tkfont.nametofont("TkDefaultFont")
        style = ttk.Style(self.root)
        linespace = self.font.metrics("linespace")
        # Treeview does not grow its rows with the font; set the height explicitly
        style.configure("Treeview", rowheight=linespace + ROW_PADDING)
        # Likewise the check box indicator keeps a fixed size
        style.configure("TCheckbutton", indicatorsize=linespace * 2 // 3)

    def _configure_colors(self) -> None:
        style = ttk.Style(self.root)
        # The native "vista" theme ignores most color options; "clam" honors them
        style.theme_use("clam")
        style.configure(
            ".",
            background=BG,
            foreground=FG,
            fieldbackground=SURFACE,
            bordercolor=BORDER,
            lightcolor=SURFACE,
            darkcolor=SURFACE,
            troughcolor=BG,
            selectbackground=SELECT_BG,
            selectforeground=FG,
            insertcolor=FG,
        )
        style.map(".", background=[("disabled", BG)], foreground=[("disabled", READ_FG)])
        style.configure("Treeview", background=BG, fieldbackground=BG, foreground=FG)
        style.map("Treeview", background=[("selected", SELECT_BG)], foreground=[("selected", FG)])
        style.configure("Treeview.Heading", background=SURFACE, foreground=FG)
        style.map("Treeview.Heading", background=[("active", ACTIVE)])
        style.configure("TButton", background=SURFACE)
        style.map("TButton", background=[("disabled", BG), ("active", ACTIVE)])
        style.configure("TCheckbutton", indicatorbackground=SURFACE, indicatorforeground=FG)
        style.map(
            "TCheckbutton",
            background=[("active", BG)],
            indicatorbackground=[("pressed", ACTIVE), ("active", ACTIVE)],
        )
        style.configure("TNotebook", background=BG)
        style.configure("TNotebook.Tab", background=SURFACE, padding=(12, 4))
        style.map(
            "TNotebook.Tab",
            background=[("selected", SELECT_BG), ("active", ACTIVE)],
            lightcolor=[("selected", SELECT_BG)],
        )
        style.configure("Vertical.TScrollbar", background=SURFACE, arrowcolor=FG)
        style.map("Vertical.TScrollbar", background=[("active", ACTIVE)])
        self.root.configure(background=BG)

    def _build_widgets(self) -> None:
        bar = ttk.Frame(self.root, padding=(8, 8, 8, 4))
        bar.pack(side=tk.TOP, fill=tk.X)

        ttk.Label(bar, text="絞り込み:").pack(side=tk.LEFT)
        self.query = tk.StringVar()
        self.query.trace_add("write", lambda *_: self.apply_filter())
        self.entry = ttk.Entry(bar, textvariable=self.query, width=30)
        self.entry.pack(side=tk.LEFT, padx=(4, 12))

        self.unread_only = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            bar, text="未読のみ表示", variable=self.unread_only, command=self.apply_filter
        ).pack(side=tk.LEFT)

        ttk.Button(bar, text="すべて既読にする", command=self._mark_all_read_button).pack(
            side=tk.RIGHT
        )
        self.refresh_button = ttk.Button(bar, text="更新", command=self.refresh_feeds)
        self.refresh_button.pack(side=tk.RIGHT, padx=(0, 6))

        self.status = tk.StringVar()
        ttk.Label(self.root, textvariable=self.status, anchor=tk.W, padding=(8, 2)).pack(
            side=tk.BOTTOM, fill=tk.X
        )

        body = ttk.Frame(self.root, padding=(8, 0, 8, 0))
        body.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self.notebook = ttk.Notebook(body)
        self.notebook.pack(fill=tk.BOTH, expand=True)
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)
        # Clicking the already selected tab leaves focus on the notebook itself
        self.notebook.bind("c", lambda _e: self._mark_all_read_key())
        self.notebook.bind("u", lambda _e: self.undo())
        # Override the ttk default so the arrows behave the same as on the list
        self.notebook.bind("<Left>", lambda _e: self.switch_tab(-1))
        self.notebook.bind("<Right>", lambda _e: self.switch_tab(1))
        self.notebook.bind("h", lambda _e: self.switch_tab(-1))
        self.notebook.bind("l", lambda _e: self.switch_tab(1))
        # Up/Down on the tab row move the list selection and hand focus back to the list
        self.notebook.bind("<Up>", lambda _e: self._move_selection_from_tabs(-1))
        self.notebook.bind("<Down>", lambda _e: self._move_selection_from_tabs(1))
        self.entry.bind("<Escape>", lambda _e: self._focus_list())
        self.notebook.bind("/", lambda _e: self.focus_filter())

        self.menu = tk.Menu(
            self.root,
            tearoff=False,
            background=SURFACE,
            foreground=FG,
            activebackground=SELECT_BG,
            activeforeground=FG,
        )
        self.menu.add_command(label="ブラウザで開く", command=self._open_selected)
        self.menu.add_command(label="未読に戻す", command=self._mark_selected_unread)

    def _add_tab(self, name: str, articles: list[Article]) -> _Tab:
        page = ttk.Frame(self.notebook)
        tree = ttk.Treeview(
            page, columns=("date", "feed", "title"), show="headings", selectmode="browse"
        )
        tree.heading("date", text="日時", anchor=tk.W)
        tree.heading("feed", text="フィード", anchor=tk.W)
        tree.heading("title", text="タイトル", anchor=tk.W)
        # Column widths follow the font size
        date_width = self.font.measure("2026-11-08 00:00") + 2 * CELL_PADDING
        feed_width = self.font.measure("あ" * 12) + 2 * CELL_PADDING
        tree.column("date", width=date_width, minwidth=date_width, stretch=False)
        tree.column("feed", width=feed_width, minwidth=feed_width // 2, stretch=False)
        tree.column("title", width=feed_width * 4, minwidth=feed_width, stretch=True)
        tree.tag_configure("read", foreground=READ_FG)
        scroll = ttk.Scrollbar(page, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        tree.bind("<ButtonRelease-1>", self._on_click)
        tree.bind("<Return>", self._on_return)
        tree.bind("<Button-3>", self._on_right_click)
        tree.bind("<Button-2>", self._on_middle_click)
        # The wheel scrolls without moving focus; focus the list so its keys (c etc.) work
        for widget in (tree, scroll):
            widget.bind("<MouseWheel>", lambda _e: self._focus_list())
        # Bound on the list only, so Space/BackSpace still edit the filter entry
        tree.bind("<space>", lambda _e: self.scroll_page(1))
        tree.bind("<BackSpace>", lambda _e: self.scroll_page(-1))
        tree.bind("j", lambda _e: self.move_selection(1))
        tree.bind("k", lambda _e: self.move_selection(-1))
        # Replace the Treeview defaults so Up/Down behave exactly like j/k
        tree.bind("<Down>", lambda _e: self.move_selection(1))
        tree.bind("<Up>", lambda _e: self.move_selection(-1))
        tree.bind("r", lambda _e: self._mark_selected_read())
        # <Control-r> is more specific than "r", so Ctrl+r does not also mark read
        tree.bind("<Control-r>", lambda _e: self._mark_selected_unread())
        tree.bind("u", lambda _e: self.undo())
        tree.bind("c", lambda _e: self._mark_all_read_key())
        tree.bind("<Tab>", lambda _e: self.switch_tab(1))
        tree.bind("<Shift-Tab>", lambda _e: self.switch_tab(-1))
        # Left/Right are unused by a flat Treeview; let them switch tabs too
        tree.bind("<Left>", lambda _e: self.switch_tab(-1))
        tree.bind("<Right>", lambda _e: self.switch_tab(1))
        # vi-style h/l, same as Left/Right
        tree.bind("h", lambda _e: self.switch_tab(-1))
        tree.bind("l", lambda _e: self.switch_tab(1))
        # vi-style search: jump to the filter entry
        tree.bind("/", lambda _e: self.focus_filter())
        # Ctrl+Tab would otherwise match the <Tab> binding above; leave it unassigned
        tree.bind("<Control-Tab>", lambda _e: "break")
        tree.bind("<Control-Shift-Tab>", lambda _e: "break")

        self.notebook.add(page, text=name)
        tab = _Tab(name, tree, articles)
        self.tabs.append(tab)
        return tab

    def _show_tabs(self, tabs: list[tuple[str, list[Article]]]) -> None:
        """Rebuild the notebook, keeping the previously selected category selected."""
        current = self._current()
        selected = current.name if current else None
        old, self.tabs = self.tabs, []
        for tab in old:
            tab.tree.master.destroy()  # destroying the page removes its tab
        for name, articles in tabs:
            tab = self._add_tab(name, articles)
            if name == selected:
                self.notebook.select(tab.tree.master)
        self.apply_filter()
        if self.root.focus_get() is not self.entry:
            self._focus_list()

    def _current(self) -> _Tab | None:
        if not self.tabs:
            return None
        return self.tabs[self.notebook.index("current")]

    def _focus_list(self) -> None:
        tab = self._current()
        if tab is not None:
            tab.tree.focus_set()

    def focus_filter(self) -> str:
        """Focus the filter entry with its text selected, so typing replaces it."""
        self.entry.focus_set()
        self.entry.select_range(0, tk.END)
        self.entry.icursor(tk.END)
        return "break"  # keep "/" itself out of the entry

    def switch_tab(self, delta: int) -> str:
        """Select the next (1) or previous (-1) category tab, wrapping around."""
        if len(self.tabs) > 1:
            index = (self.notebook.index("current") + delta) % len(self.tabs)
            self.notebook.select(index)
        return "break"  # suppress the default focus traversal

    def _on_tab_changed(self, _event: tk.Event) -> None:
        self.apply_filter()
        # Clicking a tab focuses the tab itself, which would swallow Space/BackSpace
        if self.root.focus_get() is not self.entry:
            self._focus_list()

    # ---- feed loading -----------------------------------------------------

    def refresh_feeds(self) -> None:
        self.refresh_button.state(["disabled"])
        self.status.set("取得中…")
        feeds_path = self.data_dir / FEEDS_FILENAME
        threading.Thread(target=self._worker, args=(feeds_path,), daemon=True).start()
        self.root.after(POLL_MS, self._poll_results)

    def _worker(self, feeds_path: Path) -> None:
        # Runs in a background thread: must not touch any widget.
        try:
            categories = load_categories(feeds_path)
        except ConfigError as e:
            self._results.put(e)
            return
        if not categories:
            self._results.put(ConfigError(f"feeds.txt に有効なURLが登録されていません: {feeds_path}"))
            return
        self._results.put((categories, fetch_all(unique_urls(categories))))

    def _poll_results(self) -> None:
        try:
            result = self._results.get_nowait()
        except queue.Empty:
            self.root.after(POLL_MS, self._poll_results)
            return
        self.refresh_button.state(["!disabled"])
        if isinstance(result, ConfigError):
            self._show_tabs([])
            message = str(result)
        else:
            categories, results = result
            self._show_tabs(articles_by_category(categories, results))
            message = self._summary(results)
        if self._startup_notice:
            message = f"{self._startup_notice} / {message}"
            self._startup_notice = None
        self.status.set(message)

    def _summary(self, results: list[FeedResult]) -> str:
        failed = [r for r in results if r.error is not None]
        for r in failed:
            logger.warning("フィードの取得に失敗しました: %s (%s)", r.url, r.error)
        text = f"{len(results) - len(failed)}件のフィードを取得しました（失敗 {len(failed)}件）"
        if failed:
            shown = ", ".join(r.url for r in failed[:MAX_FAILED_URLS_SHOWN])
            more = " …" if len(failed) > MAX_FAILED_URLS_SHOWN else ""
            text += f": {shown}{more}"
        return text

    # ---- list rendering ---------------------------------------------------

    def apply_filter(self) -> None:
        """Redraw the selected tab only; other tabs are redrawn when selected."""
        tab = self._current()
        if tab is None:
            return
        shown = filter_articles(
            tab.articles, self.query.get(), self.unread_only.get(), self.store.is_read
        )
        tab.tree.delete(*tab.tree.get_children())
        tab.visible = {}
        for i, article in enumerate(shown):
            iid = str(i)
            tab.visible[iid] = article
            date = article.published.astimezone().strftime("%Y-%m-%d %H:%M") if article.published else ""
            tab.tree.insert(
                "", tk.END, iid=iid,
                values=(date, article.feed_title, article.title),
                tags=("read",) if self.store.is_read(article.link) else (),
            )

    # ---- actions ----------------------------------------------------------

    def open_article(self, iid: str) -> None:
        tab = self._current()
        article = tab.visible.get(iid) if tab else None
        if article is None:
            return
        if not webbrowser.open(article.link):
            self.status.set(f"ブラウザを開けませんでした: {article.link}")
            return
        self.mark_article_read(iid)

    def mark_article_read(self, iid: str) -> None:
        tab = self._current()
        article = tab.visible.get(iid) if tab else None
        if article is None:
            return
        self.store.mark_read([article.link])
        if self.unread_only.get():
            self.apply_filter()
        else:
            tab.tree.item(iid, tags=("read",))

    def mark_all_read(self) -> None:
        tab = self._current()
        if tab is None:
            return
        self.store.mark_read(a.link for a in tab.visible.values())
        self.apply_filter()

    def _mark_all_read_button(self) -> None:
        self.mark_all_read()
        # Clicking the button focuses it, which would swallow the list's keys (←/→ etc.)
        self._focus_list()

    def _mark_all_read_key(self) -> str:
        self.mark_all_read()
        return "break"

    def _on_click(self, event: tk.Event) -> None:
        tree = event.widget
        if tree.identify_region(event.x, event.y) != "cell":
            return
        iid = tree.identify_row(event.y)
        if iid:
            self.open_article(iid)

    def scroll_page(self, direction: int) -> str:
        """Scroll the list by one page (1: forward, -1: back) and select the top row."""
        tab = self._current()
        if tab is None:
            return "break"
        tree = tab.tree
        tree.yview_scroll(direction, "pages")
        tree.update_idletasks()
        children = tree.get_children()
        if children:
            # yview()[0] is the fraction of rows scrolled past the top
            top = children[min(round(tree.yview()[0] * len(children)), len(children) - 1)]
            tree.selection_set(top)
            tree.focus(top)
        return "break"  # suppress the default Treeview key handling

    def move_selection(self, delta: int) -> str:
        """Move the selection by delta rows (vi-style j/k), keeping it visible."""
        tab = self._current()
        if tab is None:
            return "break"
        children = tab.tree.get_children()
        if not children:
            return "break"
        selection = tab.tree.selection()
        if selection:
            index = max(0, min(children.index(selection[0]) + delta, len(children) - 1))
        else:
            index = 0
        self._select_row(tab, index)
        return "break"

    def _move_selection_from_tabs(self, delta: int) -> str:
        self._focus_list()
        return self.move_selection(delta)

    def _select_row(self, tab: _Tab, index: int) -> None:
        children = tab.tree.get_children()
        if not children:
            return
        iid = children[min(index, len(children) - 1)]
        tab.tree.selection_set(iid)
        tab.tree.focus(iid)
        tab.tree.see(iid)

    def _act_on_selected(self, action) -> str:
        """Apply action to the selected row, keeping the cursor position for the keyboard."""
        tab = self._current()
        if tab is None:
            return "break"
        selection = tab.tree.selection()
        if not selection:
            return "break"
        index = tab.tree.get_children().index(selection[0])
        action(selection[0])
        # With "unread only" the row disappears on redraw; reselect the same position
        if not tab.tree.selection():
            self._select_row(tab, index)
        return "break"

    def _mark_selected_read(self) -> str:
        return self._act_on_selected(self.mark_article_read)

    def _on_return(self, _event: tk.Event) -> str:
        return self._act_on_selected(self.open_article)

    def _on_right_click(self, event: tk.Event) -> None:
        iid = event.widget.identify_row(event.y)
        if iid:
            self.mark_article_read(iid)

    def _on_middle_click(self, event: tk.Event) -> None:
        tree = event.widget
        iid = tree.identify_row(event.y)
        if not iid:
            return
        tree.selection_set(iid)
        tree.focus(iid)
        self.menu.tk_popup(event.x_root, event.y_root)

    def _open_selected(self) -> None:
        tab = self._current()
        if tab is None:
            return
        for iid in tab.tree.selection():
            self.open_article(iid)

    def _mark_selected_unread(self) -> str:
        tab = self._current()
        if tab is None:
            return "break"
        for iid in tab.tree.selection():
            article = tab.visible.get(iid)
            if article is not None:
                self.store.mark_unread(article.link)
                tab.tree.item(iid, tags=())
        return "break"

    def undo(self) -> str:
        """Revert the latest read/unread change and select the restored article."""
        links = self.store.undo()
        if links is None:
            self.status.set("取り消す操作がありません")
            return "break"
        tab = self._current()
        if tab is not None:
            tree = tab.tree
            selection = tree.selection()
            prev_link = tab.visible[selection[0]].link if selection else None
            prev_index = tree.get_children().index(selection[0]) if selection else None
            self.apply_filter()
            restored = set(links)
            target = next((iid for iid, a in tab.visible.items() if a.link in restored), None)
            if target is None and prev_link is not None:
                # Restored articles are not shown here: keep the previous selection
                target = next((iid for iid, a in tab.visible.items() if a.link == prev_link), None)
            if target is not None:
                tree.selection_set(target)
                tree.focus(target)
                tree.see(target)
            elif prev_index is not None:
                self._select_row(tab, prev_index)
        self.status.set(f"既読状態の変更を取り消しました（{len(links)}件）")
        return "break"

    def _report_exception(self, exc_type, exc_value, exc_tb) -> None:
        logger.error("予期しないエラー", exc_info=(exc_type, exc_value, exc_tb))
        self.status.set(f"予期しないエラーが発生しました: {exc_value}")
