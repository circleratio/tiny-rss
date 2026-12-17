# RSSリーダー 設計

入力: [requirement.md](requirement.md)

## 1. 全体構成

GUI（tkinter）と、GUIに依存しないロジック層（設定読み込み・取得・解析・既読管理・絞り込み）に分ける。ロジック層は単体テストで担保し、GUI層は薄く保って手動確認で担保する。

```
[feeds.txt] → config ─┐
                      ├→ fetcher（並列取得）→ parser（RSS2/RDF/Atom）→ list[Article]
                      │                                                    │
[read.json] ↔ readstate ←──── gui（分類ごとのタブ・Treeview表示）←── filtering（分類分け・絞り込み・並べ替え）
```

## 2. ディレクトリ構成

```
rss/
├─ pyproject.toml
├─ RSSReader.pyw          # ダブルクリック用ランチャー（src を sys.path に追加して main を呼ぶ）
├─ feeds.example.txt       # サンプル（配布物に含める）
├─ feeds.txt               # 利用者が作成・編集（.gitignore で除外）
├─ doc/
│  ├─ requirement.md
│  ├─ spec.md
│  └─ plan.md
├─ src/
│  └─ rss_reader/
│     ├─ __init__.py       # __version__
│     ├─ __main__.py       # 引数解析・起動
│     ├─ models.py         # データクラス・例外
│     ├─ config.py         # feeds.txt の読み込み
│     ├─ parser.py         # XML → Feed
│     ├─ fetcher.py        # HTTP取得・並列化
│     ├─ readstate.py      # 既読情報の永続化
│     ├─ filtering.py      # 絞り込み・並べ替え
│     ├─ gui.py            # tkinter 画面
│     └─ taskbar.py        # タスクバー連携（AppUserModelID・再起動コマンド）
└─ tests/
   ├─ fixtures/            # rss2.xml, rss1.rdf, atom.xml, broken.xml など
   ├─ test_config.py
   ├─ test_parser.py
   ├─ test_fetcher.py
   ├─ test_readstate.py
   └─ test_filtering.py
```

## 3. モジュール設計

### 3.1 `models.py`

```python
@dataclass(frozen=True)
class Article:
    title: str
    link: str                      # 既読管理のキー
    published: datetime | None     # timezone-aware（UTC に正規化）
    feed_title: str

@dataclass(frozen=True)
class FeedConfig:                  # feeds.txt の1フィード分の設定
    url: str
    title_patterns: tuple[str, ...] = ()   # 空なら全記事を表示
    exclude_patterns: tuple[str, ...] = () # タイトルにいずれかを含む記事を除外

@dataclass(frozen=True)
class Category:                    # feeds.txt の1分類分（タブ1つ）
    name: str
    feeds: tuple[FeedConfig, ...]

@dataclass(frozen=True)
class Feed:
    url: str
    title: str
    articles: list[Article]

@dataclass(frozen=True)
class FeedResult:
    url: str
    feed: Feed | None
    error: str | None              # 失敗時の利用者向けメッセージ

class RssReaderError(Exception): ...
class ConfigError(RssReaderError): ...
class FeedFetchError(RssReaderError): ...
class FeedParseError(RssReaderError): ...
```

### 3.2 `config.py`

```python
FEEDS_FILENAME = "feeds.txt"
TITLE_PREFIX = "title:"
EXCLUDE_TITLE_PREFIX = "!title:"
UNCATEGORIZED = "未分類"
def load_categories(path: Path) -> list[Category]
def unique_urls(categories: list[Category]) -> list[str]
```

- UTF-8（BOM付きも可: `utf-8-sig`）で読む。
- `strip()` した結果が空の行は除外する。
- `strip()` 後が `#` で始まる行:
  - インデントされている（元の行の先頭文字がスペースまたはタブ）場合はコメントとして除外する。
  - インデントされていない場合は区切り行。`lstrip("#").strip()` を分類名とし、以降のURLの所属分類を切り替える。直前のURL行は終わる（直後のインデント行は「直前に有効なURL行が無い」扱い）。分類名が空の場合は区切りとして扱わず、何もしない（所属分類も直前のURL行も変えない）。
- 元の行の先頭文字がスペースまたはタブで、かつ `strip()` 後が `http://` / `https://` で始まらない行を「インデント行」、それ以外を「URL行」として扱う（インデントされたURL行を従来どおり有効にするため）。
- 最初の区切り行より前のURLは分類 `UNCATEGORIZED` に属する。
- 戻り値は分類が初めて現れた順（`UNCATEGORIZED` はURLが現れた時点）に並べ、URLを1件も含まない分類は除く。同じ分類名の区切りが複数回現れた場合は、最初の位置の分類にまとめる。
- URL行:
  - `http://` / `https://` で始まらない行は無視し、`logging.warning` に出す。
  - 同じ分類の中の重複URLは最初の1件のみ残す（順序維持）。2件目以降の重複URL行と、それに続くインデント行は無視する。別の分類に同じURLがあるのは重複として扱わない（それぞれの分類に、それぞれのパターン付きで入る）。
- インデント行（直前の有効なURL行に属する）:
  - `strip()` 後に `title:`（大文字・小文字を区別しない）で始まる場合、残りを `strip()` した文字列をそのフィードの `title_patterns` に追加する（記述順を維持）。
  - `strip()` 後に `!title:`（同上）で始まる場合、残りを `strip()` した文字列をそのフィードの `exclude_patterns` に追加する（記述順を維持）。`!` と `title:` の間に空白は置けない。
  - 直前に有効なURL行が無い、`title:` / `!title:` 以外で始まる、`title:` / `!title:` の後が空、のいずれかの場合は無視し、`logging.warning` に出す。
  - 直前のURL行が重複などで無視された場合、そのインデント行も（警告なしで）無視する。
- ファイルが存在しない場合は `ConfigError("feeds.txt が見つかりません: <path>（feeds.example.txt をコピーして作成してください）")` を送出する。
- 有効URLが0件の場合は空リストを返す（メッセージ表示はGUI側）。
- `unique_urls`: 全分類のURLを重複なく、初出順に返す（取得対象の一覧。ステータスバーの件数もこの件数）。

### 3.3 `parser.py`

```python
def parse_feed(data: bytes, url: str) -> Feed
def parse_date(text: str | None) -> datetime | None
```

- `xml.etree.ElementTree.fromstring` で解析する。`ParseError` は `FeedParseError` に変換する。
- 文字コード: 標準の expat は Shift_JIS / EUC-JP などのマルチバイト文字コードを扱えないため、XML宣言の `encoding` が UTF-8 / UTF-16 / ASCII / Latin-1 以外の場合は、Python のコーデックでデコードし、宣言から `encoding` を除いて UTF-8 に変換してから解析する。未知の文字コード名は `FeedParseError("未対応の文字コードです")`。
- ルート要素で形式を判定する。

| 形式 | ルート | フィード名 | 記事要素 | タイトル | リンク | 日時 |
|---|---|---|---|---|---|---|
| RSS 2.0 | `rss` | `channel/title` | `channel/item` | `title` | `link` | `pubDate`（なければ `dc:date`） |
| RSS 1.0 | `rdf:RDF` | `rss1:channel/rss1:title` | `rss1:item` | `rss1:title` | `rss1:link` | `dc:date` |
| Atom | `atom:feed` | `atom:title` | `atom:entry` | `atom:title` | `atom:link` の `rel="alternate"`（または rel 省略）の `href` | `atom:published`（なければ `atom:updated`） |

  - 名前空間: `rss1 = http://purl.org/rss/1.0/`、`atom = http://www.w3.org/2005/Atom`、`dc = http://purl.org/dc/elements/1.1/`
  - 上記以外のルートは `FeedParseError("未対応のフィード形式です")`。
- タイトルは `html.unescape` した後、連続空白を1つにまとめる。空なら `(無題)`。
- フィード名が取れない場合はフィードURLのホスト名を使う。
- リンクは `urljoin(url, link)` で絶対URLにする。リンクが空の記事、および絶対URLのスキームが `http` / `https` 以外またはホストが空の記事は除外する（定数 `ALLOWED_SCHEMES`）。
  - 理由: Windows の `webbrowser.open` は `os.startfile` を経由するため、`file:` や他のスキームのURLを渡すとローカルのファイルやプログラムが起動しうる。`Article.link` は parser でのみ生成されるため、ここで制限すれば GUI に安全なURLだけが渡る。
- `parse_date`:
  1. `email.utils.parsedate_to_datetime`（RFC 822 形式）を試す。
  2. 失敗したら末尾 `Z` を `+00:00` に置換して `datetime.fromisoformat`（ISO 8601 / W3CDTF）を試す。
  3. どちらも失敗したら `None`。
  - タイムゾーン情報が無い場合は UTC とみなす。結果は UTC に正規化して返す。
- XML の安全性: 標準ライブラリの expat（2.4.1以降）はエンティティ展開攻撃を抑止するため、追加対策はしない。

### 3.4 `fetcher.py`

```python
USER_AGENT = f"rss_reader/{__version__}"
TIMEOUT_SEC = 15
MAX_WORKERS = 8

def fetch(url: str, timeout: float = TIMEOUT_SEC) -> bytes
def fetch_feed(url: str) -> FeedResult
def fetch_all(urls: list[str]) -> list[FeedResult]
```

- `fetch`: `urllib.request.urlopen` で取得する。`HTTPError` / `URLError` / `TimeoutError` / `OSError` を `FeedFetchError` に変換する（メッセージ例: `HTTP 404`、`接続できません: <理由>`、`タイムアウト`）。
- `fetch_feed`: `fetch` → `parse_feed` を行い、`RssReaderError` を捕捉して `FeedResult(error=...)` を返す。例外を外に出さない。
- `fetch_all`: `ThreadPoolExecutor(max_workers=MAX_WORKERS)` で並列実行し、結果を `urls` の順序で返す。

### 3.5 `readstate.py`

```python
READ_FILENAME = "read.json"

class ReadStore:
    def __init__(self, path: Path) -> None   # 読み込みまで行う
    def is_read(self, link: str) -> bool
    def mark_read(self, links: Iterable[str]) -> list[str]  # 変更後すぐ保存。新たに既読にしたリンクを返す
    def mark_unread(self, link: str) -> bool                # 変更後すぐ保存。未読に変わったら True
    def undo(self) -> list[str] | None       # 直前の変更を取り消して保存。戻したリンクを返す（履歴が空なら None）
    load_warning: str | None                 # 読み込み時の警告（GUIのステータスに表示）
```

- 取り消し履歴（Undo）:
  - `mark_read` / `mark_unread` は、状態が実際に変わったリンクがあるときだけ、1回の呼び出しを1件の履歴としてスタック（`list`）に積む。変化が無ければ積まない（既読の記事を開き直した場合など）。
  - 履歴の1件は `dict[str, str | None]`（リンク → 変更前の値。`None` は未読だったことを表し、文字列は既読にした日時）。`undo` は最後の1件を取り出し、`None` のリンクは既読から外し、文字列のリンクはその日時のまま既読に戻す（既読日時も元に戻る）。
  - 履歴はメモリ上のみで保持し、`read.json` には保存しない（再起動で消える）。件数の上限は設けない（1操作あたりリンク数件〜表示中の記事数で、起動中に溜まる量は小さいため）。Redo は持たない。
  - 取り消しの結果は通常の変更と同様にすぐ保存する。

- ファイル形式:

  ```json
  {"version": 1, "read": {"https://example.com/a": "2026-11-08T12:30:00+00:00"}}
  ```

  値は既読にした日時（将来の古いデータ整理用。現時点では削除処理はしない）。
- ファイルが無ければ空で開始する。
- JSON が壊れている／形式が違う場合は `read.json.bak` にリネームして退避し、空で開始する。`load_warning` に「既読情報が壊れていたため初期化しました」を設定する。
- 保存は同じフォルダの一時ファイルへ書き込み後 `os.replace` で置き換える（書き込み途中の破損防止）。保存失敗（`OSError`）は `logging.error` に出し、メモリ上の状態は維持する。

### 3.6 `filtering.py`

```python
def merge_articles(results: list[FeedResult],
                   title_patterns: Mapping[str, Sequence[str]] | None = None,
                   exclude_patterns: Mapping[str, Sequence[str]] | None = None) -> list[Article]
def matches_patterns(title: str, patterns: Sequence[str]) -> bool
def sort_articles(articles: list[Article]) -> list[Article]
def filter_articles(articles: list[Article], query: str,
                    unread_only: bool, is_read: Callable[[str], bool]) -> list[Article]
def articles_by_category(categories: list[Category],
                         results: list[FeedResult]) -> list[tuple[str, list[Article]]]
```

- `articles_by_category`: 分類ごとに、その分類のフィードのURLに対応する `FeedResult` を分類内の記述順に集め、その分類の `FeedConfig` から作った `{url: title_patterns}`・`{url: exclude_patterns}` で `merge_articles` → `sort_articles` した結果を `(分類名, 記事リスト)` として、分類の順に返す。`results` に無いURLは無視する。重複リンクの除去は分類の中だけで行う（別の分類に同じ記事があっても、それぞれの分類に残る）。

- `merge_articles`: 成功したフィードの記事を結合し、同じ `link` の記事は最初の1件のみ残す。
  - `title_patterns` はフィードURL（`FeedResult.url`）→ パターン列の対応。パターンが指定されたフィードの記事は `matches_patterns` が真のものだけを残す。対応が無い、またはパターン列が空のフィードは全記事を残す。
  - `exclude_patterns` も同じ形の対応。除外パターンが指定されたフィードの記事のうち、`matches_patterns` が真（いずれかを含む）のものを除外する。`title_patterns` と両方指定されている場合は、`title_patterns` に一致し、かつ `exclude_patterns` に一致しない記事だけを残す。
  - パターンによる除外は重複除去より先に行う（フィードAで除外された記事と同じリンクの記事がパターン無しのフィードBにあれば、Bの記事として表示される）。
- `matches_patterns`: パターン列のいずれかについて `pattern.casefold()` が `title.casefold()` に含まれれば真（OR条件）。パターン列が空なら真。
- パターンで除外された記事は一覧の元データ（各タブの記事リスト）に入らないため、絞り込み・未読のみ表示・すべて既読にするの対象にもならない。
- `sort_articles`: `published` の降順。`None` は末尾（その中では元の順序を維持）。
- `filter_articles`: `query.strip().casefold()` が `title.casefold()` に含まれるものを残す。空文字なら全件。`unread_only` が真なら既読を除外する。

### 3.7 `gui.py`

```python
class App:
    def __init__(self, root: tk.Tk, data_dir: Path) -> None
    def refresh_feeds(self) -> None      # 「更新」ボタン・起動時
    def apply_filter(self) -> None       # 一覧の再描画
```

画面レイアウト:

```
┌────────────────────────────────────────────────────────────┐
│ 絞り込み:[__________]  ■未読のみ表示   [更新] [すべて既読にする] │
├────────────────────────────────────────────────────────────┤
│ [技術ニュース] [セキュリティ] [ニュースサイト] ...              │  ← ttk.Notebook（分類ごとのタブ）
│ 日時             │ フィード    │ タイトル                      │  ← タブごとに ttk.Treeview + 縦スクロールバー
│ ...                                                        │
├────────────────────────────────────────────────────────────┤
│ ステータス: 12件のフィードを取得しました（失敗 1件: https://...） │
└────────────────────────────────────────────────────────────┘
```

- ウィンドウタイトル `RSS Reader`、初期サイズ 1200×750。
- 文字サイズ: 定数 `FONT_SIZE = 16`（ポイント）。Tk の標準名前付きフォント `TkDefaultFont` / `TkTextFont` / `TkHeadingFont` / `TkMenuFont` のサイズを変更し、全ウィジェットに反映させる。Treeview の行の高さは自動では追従しないため、`ttk.Style` で `rowheight = フォントの linespace + 8px` を設定する。チェックボックスの印も同様に `indicatorsize = linespace × 2/3` を設定する。
- 配色: `vista` テーマは色指定の大半を無視するため、`ttk.Style.theme_use("clam")` に切り替えてから色を指定する。スタイル設定はテーマごとに保持されるので、テーマ切り替えはフォント設定より先に行う。色は定数で持つ。

  | 定数 | 値 | 用途 |
  |---|---|---|
  | `BG` | `#1E2228` | 背景（ウィンドウ・一覧） |
  | `FG` | `#E3E5E8` | 文字（未読） |
  | `READ_FG` | `#8B929C` | 既読行の文字・無効状態の文字 |
  | `SELECT_BG` | `#2D4F7C` | 選択行・メニューのハイライト |
  | `SURFACE` | `#2A2F37` | 見出し・ボタン・入力欄・スクロールバー・メニュー |
  | `BORDER` | `#3A414B` | 枠線 |
  | `ACTIVE` | `#353B45` | マウスが乗ったボタン・見出し |

  背景とのコントラスト比は、`FG` が 12.7:1、`READ_FG` が 5.1:1。中クリックで出すメニュー（`tk.Menu`）は ttk の対象外なので、生成時に色を指定する。
- 列幅はフォントから算出する: 日時 = `"2026-11-08 00:00"` の描画幅 + 余白、フィード = 全角12文字分 + 余白（固定）、タイトルは残り（伸縮）。
- タブ: `ttk.Notebook` に分類ごとのページ（Frame）を追加し、ページごとに Treeview と縦スクロールバーを置く（タブを行き来してもスクロール位置が保たれる）。タブの状態は内部クラス `_Tab`（`name`・`tree`・`articles`・`visible`）で持ち、`App.tabs: list[_Tab]` に分類の順で並べる。選択中のタブは `notebook.index("current")` で求める。
  - タブは取得結果を受け取るたびに作り直す（全ページを破棄して `articles_by_category` の結果から作成）。作り直す前に選んでいたタブの分類名を覚えておき、同じ名前のタブがあればそれを、無ければ先頭を選ぶ。
  - `ConfigError`・有効URL 0件のときはタブを置かない（ステータスバーにメッセージを出す）。タブが無い間、一覧に対する操作は何もしない。
  - キーでの切り替えは Treeview の `<Tab>` / `<Shift-Tab>`、Treeview と Notebook の `<Right>` / `<Left>` と `l` / `h` に `switch_tab(±1)` をバインドして行う（Notebook の ←/→ は ttk 既定の切り替えを置き換え、端での循環を一覧と揃える。見出しのみの Treeview では ←/→ に既定の役割が無い）。`switch_tab` は `(現在の番号 + delta) % タブ数` のタブを `notebook.select` で選び（端では循環）、`"break"` を返して Tk 既定のフォーカス移動（`all` の `<Tab>` バインド）を抑止する。タブが1つ以下なら何もしない。
  - `notebook.enable_traversal()` は呼ばない（Ctrl+Tab／Ctrl+Shift+Tab を割り当てないため）。修飾キーの多いイベントにも `<Tab>` のバインドが一致してしまうので、Treeview の `<Control-Tab>` / `<Control-Shift-Tab>` には何もせず `"break"` を返すハンドラをバインドする。絞り込み欄のバインドは変えない（Tab・Shift+Tab は Tk 既定のフォーカス移動）。
  - `<<NotebookTabChanged>>` で `apply_filter` を呼び、切り替え先のタブを現在の絞り込み条件で描画し直す（他のタブで変わった既読状態も反映される）。あわせて、フォーカスが絞り込み欄に無ければ切り替え先の Treeview にフォーカスを移す（タブをクリックするとタブ自体にフォーカスが移り、スペースでのページ送りが効かなくなるため）。
  - 配色: `TNotebook` は背景 `BG`。`TNotebook.Tab` は通常 `SURFACE`、選択中 `SELECT_BG`、マウスが乗ったとき `ACTIVE`。
- 起動時のフォーカスは Treeview に置く。スペース・BackSpace・j・k・h・l・/・r・u・c・Ctrl+r・Tab・Shift+Tab は Treeview（h・l・/・u・c は Notebook にも）にのみバインドし、絞り込み欄での入力を妨げない。絞り込み欄で Esc を押したときは選択中のタブの Treeview にフォーカスを移す。
- Treeview の各行の iid は表示中リストのインデックス、値として `Article` をタブごとの dict（`_Tab.visible`）で保持する。
- `apply_filter` は選択中のタブだけを描画し直す。一覧に対する操作（クリック・Enter・j／k・r・Ctrl+r・u・c・右クリック・中クリック・スペース／BackSpace・すべて既読にする）は選択中のタブの Treeview と記事を対象とする。
- 既読行は tag `read`（`foreground=READ_FG`）を付ける。
- `_act_on_selected(action)` は選択行に `action(iid)` を実行し、「未読のみ表示」による再描画で選択が消えた場合は、元と同じ位置の行（末尾を超える場合は最終行）を選択し直す（キーボードで連続して読み進められるようにするため）。
- 操作とイベント:

| 操作 | バインド | 動作 |
|---|---|---|
| 記事をクリック | `<ButtonRelease-1>`（`identify_region` が `cell` の行のみ。見出しや列境界は対象外） | `webbrowser.open(link)` → `mark_read` → その行に `read` tag を付与（「未読のみ表示」中は一覧を再描画） |
| Enter キー | `<Return>` | `_act_on_selected(open_article)`: 選択中の記事をクリックと同様に開く |
| j／k キー、↓／↑ キー | Treeview の `j` / `k`、`<Down>` / `<Up>` | `move_selection(±1)`: 選択を1行下／上へ移し（端で止まる。未選択なら先頭行）、`see` で表示する。`"break"` を返し、↓／↑ では Treeview 既定の移動を置き換える |
| ↓／↑ キー（タブにフォーカスがあるとき） | Notebook の `<Down>` / `<Up>` | `_move_selection_from_tabs(±1)`: `_focus_list` で Treeview にフォーカスを移してから `move_selection(±1)` |
| r キー | Treeview の `r` | `_act_on_selected(mark_article_read)`: 選択中の記事を右クリックと同様に既読にする |
| Ctrl+r キー | Treeview の `<Control-r>`（`r` より具体的なので `r` のバインドは呼ばれない） | `_mark_selected_unread`: 選択中の記事を未読に戻す。`"break"` を返す |
| c キー | Treeview の `c`、Notebook の `c` | `mark_all_read`: 「すべて既読にする」ボタンと同じ。`"break"` を返す。選択中のタブをクリックし直した場合は `<<NotebookTabChanged>>` が発生せずフォーカスが Notebook に残るため、Notebook にもバインドする |
| / キー | Treeview・Notebook の `/` | `focus_filter`: 絞り込み欄にフォーカスを移し、文字列を全選択してカーソルを末尾に置く。`"break"` を返す（`/` は Treeview に届いたイベントなので絞り込み欄には入力されない） |
| u キー | Treeview の `u`、Notebook の `u` | `undo`: 直前の既読状態の変更を取り消す（下記）。`"break"` を返す。Notebook にもバインドする理由は c キーと同じ |
| スペースキー | Treeview の `<space>` | `scroll_page(1)`: `yview_scroll(1, "pages")` の後、`yview()[0]` から求めた表示先頭行を選択・フォーカスする。`"break"` を返し既定の処理を抑止 |
| BackSpace キー | Treeview の `<BackSpace>` | `scroll_page(-1)`: 1ページ前へ。以降は同上 |
| 絞り込み欄で Esc | Entry の `<Escape>` | 記事一覧にフォーカスを移す |
| 右クリック | `<Button-3>` | `mark_article_read`: ブラウザは開かずに `mark_read` → その行に `read` tag を付与（「未読のみ表示」中は一覧を再描画） |
| ホイール | Treeview・縦スクロールバーの `<MouseWheel>` | `_focus_list`: 一覧にフォーカスを移す（ホイールだけではフォーカスが移らず、チェックボックス・ボタン・絞り込み欄にフォーカスが残っていると c などのキーが一覧に届かないため）。スクロール自体は Tk 既定の処理に任せる（`"break"` を返さない） |
| 中クリック | `<Button-2>` | 行を選択し、メニュー「ブラウザで開く」「未読に戻す」を表示 |
| 絞り込み入力 | `StringVar.trace_add("write")` | `apply_filter` |
| 未読のみ表示 | `BooleanVar`（初期値 `True`）の command | `apply_filter` |
| 更新 | ボタン | `refresh_feeds` |
| すべて既読にする | ボタン | 選択中のタブで表示中の全記事を `mark_read`（ブラウザは開かない）→ `apply_filter` → 選択中のタブの Treeview にフォーカスを戻す（クリックでボタンにフォーカスが移り、←/→ などのキーが一覧に届かなくなるため） |
| タブ切り替え | クリック、Treeview の `<Tab>` / `<Shift-Tab>`、Treeview・Notebook の `<Right>` / `<Left>`・`l` / `h`（`switch_tab(±1)`）、`<<NotebookTabChanged>>` | `apply_filter`、絞り込み欄にフォーカスが無ければ Treeview にフォーカス |

- 取り消し（`App.undo`）:
  - `ReadStore.undo()` が `None` なら、ステータスバーに「取り消す操作がありません」を表示して終わる。
  - 戻したリンクがあれば、取り消し前に選択していた記事のリンクと位置を覚えてから `apply_filter` で選択中のタブを描画し直す（「未読のみ表示」中は、未読に戻った記事が現れ、既読に戻った記事が消える）。
  - 描画後、表示中の行のうちリンクが戻したリンクに含まれる最も上の行を選択し `see` で表示する。該当行が無ければ（別のタブの記事だった、絞り込みで隠れている等）、元の記事がまだ表示されていればその行を、消えていれば元と同じ位置の行を選択し直す（選択を変えない）。
  - ステータスバーに「既読状態の変更を取り消しました（N件）」を表示する。
  - 履歴はタブの作り直し（「更新」）とは無関係に `ReadStore` が持つので、再取得後も取り消せる。
- バックグラウンド取得:
  - `refresh_feeds` は「更新」ボタンを無効化し、ステータスを「取得中…」にして `threading.Thread(daemon=True)` で `fetch_all` を実行する。
  - ワーカーは結果を `queue.Queue` に入れるだけで、ウィジェットには触れない（tkinter はスレッドセーフでないため）。
  - ワーカーは `load_categories` で得た分類から `unique_urls` で求めた URL 一覧を `fetch_all` に渡し、分類と取得結果の組をキューに入れる。
  - メインスレッドは `root.after(100, ...)` でキューを監視し、結果を受け取ったら `articles_by_category(categories, results)` でタブを作り直して `apply_filter`、ボタンを再度有効化する。
- ステータスバーの表示:
  - 成功時: `N件のフィードを取得しました（失敗 M件）`。件数は `unique_urls` のURL単位（複数の分類に書いたURLは1件）。失敗があれば `: URL1, URL2 …`（先頭3件まで）を続ける。失敗の詳細は `logging.warning` にも出す。
  - `ConfigError` 時: そのメッセージを表示し、タブは置かない。
  - 有効URL 0件時: `feeds.txt に有効なURLが登録されていません: <path>`。
  - `ReadStore.load_warning` があれば、起動直後の取得結果メッセージの前に `<警告> / <取得結果>` の形で表示する（「取得中…」で上書きされないようにするため）。

### 3.8 `__main__.py`

```python
def build_parser() -> argparse.ArgumentParser
def main(argv: list[str] | None = None) -> int
```

| 引数 | 説明 | 既定値 |
|---|---|---|
| `--data-dir DIR` | `feeds.txt` と `read.json` を置くフォルダ | カレントフォルダ |
| `--version` | `rss_reader <version>` を表示して終了 | — |
| `--help` / `-h` | 使いかたを表示して終了 | — |

| 終了コード | 条件 |
|---|---|
| 0 | 正常終了（ウィンドウを閉じた）、`--help`、`--version` |
| 1 | `--data-dir` が存在しないフォルダ（メッセージを標準エラーに出力） |
| 2 | 不正な引数（argparse 既定の挙動） |

- `logging.basicConfig(level=WARNING)` で標準エラーへ出力する（`.pyw` 起動時は捨てられる）。
- ランチャー名はパッケージ名と別にする（`rss_reader.pyw` だとプロジェクト直下で `import rss_reader` がランチャーを拾ってしまうため）。
- `RSSReader.pyw` は自身のフォルダの `src` を `sys.path` に追加し、`--data-dir` に自身のフォルダを渡して `main` を呼ぶ。あわせて `relaunch_command`（`"<pythonw.exe>" "<RSSReader.pyw の絶対パス>"`）を渡す。
- タスクバー連携（`taskbar.py`。`main` に `relaunch_command` が渡されたときのみ行う）
  - 背景: 何もしないとウィンドウは `pythonw.exe` としてグループ化され、ピン留めすると引数なしの `pythonw.exe` が登録される。Windows はこれを同じ実行ファイルを指すスタートメニューの IDLE ショートカットと同一視するため、ピン留めから IDLE が起動してしまう。
  - `Tk()` 生成前に `SetCurrentProcessExplicitAppUserModelID("circleratio.RSSReader")` でプロセスに固有の AppUserModelID を与える。
  - ウィンドウ生成後、`SHGetPropertyStoreForWindow` で取得したプロパティストアに `System.AppUserModel.RelaunchCommand`・`RelaunchIconResource`（`<python 実行ファイル>,0`）・`RelaunchDisplayNameResource`（`RSS Reader`）・`ID` を設定する。ピン留め時はこのコマンドが登録される。
  - 設定に失敗してもログ出力のみで起動は継続する。Windows 以外では何もしない。

## 4. エラーハンドリング方針

| 発生箇所 | 元の例外 | 変換先 | 利用者への見え方 |
|---|---|---|---|
| config | `FileNotFoundError` | `ConfigError` | ステータスバーにメッセージ |
| config | 不正なインデント行 | — | ログ出力のみ（行は無視） |
| fetcher | `HTTPError` / `URLError` / `TimeoutError` / `OSError` | `FeedFetchError` | `FeedResult.error` → ステータスバーに失敗件数とURL |
| parser | `ParseError` / 未対応ルート | `FeedParseError` | 同上 |
| readstate 読み込み | `json.JSONDecodeError` / 形式不一致 | — | `.bak` に退避し `load_warning` を表示 |
| readstate 保存 | `OSError` | — | ログ出力のみ。動作は継続 |
| ブラウザ起動 | `webbrowser.open` が False | — | ステータスバーに「ブラウザを開けませんでした」。既読にはしない |

- 1フィードの失敗で全体を止めない。GUI のイベントハンドラ内で想定外の例外が出た場合も `report_callback_exception` で `logging.exception` に出し、アプリは継続する。

## 5. パッケージング

- `pyproject.toml`（setuptools、`src` レイアウト）
  - `requires-python = ">=3.10"`、依存パッケージなし
  - バージョンは `rss_reader/__init__.py` の `__version__` を唯一の定義とし、`[tool.setuptools.dynamic] version = {attr = "rss_reader.__version__"}` で参照する
  - `[project.gui-scripts] rss-reader = "rss_reader.__main__:main"`（コンソールを出さない起動コマンド）
- インストールせずに使う場合は `PYTHONPATH=src` で `python -m rss_reader`、または `RSSReader.pyw` をダブルクリックする。

## 6. テスト方針

- フレームワークは標準の `unittest`（`python -m unittest discover -s tests`）。ネットワークには接続しない。
- `test_config.py`: コメント・空行・前後空白・BOM・非HTTP行・重複の扱い、ファイル無しで `ConfigError`、有効0件で空リスト。分類（区切り行で分類が分かれる、分類名の前後空白・連続する `#` の除去、URLを含まない分類は除かれる、`#` だけの行は区切りにならない、同名の分類はまとまる、区切り行より前のURLは先頭の「未分類」、区切り行が無ければ「未分類」のみ、別の分類の同じURLはそれぞれのパターン付きで残る、同じ分類内の重複URLは1件、区切り行の直後のインデント行は無視、インデントされた `#` は区切りにならない）。`unique_urls` が重複なく初出順。インデント行の `title:` パターン（スペース/タブのインデント、複数行、前後空白、`TITLE:` の大文字）、`!title:` 除外パターン（複数行、前後空白、`!TITLE:` の大文字、`title:` との併用）、パターン無しのフィードは空タプル、無視されるインデント行（URL行より前、`title:` / `!title:` 以外、`title:` / `!title:` の後が空、インデントされた `#` コメント、重複URL行に続く行）。
- `test_parser.py`: RSS 2.0 / RSS 1.0（Shift_JIS）/ Atom の各フィクスチャからフィード名・記事数・タイトル・リンク・日時が取れること。EUC-JP の変換、未知の文字コードで `FeedParseError`。Atom の複数 link から alternate を選ぶこと、相対リンクの絶対化、HTMLエンティティの展開、リンク無し記事の除外、`file:` / `javascript:` / `ftp:` など http(s) 以外のリンクの除外、壊れたXMLと未対応ルートで `FeedParseError`。`parse_date` は RFC 822（タイムゾーン有り/無し）、ISO 8601（`Z`/オフセット/日付のみ）、不正文字列で `None`。
- `test_fetcher.py`: `urlopen` を `unittest.mock.patch` で差し替え、正常時のバイト列取得、HTTPError/URLError/タイムアウトの `FeedFetchError` 変換、`fetch_all` が一部失敗でも全件の `FeedResult` を入力順で返すこと。
- `test_readstate.py`: 一時フォルダでの保存→再読み込み、未読に戻す、ファイル無しで空開始、壊れたJSONで `.bak` 退避と `load_warning` 設定。取り消し（既読化の取り消しで未読に戻りファイルにも反映、未読化の取り消しで元の既読日時のまま既読に戻る、複数リンクの `mark_read` は1回でまとめて戻る、新しい順に1件ずつさかのぼる、状態が変わらない操作は履歴に積まれない、履歴が空なら `None`、`mark_read` / `mark_unread` の戻り値、再読み込みした `ReadStore` は履歴を持たない）。
- `test_filtering.py`: 重複リンクの除去、日時降順と `None` の末尾配置、大文字小文字を区別しない部分一致、空クエリで全件、未読のみ表示との併用。フィードごとの表示パターン（一致する記事のみ残る、複数パターンのOR、大文字小文字無視、パターン無しのフィードに影響しない、除外された記事と同じリンクが別フィードにあれば残る）。除外パターン（一致する記事が除かれる、複数パターンのOR、他フィードに影響しない、`title_patterns` との併用で除外が優先）。`articles_by_category`（分類ごとに自分のフィードの記事だけが日時降順で入る、分類の順序を保つ、同じURLでも分類ごとのパターンが適用される、同じ記事が別の分類にもそれぞれ残る、取得失敗のフィードは空として扱う）。
- GUI（`gui.py`）は単体テストの対象外とし、実装計画の手動動作確認で requirement.md の使いかたと突き合わせる。
