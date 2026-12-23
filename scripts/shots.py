"""Look at carrel the way the iPad shows it, in WebKit at 820x1180.

    uv run --group shots python scripts/shots.py URL --out DIR [--size WxH | --landscape] [--dark]
        [--theme THEME] [--dark-pages] [--sizes UI,LIBRARY,CHAT]
        [--layout PLACE] [--tabs] [--find QUERY] [--highlight] [--settings] [--note TEXT]
        [--info] [--overview] [--type TEXT] [--chat ID] [--ask QUESTION] [--model M]
        [--view areas|all|map] [--area TOPIC] [--more] [--rich] [--search Q [--text | --meaning]]
        [--review SCOPE [--peek]] [--add SOURCE [--add-run]]

URL is a page of a running carrel: a reading page, e.g. http://127.0.0.1:8517/read/<pdf>, or
the library, http://127.0.0.1:8517/. Takes a shot once the PDF, or the library, is drawn.
--size sets the window (--landscape: 1180x820), --dark the system's dark scheme (which the
default theme follows), --theme one of the six themes (carrel-light, plain-dark, eink, ...),
--dark-pages darkens the PDF in a dark theme, and --sizes the text sizes in px of the rest of the
page, the library and the chat (17 each by default). The library: --view
starts it in Areas or All, --area at a topic (--rich with rich rows), and prints how many of
the area map's tiles are named; --more taps the map's "+N more" and shoots its card. --search types Q into its
search box, and with --text searches the papers' text and taps the first snippet, which opens
the paper at that page with Q in find; with --meaning it describes Q to meaning search and prints
the nearest papers. --view map shows the meaning map whole, zooms in twice on a paper, taps it
for its peek, lights an area from Areas, and with --search lights the papers found and fits them.
--review opens the review of SCOPE in its tab; --peek
taps a paper it cites, then the peek's first page. --layout puts the chat below, above, left, right, over the page (sheet), on a tab, or
hides it, as this device's choice. With --tabs, it opens the list, a second paper, goes back
to the first and checks it comes back at the page it was on, closes the second, and reloads
to see the tabs come back. --find types QUERY into find a letter at a time and prints what it
found. --highlight turns the pen on, selects a line on page 1 and checks it is highlighted, saved
and quoted for the chat; reloads, taps the highlight, recolours it, asks about it, and removes it,
checking each save. It writes into the served PDF: run it against a carrel serving a throwaway
library, never the reader's own. --settings opens the settings from the gear and takes a shot,
then from the model's name, at the chat's part, and takes another; --note also types TEXT into the note about the reader and checks it is saved,
which changes the note every chat carries: serve with XDG_STATE_HOME set to a scratch folder
for it. --info opens the page badge's sheet, with what the library knows of the paper, then
opens every section and opens the sheet out over the pane (on a phone it is over the page already).
--overview looks at the chat's Overview button, opens the paper's overview note and deletes it,
which moves the note to the Trash: a throwaway library again, with a note put in its
overview_dir by hand (no model is asked). --type types TEXT into the question box and takes a
shot without sending it, for the slash commands' list. --chat opens the chat with that id and
takes a shot of each of a few of its formulas, code blocks and tables, then taps its last link to a
paper's text file, shoots the peek and opens the paper: an earlier chat, VS Code's or
carrel's, is drawn from its transcript, and no question is asked, so it can be the reader's
library. The browser's chats run on Haiku (--model), as testing the page needs no more. With --ask, it also types the question, waits for the answer
(this runs a real Claude Code turn, which costs; --allow taps Allow on each permission
request), opens the turn's fold, taps the answer's first citation, reloads the page to see
the chat come back, and takes a shot after each step. Prints the page the PDF is on at each
step. Each run starts a new chat: the browser remembers none. --add types SOURCE into the
library's Add sheet (a PDF's path is chosen as the file, into the first area) and shoots what
it shows (a paper the library has is shown at once, and nothing runs); title words are looked
up (Find, which only reads) and what it found is shot, with any add it would start blocked;
--add-run also presses Add (or lets Find's add run) and shoots the command running and the
card its end draws, which adds the paper: a throwaway library only.
"""

import argparse
import json
import time
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

IPAD = {"width": 820, "height": 1180}
LIBRARY_DRAWN = "#desk-view .desk-section, #area-page .area-title, #all-view .rows, #all-view .list-note, #map-view canvas"
LAYOUTS = ["bottom", "top", "left", "right", "sheet", "tab", "hidden"]
THEMES = ["carrel-light", "carrel-dark", "plain-light", "plain-dark", "eink", "eink-colour"]


def look_script(theme: str | None, dark_pages: bool, sizes: str | None) -> str:
    """Sets this device's look (boot.js's `carrel.look`) before the page's own script reads it."""
    look: dict = {"darkPages": dark_pages}
    if theme in ("eink", "eink-colour"):
        look |= {"family": "eink", "ink": "colour" if theme == "eink-colour" else "mono"}
    elif theme:
        family, mode = theme.split("-")
        look |= {"family": family, "mode": mode}
    if sizes:
        look |= dict(zip(("ui", "library", "chat"), (int(n) for n in sizes.split(","))))
    return f"localStorage.setItem('carrel.look', {json.dumps(json.dumps(look))});"


def layout_script(layout: str) -> str:
    """Sets this device's layout before the page's own script reads it."""
    place, hidden = ("bottom", True) if layout == "hidden" else (layout, False)
    value = json.dumps({"place": place, "hidden": hidden, "share": 0.4})
    return f"localStorage.setItem('carrel.layout', {json.dumps(value)});"


def tabs_pass(page, out: Path) -> None:
    """Two papers in tabs: the first keeps its place while the second is showing."""
    first = page.url
    page.locator("#viewerContainer").evaluate("c => c.scrollTop = c.scrollHeight / 3")
    page.wait_for_timeout(1200)
    kept = page.inner_text("#page-badge")
    print("first paper at:", kept)
    page.click("#tab-papers")
    page.wait_for_timeout(300)
    print("list showing, address:", page.url)
    page.screenshot(path=out / "tabs-1-list.png")
    page.wait_for_selector("#papers-pane .paper-row:visible", timeout=30_000)
    links = page.locator("#papers-pane .paper-row:visible")
    for i in range(links.count()):
        href = links.nth(i).get_attribute("href")
        if href and href not in first:
            links.nth(i).click()
            break
    page.wait_for_selector(".pdfViewer .page canvas", timeout=30_000)
    page.wait_for_timeout(800)
    print(
        "second paper:",
        page.inner_text("#page-badge"),
        "| tabs:",
        page.locator(".tab.paper").count(),
    )
    page.screenshot(path=out / "tabs-2-second.png")
    page.locator(".tab.paper .label").first.click()
    page.wait_for_selector(".pdfViewer .page canvas", timeout=30_000)
    page.wait_for_timeout(1200)
    back = page.inner_text("#page-badge")
    print("first again at:", back, "(kept)" if back == kept else f"(was {kept})")
    page.screenshot(path=out / "tabs-3-first-again.png")
    page.locator(".tab.paper .label").nth(1).click()
    page.wait_for_timeout(800)
    page.locator('.tab.paper[aria-selected="true"] .close').click()
    page.wait_for_timeout(800)
    print("closed the second; tabs:", page.locator(".tab.paper").count(), "| address:", page.url)
    page.reload()
    page.wait_for_selector(".pdfViewer .page canvas", timeout=30_000)
    page.wait_for_timeout(1200)
    print(
        "after a reload, tabs:",
        page.locator(".tab.paper").count(),
        "| at:",
        page.inner_text("#page-badge"),
    )
    page.screenshot(path=out / "tabs-4-reload.png")


def find_pass(page, query: str, out: Path) -> None:
    """Find, typed as fingers type it: a letter at a time."""
    page.click("#find-button")
    page.type("#find-input", query, delay=120)
    page.wait_for_timeout(1500)
    print(
        f"find {query!r}:",
        page.inner_text("#find-count"),
        "| marked:",
        page.locator(".textLayer .highlight").count(),
    )
    page.screenshot(path=out / "find.png")
    page.click("#find-done")


def center(page, selector: str) -> tuple[float, float]:
    box = page.locator(selector).first.bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def saved(page, act) -> str:
    """Does `act()` and waits for the PDF to be saved; the save's status."""
    with page.expect_response(lambda r: r.request.method == "PUT", timeout=10_000) as info:
        act()
    return str(info.value.status)


def highlight_pass(page, out: Path) -> None:
    """A highlight made with the pen, saved, tapped, recoloured, asked about and removed."""
    if page.get_attribute("#pen", "aria-pressed") != "true":
        page.click("#pen")
    select = """() => {
      const span = [...document.querySelectorAll('.page[data-page-number="1"] .textLayer span')]
        .find((each) => each.textContent.length > 40);
      const range = document.createRange();
      range.setStart(span.firstChild, 0);
      range.setEnd(span.firstChild, 40);
      document.getSelection().removeAllRanges();
      document.getSelection().addRange(range);
      return range.toString();
    }"""
    status = saved(page, lambda: print("selected:", repr(page.evaluate(select))))
    page.wait_for_timeout(300)
    print(
        "highlighted, saved:",
        status,
        "| highlights:",
        page.locator(".highlightEditor").count(),
        "| quoted:",
        repr(page.inner_text("#quote .words")),
    )
    page.screenshot(path=out / "highlight-1-made.png")
    page.reload()
    page.wait_for_selector(".annotationLayer .highlightAnnotation", timeout=30_000)
    page.wait_for_timeout(800)
    print(
        "after a reload, in the file:",
        page.locator(".annotationLayer .highlightAnnotation").count(),
    )
    page.touchscreen.tap(*center(page, ".annotationLayer .highlightAnnotation"))
    page.wait_for_timeout(300)
    print("tapped, panel shown:", page.locator("#mark-panel").is_visible())
    page.screenshot(path=out / "highlight-2-panel.png")
    print("recoloured, saved:", saved(page, lambda: page.click('#mark-panel [aria-label="Pink"]')))
    page.wait_for_timeout(300)
    page.screenshot(path=out / "highlight-3-pink.png")
    page.touchscreen.tap(*center(page, ".highlightEditor, .annotationLayer .highlightAnnotation"))
    page.wait_for_timeout(300)
    page.click("#mark-ask")
    page.wait_for_timeout(500)
    print("asked about it, quoted:", repr(page.inner_text("#quote .words")))
    page.screenshot(path=out / "highlight-4-ask.png")
    page.touchscreen.tap(*center(page, ".highlightEditor, .annotationLayer .highlightAnnotation"))
    page.wait_for_timeout(300)
    print("removed, saved:", saved(page, lambda: page.click("#mark-remove")))
    page.click("#pen")  # off again
    page.reload()
    page.wait_for_selector(".pdfViewer .page canvas", timeout=30_000)
    page.wait_for_timeout(1000)
    print(
        "after a reload, in the file:",
        page.locator(".annotationLayer .highlightAnnotation").count(),
    )


def settings_pass(page, note: str | None, out: Path) -> None:
    """The settings, opened from the gear, then at the chat's part from the model's name."""
    page.click("#settings-button")
    page.wait_for_selector("#reader-note")
    page.wait_for_timeout(400)  # the dialog's fade
    print(
        "settings: look",
        page.eval_on_selector_all(
            '#settings-dialog [data-pref][aria-checked="true"]',
            "els => els.map(e => e.textContent)",
        ),
        "| sizes:",
        page.eval_on_selector_all(".size-value", "els => els.map(e => e.textContent)"),
    )
    page.screenshot(path=out / "settings-0-look.png")
    page.locator(".place-choices").scroll_into_view_if_needed()
    print(
        "settings: layout",
        page.eval_on_selector_all(
            '.place-choices [aria-checked="true"]', "els => els.map(e => e.textContent)"
        ),
    )
    page.screenshot(path=out / "settings-0-layout.png")
    page.click("#settings-dialog .settings-title button")  # Done
    page.wait_for_timeout(300)
    page.click("#model")
    page.wait_for_selector("#reader-note")
    page.wait_for_selector(".model-choices button", timeout=30_000)  # Claude Code says which
    page.wait_for_timeout(400)  # the dialog's fade
    print(
        "settings: model",
        page.inner_text('#settings-dialog [aria-checked="true"] .name'),
        "| note:",
        repr(page.input_value("#reader-note")),
    )
    page.screenshot(path=out / "settings-1-sheet.png")
    if page.is_visible(".more-models"):
        page.click(".more-models")
        print(
            "settings: models",
            page.eval_on_selector_all(".model-choices .name", "els => els.map(e => e.textContent)"),
        )
        page.screenshot(path=out / "settings-1-older.png")
        page.click(".more-models")
    if note is not None:
        with page.expect_response(
            lambda r: r.url.endswith("/api/settings") and r.request.method == "PUT"
        ) as info:
            page.fill("#reader-note", note)
        print(
            "note saved:",
            info.value.status,
            "|",
            page.inner_text("#settings-dialog .note-foot"),
        )
        page.screenshot(path=out / "settings-2-note.png")
    page.click("#settings-dialog .settings-title button")  # Done
    page.wait_for_timeout(300)
    print("closed, status line:", page.inner_text("#chat-foot"))


def info_pass(page, out: Path) -> None:
    """The page badge's sheet: as it opens, with every section open, then opened out."""

    def folds() -> str:
        return " | ".join(
            page.eval_on_selector_all(
                "#contents-sheet .fold-head",
                """(heads) => heads.map((head) => `${head.getAttribute('aria-expanded') === 'true' ? '▾' : '▸'} `
                    + `${head.querySelector('.fold-title').textContent} (${head.querySelector('.fold-note').textContent})`)""",
            )
        )

    page.click("#page-badge")
    page.wait_for_selector("#paper-info:not([hidden])", timeout=10_000)
    page.wait_for_timeout(800)  # the similar papers and the outline come later
    print("paper sheet:", page.inner_text("#contents-sheet .paper-head").replace("\n", " | "))
    print("sections:", folds())
    page.screenshot(path=out / "info.png")
    for head in page.query_selector_all('#contents-sheet .fold-head[aria-expanded="false"]'):
        head.click()
    page.wait_for_timeout(400)
    page.screenshot(path=out / "info-open.png")
    if page.is_visible("#sheet-size"):
        page.click("#sheet-size")
        page.wait_for_timeout(300)
        page.screenshot(path=out / "info-large.png")
        page.mouse.click(5, page.viewport_size["height"] - 5)  # a tap outside the pane's sheet
        page.wait_for_timeout(200)
        print(
            "opened out, after a tap elsewhere:",
            "open" if page.is_visible("#contents-sheet") else "closed",
        )
    else:
        print("on a phone: over the whole page from the start")
    page.keyboard.press("Escape")
    page.wait_for_timeout(200)
    print("after Escape:", "open" if page.is_visible("#contents-sheet") else "closed")


def overview_pass(page, out: Path) -> None:
    """The Overview button, the note it shows, and Delete."""
    page.wait_for_timeout(800)  # the note looked up
    button = page.locator("#overview")
    print(
        "overview button:",
        button.get_attribute("title"),
        "| has a note:",
        "has-note" in (button.get_attribute("class") or ""),
    )
    page.screenshot(path=out / "overview-1-button.png")
    if "has-note" not in (button.get_attribute("class") or ""):
        ask_overview(page, out)
        return
    button.click()
    page.wait_for_selector("#overview-sheet:not([hidden])")
    page.wait_for_timeout(300)
    print(
        "overview sheet:",
        page.inner_text("#overview-sheet .name"),
        "| maths:",
        page.locator("#overview-sheet .katex").count(),
    )
    page.screenshot(path=out / "overview-2-sheet.png")
    page.get_by_role("button", name="Delete").click()
    page.wait_for_timeout(200)
    page.screenshot(path=out / "overview-3-confirm.png")
    with page.expect_response(lambda r: r.request.method == "DELETE") as info:
        page.locator("#overview-sheet .buttons").get_by_role("button", name="Delete").click()
    page.wait_for_timeout(300)
    print(
        "deleted:",
        info.value.status,
        "| sheet hidden:",
        page.locator("#overview-sheet").is_hidden(),
        "| button:",
        button.get_attribute("title"),
    )
    ask_overview(page, out)


def ask_overview(page, out: Path) -> None:
    """The pen asks before writing an overview; Cancel, so nothing is asked."""
    page.locator("#overview").click()
    page.wait_for_selector("#overview-sheet.confirm:not([hidden])")
    print("overview asks:", page.inner_text("#overview-sheet").replace("\n", " | "))
    page.screenshot(path=out / "overview-4-ask.png")
    page.locator("#overview-sheet").get_by_role("button", name="Cancel").click()
    print("cancelled, sheet hidden:", page.locator("#overview-sheet").is_hidden())


def type_pass(page, text: str, out: Path) -> None:
    """Types into the question box, a letter at a time, and sends nothing."""
    page.click("#question")
    page.type("#question", text, delay=80)
    if text.startswith("/"):
        # The first list starts a Claude Code process on the laptop.
        page.wait_for_selector("#commands:not([hidden])", timeout=20_000)
    page.wait_for_timeout(300)
    names = page.locator("#commands .name").all_inner_texts()
    print(f"typed {text!r}, commands listed:", len(names), names[:8])
    page.screenshot(path=out / "type.png")
    page.fill("#question", "")


def chat_pass(page, chat: str, out: Path) -> None:
    """An earlier chat, drawn from its transcript: its formulas, code blocks and tables."""
    if page.locator("#tab-chat").is_visible():
        page.click("#tab-chat")
    page.wait_for_selector(".question", timeout=15_000)
    page.wait_for_timeout(1500)
    print(
        f"chat {chat[:8]}:",
        page.locator(".question").count(),
        "questions |",
        page.locator(".answer .katex").count(),
        "formulas, of them",
        page.locator(".answer .katex-error").count(),
        "failed |",
        page.locator(".answer .code").count(),
        "code blocks,",
        page.locator(".answer code.hljs").count(),
        "coloured |",
        page.locator(".answer .table").count(),
        "tables",
    )
    for error in page.locator(".answer .katex-error").all()[:5]:
        print("  failed:", error.get_attribute("title"))
    # The most lines any entry of a table's first column is broken over: 1 when none is.
    lines = page.evaluate(
        """() => [...document.querySelectorAll('.answer table')].map((table) =>
             Math.max(...[...table.rows].map((row) => {
               const range = document.createRange();
               range.selectNodeContents(row.cells[0]);
               return new Set([...range.getClientRects()].map((rect) => Math.round(rect.top))).size;
             })))"""
    )
    if lines:
        print("  tables' first columns, most lines to an entry:", lines)
    # Each formula, code block and table in its answer, a few of each kind.
    shown = 0
    kinds = (
        ".answer .maths.display",
        ".answer .maths:not(.display)",
        ".answer .code",
        ".answer .table",
    )
    for selector in kinds:
        for each in page.locator(selector).all()[:3]:
            each.scroll_into_view_if_needed()
            page.wait_for_timeout(150)
            shown += 1
            page.screenshot(path=out / f"chat-{chat[:8]}-{shown:02}.png")
    if not shown:
        page.screenshot(path=out / f"chat-{chat[:8]}-01.png")
    # A link to a library paper's text file, as answers copy them from reviews: its peek, then Open.
    links = page.locator('.answer a[href$=".txt"]')
    print("  links to papers' text files:", links.count())
    if not links.count():
        return
    link = links.last
    link.scroll_into_view_if_needed()
    page.wait_for_timeout(300)
    link.click()
    try:
        page.wait_for_selector("#peek:not([hidden])", timeout=3000)
    except PlaywrightError:
        print("  peek: none")
        page.screenshot(path=out / f"chat-{chat[:8]}-peek.png")
        return
    page.wait_for_timeout(200)
    print("  peek:", " | ".join(page.inner_text("#peek").splitlines()))
    page.screenshot(path=out / f"chat-{chat[:8]}-peek.png")
    page.click("#peek .primary")
    page.wait_for_selector(".pdfViewer .page canvas", timeout=30_000)
    page.wait_for_timeout(1500)
    print("  opened:", page.locator(".tab.paper[aria-selected=true]").first.inner_text())
    page.screenshot(path=out / f"chat-{chat[:8]}-opened.png")


def map_pass(page, args, out: Path) -> None:
    """The meaning map: whole, nearer, close, a paper's peek, an area lit, and a search."""
    status = "#map-view .map-status"
    # Selectors, not predicates: the page's CSP refuses Playwright's evaluated strings.
    page.wait_for_selector(f"{status}:has-text('paper')", timeout=180_000)
    page.wait_for_timeout(3500)  # the map grows in
    print("map:", page.inner_text(status))
    page.screenshot(path=out / "map-1-whole.png")

    # Where a paper is on the screen while the map is fitted whole, as meaning-map.js fits it.
    drawn = page.evaluate("fetch('/api/map').then((r) => r.json())")
    box = page.locator("#map-view canvas").bounding_box()
    points = drawn["points"]
    x0, x1 = min(p["x"] for p in points), max(p["x"] for p in points)
    y0, y1 = min(p["y"] for p in points), max(p["y"] for p in points)
    k = min((box["width"] - 72) / max(x1 - x0, 40), (box["height"] - 72) / max(y1 - y0, 40))

    def screen(p):
        return (
            box["x"] + box["width"] / 2 + (p["x"] - (x0 + x1) / 2) * k,
            box["y"] + box["height"] / 2 + (p["y"] - (y0 + y1) / 2) * k,
        )

    # The most central paper of the largest neighbourhood, away from every place's name.
    places = [screen(r) for r in drawn["regions"]]
    hoods = {}
    for p in points:
        hoods.setdefault(p["h"], []).append(p)
    clear = [
        p
        for p in max(hoods.values(), key=len)
        if all(abs(screen(p)[0] - x) > 70 or abs(screen(p)[1] - y) > 24 for x, y in places)
    ]
    target = max(clear or points, key=lambda p: p["rank"])
    x, y = screen(target)
    for name in ("map-2-nearer", "map-3-titles"):
        page.mouse.dblclick(x, y)
        page.wait_for_timeout(1200)
        page.screenshot(path=out / f"{name}.png")
    page.keyboard.press("Escape")
    page.mouse.click(x, y)
    page.wait_for_timeout(700)
    peek = page.locator("#map-view .map-peek")
    print(
        "peek:",
        peek.locator(".peek-title").inner_text() if peek.is_visible() else "(none)",
        "| asked for:",
        target["id"].rsplit("/", 1)[-1][:60],
    )
    page.screenshot(path=out / "map-4-peek.png")
    # A similar paper, picked in the peek: it moves to the middle of what the peek leaves.
    if peek.is_visible() and peek.locator(".fold").count():
        if peek.locator(".fold-body").is_hidden():
            peek.locator(".fold-head").click()
        before = peek.bounding_box()
        peek.locator(".fold-body li button").first.click()
        page.wait_for_timeout(900)
        print(
            "similar picked:",
            peek.locator(".peek-title").inner_text(),
            "| peek stayed put:",
            before["x"] == peek.bounding_box()["x"],
        )
        page.screenshot(path=out / "map-5-similar.png")
    page.keyboard.press("Escape")

    page.click("#map-view .map-areas")
    page.wait_for_timeout(300)
    page.screenshot(path=out / "map-5-areas.png")
    page.locator("#map-view .map-legend .choice").nth(2).click()
    page.wait_for_timeout(900)
    print("area lit:", page.inner_text(status))
    page.screenshot(path=out / "map-6-area.png")
    page.click("#map-view .map-fit")  # Every area

    if not args.search:
        return
    if args.text or args.meaning:
        page.click(f'#depth [data-depth="{"text" if args.text else "meaning"}"]')
    page.type("#filter", args.search, delay=60)
    page.wait_for_selector(f"{status}:has-text('“'):not(:has(.searching))", timeout=60_000)
    page.wait_for_timeout(500)
    print("map search:", page.inner_text(status))
    page.screenshot(path=out / "map-7-search.png")
    if page.locator("#map-view .map-fit").count():
        page.click("#map-view .map-fit")
        page.wait_for_timeout(900)
        page.screenshot(path=out / "map-8-search-fit.png")


def map_named(page) -> str:
    """What the area map names: its tiles, the tiles inside them, and its smallest label."""
    if not page.locator(".treemap").count():
        return "-"
    named, inner, smallest = (
        page.get_attribute(".treemap", f"data-{key}") for key in ("named", "inner", "smallest")
    )
    return f"named {named}, inside {inner}, smallest {smallest} px"


def more_pass(page, out: Path) -> None:
    """The area map's "+N more" at its own level, and the card of what it holds."""
    tile = page.locator(".treemap .tile[data-more]")
    if not tile.count():
        print("more: the map merged nothing at its own level")
        return
    tile.first.click()
    page.wait_for_selector("#more-sheet:not([hidden])")
    page.wait_for_timeout(300)
    print(
        "more:",
        page.inner_text("#more-sheet .sheet-header"),
        "|",
        ", ".join(page.locator("#more-sheet .bar-row .name").all_inner_texts()),
    )
    page.screenshot(path=out / "library-more.png")


def library_pass(page, args, out: Path) -> None:
    """The library: its view, an area, a search by titles, by text or by meaning."""
    page.wait_for_selector(LIBRARY_DRAWN, timeout=30_000)
    page.wait_for_timeout(600)
    view = page.get_attribute("#papers-pane", "data-view")
    if view == "map":
        map_pass(page, args, out)
        return
    title = page.locator("#area-page .area-title")
    print(
        "library:",
        view,
        "|",
        title.inner_text() if view == "areas" and title.count() else "",
        "|",
        page.inner_text("#library-count") or page.inner_text("#area-page .area-count")
        if view == "areas"
        else page.inner_text("#library-count"),
        "| rows:",
        page.locator(".paper-row").count(),
        "| tiles:",
        page.locator(".treemap .tile").count(),
        "| map:",
        map_named(page),
        "| tree:",
        page.locator("#area-tree").is_visible(),
    )
    page.screenshot(
        path=out / f"library-{view}{'-' + args.area.replace('/', '-') if args.area else ''}.png"
    )
    if args.more:
        more_pass(page, out)
    if not args.search:
        return
    if args.text or args.meaning:
        page.click(f'#depth [data-depth="{"text" if args.text else "meaning"}"]')
    page.type("#filter", args.search, delay=60)
    if args.meaning:
        page.wait_for_selector(".text-head, .list-note.error", timeout=60_000)
        page.wait_for_timeout(400)
        titles = page.locator(".paper-row .title")
        print(
            "meaning search:",
            page.locator(".text-head").first.inner_text()
            if page.locator(".text-head").count()
            else page.inner_text(".list-note.error"),
            "| first:",
            [titles.nth(i).inner_text()[:60] for i in range(min(5, titles.count()))],
        )
    elif args.text:
        page.wait_for_selector(".text-result, .text-head, .list-note.error", timeout=20_000)
        page.wait_for_timeout(400)
        print(
            "text search:",
            page.locator(".text-head").first.inner_text()
            if page.locator(".text-head").count()
            else "",
            "| papers shown:",
            page.locator(".text-result").count(),
        )
    else:
        page.wait_for_timeout(600)
        print(
            "searched titles:",
            page.inner_text("#library-count") or "",
            "| rows:",
            page.locator(".paper-row").count(),
        )
    depth = "-text" if args.text else "-meaning" if args.meaning else ""
    page.screenshot(path=out / f"library-search{depth}.png")
    if args.text and page.locator(".snippet").count():
        snippet = page.locator(".snippet").first
        print("tapping:", " ".join(snippet.inner_text().split())[:120])
        snippet.click()
        page.wait_for_selector(".pdfViewer .page canvas", timeout=30_000)
        page.wait_for_timeout(2500)
        print(
            "opened at:",
            page.inner_text("#page-badge"),
            "| find:",
            page.input_value("#find-input"),
            page.inner_text("#find-count"),
            "| marked:",
            page.locator(".textLayer .highlight").count(),
        )
        page.screenshot(path=out / "library-search-opened.png")


def add_pass(page, source: str, run: bool, out: Path) -> None:
    """The Add sheet with `source` typed in: what it says before anything runs (a paper the
    library has is shown at once), and with `run`, the card the command's end draws."""
    page.click("#library-add")
    page.wait_for_selector("#add-sheet:not([hidden])")
    if source.endswith(".pdf") and Path(source).is_file():  # a PDF, into the first area
        page.set_input_files('#add-sheet input[type="file"]', source)
        page.select_option("#add-sheet .add-where select", index=1)
    else:
        page.type("#add-sheet .add-row input", source, delay=20)
    page.wait_for_timeout(300)
    button = page.inner_text("#add-sheet .add-row button")
    print(
        "add:", source, "| button:", button, "|", page.inner_text("#add-sheet .add-results") or "-"
    )
    page.screenshot(path=out / "add-typed.png")
    if button == "Find":
        if not run:  # Find only reads, but adds the paper the words clearly name
            page.route("**/api/add", lambda route: route.abort())
        page.click("#add-sheet .add-row button")
        page.wait_for_selector("#add-sheet .add-result:not(.running)", timeout=180_000)
        page.wait_for_timeout(300)
        print("found:", " | ".join(page.inner_text("#add-sheet .add-results").split("\n")[:8]))
        page.screenshot(path=out / "add-found.png")
        if page.locator("#add-sheet .choice-abstract").count():
            page.click("#add-sheet .choice-abstract summary")
            page.wait_for_timeout(200)
            page.screenshot(path=out / "add-found-abstract.png")
        return
    if not run or button != "Add":
        return
    page.click("#add-sheet .add-row button")
    page.wait_for_timeout(400)
    page.screenshot(path=out / "add-running.png")
    page.wait_for_selector("#add-sheet .add-result:not(.running)", timeout=180_000)
    page.wait_for_timeout(300)
    print("added:", " | ".join(page.inner_text("#add-sheet .add-result").split("\n")[:4]))
    page.screenshot(path=out / "add-result.png")
    page.click("#add-sheet .result-output summary")
    page.wait_for_timeout(200)
    page.screenshot(path=out / "add-result-output.png")


def review_pass(page, peek: bool, out: Path) -> None:
    """A review in its tab, and the peek at a paper it cites."""
    page.wait_for_selector(".review-body", timeout=30_000)
    page.wait_for_timeout(1500)  # diagrams
    print(
        "review:",
        page.locator(".review-body h1").first.inner_text()
        if page.locator(".review-body h1").count()
        else "",
        "| callouts:",
        page.locator(".review-body .callout").count(),
        "| diagrams drawn:",
        page.locator(".review-body .diagram.drawn").count(),
        "| links to papers:",
        page.locator('.review-body a[data-kind="paper"]').count(),
        "| to pages:",
        page.locator('.review-body a[data-kind="page"]').count(),
        "| tab:",
        page.locator(".tab.review").count(),
    )
    page.screenshot(path=out / "review-1-open.png")
    if not peek:
        return
    # A paper cited with a page in the same paragraph, so the peek offers both.
    link = page.locator(
        '.review-body :is(p, li):has(a[data-kind="page"]) a[data-kind="paper"]'
    ).first
    if not link.count():
        link = page.locator('.review-body a[data-kind="paper"]').first
    link.scroll_into_view_if_needed()
    page.evaluate("document.getElementById('review-pane').scrollBy(0, -200)")
    page.wait_for_timeout(300)
    link.click()
    page.wait_for_selector("#peek:not([hidden])")
    page.wait_for_timeout(200)
    print("peek:", " | ".join(page.inner_text("#peek").splitlines()))
    page.screenshot(path=out / "review-2-peek.png")
    pages = page.locator("#peek .secondary")
    if pages.count():
        pages.first.click()
        page.wait_for_selector(".pdfViewer .page canvas", timeout=30_000)
        page.wait_for_timeout(1500)
        print(
            "opened at:",
            page.inner_text("#page-badge"),
            "| tabs:",
            page.locator(".tab.paper").count(),
        )
        page.screenshot(path=out / "review-3-page.png")
        page.locator(".tab.review .label").first.click()
        page.wait_for_timeout(800)
        print(
            "back to the review, scrolled to:",
            page.evaluate("document.getElementById('review-pane').scrollTop"),
        )
        page.screenshot(path=out / "review-4-back.png")


def wait_for_answer(page, timeout: int, allow: bool, out: Path) -> None:
    """Waits for the turn's end, printing each permission request (and tapping Allow)."""
    seen = 0
    deadline = time.monotonic() + timeout

    def ended() -> bool:
        return (
            page.locator("#stop").is_hidden()
            and not page.locator(".work.running").count()
            and page.locator(".answer, .row.result").count() > 0
        )

    while not ended():
        if time.monotonic() > deadline:
            page.screenshot(path=out / "timeout.png")
            raise TimeoutError(f"no answer in {timeout} s (screenshot: {out / 'timeout.png'})")
        requests = page.locator(".permission")
        for i in range(seen, requests.count()):
            print("asked:", requests.nth(i).inner_text().splitlines()[0])
            if allow:
                requests.nth(i).get_by_role("button", name="Allow").click()
        seen = requests.count()
        page.wait_for_timeout(300)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--ask")
    parser.add_argument("--layout", choices=LAYOUTS, help="where the chat sits")
    parser.add_argument("--tabs", action="store_true", help="open, switch and close paper tabs")
    parser.add_argument("--find", help="find this in the paper, typed a letter at a time")
    parser.add_argument(
        "--highlight", action="store_true", help="make, save, change and remove a highlight"
    )
    parser.add_argument("--settings", action="store_true", help="open the chat's settings")
    parser.add_argument("--note", help="with --settings, type this note about the reader")
    parser.add_argument("--info", action="store_true", help="what the library knows of the paper")
    parser.add_argument(
        "--overview", action="store_true", help="show the paper's overview note and delete it"
    )
    parser.add_argument("--type", help="type this into the question box, without sending it")
    parser.add_argument("--chat", help="open the chat with this id and shoot its answers")
    parser.add_argument(
        "--model", default="haiku", help="the model this browser's chats start on (default: haiku)"
    )
    parser.add_argument("--browser", default="webkit", choices=["webkit", "chromium"])
    parser.add_argument("--size", help="the window, WxH (default: the iPad in portrait, 820x1180)")
    parser.add_argument("--landscape", action="store_true", help="the iPad in landscape, 1180x820")
    parser.add_argument("--dark", action="store_true", help="the system's dark scheme")
    parser.add_argument("--theme", choices=THEMES, help="this device's theme")
    parser.add_argument("--dark-pages", action="store_true", help="darken the PDF in a dark theme")
    parser.add_argument("--sizes", help="the text sizes in px: UI,LIBRARY,CHAT")
    parser.add_argument(
        "--view", choices=["desk", "areas", "all", "map"], help="the library's view"
    )
    parser.add_argument("--area", help="the library open at this topic")
    parser.add_argument("--more", action="store_true", help="open the area map's +N more card")
    parser.add_argument("--rich", action="store_true", help="the library's rows, rich")
    parser.add_argument("--search", help="type this into the library's search box")
    parser.add_argument(
        "--text", action="store_true", help="with --search, search the papers' text"
    )
    parser.add_argument(
        "--meaning", action="store_true", help="with --search, search the papers by meaning"
    )
    parser.add_argument(
        "--add", help="type this into the Add sheet (a PDF's path: choose it, into the first area)"
    )
    parser.add_argument(
        "--add-run", action="store_true", help="with --add, press Add: a throwaway library only"
    )
    parser.add_argument("--review", help="open the review of this scope")
    parser.add_argument("--peek", action="store_true", help="with --review, peek at a cited paper")
    parser.add_argument("--timeout", type=int, default=240, help="seconds to wait for an answer")
    parser.add_argument("--allow", action="store_true", help="tap Allow on each permission request")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = getattr(p, args.browser).launch()
        viewport = dict(IPAD)
        if args.landscape:
            viewport = {"width": 1180, "height": 820}
        if args.size:
            width, height = (int(n) for n in args.size.lower().split("x"))
            viewport = {"width": width, "height": height}
        page = browser.new_page(
            viewport=viewport,
            device_scale_factor=2,
            has_touch=True,
            color_scheme="dark" if args.dark else "light",
        )
        page.on(
            "console",
            lambda m: (
                print(f"console {m.type}: {m.text}") if m.type in ("error", "warning") else None
            ),
        )
        page.on("pageerror", lambda e: print(f"page error: {e}"))
        page.add_init_script(f"localStorage.setItem('carrel.model', {json.dumps(args.model)});")
        if args.theme or args.dark_pages or args.sizes:
            page.add_init_script(look_script(args.theme, args.dark_pages, args.sizes))
        if args.layout:
            page.add_init_script(layout_script(args.layout))
        if args.chat:
            page.add_init_script(f"localStorage.setItem('carrel.chat', {json.dumps(args.chat)});")
        if args.view or args.area or args.rich:
            state = {
                "view": args.view or "areas",
                "area": args.area or "",
                "density": "rich" if args.rich else "compact",
            }
            page.add_init_script(
                f"localStorage.setItem('carrel.library', {json.dumps(json.dumps(state))});"
            )
        url = args.url
        if args.review:
            url = url.split("/", 3)[:3]
            url = "/".join(url) + "/review/" + args.review
        page.goto(url)
        if args.review:
            review_pass(page, args.peek, args.out)
        elif "/read/" in url:
            page.wait_for_selector(".pdfViewer .page canvas", timeout=30_000)
            page.wait_for_timeout(800)
            print("opened:", page.inner_text("#page-badge"))
            page.screenshot(path=args.out / f"1-open{'-' + args.layout if args.layout else ''}.png")
        else:
            library_pass(page, args, args.out)
            if args.add:
                add_pass(page, args.add, args.add_run, args.out)

        if args.tabs:
            tabs_pass(page, args.out)

        if args.find:
            find_pass(page, args.find, args.out)

        if args.highlight:
            highlight_pass(page, args.out)

        if args.settings or args.note is not None:
            settings_pass(page, args.note, args.out)

        if args.info:
            info_pass(page, args.out)

        if args.overview:
            overview_pass(page, args.out)

        if args.type:
            type_pass(page, args.type, args.out)

        if args.chat:
            chat_pass(page, args.chat, args.out)

        if args.ask:
            page.fill("#question", args.ask)
            page.click("#send")
            wait_for_answer(page, args.timeout, args.allow, args.out)
            page.wait_for_timeout(500)
            print("answered:", page.locator(".work > summary, .row.result").last.inner_text())
            print("status:", page.inner_text("#status"))
            page.screenshot(path=args.out / "2-answer.png")
            if page.locator(".work").count():
                page.locator(".work > summary").last.click()
                page.wait_for_timeout(300)
                page.screenshot(path=args.out / "3-fold.png")
                page.locator(".work > summary").last.click()
            citation = page.locator('.answer a[href^="http://pdf.invalid/"]').first
            if citation.count():
                print("citation:", citation.inner_text(), citation.get_attribute("href"))
                citation.click()
                page.wait_for_timeout(1500)
                print("after the citation:", page.inner_text("#page-badge"), "| url:", page.url)
                print("questions still shown:", page.locator(".question").count())
                page.screenshot(path=args.out / "4-citation.png")
            else:
                print("no citation in the answer")
            page.reload()
            page.wait_for_selector(".question", timeout=15_000)
            page.wait_for_timeout(1000)
            print("after a reload, questions shown:", page.locator(".question").count())
            page.screenshot(path=args.out / "5-reload.png")
        browser.close()


if __name__ == "__main__":
    main()
