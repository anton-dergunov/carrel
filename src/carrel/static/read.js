// The PDF, drawn with PDF.js. Every paper tab shares this one viewer: a tab keeps its paper's
// place, and showing the tab loads the paper again and puts the place back. (A viewer per tab
// would keep a set of rendered pages per tab, which is what makes iPad Safari drop a page.)
//
// Highlights are PDF.js's highlight editors, kept in the PDF the way vscode-pdf-viewer keeps
// them, and every change is saved at once: an app that iOS closes in the background keeps
// nothing that was not. The editors stay in PDF.js's NONE mode, where selecting text does
// nothing to them; an edit enters HIGHLIGHT mode for as long as it takes.

import './polyfill.js'; // before PDF.js
import * as pdfjsLib from './vendor/pdfjs/pdf.min.mjs';
import { createCiteMark } from './cite-mark.js';
import { redrawn, sharpen, strike } from './page-adjust.js';
import { HIGHLIGHT_COLORS, lineBoxes } from './highlight.js';
import { off } from './off.js';
import { panAlongAxis } from './pan.js';
import { pinchToZoom, stopPageZoom } from './pinch.js';
import { createSnapshots } from './snapshots.js';

// The viewer component reads the library from `globalThis.pdfjsLib` when its module is
// evaluated, so it is imported only after this.
globalThis.pdfjsLib = pdfjsLib;
const { EventBus, FindState, LinkTarget, PDFFindController, PDFLinkService, PDFViewer } = await import('./vendor/pdfjs/pdf_viewer.mjs');
const { AnnotationEditorParamsType, AnnotationEditorType } = pdfjsLib;

const ASSETS = '/static/vendor/pdfjs/';
// Room left above a destination: hyperref anchors a float below its caption.
const DEST_CONTEXT_PX = 72;
// On e-ink each page is drawn once, at the screen's full resolution. Under PDF.js's own cap on a
// phone or tablet (5.24 MP) a page at page width on the Boox (7.4 MP) was drawn twice: whole at
// 42% of the screen's pixels, then the part in view sharp, and the first drawing sat up to 5 CSS
// px lower than the second, so on every turn the text jumped up as the sharp one landed, on a
// screen where each repaint shows. 16.7 MP draws a page whole up to about 1.5× page width; zoomed
// in further, the two drawings come back. PDF.js keeps about ten pages drawn: some 300 MB of
// canvases at most, against 80 under its cap.
const EINK_CANVAS_PIXELS = 2 ** 24;
// The Mac keeps PDF.js's own cap (2^25), measured against 2^24 on 2026-11-25 (architecture.md).
const canvasPixels = () => (window.carrelLook.eink() ? EINK_CANVAS_PIXELS : undefined);
// The papers kept loaded (PDF.js's documents), the one showing among them: coming back to a tab
// skips fetching and parsing its paper again. Each holds its worker's memory, tens of MB.
const KEPT_PAPERS = 3;
// How long after the app comes back its sideways scroll is put back (see createReader), and how
// long the trace of a return runs.
const SETTLE_MS = 1500;
const TRACE_MS = 3000;

pdfjsLib.GlobalWorkerOptions.workerSrc = `${ASSETS}pdf.worker.min.mjs`;

/**
 * The viewer in `#viewerContainer`. `onPage(number, count)` follows the page in view,
 * `onPlace(place)` the place to come back to: {page, scale, left, top}, the scale being
 * 'page-width' or a percentage, left and top in the page's own coordinates;
 * `onFound({current, total, pending})` what a search found; and `onSaved(state)` how the
 * last change to the highlights went: 'saved', 'unsaved' (to be tried again), or 'conflict'
 * (the PDF changed elsewhere, and the paper was loaded again without it).
 */
export function createReader({ onPage, onPlace, onFound, onSaved }) {
  const container = document.getElementById('viewerContainer');
  const eventBus = new EventBus();
  const linkService = new PDFLinkService({ eventBus, externalLinkTarget: LinkTarget.BLANK });
  const findController = off('find') ? undefined : new PDFFindController({ eventBus, linkService });
  const viewer = new PDFViewer({
    container,
    eventBus,
    linkService,
    findController,
    removePageBorders: true,
    maxCanvasPixels: canvasPixels(),
    annotationEditorMode: AnnotationEditorType.NONE,
    annotationEditorHighlightColors: HIGHLIGHT_COLORS.map((color) => `${color.name}=${color.value}`).join(','),
  });
  linkService.setViewer(viewer);
  // The mark a citation's rectangles draw.
  // Each of these can be left out for a measurement (off.js), for a stand-in that does nothing.
  const citeMark = off('citemark') ? { show: async () => false, clear() {} } : createCiteMark({ viewer, eventBus, container });
  // The pages a tab showed, over the pane when it comes back until they are drawn again.
  // A copy is the canvases in view, some 70 MB on the Mac: fewer papers' on a tablet, whose browser
  // drops a page that takes much memory, and one on e-ink, whose pages are drawn whole at full size.
  const snapshots = off('snapshots') ? { take() {}, cover() {}, clear() {} } : createSnapshots({ viewer, eventBus, container, papers: snapshotPapers() });
  // Links inside the PDF go through this too.
  linkService.goToDestination = (dest) => scrollToDestination(dest);

  let file = null;
  let pdfDocument = null;
  // The paper as loaded, for saving it: {file, url, document, task, version, base, outlines}; the
  // task is the loading task, which is what PDF.js tears a document down through.
  let paper = null;
  // The other papers kept loaded, the most recent last: file → paper.
  const kept = new Map();
  // Where to go once the document's pages are laid out: a place, or a target {page, dest, rect}.
  let pending = null;
  let lastPlace = null;
  let uiManager = null;
  // Whether the paper showing was loaded with PDF.js drawing the letters' outlines (Settings →
  // Pages), and which of its pages are scans, for the black-and-white option.
  let outlines = window.carrelLook.outlines();
  let scans = new Set();
  // How far each page is drawn again over itself to embolden it, in pt, and how much it is
  // sharpened (Settings → Pages): drawn on each canvas once PDF.js has drawn it (page-adjust.js).
  let embolden = window.carrelLook.embolden();
  let sharpening = window.carrelLook.sharpen();

  eventBus.on('pagesinit', () => {
    viewer.currentScaleValue = 'page-width';
    onPage(viewer.currentPageNumber, viewer.pagesCount);
    const { place, target } = pending ?? {};
    pending = null;
    if (place) restore(place);
    else if (target) void goTo(target).then(() => findTarget(target));
  });
  eventBus.on('pagechanging', ({ pageNumber }) => onPage(pageNumber, viewer.pagesCount));
  // A page that is a scan is marked before it is drawn, for the CSS's black and white.
  eventBus.on('pagerender', ({ source, pageNumber }) => source.div?.toggleAttribute('data-scan', scans.has(pageNumber)));

  // A page, and the detail canvas over the part in view, once drawn: emboldened by the width
  // chosen (as a share of the page's width in pt, so in the canvas's own pixels), then sharpened.
  // A page only scaled while a pinch settles (cssTransform) was not drawn again, and is left be.
  eventBus.on('pagerender', ({ source }) => source?.canvas && !off('adjust') && redrawn(source.canvas));
  eventBus.on('pagerendered', ({ source, cssTransform, error }) => {
    if (off('adjust')) return;
    const canvas = source?.canvas;
    const view = source?.pageView ?? source;
    if (cssTransform || error || !canvas?.width || !view?.div) return;
    if (embolden) {
      const share = canvas.getBoundingClientRect().width / view.div.getBoundingClientRect().width;
      const pageWidth = view.viewport.width / view.viewport.scale; // in pt, turned with the page
      if (share > 0) strike(canvas, (embolden * canvas.width) / (share * pageWidth));
    }
    if (sharpening) void sharpen(canvas, sharpening);
  });

  document.addEventListener('carrel:look', () => {
    // E-ink's full-size pages: from the next paper loaded (the viewer reads it laying a paper out).
    viewer.maxCanvasPixels = canvasPixels();
    // The letters' outlines are a way of loading the paper: a change loads it again, in place.
    if (window.carrelLook.outlines() !== outlines && file && paper) {
      const { file: pdf, url } = paper;
      file = null;
      embolden = window.carrelLook.embolden();
      sharpening = window.carrelLook.sharpen();
      void open(pdf, url, { place: lastPlace }).catch((error) => console.warn(`The paper was not loaded again: ${error}`));
    } else if (window.carrelLook.embolden() !== embolden || window.carrelLook.sharpen() !== sharpening) {
      // Both are drawn on the pages: they are drawn again.
      embolden = window.carrelLook.embolden();
      sharpening = window.carrelLook.sharpen();
      if (pdfDocument) viewer.refresh();
    }
  });
  eventBus.on('updateviewarea', ({ location }) => {
    if (file && location) {
      lastPlace = { page: location.pageNumber, scale: location.scale, left: Math.round(location.left), top: Math.round(location.top) };
      // Hidden, just back, or laid out for the app switcher, the scroll may be the browser's (below).
      if (readersPlace()) onPlace(lastPlace);
    }
  });

  eventBus.on('updatefindcontrolstate', ({ state, matchesCount }) => {
    onFound({ ...matchesCount, pending: state === FindState.PENDING });
  });
  eventBus.on('updatefindmatchescount', ({ matchesCount }) => onFound({ ...matchesCount, pending: false }));

  // A new document has a new editor manager.
  eventBus.on('annotationeditoruimanager', ({ uiManager: manager }) => {
    uiManager = manager;
    trackCommands(manager, edited);
    joinLines(manager);
  });

  // A change of height alone leaves the scale as it is: setting the page again would move the
  // scroll to the top of the page.
  let width = 0;
  new ResizeObserver(() => {
    if (container.clientWidth !== width) refit();
  }).observe(container);

  // Coming back to the app (iPad Safari) left a zoomed paper at its left edge, with the zoom and
  // the vertical scroll kept. As the app is left, while the page is still showing, iPadOS lays it
  // out at the other orientation's width for the app switcher's picture (1180 px for 820 on an iPad
  // Air held upright), where the paper may fit, and the browser clamps the sideways scroll to 0;
  // the page is hidden some 160 ms later (traces of 13 Dec 2026). So the reader's place is the last
  // scroll at the width they scrolled at: a scroll at another width, before they scroll there
  // themselves, is the browser's, and neither moves the place held nor is saved, or a reload comes
  // back to the edge too. For a moment after the page shows again the place is put back whenever
  // the scroll differs, however late Safari moves it; the reader's first touch, wheel or key ends
  // that, as does a change of zoom.
  let held = null; // {left, top, scale, width}, the reader's place as the page was hidden
  let seen = null; // the reader's last scroll, at the width they scrolled at
  let laidWidth = container.clientWidth; // the width the container was last seen resized to
  let settleUntil = 0; // until when the scroll is put back (performance.now())
  let settleFrame = 0;
  const settling = () => performance.now() < settleUntil;
  // What the scroll did around a return, for the server's log (temporary: to see what Safari does).
  const trace = resumeTrace(() => ({
    left: Math.round(container.scrollLeft),
    top: Math.round(container.scrollTop),
    width: container.clientWidth,
    scrollWidth: container.scrollWidth,
    scale: Math.round(viewer.currentScale * 1000) / 1000,
    held: held && Math.round(held.left),
    seen: seen && `${Math.round(seen.left)}@${seen.width}`,
  }));
  // The page's first place, as loaded: a page iOS reloaded while away shows here, not as a return.
  trace.begin('reader made');
  trace.finish(2 * TRACE_MS);
  container.addEventListener(
    'scroll',
    () => {
      trace.note('scroll');
      // A scroll at a width not yet seen resized to is the clamp of a resize in flight.
      const width = container.clientWidth;
      if (document.visibilityState === 'visible' && width && width === laidWidth && !settling() && (!seen || width === seen.width || touched())) {
        seen = { left: container.scrollLeft, top: container.scrollTop, scale: viewer.currentScale, width };
      }
    },
    { passive: true },
  );
  function hold(why) {
    trace.begin(why);
    // Held once a time away; never the scroll now, which may be the switcher's clamp.
    if (!pdfDocument || settling() || held) return;
    held = seen;
    trace.note('held');
  }
  function putBack() {
    if (!held || !settling() || held.scale !== viewer.currentScale) return endSettling();
    const left = Math.min(held.left, container.scrollWidth - container.clientWidth);
    if (container.clientWidth && Math.abs(container.scrollLeft - left) > 1) {
      container.scrollLeft = left;
      trace.note('put back');
    }
    settleFrame = requestAnimationFrame(putBack);
  }
  function endSettling() {
    if (!settleUntil) return;
    settleUntil = 0;
    held = null;
    cancelAnimationFrame(settleFrame);
    trace.note('settled');
    // The place as it is now, which the settling kept from being saved.
    if (lastPlace && readersPlace()) onPlace(lastPlace);
  }
  function afterResume(why) {
    if (document.visibilityState !== 'visible') return;
    trace.note(why);
    held ??= seen;
    settle(SETTLE_MS);
    trace.finish(TRACE_MS);
  }
  function settle(ms) {
    settleUntil = performance.now() + ms;
    cancelAnimationFrame(settleFrame);
    putBack();
  }
  document.addEventListener('visibilitychange', () => (document.visibilityState === 'hidden' ? hold('hidden') : afterResume('visible')));
  window.addEventListener('pagehide', () => hold('pagehide'));
  window.addEventListener('pageshow', (event) => afterResume(event.persisted ? 'pageshow persisted' : 'pageshow'));
  // The reader's own hand: what ends the settling, and what makes a scroll at a new width theirs
  // (the iPad turned, then the paper moved).
  let touchedAt = -Infinity;
  const touched = () => performance.now() - touchedAt < 1000;
  for (const type of ['touchstart', 'touchmove', 'wheel', 'keydown', 'pointerdown']) {
    window.addEventListener(
      type,
      () => {
        touchedAt = performance.now();
        if (settling()) {
          trace.note(type);
          endSettling();
        }
      },
      { capture: true, passive: true },
    );
  }
  new ResizeObserver(() => {
    const back = container.clientWidth !== laidWidth && container.clientWidth === seen?.width;
    laidWidth = container.clientWidth;
    trace.note('resize');
    if (settling()) putBack();
    // Back at the reader's width with no hand on the page (the switcher's picture taken, the app
    // never hidden): their place is put back as after a return.
    else if (back && !touched() && document.visibilityState === 'visible') {
      held = seen;
      trace.note('back to width');
      settle(SETTLE_MS);
    }
  }).observe(container);
  // A new paper starts with no place of the reader's: its own is put back as it opens.
  eventBus.on('pagesinit', () => {
    seen = null;
    held = null;
  });
  /** Whether the scroll now is the reader's to save: none of the browser's own, while hidden,
   * just back, or at a width the reader has not scrolled at. */
  const readersPlace = () =>
    document.visibilityState === 'visible' && !settling() && container.clientWidth === laidWidth && (!seen || seen.width === container.clientWidth);

  if (!off('pinch')) {
    stopPageZoom();
    pinchToZoom({ container, viewer, eventBus });
  }
  if (!off('pan')) panAlongAxis({ container, eventBus });

  /**
   * Fits the width again, unless the reader zoomed in or out. Not while the split is dragged:
   * drawing every page at a new scale at each step is what makes dragging slow; the drag fits
   * once at its end.
   */
  function refit() {
    if (!container.clientWidth || document.body.classList.contains('dragging')) return;
    width = container.clientWidth;
    if (viewer.pagesCount && viewer.currentScaleValue === 'page-width') {
      const page = viewer.currentPageNumber;
      viewer.currentScaleValue = 'page-width';
      viewer.currentPageNumber = page;
    }
  }

  function restore({ page, scale, left, top }) {
    if (!(page >= 1 && page <= viewer.pagesCount)) return;
    if (typeof scale === 'number' && scale > 0) viewer.currentScale = scale / 100;
    else viewer.currentScaleValue = 'page-width';
    viewer.scrollPageIntoView({
      pageNumber: page,
      destArray: [null, { name: 'XYZ' }, left ?? null, top ?? null, null],
      ignoreDestinationZoom: true,
    });
  }

  /**
   * A citation's rectangles are the most exact place there is, and are marked; otherwise a named
   * destination wins over a page when the PDF has it, and the page is the fallback.
   */
  async function goTo({ page, dest, rect, mark = true }) {
    if (rect && page && pdfDocument && (await citeMark.show(pdfDocument, page, rect, { mark }))) return;
    citeMark.clear(false);
    const found = dest ? await scrollToDestination(dest) : false;
    if (!found && page && page <= viewer.pagesCount) {
      viewer.currentPageNumber = page;
    }
  }

  async function scrollToDestination(dest) {
    if (!pdfDocument) {
      return false;
    }
    const explicit = typeof dest === 'string' ? await pdfDocument.getDestination(dest).catch(() => null) : await dest;
    if (!Array.isArray(explicit)) {
      return false;
    }
    const [ref] = explicit;
    const pageNumber =
      ref && typeof ref === 'object'
        ? (await pdfDocument.getPageIndex(ref)) + 1
        : Number.isInteger(ref)
          ? ref + 1
          : 0;
    if (!(pageNumber >= 1 && pageNumber <= viewer.pagesCount)) {
      return false;
    }
    viewer.scrollPageIntoView({ pageNumber, destArray: explicit, ignoreDestinationZoom: true });
    container.scrollTop = Math.max(0, container.scrollTop - DEST_CONTEXT_PX);
    return true;
  }

  let loading = 0;

  /**
   * Shows a paper: `place` puts back where the reader was, `target` ({page, dest, search, rect})
   * goes to a citation. The paper already shown only moves.
   */
  async function open(pdf, url, { place, target } = {}) {
    target = target?.page || target?.dest || target?.search ? target : null;
    if (pdf === file) {
      if (!pdfDocument) pending = { place, target }; // still loading
      else if (target) {
        await goTo(target);
        findTarget(target);
      } else if (place) restore(place);
      return;
    }
    // The paper coming back to its place: the copies of its pages (taken by `leave`) over the pane
    // until they are drawn.
    const covered = place && !target ? snapshots.cover(pdf) : snapshots.clear();
    // The paper going stays in the viewer until the next is laid out (its save needs its editors),
    // hidden at once: it would otherwise show under the new paper's tab.
    viewer.viewer.toggleAttribute('data-leaving', true);
    file = pdf;
    citeMark.clear(false);
    pending = { place, target };
    const ticket = ++loading;
    // The paper showing is saved before it goes: its editors go with it.
    await saving;
    // The frame with the copies goes out before the paper is laid out: laid out at once, the work
    // held that frame back until about when the pages themselves were drawn.
    if (covered) await nextFrame();
    if (ticket !== loading) return;
    pdfDocument = null;
    scans = new Set();
    void markScans(pdf, ticket);
    const next = reusable(pdf) ?? (await load(pdf, url, ticket));
    if (!next) return; // another paper was asked for meanwhile
    if (ticket !== loading) {
      retire(next);
      return;
    }
    const previous = paper;
    paper = next;
    pdfDocument = next.document;
    outlines = next.outlines;
    uiManager = null;
    viewer.setDocument(next.document);
    viewer.viewer.removeAttribute('data-leaving');
    linkService.setDocument(next.document, null);
    if (previous && previous !== next) retire(previous);
    if (next.reused) void checkVersion(next);
  }

  /** Fetches and parses a paper: {file, url, document, task, version, base, outlines}, or null
   * when another paper was asked for meanwhile. */
  async function load(pdf, url, ticket) {
    let task = null;
    try {
      // Fetched here rather than by PDF.js, for the version a save names.
      const response = await fetch(url, { cache: 'no-cache' });
      if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
      const version = response.headers.get('ETag');
      const data = new Uint8Array(await response.arrayBuffer());
      const base = data.length; // PDF.js hands the bytes to its worker, which empties `data`
      if (ticket !== loading) return null;
      const withOutlines = window.carrelLook.outlines();
      task = pdfjsLib.getDocument({
        data,
        cMapUrl: `${ASSETS}cmaps/`,
        cMapPacked: true,
        standardFontDataUrl: `${ASSETS}standard_fonts/`,
        wasmUrl: `${ASSETS}wasm/`,
        iccUrl: `${ASSETS}iccs/`,
        // The pages' canvases on the GPU. Without it PDF.js asks for canvases it will read back,
        // which Safari keeps off the GPU: in WebKit at 2x a page took 74 ms to appear after a jump
        // and a scroll had frames of 25–33 ms; with it, 46–63 ms and 18–19 ms.
        enableHWA: true,
        // Settings → Pages: PDF.js fills each letter's outline itself, and a font the PDF does not
        // embed comes from its own standard fonts. On the Boox the letters were crisper so, at no
        // cost in drawing (crisp-pages).
        disableFontFace: withOutlines,
      });
      const document = await task.promise;
      if (ticket !== loading) {
        void task.destroy();
        return null;
      }
      return { file: pdf, url, document, task, version, base, outlines: withOutlines };
    } catch (error) {
      if (ticket === loading) {
        file = null; // asking again tries again
        snapshots.clear();
      }
      void task?.destroy();
      throw error;
    }
  }

  /**
   * A paper kept loaded, taken out of the kept ones, if it can be shown as it is: loaded the way
   * Settings → Pages now asks, and with no highlight changed in it since (a highlight edited is
   * in the file, which is loaded again with it).
   */
  function reusable(pdf) {
    const entry = kept.get(pdf);
    if (!entry) return null;
    kept.delete(pdf);
    if (entry.outlines !== window.carrelLook.outlines() || entry.document.annotationStorage.size > 0) {
      void entry.task.destroy();
      return null;
    }
    entry.reused = true;
    return entry;
  }

  /** A paper no longer showing: kept loaded if it can be shown again as it is, else let go. */
  function retire(entry) {
    entry.reused = false;
    if (entry.stale || entry.outlines !== window.carrelLook.outlines() || entry.document.annotationStorage.size > 0) {
      void entry.task.destroy();
      return;
    }
    kept.delete(entry.file);
    kept.set(entry.file, entry);
    while (kept.size > KEPT_PAPERS - 1) {
      const [oldest, gone] = kept.entries().next().value;
      kept.delete(oldest);
      void gone.task.destroy();
    }
  }

  /** A kept paper shown again: if the file changed meanwhile (another app's highlight), it is
   * loaded again, in place. A save would not overwrite it either way: it names its version. */
  async function checkVersion(entry) {
    const response = await fetch(entry.url, { method: 'HEAD', cache: 'no-store' }).catch(() => null);
    const now = response?.ok ? response.headers.get('ETag') : null;
    if (!now || now === entry.version || paper !== entry) return;
    entry.stale = true;
    file = null;
    void open(entry.file, entry.url, { place: lastPlace }).catch((error) => console.warn(`The paper was not loaded again: ${error}`));
  }

  /** Asks the laptop which of the paper's pages are scans, and marks those already laid out. */
  async function markScans(pdf, ticket) {
    const response = await fetch(`/api/scans/${pdf.split('/').map(encodeURIComponent).join('/')}`).catch(() => null);
    if (!response?.ok || ticket !== loading) return;
    const { pages } = await response.json();
    if (ticket !== loading) return;
    scans = new Set(pages);
    for (let index = 0; index < viewer.pagesCount; index++) {
      viewer.getPageView(index)?.div?.toggleAttribute('data-scan', scans.has(index + 1));
    }
  }

  // Saving: one save at a time, and an edit made during one is saved after it.
  let saving = Promise.resolve();
  let dirty = false;
  let running = false;
  let unsaved = false;

  function edited() {
    dirty = true;
    if (running) return;
    running = true;
    saving = (async () => {
      try {
        while (dirty && paper) {
          dirty = false;
          await save(paper);
        }
      } finally {
        running = false;
      }
    })();
  }

  async function save(target) {
    let response;
    try {
      // saveDocument() warns when there is nothing to save; getData() is the paper as loaded.
      const { document } = target;
      const bytes = document.annotationStorage.size > 0 ? await document.saveDocument() : await document.getData();
      response = await fetch(target.url, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/pdf', 'If-Match': target.version, 'X-Carrel-Base-Length': String(target.base) },
        body: bytes,
      });
    } catch (error) {
      // Offline, or the server asleep: tried again on the next edit, or when it may be back.
      console.warn(`Highlights not saved yet: ${error}`);
      unsaved = true;
      onSaved('unsaved');
      return;
    }
    if (response.status === 409) {
      unsaved = false;
      onSaved('conflict');
      if (paper === target) {
        // What is on the laptop now, at the same place.
        file = null;
        void open(target.file, target.url, { place: lastPlace });
      }
      return;
    }
    if (!response.ok) {
      console.warn(`Highlights not saved: ${response.status} ${await response.text()}`);
      unsaved = true;
      onSaved('unsaved');
      return;
    }
    target.version = response.headers.get('ETag');
    unsaved = false;
    onSaved('saved');
  }

  function retry() {
    if (unsaved && !running) edited();
  }
  window.addEventListener('online', retry);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') retry();
  });

  /** Puts the editors in `mode`, and waits until they are. */
  async function editorMode(mode) {
    if (!uiManager || uiManager.getMode() === mode) return;
    const changed = new Promise((resolve) => eventBus.on('annotationeditormodechanged', resolve, { once: true }));
    viewer.annotationEditorMode = { mode };
    await changed;
  }

  /** What is selected in the paper showing: {text, page}, or null. */
  function selected() {
    const selection = document.getSelection();
    const text = selection?.isCollapsed ? '' : selection?.toString().trim();
    const layer = text ? textLayerOf(selection.anchorNode) : null;
    const page = layer?.closest('.page')?.dataset.pageNumber;
    return layer && container.contains(layer) ? { text, page: Number(page) || null } : null;
  }

  /** Highlights the text selected in the paper in `color`; its text, or null. */
  async function highlightSelection(color) {
    const text = selected()?.text;
    if (!uiManager || !text) return null;
    await editorMode(AnnotationEditorType.HIGHLIGHT);
    // With no editor selected, this is the colour of the next highlight.
    uiManager.updateParams(AnnotationEditorParamsType.HIGHLIGHT_COLOR, color);
    uiManager.highlightSelection('carrel');
    await editorMode(AnnotationEditorType.NONE);
    return text;
  }

  /**
   * The highlight at a point of the screen: {page, editorId} for one made since the paper was
   * loaded, {page, annotationId} for one in the file; with its `rect` on the screen.
   */
  function highlightAt(x, y) {
    const pageDiv = document.elementsFromPoint(x, y).find((element) => element.classList.contains('page'));
    if (!uiManager || !pageDiv) return null;
    const page = Number(pageDiv.dataset.pageNumber);
    const inside = (rect) => rect.width && x >= rect.left && x <= rect.right && y >= rect.top && y <= rect.bottom;
    for (const editor of uiManager.getEditors(page - 1)) {
      if (editor.editorType !== 'highlight' || editor.deleted || editor.isEmpty()) continue;
      const rect = editor.div.getBoundingClientRect();
      if (inside(rect)) return { page, editorId: editor.id, rect, color: editor.color };
    }
    for (const section of pageDiv.querySelectorAll('.annotationLayer .highlightAnnotation')) {
      const rect = section.getBoundingClientRect();
      if (!section.hidden && inside(rect)) return { page, annotationId: section.dataset.annotationId, rect };
    }
    return null;
  }

  /** Does `act(editor)` to a highlight `highlightAt` found, in HIGHLIGHT mode. */
  async function editHighlight(found, act) {
    if (!uiManager) return;
    await editorMode(AnnotationEditorType.HIGHLIGHT);
    // A highlight in the file is an editor only in this mode.
    const editor = [...uiManager.getEditors(found.page - 1)].find((each) =>
      found.editorId ? each.id === found.editorId : each.annotationElementId === found.annotationId,
    );
    if (editor) act(editor);
    await editorMode(AnnotationEditorType.NONE);
  }

  /** Gives a highlight another colour. */
  function recolor(found, color) {
    return editHighlight(found, (editor) => editor.updateParams(AnnotationEditorParamsType.HIGHLIGHT_COLOR, color));
  }

  /**
   * Removes a highlight, as vscode-pdf-viewer's eraser does: pdf.js's own delete selects the
   * highlight first, which builds a toolbar for it that then fails on the removed editor.
   */
  function remove(found) {
    return editHighlight(found, (editor) => {
      const layer = editor.parent;
      if (!layer) return;
      uiManager.addCommands({ cmd: () => editor.remove(), undo: () => layer.addOrRebuild(editor), mustExec: true });
    });
  }

  /** The words under a highlight, from the text drawn on its page. */
  async function textOf(found) {
    const pageView = viewer.getPageView(found.page - 1);
    let quads = null;
    if (found.editorId) {
      quads = uiManager?.getEditor(found.editorId)?.serialize()?.quadPoints;
    } else {
      const annotations = await pageView.pdfPage.getAnnotations();
      quads = annotations.find((annotation) => annotation.id === found.annotationId)?.quadPoints;
    }
    const textLayer = pageView.div.querySelector('.textLayer');
    if (!textLayer) return '';
    const box = pageView.div.getBoundingClientRect();
    const rects = quads?.length ? quadRects(quads, pageView.viewport, box) : [found.rect];
    return wordsIn(textLayer, rects);
  }

  /** A target's words, found from the page it names: the first match there or after it. */
  function findTarget(target) {
    if (target?.search) find(target.search);
  }

  /** Finds `query` in the paper: the next match, or with `previous` the one before. */
  function find(query, { again = false, previous = false } = {}) {
    eventBus.dispatch('find', {
      source: null,
      type: again ? 'again' : '',
      query,
      caseSensitive: false,
      entireWord: false,
      highlightAll: true,
      findPrevious: previous,
      matchDiacritics: false,
    });
  }

  /** The paper's own contents, as PDF.js reads its outline: [{title, dest, items}]. */
  async function outline() {
    return (pdfDocument && (await pdfDocument.getOutline().catch(() => null))) ?? [];
  }

  /**
   * Where each of the outline's entries leads, in its order: {page, top} with `top` in points from
   * the top of the page, or null for an entry that leads nowhere this paper has. Highlights are
   * placed among the entries by it.
   */
  async function outlinePlaces(items) {
    const document = pdfDocument;
    if (!document) return [];
    const flat = [];
    const walk = (list) => {
      for (const item of list) {
        flat.push(item);
        if (item.items?.length) walk(item.items);
      }
    };
    walk(items);
    const tops = new Map(); // page → its height, for a top measured from the bottom
    return Promise.all(
      flat.map(async (item) => {
        try {
          const dest = typeof item.dest === 'string' ? await document.getDestination(item.dest) : item.dest;
          if (!Array.isArray(dest)) return null;
          const index = typeof dest[0] === 'object' && dest[0] ? await document.getPageIndex(dest[0]) : Number(dest[0]);
          if (!(index >= 0)) return null;
          if (!tops.has(index)) tops.set(index, document.getPage(index + 1).then((page) => page.view));
          const [, , , y1] = await tops.get(index);
          // XYZ and FitH carry the top of the view (from the page's bottom); the rest, none.
          const name = dest[1]?.name;
          const y = name === 'XYZ' ? dest[3] : name === 'FitH' || name === 'FitBH' ? dest[2] : null;
          return { page: index + 1, top: typeof y === 'number' ? y1 - y : 0 };
        } catch {
          return null;
        }
      }),
    );
  }

  return {
    open,
    /** The paper's tab is being left: the pages in view are copied while they still are. */
    leave: () => file && pdfDocument && snapshots.take(file),
    goTo,
    refit,
    /** Zooms the paper a step in (1) or out (-1), or back to the page's width (0); false with
     * no paper showing. */
    zoom(step) {
      if (!viewer.pagesCount) return false;
      if (step > 0) viewer.increaseScale();
      else if (step < 0) viewer.decreaseScale();
      else viewer.currentScaleValue = 'page-width';
      return true;
    },
    find,
    endFind: () => eventBus.dispatch('findbarclose', { source: null }),
    outline,
    outlinePlaces,
    goToDestination: (dest) => scrollToDestination(dest),
    clearMark: () => citeMark.clear(true),
    file: () => file,
    /** Whether a highlight is being saved, or waits to be: it is only in the page until it is. */
    busy: () => running || dirty || unsaved,
    pagesCount: () => (pdfDocument ? viewer.pagesCount : 0),
    currentPage: () => (pdfDocument ? viewer.currentPageNumber || null : null),
    selected,
    highlightSelection,
    highlightAt,
    recolor,
    remove,
    textOf,
  };
}

/** How many papers' pages `snapshots.js` keeps copies of on this device. */
function snapshotPapers() {
  if (window.carrelLook.eink()) return 1;
  return navigator.maxTouchPoints > 1 ? 2 : 6;
}

/** Resolves once the next frame has been drawn. */
function nextFrame() {
  return new Promise((resolve) => requestAnimationFrame(() => setTimeout(resolve)));
}

/** The text layer a node of a selection is in, if it is in one. */
function textLayerOf(node) {
  const element = node?.nodeType === Node.ELEMENT_NODE ? node : node?.parentElement;
  return element?.closest('.textLayer') ?? null;
}

/** A highlight made from a selection is drawn line by line, without holes (`lineBoxes`). */
function joinLines(uiManager) {
  const boxes = uiManager.getSelectionBoxes.bind(uiManager);
  uiManager.getSelectionBoxes = (textLayer) => {
    const found = boxes(textLayer);
    if (!found) return found;
    // The boxes are fractions of the page as it is unrotated.
    const { width, height } = textLayer.getBoundingClientRect();
    const turned = ['90', '270'].includes(textLayer.getAttribute('data-main-rotation'));
    return lineBoxes(found, turned ? height / width : width / height);
  };
}

/**
 * Every highlight edit (create, recolor, delete) and every undo or redo goes through these
 * methods, so each one is a change to save. PDF.js's own "modified" flag would not do: it is
 * set merely by entering HIGHLIGHT mode, and misses removing a highlight already in the file.
 */
function trackCommands(uiManager, onEdited) {
  for (const method of ['addCommands', 'undo', 'redo']) {
    const original = uiManager[method].bind(uiManager);
    uiManager[method] = (...args) => {
      original(...args);
      // After PDF.js has put the change in the document's annotation storage.
      setTimeout(onEdited);
    };
  }
}

/** A highlight's quadrilaterals (PDF points, eight numbers each) as rectangles on the screen. */
function quadRects(quads, viewport, box) {
  const rects = [];
  for (let i = 0; i + 7 < quads.length; i += 8) {
    const xs = [quads[i], quads[i + 2], quads[i + 4], quads[i + 6]];
    const ys = [quads[i + 1], quads[i + 3], quads[i + 5], quads[i + 7]];
    const [x1, y1] = viewport.convertToViewportPoint(Math.min(...xs), Math.min(...ys));
    const [x2, y2] = viewport.convertToViewportPoint(Math.max(...xs), Math.max(...ys));
    rects.push(new DOMRect(box.left + Math.min(x1, x2), box.top + Math.min(y1, y2), Math.abs(x2 - x1), Math.abs(y2 - y1)));
  }
  return rects;
}

/** The characters of a text layer whose middle is inside one of `rects`, as words. */
function wordsIn(textLayer, rects) {
  const overlaps = (a, b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
  const range = document.createRange();
  let text = '';
  const walker = document.createTreeWalker(textLayer, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const span = node.parentElement.getBoundingClientRect();
    if (!rects.some((rect) => overlaps(rect, span))) continue;
    let piece = '';
    for (let i = 0; i < node.length; i++) {
      range.setStart(node, i);
      range.setEnd(node, i + 1);
      const char = range.getBoundingClientRect();
      const x = char.left + char.width / 2;
      const y = char.top + char.height / 2;
      if (rects.some((rect) => x >= rect.left && x <= rect.right && y >= rect.top && y <= rect.bottom)) piece += node.data[i];
    }
    if (piece) text += (text && !/\s$/.test(text) ? ' ' : '') + piece;
  }
  return text.replace(/\s+/g, ' ').trim();
}

/**
 * A trace of the scroll around a return to the app, sent to the server's log in one entry:
 * each event with the time since the page was hidden and what `state()` says then. Begun as the
 * page is hidden; `finish(ms)` sends it that long after the page shows again. It starts with how
 * this page was loaded, which says whether iOS reloaded it while it was away.
 */
function resumeTrace(state) {
  // Only the iPad's (and the iPhone's) Safari, whose return is the question.
  if (!('ontouchstart' in window && 'ongesturestart' in window)) return { begin() {}, note() {}, finish() {} };
  const loaded = performance.getEntriesByType('navigation')[0]?.type ?? '?';
  let lines = null;
  let began = 0;
  let timer = 0;
  const line = (what) => {
    const { left, top, width, scrollWidth, scale, held, seen } = state();
    return `${Math.round(performance.now() - began)} ${what} ${document.visibilityState} left=${left} top=${top} w=${width}/${scrollWidth} scale=${scale} held=${held} seen=${seen}`;
  };
  return {
    begin(why) {
      clearTimeout(timer);
      // One trace a time away: a pagehide after hiding, or a hide soon after loading, joins it.
      if (lines) return void lines.push(line(why));
      began = performance.now();
      lines = [`loaded by ${loaded}, ${Math.round(began / 1000)} s ago`];
      lines.push(line(why));
    },
    note(what) {
      // Nothing outside a trace: reading the sizes at every scroll would cost a layout each.
      if (lines && lines.length < 150) lines.push(line(what));
    },
    finish(ms) {
      clearTimeout(timer);
      timer = setTimeout(() => {
        if (!lines) return;
        const message = `resume trace\n${lines.join('\n')}`.slice(0, 7000);
        lines = null;
        fetch('/api/log', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ level: 'trace', message, where: location.pathname }),
          keepalive: true,
        }).catch(() => {});
      }, ms);
    },
  };
}
