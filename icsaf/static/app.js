// 本番画面と鑑賞者画面で共用。画面の文字列はすべて textContent で入れる。
'use strict';

const $ = id => document.getElementById(id);
const STAGE = document.body.classList.contains('stage');
const POLL_MS = 400;
const DRAFT_MS = 150;

let ui = { name: 'Tusq', text: { ai_name: 'AI', typing: '{name} is typing...' }, qr_inverted: true };
let state = null;

// ---------------------------------------------------------------- 通信
async function request(url, body) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 5000);
  try {
    const res = await fetch(url, {
      cache: 'no-store', signal: ctl.signal,
      ...(body && {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      }),
    });
    if (!res.ok) throw new Error(res.status);
    return await res.json();
  } finally {
    clearTimeout(timer);
  }
}

let failures = 0;
async function poll() {
  try {
    const next = await request('/api/state' + (state ? '?v=' + state.v : ''));
    failures = 0;
    // 変化がないときは {v, offline} だけが返る
    state = next.messages ? next : { ...state, ...next };
    render();
  } catch (e) {
    if (++failures === 3 && STAGE) $('error').textContent = 'server disconnected';
  }
  setTimeout(poll, POLL_MS);
}

// ---------------------------------------------------------------- 描画
const shown = {};
function changed(key, value) {
  const s = JSON.stringify(value);
  if (shown[key] === s) return false;
  shown[key] = s;
  return true;
}

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  e.textContent = text;
  return e;
}

function render() {
  if (changed('messages', state.messages)) {
    $('log').replaceChildren(...state.messages.flatMap(m =>
      [el('p', 'who', m.who + ':'), el('p', '', m.text)]));
    scrollToEnd();
  }
  const who = state.ai_busy ? ui.text.ai_name : state.draft ? ui.name : '';
  $('typing').textContent = who && ui.text.typing.replace('{name}', who);
  if (STAGE) renderStage(); else renderDraft();
}

function renderDraft() {
  if (!changed('draft', state.draft)) return;
  $('draft').textContent = state.draft;
  $('draft').scrollLeft = $('draft').scrollWidth;   // 長い文は末尾を見せる
}

function renderStage() {
  $('error').textContent = state.error;
  $('offline').hidden = !state.offline;
  $('fallback').hidden = !state.fallback;
  if (changed('word', state.word)) {
    $('word').textContent = state.word || '-';
    fitWord();
  }
  if (changed('cv', state.cv)) {
    $('cv').replaceChildren(...[0, 1, 2, 3, 4, 5].map(i =>
      el('span', '', `- CV${i + 1}: ${state.cv ? state.cv[i] : '-'}`)));
  }
  if (changed('qr', [state.viewer_url, ui.qr_inverted])) drawQR(state.viewer_url);
  restoreInput();
}

function fitWord() {
  const w = $('word');
  w.classList.remove('long');
  const line = parseFloat(getComputedStyle(w).lineHeight);
  w.classList.toggle('long', w.scrollHeight > line * 2.5);
}

function drawQR(url) {
  const box = $('qr');
  box.replaceChildren();
  if (!url) return;
  const qr = qrcode(0, 'M');
  qr.addData(url);
  qr.make();
  const n = qr.getModuleCount();
  const cell = 234 / n, pad = 28;
  let d = '';
  for (let r = 0; r < n; r++) {
    for (let c = 0; c < n; c++) {
      if (qr.isDark(r, c)) d += `M${c} ${r}h1v1h-1z`;
    }
  }
  const NS = 'http://www.w3.org/2000/svg';
  const make = (tag, attrs) => {
    const e = document.createElementNS(NS, tag);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    return e;
  };
  // モックアップは黒地に白。読めない端末が多ければ config.json の qr_inverted を false にする
  const [bg, fg] = ui.qr_inverted ? ['#000', '#fff'] : ['#fff', '#000'];
  const svg = make('svg', { viewBox: '0 0 290 290', 'shape-rendering': 'crispEdges' });
  svg.append(make('rect', { width: 290, height: 290, fill: bg }),
    make('path', { d, fill: fg, transform: `translate(${pad} ${pad}) scale(${cell})` }));
  box.append(svg);
}

// ---------------------------------------------------------------- スクロールバー
const log = $('log'), track = $('track'), thumb = $('thumb');
let atEnd = true;

function moveThumb() {
  const range = log.scrollHeight - log.clientHeight;
  const ratio = range > 1 ? Math.min(1, Math.max(0, log.scrollTop / range)) : 0;
  thumb.style.transform = `translateY(${ratio * (track.offsetHeight - thumb.offsetHeight)}px)`;
}
function scrollToEnd() {
  atEnd = true;
  log.scrollTop = log.scrollHeight;
  moveThumb();
}
log.addEventListener('scroll', () => {
  atEnd = log.scrollHeight - log.clientHeight - log.scrollTop < 4;
  moveThumb();
});
function drag(e) {
  const r = track.getBoundingClientRect(), h = thumb.offsetHeight;
  const ratio = Math.min(1, Math.max(0, (e.clientY - r.top - h / 2) / (r.height - h)));
  log.scrollTop = ratio * (log.scrollHeight - log.clientHeight);
}
track.addEventListener('pointerdown', e => {
  e.preventDefault();
  track.setPointerCapture(e.pointerId);
  drag(e);
});
track.addEventListener('pointermove', e => {
  if (track.hasPointerCapture(e.pointerId)) drag(e);
});
window.addEventListener('resize', () => {
  if (atEnd) scrollToEnd(); else moveThumb();
  if (STAGE) fitWord();
});

// ---------------------------------------------------------------- 本番画面の入力
let restoredId;
function restoreInput() {
  const input = $('input');
  if (restoredId === undefined) {     // 画面を開いた直後
    restoredId = state.restore ? state.restore.id : 0;
    if (!input.value) input.value = state.draft;
    return;
  }
  // 失敗した文を入力欄に戻す。変換中に書き換えると入力が壊れるので、確定を待つ
  if (state.restore && state.restore.id !== restoredId && !composing) {
    restoredId = state.restore.id;
    input.value = [state.restore.text, input.value].filter(Boolean).join(' ');
    pushDraft();
  }
}

let composing = false;
let pushDraft = () => {};

function setupStage() {
  const input = $('input');
  let seq = 0, timer = 0, dirty = false, sending = false;
  // 再読み込みしても前より大きくなるように、時刻を連番に使う
  const nextSeq = () => (seq = Math.max(seq + 1, Date.now()));

  pushDraft = () => {
    if (timer) { dirty = true; return; }
    request('/api/draft', { text: input.value, seq: nextSeq() }).catch(() => {});
    timer = setTimeout(() => {
      timer = 0;
      if (dirty) { dirty = false; pushDraft(); }
    }, DRAFT_MS);
  };

  async function send() {
    const text = input.value;
    if (!text.trim() || sending) return;
    if (state && state.ai_busy && text.trim() !== '/clear') return;   // 文字は残す
    sending = true;
    try {
      const res = await request('/api/send', { text, seq: nextSeq() });
      if (res.ok) {
        // 送信中に打ち足された分は残す
        input.value = input.value.startsWith(text) ? input.value.slice(text.length) : input.value;
        dirty = false;
        if (input.value) pushDraft();
      }
    } catch (e) {
      $('error').textContent = 'send failed';
    } finally {
      sending = false;
    }
  }

  input.addEventListener('compositionstart', () => { composing = true; });
  input.addEventListener('compositionend', () => { composing = false; });
  input.addEventListener('input', pushDraft);
  input.addEventListener('keydown', e => {
    if (e.key !== 'Enter') return;
    e.preventDefault();
    // 229 は Safari の変換確定の Enter（isComposing が false で届く）
    if (e.isComposing || e.keyCode === 229) return;
    send();
  });
  $('form').addEventListener('submit', e => { e.preventDefault(); send(); });

  // 本番中に入力欄のフォーカスを失わないようにする
  document.addEventListener('click', () => {
    if (!String(getSelection())) input.focus();
  });
  window.addEventListener('focus', () => input.focus());
  input.focus();

  const tick = () => { $('clock').textContent = new Date().toTimeString().slice(0, 8); };
  tick();
  setInterval(tick, 250);
}

// ---------------------------------------------------------------- 開始
(async () => {
  if (STAGE) setupStage();
  try {
    ui = await request('/api/ui');
    document.title = $('title').textContent = ui.text.title;
    $('t-chat').textContent = ui.text.chat;
    if (STAGE) {
      for (const k of ['system', 'word', 'cv']) $('t-' + k).textContent = ui.text[k];
      for (const k of ['offline', 'fallback']) $(k).textContent = ui.text[k];
    }
  } catch (e) { /* HTMLに書いてある初期値のまま続ける */ }
  poll();
})();
