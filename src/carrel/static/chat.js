// The chat beside the papers. A chat lives on the server; this page attaches to it over a WebSocket
// and draws its messages, each {seq, kind, data}, `kind` being the SDK's class name. When the
// socket drops (a reload, another paper, the tablet asleep), the page attaches again and asks
// only for the messages after the last it drew.
//
// Each question opens a turn: the answer is drawn as markdown (with its maths and code), and
// everything else (tools, thinking, system messages, text written between tool calls) folds into
// one row per turn. A kind this page does not know is a plain row in that fold, so an SDK update
// never breaks the chat, it only looks plainer.
//
// A question that starts with `/` is a slash command, run by Claude Code as in the terminal; the
// box lists the commands that match while one is typed.

import { loadLibrary } from './library.js';
import { libraryPath, namesFile, paperOfLink, parsePaperLink } from './links.js';
import { drawMarkdown } from './markdown.js';
import { linkPages } from './page-links.js';
import { startOverview } from './overview.js';
import { startSettings } from './settings.js';

const RESULT_PREVIEW = 4000;
// System messages that say nothing to the reader.
const QUIET_SYSTEM = new Set(['thinking_tokens', 'status']);
const CHAT_KEY = 'carrel.chat';
// What is typed in the box and not yet asked: kept on the device, so a page loaded again (iPad
// Safari drops one in the background; the Mac app lets a window closed for a while go) keeps it.
const DRAFT_KEY = 'carrel.draft';
const RECONNECT_MAX_MS = 15_000;
// A chat changed this recently may still be open in VS Code or the terminal.
const RECENT_S = 300;

// A passage quoted in a question, as its bubble shows it; the agent gets all of it.
const QUOTE_SHOWN = 280;
// On e-ink an answer streams in a few large updates, each a repaint of the screen: its whole
// paragraphs, at most this often, and all of it once it is complete.
export const EINK_DRAW_MS = 3000;

/** The part of a streaming answer drawn on e-ink: up to its last blank line. */
export function wholeParagraphs(text) {
  const end = text.lastIndexOf('\n\n');
  return end < 0 ? '' : text.slice(0, end);
}

/**
 * `currentPaper()` and `currentPage()` say what a question is about, or `currentReview()` the
 * review's scope when one is in view; `openTarget` follows a citation, `openReview(scope)`
 * opens a review, and `reviewNamed(file)` says which review a file is ({scope, title}, or null);
 * `papers()` lists the library's papers ({title, pdf, text, …}), so a plain "p. 7" in an answer
 * can be linked to the paper it is about (page-links.js); `peek` is peek.js's card, for a link to
 * a paper's text file; `layout` is layout.js's control, for the
 * settings' choice of where the chat sits; `reveal()` brings the chat into view; `onActivity()` says an answer ended or a question for
 * the reader came, so a chat out of sight can say so. Returns `quote(passage)`, which sets the passage the next question
 * carries ({pdf, page, text}, or null for none), `quoted()`, the one it would carry, `focus()`,
 * `about(pdf)`, the paper the next question is about, and `showOverview()`.
 */
export function startChat({
  currentPaper,
  currentPage,
  currentReview = () => null,
  openTarget,
  openReview = () => {},
  reviewNamed = () => null,
  papers = () => [],
  peek = null,
  reveal,
  onActivity = () => {},
  layout = null,
}) {
  const log = document.getElementById('log');
  const form = document.getElementById('ask');
  const question = document.getElementById('question');
  const send = document.getElementById('send');
  const stop = document.getElementById('stop');
  const status = document.getElementById('status');
  const sheet = document.getElementById('chats-sheet');
  const quoteBox = document.getElementById('quote');
  const modelButton = document.getElementById('model');
  const commandList = document.getElementById('commands');
  const settings = startSettings({
    liveModel: () => (model ? { model, exact, effort } : null),
    name: (setting) => runsOn(setting),
    onOpen: () => showSheet(false),
    onModel: () => renderStatus(),
    layout,
  });
  /** {model, exact, effort} as the status line names it: "Opus 5.6 · High", "Opus 5.6" on Auto,
   * or "Opus" while its version is not known. */
  const runsOn = ({ model: id, exact: version, effort: level }) =>
    [modelName(version ?? id), level ? settings.effortName(level) : null].filter(Boolean).join(' · ');
  const overview = startOverview({
    // In this chat when it is only about this paper, so the paper the skill reads stays in a
    // chat about it; else in a new one, and this chat waits in the list.
    ask(text, pdf) {
      if (!onlyAbout(pdf)) switchChat(null);
      void ask(text);
    },
    inThisChat: (pdf) => onlyAbout(pdf),
    async openPaper(pdf) {
      await openTarget({ file: pdf });
      reveal();
    },
    onOpen() {
      showSheet(false);
      void settings.show(false);
    },
  });

  let chatId = remembered();
  let epoch = null;
  let lastSeq = 0;
  let socket = null;
  let attached = false;
  let waiting = []; // asks waiting for the socket to attach
  let reconnectDelay = 1000;
  let reconnectTimer = 0;
  let busy = false;
  let cacheExpiresAt = null;
  let usage = null; // the plan's usage limits, from /api/usage
  let usageAskedAt = 0;
  let usageTimer = 0;
  let model = null; // the model this chat's process runs on; null while there is none
  let exact = null; // the version that is, once Claude Code has said
  let effort = null; // the effort it thinks with; null for Claude Code's default

  // Answer blocks drawn from the stream that the complete message has not yet replaced.
  const streamed = [];
  const toolRows = new Map();
  const permissionRows = new Map();
  let turn = null;
  let lastPaper = null;
  // The papers this chat's questions were asked about, by stem; '' for the library.
  const askedAbout = new Set();
  // The passage the next question carries: {pdf, page, text}.
  let passage = null;

  // The connection.

  function connect() {
    clearTimeout(reconnectTimer);
    if (socket) return;
    const scheme = location.protocol === 'https:' ? 'wss://' : 'ws://';
    const query = new URLSearchParams({ chat: chatId ?? 'new', after: String(lastSeq), epoch: epoch ?? '' });
    const ws = new WebSocket(`${scheme}${location.host}/ws?${query}`);
    socket = ws;
    ws.addEventListener('message', (event) => {
      if (ws === socket) receive(JSON.parse(event.data));
    });
    ws.addEventListener('close', () => {
      if (ws !== socket) return;
      socket = null;
      attached = false;
      renderStatus();
      reconnectTimer = setTimeout(connect, reconnectDelay);
      reconnectDelay = Math.min(reconnectDelay * 2, RECONNECT_MAX_MS);
    });
  }

  function reconnectNow() {
    if (!socket) {
      reconnectDelay = 1000;
      connect();
    }
  }

  function whenAttached() {
    if (attached) return Promise.resolve();
    connect();
    return new Promise((resolve) => waiting.push(resolve));
  }

  /** Leaves this chat for another, or for a new one (null). */
  function switchChat(id) {
    chatId = id;
    remember(id);
    epoch = null;
    lastSeq = 0;
    clearLog();
    const old = socket;
    socket = null;
    attached = false;
    old?.close();
    connect();
  }

  function receive(message) {
    const { seq, kind, data } = message;
    if (kind === 'Chat') return chatState(data);
    if (kind === 'Limits') return askUsage();
    if (seq != null) {
      if (seq <= lastSeq) return;
      lastSeq = seq;
    }
    show(kind, data);
  }

  function chatState(data) {
    if ('replay_from' in data) {
      // Attached: what follows is the log after `replay_from`.
      if (data.replay_from === 0) clearLog();
      chatId = data.id;
      remember(chatId);
      epoch = data.epoch;
      attached = true;
      reconnectDelay = 1000;
      for (const resolve of waiting.splice(0)) resolve();
    }
    setBusy(data.busy);
    cacheExpiresAt = data.cache_expires_at;
    model = data.model ?? null;
    exact = data.runs_on ?? null;
    effort = data.effort ?? null;
    renderStatus();
  }

  async function ask(text, { confirmed = false } = {}) {
    if (!text.trim() || busy) return;
    if (!confirmed && expired() && log.querySelector('.question')) {
      return confirmExpired(text);
    }
    await whenAttached();
    socket.send(
      JSON.stringify({
        type: 'ask',
        text,
        paper: currentPaper(),
        page: currentPage(),
        review: currentReview(),
        selection: passage,
        model: settings.model(),
        effort: settings.effort(),
      }),
    );
    setBusy(true);
    quote(null);
    showCommands(false);
  }

  /** Shows the passage the next question carries over the box, or none. */
  function quote(next) {
    passage = next?.text ? next : null;
    quoteBox.hidden = !passage;
    if (!passage) return;
    quoteBox.querySelector('.words').textContent = passage.text;
    quoteBox.querySelector('.where').textContent = passage.page ? `p. ${passage.page}` : '';
  }

  function setBusy(value) {
    busy = value;
    send.hidden = value;
    stop.hidden = !value;
    renderStatus();
  }

  // The status line: the model (a button that opens the settings), the connection, the prompt
  // cache, and what is left of the plan's usage limits.

  /** Reads the usage again, soon: the asks of a moment (a chat's replayed answers) are one. */
  function askUsage() {
    clearTimeout(usageTimer);
    usageTimer = setTimeout(async () => {
      usageAskedAt = Date.now();
      try {
        const response = await fetch('/api/usage');
        if (response.ok) usage = await response.json();
      } catch {
        return; // offline: the line keeps what it showed
      }
      renderStatus();
    }, 1000);
  }

  function expired() {
    return cacheExpiresAt != null && Date.now() / 1000 > cacheExpiresAt;
  }

  function renderStatus() {
    const parts = [];
    // What this chat runs on, or what its next question starts on.
    const shown = model
      ? { model, exact, effort }
      : { model: settings.model(), exact: settings.exact(), effort: settings.effort() };
    modelButton.textContent = shown.model ? runsOn(shown) : 'Model';
    if (!attached) parts.push('reconnecting…');
    // While a question runs it reads the cache again and refreshes it: no countdown till it ends.
    if (cacheExpiresAt != null && !busy) {
      const left = cacheExpiresAt - Date.now() / 1000;
      parts.push(left > 0 ? `cache ${Math.ceil(left / 60)} min` : 'cache expired');
    }
    const now = Date.now() / 1000;
    const left = usageText(usage, now);
    parts.push(...left.parts);
    status.textContent = parts.join(' · ');
    status.title = status.textContent;
    status.classList.toggle('warn', left.warn);
    // A window that has reset since it was read: read it again.
    if (usage?.limits?.some((limit) => limit.resets_at && limit.resets_at <= now) && Date.now() - usageAskedAt > 60_000) {
      askUsage();
    }
  }
  setInterval(renderStatus, 30_000);

  function confirmExpired(text) {
    const box = append('div', 'row permission expired');
    box.append(
      `This chat's cache expired ${ago(Date.now() / 1000 - cacheExpiresAt)}: the answer re-reads the whole chat at full price. A new chat may cost less.`,
    );
    const buttons = box.appendChild(document.createElement('div'));
    buttons.className = 'buttons';
    const choose = (label, action) => {
      const button = buttons.appendChild(document.createElement('button'));
      button.type = 'button';
      button.textContent = label;
      button.addEventListener('click', () => {
        box.remove();
        action();
      });
    };
    choose('Ask anyway', () => void ask(text, { confirmed: true }));
    choose('New chat', () => {
      switchChat(null);
      void ask(text, { confirmed: true });
    });
    choose('Cancel', () => {
      question.value = text;
      grow();
    });
    box.scrollIntoView({ block: 'nearest' });
  }

  // The messages.

  function show(kind, data) {
    switch (kind) {
      case 'Question':
        return startTurn(data);
      case 'StreamEvent':
        return streamEvent(data);
      case 'AssistantMessage':
        return assistant(data);
      case 'UserMessage':
        return toolResults(data);
      case 'SystemMessage':
        if (data.subtype === 'init') return step('system', `Session started · ${data.data?.model ?? ''}`);
        return QUIET_SYSTEM.has(data.subtype) ? undefined : step('system', data.subtype, data);
      case 'HookEventMessage':
      case 'RateLimitEvent':
        return undefined; // the reader's own hooks, on every turn; limits are in the status line
      case 'ResultMessage':
        askUsage(); // an answer spent some of the plan
        return result(data);
      case 'PermissionRequest':
        return permission(data);
      case 'PermissionDecision':
        return decided(data);
      case 'Error':
        return row('error', data.message);
      default:
        return step('unknown', kind, data);
    }
  }

  function startTurn({ text, paper, pdf, page, selection, review }) {
    endTurn();
    streamed.length = 0;
    const bubble = append('div', 'question');
    if (text.startsWith('/')) bubble.classList.add('command');
    // A question asked here names its PDF; one read back from a transcript, its paper's stem.
    askedAbout.add(review ? `review:${review}` : pdf ? stem(pdf) : (paper ?? ''));
    if (review && `review:${review}` !== lastPaper) {
      // The review it was asked beside: a tap opens its tab.
      bubble.append(reviewLink(review));
      lastPaper = `review:${review}`;
    }
    if (paper && paper !== lastPaper) {
      // Which paper the question was about, when it changed: a tap opens it.
      bubble.append(placeLink('about', page ? `${paper} · p. ${page}` : paper, pdf, page));
    }
    if (paper) lastPaper = paper;
    if (selection?.text) {
      // The passage it quotes, and where it is: a tap goes there.
      const quoted = bubble.appendChild(document.createElement('blockquote'));
      quoted.className = 'quoted';
      const words = selection.text.length > QUOTE_SHOWN ? `${selection.text.slice(0, QUOTE_SHOWN - 1).trimEnd()}…` : selection.text;
      quoted.append(words);
      const from = [selection.paper, selection.page && `p. ${selection.page}`].filter(Boolean).join(' · ');
      if (from) quoted.append(placeLink('from', from, selection.pdf ?? pdf, selection.page));
    }
    bubble.append(text);
    // The PDF the answer's plain page citations link to: a question read back from a transcript
    // names only its paper's stem.
    const asked = pdf ?? (paper ? papers().find((entry) => entry.pdf && stem(entry.pdf) === paper)?.pdf : undefined);
    turn = { question: bubble, fold: null, steps: 0, texts: [], text, pdf: asked };
  }

  /** A line naming the review a question was asked beside; a tap opens it. */
  function reviewLink(file) {
    const named = reviewNamed(file) ?? { scope: scopeOfReview(file), title: null };
    const link = document.createElement('a');
    link.className = 'about review';
    link.href = '#';
    link.textContent = `Review · ${named.title ?? named.scope}`;
    link.addEventListener('click', (event) => {
      event.preventDefault();
      event.stopPropagation();
      openReview(named.scope, named.title);
    });
    return link;
  }

  /** A line naming a place in a paper; a tap opens it there when the paper is known. */
  function placeLink(className, label, pdf, page) {
    const link = document.createElement(pdf ? 'a' : 'div');
    link.className = className;
    link.textContent = label;
    if (pdf) {
      link.href = '#';
      link.addEventListener('click', (event) => {
        event.preventDefault();
        event.stopPropagation();
        openTarget({ file: pdf, page });
      });
    }
    return link;
  }

  /** The turn's fold, made when it gets its first step. */
  function fold() {
    turn ??= { question: null, fold: null, steps: 0, texts: [] };
    if (!turn.fold) {
      const details = document.createElement('details');
      details.className = 'row work running';
      details.appendChild(document.createElement('summary'));
      const body = details.appendChild(document.createElement('div'));
      body.className = 'steps';
      if (turn.question) turn.question.after(details);
      else log.append(details);
      turn.fold = { details, body };
    }
    return turn.fold;
  }

  function summarize(text) {
    const { details } = fold();
    details.querySelector('summary').textContent = text;
  }

  function step(className, title, body) {
    const { body: steps } = fold();
    const stick = nearBottom();
    let element;
    if (body === undefined) {
      element = steps.appendChild(document.createElement('div'));
      element.className = `row ${className}`;
      element.textContent = title;
    } else {
      element = steps.appendChild(document.createElement('details'));
      element.className = `row ${className}`;
      element.appendChild(document.createElement('summary')).textContent = title;
      const pre = element.appendChild(document.createElement('pre'));
      pre.textContent = typeof body === 'string' ? body : JSON.stringify(body, null, 1);
    }
    turn.steps += 1;
    summarize(`${turn.steps} ${turn.steps === 1 ? 'step' : 'steps'} · ${title}`);
    if (stick) log.scrollTop = log.scrollHeight;
    return element;
  }

  /** Text the model wrote before a tool call is part of the work, not the answer. */
  function foldTexts() {
    if (!turn?.texts.length) return;
    const { body } = fold();
    for (const element of turn.texts) {
      element.classList.add('aside');
      body.append(element);
    }
    turn.texts = [];
  }

  function endTurn(summary) {
    if (!turn) return;
    if (turn.fold) {
      turn.fold.details.classList.remove('running');
      summarize(summary ?? `${turn.steps} ${turn.steps === 1 ? 'step' : 'steps'}`);
    } else if (summary) {
      row('result', summary);
    }
    turn = null;
  }

  // The reply as it streams: one block per text block of the model's message.
  function streamEvent({ event, parent_tool_use_id }) {
    if (parent_tool_use_id) return; // a subagent's own text
    if (event.type === 'content_block_start' && event.content_block?.type === 'text') {
      streamed.push(answerBlock());
    } else if (event.type === 'content_block_delta' && event.delta?.type === 'text_delta') {
      const block = streamed.at(-1) ?? (streamed.push(answerBlock()), streamed.at(-1));
      block.update(block.text + event.delta.text);
    }
  }

  function assistant({ content, parent_tool_use_id }) {
    if (parent_tool_use_id) return;
    for (const block of content ?? []) {
      if ('text' in block && !('thinking' in block)) {
        // The complete text replaces what was streamed for it.
        (streamed.shift() ?? answerBlock()).update(block.text, true);
      } else if ('thinking' in block) {
        if (block.thinking) step('thinking', 'Thinking', block.thinking);
      } else if ('name' in block && 'input' in block) {
        foldTexts();
        toolRows.set(block.id, step('tool', describeTool(block.name, block.input), block.input));
      }
    }
  }

  function toolResults({ content }) {
    if (!Array.isArray(content)) return;
    for (const block of content) {
      const rowFor = block.tool_use_id && toolRows.get(block.tool_use_id);
      if (!rowFor) continue;
      const text = typeof block.content === 'string' ? block.content : JSON.stringify(block.content, null, 1);
      const pre = rowFor.appendChild(document.createElement('pre'));
      pre.className = 'result';
      pre.textContent = text.length > RESULT_PREVIEW ? `${text.slice(0, RESULT_PREVIEW)}\n…` : text;
      if (block.is_error) rowFor.classList.add('failed');
    }
  }

  function result(data) {
    streamed.length = 0;
    const parts = [];
    if (turn?.steps) parts.push(`${turn.steps} ${turn.steps === 1 ? 'step' : 'steps'}`);
    if (data.is_error) parts.push(`stopped: ${data.subtype}`);
    if (data.duration_ms != null) parts.push(`${Math.round(data.duration_ms / 1000)} s`);
    if (data.total_cost_usd != null) parts.push(`$${data.total_cost_usd.toFixed(2)}`);
    const failed = data.is_error && turn?.fold;
    const asked = turn?.text;
    endTurn(parts.join(' · ') || 'Done');
    if (failed) failed.details.classList.add('failed');
    // A turn ending while this page watched, not one replayed when it attached.
    if (busy) {
      onActivity();
      void overview.turnEnded(asked);
    }
  }

  function permission({ id, tool, input, title, description, decision_reason, blocked_path }) {
    const box = append('div', 'row permission');
    // Claude Code's own sentence when it gives one ("Claude wants to read foo.txt").
    box.append(title || `${describeTool(tool, input)}?`);
    const why = [description, decision_reason, blocked_path && `Path: ${blocked_path}`].filter(Boolean);
    if (why.length) {
      box.appendChild(document.createElement('div')).className = 'why';
      box.lastChild.textContent = why.join(' · ');
    }
    const detail = box.appendChild(document.createElement('pre'));
    detail.textContent = JSON.stringify(input, null, 1);
    const buttons = box.appendChild(document.createElement('div'));
    buttons.className = 'buttons';
    for (const [label, allow] of [['Allow', true], ['Deny', false]]) {
      const button = buttons.appendChild(document.createElement('button'));
      button.type = 'button';
      button.textContent = label;
      button.addEventListener('click', () => socket?.send(JSON.stringify({ type: 'permission', id, allow })));
    }
    permissionRows.set(id, buttons);
    if (busy) onActivity();
  }

  function decided({ id, allow }) {
    const buttons = permissionRows.get(id);
    if (buttons) buttons.replaceChildren(allow ? 'Allowed' : 'Denied');
  }

  // Drawing.

  function nearBottom() {
    return log.scrollHeight - log.scrollTop - log.clientHeight < 40;
  }

  function append(tag, className) {
    const stick = nearBottom();
    const element = log.appendChild(document.createElement(tag));
    element.className = className;
    if (stick) log.scrollTop = log.scrollHeight;
    return element;
  }

  function row(className, text) {
    append('div', `row ${className}`).textContent = text;
  }

  /** Whether every question so far was asked about this paper (none is, too). */
  function onlyAbout(pdf) {
    return [...askedAbout].every((asked) => asked === stem(pdf));
  }

  function clearLog() {
    askedAbout.clear();
    log.replaceChildren();
    streamed.length = 0;
    toolRows.clear();
    permissionRows.clear();
    turn = null;
    lastPaper = null;
  }

  function answerBlock() {
    const element = append('div', 'answer');
    turn?.texts.push(element);
    const asked = turn?.pdf;
    let frame = 0;
    let later = 0; // e-ink's next draw
    let drawnAt = 0;
    let drawn = '';
    const paint = (text) => {
      const stick = nearBottom();
      drawn = text;
      drawnAt = performance.now();
      drawMarkdown(element, text, { diagrams: block.complete });
      linkPages(element, asked, papers());
      if (stick) log.scrollTop = log.scrollHeight;
    };
    const block = {
      text: '',
      complete: false,
      /** The text so far, or all of it (`complete`), when its diagrams are drawn too. */
      update(text, complete = false) {
        block.text = text;
        block.complete = complete;
        if (!complete && window.carrelLook?.eink()) {
          later ||= setTimeout(() => {
            later = 0;
            const whole = wholeParagraphs(block.text);
            if (whole.length > drawn.length) paint(whole);
          }, Math.max(0, drawnAt + EINK_DRAW_MS - performance.now()));
          return;
        }
        clearTimeout(later);
        later = 0;
        frame ||= requestAnimationFrame(() => {
          frame = 0;
          paint(block.text);
        });
      },
    };
    return block;
  }

  // The chats: a new one, or one of the earlier ones.

  const chatsButton = document.getElementById('chats');

  function showSheet(open) {
    if (open) {
      void settings.show(false);
      overview.hide();
    }
    sheet.hidden = !open;
    chatsButton.setAttribute('aria-expanded', String(open));
  }

  async function showChats() {
    if (!sheet.hidden) {
      showSheet(false);
      return;
    }
    sheet.replaceChildren(sheetHeader('Loading…'));
    showSheet(true);
    let chats;
    try {
      const response = await fetch('/api/chats');
      chats = await response.json();
    } catch (error) {
      sheet.replaceChildren(sheetHeader(`Could not list the chats: ${error}`));
      return;
    }
    const list = document.createElement('ul');
    const now = Date.now() / 1000;
    for (const chat of chats) {
      const item = list.appendChild(document.createElement('li'));
      if (chat.id === chatId) item.className = 'current';
      const button = item.appendChild(document.createElement('button'));
      button.type = 'button';
      const title = button.appendChild(document.createElement('span'));
      title.className = 'first';
      title.textContent = chat.first_question || chat.title || 'An empty chat';
      const meta = button.appendChild(document.createElement('span'));
      meta.className = 'meta';
      const state = chat.busy ? 'answering' : chat.live ? 'open' : now - chat.last_modified < RECENT_S ? 'recent' : '';
      meta.textContent = [chat.paper, ago(now - chat.last_modified), state].filter(Boolean).join(' · ');
      button.addEventListener('click', () => {
        showSheet(false);
        if (chat.id !== chatId) switchChat(chat.id);
      });
    }
    sheet.replaceChildren(sheetHeader(chats.length ? 'Chats in this library' : 'No chats yet'), list);
  }

  function sheetHeader(text) {
    const header = document.createElement('div');
    header.className = 'sheet-header';
    header.textContent = text;
    return header;
  }

  // Citations move the PDF; a link to a paper's text file (as reviews link papers, and an answer
  // copies) opens a peek at the paper, and one to a review opens it; a link to a paper's overview
  // note opens it, with its paper; any other link opens in a new tab. A path is read from the
  // link as written: the page's address would resolve it to nothing.
  log.addEventListener('click', (event) => {
    const link = event.target.closest('a[href]');
    if (!link || link.classList.contains('about')) return;
    event.preventDefault();
    void follow(link);
  });

  async function follow(link) {
    const target = parsePaperLink(link.href);
    if (target) {
      openTarget(target);
      return;
    }
    const href = link.getAttribute('href');
    const path = libraryPath(href);
    // The library's document, loaded once for the page (at once when it is already there).
    const library = path ? await loadLibrary().catch(() => null) : null;
    const paper = library && paperOfLink(href, library.papers);
    const review = library?.reviews.find((each) => namesFile(path, each.path));
    if (paper) {
      peek?.toggle(link, paper, log);
    } else if (review) {
      openReview(review.scope, review.title);
    } else if (overview.opensLink(new URL(link.href))) {
      // shown over the chat
    } else {
      window.open(link.href, '_blank', 'noopener');
    }
  }
  log.addEventListener('scroll', () => peek?.close(), { passive: true });

  form.addEventListener('submit', (event) => {
    event.preventDefault();
    const text = question.value;
    question.value = '';
    grow();
    void ask(text);
  });
  question.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  function grow() {
    keepDraft(question.value);
    // An empty box takes its natural height, which is smaller while it is not being typed in.
    if (!question.value) {
      question.style.height = '';
      return;
    }
    question.style.height = 'auto';
    question.style.height = `${Math.min(question.scrollHeight, 160)}px`;
  }
  question.addEventListener('input', () => {
    grow();
    void listCommands();
  });
  question.value = draft();
  grow();

  // The slash commands that match what is typed, while the box holds just one being typed.

  let commands = null; // as Claude Code offers them: a promise, fetched once

  function loadCommands() {
    commands ??= fetch('/api/commands')
      .then((response) => response.json())
      .catch(() => {
        commands = null; // asked again next time
        return [];
      });
    return commands;
  }

  async function listCommands() {
    if (!/^\/\S*$/.test(question.value)) return showCommands(false);
    const offered = await loadCommands();
    // What the box holds now, the fetch done.
    const typed = /^\/(\S*)$/.exec(question.value)?.[1];
    if (typed == null) return showCommands(false);
    const matching = offered.filter(({ name }) => name.toLowerCase().startsWith(typed.toLowerCase()));
    if (!matching.length || (matching.length === 1 && matching[0].name === typed)) return showCommands(false);
    commandList.replaceChildren(
      ...matching.map(({ name, description, hint }) => {
        const item = document.createElement('button');
        item.type = 'button';
        item.setAttribute('role', 'option');
        item.append(span('name', `/${name}`));
        if (hint) item.append(span('hint', hint));
        item.append(span('description', description));
        item.addEventListener('click', () => {
          question.value = `/${name} `;
          showCommands(false);
          grow();
          question.focus({ preventScroll: true });
        });
        return item;
      }),
    );
    return showCommands(true);
  }

  // The first list starts a Claude Code process on the laptop, which takes a few seconds: asked
  // for as soon as the box is.
  question.addEventListener('focus', () => void loadCommands(), { once: true });

  function showCommands(open) {
    commandList.hidden = !open;
    if (!open) commandList.replaceChildren();
  }
  stop.addEventListener('click', () => socket?.send(JSON.stringify({ type: 'stop' })));
  document.getElementById('new-chat').addEventListener('click', () => {
    showSheet(false);
    void settings.show(false);
    switchChat(null);
  });
  chatsButton.addEventListener('click', () => void showChats());

  // Back from sleep or from another app: attach again now, not at the next back-off.
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState !== 'visible') return;
    reconnectNow();
    if (Date.now() - usageAskedAt > 5 * 60_000) askUsage();
  });
  window.addEventListener('pageshow', reconnectNow);
  window.addEventListener('online', reconnectNow);

  quoteBox.querySelector('.drop').addEventListener('click', () => quote(null));
  quoteBox.querySelector('.words').addEventListener('click', () => {
    if (passage) openTarget({ file: passage.pdf, page: passage.page });
  });

  renderStatus();
  askUsage();
  connect();
  return {
    quote,
    quoted: () => passage,
    /** Puts the cursor in the question box. */
    focus: () => question.focus({ preventScroll: true }),
    about: (pdf) => overview.about(pdf),
    showOverview: () => overview.show(),
  };
}

/** A review's scope from its file, as the library lays reviews out: reviews/<scope>.md, or reviews/<scope>/index.md. */
export function scopeOfReview(file) {
  return file.replace(/^(?:.*\/)?reviews\//, '').replace(/(?:\/index)?\.md$/, '');
}

/** A paper's stem, which its PDF and its text share: "llm/x/A Paper.pdf" → "A Paper". */
export function stem(path) {
  return path.split('/').at(-1).replace(/\.(pdf|txt|md)$/i, '').normalize('NFC');
}

function span(className, text) {
  const element = document.createElement('span');
  element.className = className;
  element.textContent = text;
  return element;
}

function draft() {
  try {
    return localStorage.getItem(DRAFT_KEY) ?? '';
  } catch {
    return '';
  }
}

function keepDraft(text) {
  try {
    if (text) localStorage.setItem(DRAFT_KEY, text);
    else localStorage.removeItem(DRAFT_KEY);
  } catch {
    // Private browsing: the draft lasts as long as the page.
  }
}

function remembered() {
  try {
    return localStorage.getItem(CHAT_KEY);
  } catch {
    return null;
  }
}

function remember(id) {
  try {
    if (id) localStorage.setItem(CHAT_KEY, id);
    else localStorage.removeItem(CHAT_KEY);
  } catch {
    // Private browsing: the chat is still on the server, in the list of chats.
  }
}

/** "haiku" → "Haiku", "claude-opus-5-5" → "Opus 5.5". */
export function modelName(id) {
  const found = /^claude-([a-z]+)-(\d+)(?:-(\d))?(?:\b|$)/.exec(id);
  const [name, version] = found ? [found[1], found[3] ? `${found[2]}.${found[3]}` : found[2]] : [id, ''];
  return `${name.charAt(0).toUpperCase()}${name.slice(1)}${version ? ` ${version}` : ''}`;
}

const USAGE_NAMES = { session: '5 h', weekly_all: 'week' };

/**
 * What is left of the plan's usage limits, as the status line shows them: the 5-hour window with
 * the time it resets ("5 h 63% left · resets 00:40", always within 5 hours), the week with how long
 * until it resets ("week 82% left · resets in 3 d 1 h"), and any other limit (a model's week) only
 * when it is close. `warn` when one shown is close. Nothing for an API key. `now` in seconds.
 */
export function usageText(usage, now = Date.now() / 1000) {
  const parts = [];
  let warn = false;
  if (!usage?.available) return { parts, warn };
  for (const limit of usage.limits ?? []) {
    const close = Boolean(limit.severity) && limit.severity !== 'normal';
    if (!(limit.kind in USAGE_NAMES) && !close) continue;
    const name = USAGE_NAMES[limit.kind] ?? limit.kind.replace(/^weekly_/, 'week ').replaceAll('_', ' ');
    const reset = limit.resets_at != null && limit.resets_at <= now;
    const left = reset ? 100 : Math.max(0, 100 - Math.round(limit.percent ?? 0));
    let text = `${name} ${left > 0 ? `${left}% left` : 'used up'}`;
    if (!reset && limit.resets_at != null) {
      text += limit.kind === 'session' ? ` · resets ${clock(limit.resets_at)}` : ` · resets in ${duration(limit.resets_at - now)}`;
    }
    parts.push(text);
    warn ||= close && !reset;
  }
  return { parts, warn };
}

/** "3 d 1 h", "5 h 20 min", "12 min". */
export function duration(seconds) {
  const minutes = Math.max(1, Math.round(seconds / 60));
  const days = Math.floor(minutes / 1440);
  const hours = Math.floor((minutes % 1440) / 60);
  if (days) return hours ? `${days} d ${hours} h` : `${days} d`;
  if (hours) return minutes % 60 ? `${hours} h ${minutes % 60} min` : `${hours} h`;
  return `${minutes} min`;
}

function clock(seconds) {
  return new Date(seconds * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

/** "just now", "12 min ago", "3 h ago", "2 days ago". */
export function ago(seconds) {
  if (seconds < 60) return 'just now';
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h ago`;
  const days = Math.floor(seconds / 86400);
  return days === 1 ? 'a day ago' : `${days} days ago`;
}

/** A tool use as one line: "Read Zep.txt, pages 8–9", "Grep 'win rate' in library/". */
export function describeTool(name, input = {}) {
  const base = (path) => String(path ?? '').split('/').filter(Boolean).at(-1) ?? '';
  switch (name) {
    case 'Read': {
      const range = input.pages ? `, pages ${input.pages}` : input.offset ? `, from line ${input.offset}` : '';
      return `Read ${base(input.file_path)}${range}`;
    }
    case 'Grep':
      return `Grep '${input.pattern}'${input.path ? ` in ${base(input.path)}/` : ''}`;
    case 'Glob':
      return `Glob ${input.pattern}`;
    case 'Bash':
      return `Bash: ${String(input.command ?? '').split('\n')[0].slice(0, 120)}`;
    case 'WebSearch':
      return `Search the web: ${input.query}`;
    case 'WebFetch':
      return `Fetch ${input.url}`;
    case 'SandboxNetworkAccess':
      return `Connect to ${input.host} from Bash`;
    case 'Skill':
      return `Skill ${input.skill ?? input.command ?? ''}`;
    case 'Edit':
    case 'Write':
      return `${name} ${base(input.file_path)}`;
    default:
      return name;
  }
}
