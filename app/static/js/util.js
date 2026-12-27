// 共用小工具：DOM、數字/日期格式、對話框、提示訊息
export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

/** 建立元素；文字一律走 textContent，不拼 innerHTML。 */
export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value == null || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key === 'style' && typeof value === 'object') {
      for (const [prop, v] of Object.entries(value)) {
        if (prop.startsWith('--')) node.style.setProperty(prop, v);
        else node.style[prop] = v;
      }
    }
    else if (key === 'dataset') Object.assign(node.dataset, value);
    else if (key.startsWith('on') && typeof value === 'function') node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? '' : value);
  }
  for (const child of children.flat()) {
    if (child == null || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

const SVGNS = 'http://www.w3.org/2000/svg';
export function svg(tag, attrs = {}) {
  const node = document.createElementNS(SVGNS, tag);
  for (const [key, value] of Object.entries(attrs)) if (value != null) node.setAttribute(key, value);
  return node;
}

const ICONS = {
  edit: 'M13.5 3.5l3 3L7 16H4v-3z M11.5 5.5l3 3',
  trash: 'M4 6h12 M8 6V4h4v2 M6 6l1 10h6l1-10',
  plus: 'M10 4v12 M4 10h12',
  left: 'M12 5l-5 5 5 5',
  right: 'M8 5l5 5-5 5',
  down: 'M5 8l5 5 5-5',
  up: 'M5 12l5-5 5 5',
};
export function icon(name) {
  const s = svg('svg', { viewBox: '0 0 20 20', 'aria-hidden': 'true' });
  s.append(svg('path', { d: ICONS[name] }));
  return s;
}

// ---------------------------------------------------------------- numbers
export const round2 = (n) => {
  const v = Math.round((Number(n) || 0) * 100) / 100;
  return Object.is(v, -0) ? 0 : v;
};
const nf = new Intl.NumberFormat('zh-TW', { maximumFractionDigits: 2 });
const nfCents = new Intl.NumberFormat('zh-TW', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
/** 固定顯示兩位小數的幣別（「設定」頁幣別的小數位數＝2，例如美金；由 calc.js 的 applySettings 設定） */
let centsCurrencies = new Set(['USD']);
export function setCentsCurrencies(codes) { centsCurrencies = new Set(codes); }
const numberFormat = (currency) => (centsCurrencies.has(currency) ? nfCents : nf);
/** 一般數字：1,234.5；固定兩位小數的幣別（例如美金）：1,234.50 */
export const fmt = (n, currency) => numberFormat(currency).format(round2(n));
/** 帶正負號：+1,234 / -1,234 / 0 */
export function fmtSigned(n, currency) {
  const v = round2(n);
  const f = numberFormat(currency);
  if (v > 0) return '+' + f.format(v);
  if (v < 0) return '-' + f.format(-v);
  return f.format(0);
}
/** 損益：回傳 { text, cls, icon }，台股慣例紅漲綠跌，並附 ▲▼ 不只靠顏色 */
export function pnlParts(n, currency) {
  const v = round2(n);
  const f = numberFormat(currency);
  if (v > 0) return { text: '+' + f.format(v), cls: 'trend-up', icon: '▲' };
  if (v < 0) return { text: '-' + f.format(-v), cls: 'trend-down', icon: '▼' };
  return { text: f.format(0), cls: '', icon: '' };
}
export function pnlNode(n, tag = 'span', currency) {
  const p = pnlParts(n, currency);
  const node = el(tag, { class: p.cls });
  if (p.icon) node.append(el('span', { class: 'trend-icon', 'aria-hidden': 'true', text: p.icon }));
  node.append(p.text);
  return node;
}
/** 解析輸入框數字，空白回傳 null */
export function parseNum(value) {
  if (value == null || String(value).trim() === '') return null;
  const n = Number(String(value).replace(/,/g, ''));
  return Number.isFinite(n) ? n : NaN;
}

// ---------------------------------------------------------------- dates
const pad = (n) => String(n).padStart(2, '0');
export const ymd = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
export const ym = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}`;
export const todayStr = () => ymd(new Date());
export function daysBetween(fromStr, toStr) {
  const a = new Date(fromStr + 'T00:00:00');
  const b = new Date(toStr + 'T00:00:00');
  return Math.round((b - a) / 86400000);
}
/** 查詢列的快速期間 */
export function presetRange(preset) {
  const now = new Date();
  const y = now.getFullYear();
  const m = now.getMonth();
  const monthEnd = ymd(new Date(y, m + 1, 0));
  switch (preset) {
    case 'month': return { from: ymd(new Date(y, m, 1)), to: monthEnd };
    case 'year': return { from: `${y}-01-01`, to: `${y}-12-31` };
    case '12m': return { from: ymd(new Date(y, m - 11, 1)), to: monthEnd };
    default: return { from: '', to: '' };
  }
}
export function matchPreset(from, to) {
  for (const p of ['month', 'year', '12m', 'all']) {
    const r = presetRange(p);
    if (r.from === from && r.to === to) return p;
  }
  return '';
}

// ---------------------------------------------------------------- feedback
let toastTimer;
/** 提示訊息；action（{ text, onClick }）是訊息後面的按鈕，例如刪除後的「復原」（顯示久一點） */
export function toast(message, type = 'ok', action = null) {
  const node = $('#toast');
  node.replaceChildren(message);
  if (action) {
    node.append(el('button', { type: 'button', text: action.text, onclick: () => { node.hidden = true; action.onClick(); } }));
  }
  node.className = 'toast' + (type === 'error' ? ' error' : '');
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { node.hidden = true; }, action ? 8000 : type === 'error' ? 4200 : 2200);
}

/** 確認對話框，details 為 [[標籤, 值], ...] */
export function confirmDialog({ title = '確認刪除', message, details = [], okText = '刪除' }) {
  const dlg = $('#dlg-confirm');
  $('#dlg-confirm-title').textContent = title;
  $('#dlg-confirm-msg').textContent = message;
  $('#dlg-confirm-ok').textContent = okText;
  const box = $('#dlg-confirm-detail');
  box.replaceChildren(...details.map(([k, v]) => el('div', {}, el('span', { text: k }), el('span', { text: v }))));
  return new Promise((resolve) => {
    const onClick = (e) => {
      const btn = e.target.closest('[data-answer]');
      if (!btn) return;
      dlg.close(btn.dataset.answer);
    };
    const onClose = () => {
      dlg.removeEventListener('click', onClick);
      resolve(dlg.returnValue === 'yes');
    };
    dlg.returnValue = '';
    dlg.addEventListener('click', onClick);
    dlg.addEventListener('close', onClose, { once: true });
    dlg.showModal();
    $('[data-answer="no"]', dlg).focus();
  });
}

/** 對話框共用：[data-close] 關閉、點背景關閉 */
export function wireDialog(dlg) {
  dlg.addEventListener('click', (e) => {
    if (e.target.closest('[data-close]')) dlg.close();
    else if (e.target === dlg) {
      const r = dlg.getBoundingClientRect();
      const inside = e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom;
      if (!inside) dlg.close();
    }
  });
}

/**
 * 往下捲動時固定在上方的區塊（CSS 的 .sticky-tools 負責固定）：
 * 固定後加上 is-stuck（顯示陰影）；給 heightVar 時，把區塊高度寫進該 CSS 變數（讓表格欄位標題接在下面）。
 */
export function pinOnScroll(block, heightVar) {
  // 頂部主選單的高度（style.css 的 --topbar-h）：固定在它的下方
  const TOPBAR = parseInt(getComputedStyle(document.documentElement).getPropertyValue('--topbar-h'), 10) || 0;
  if (heightVar) {
    const setHeight = () => document.documentElement.style.setProperty(heightVar, `${block.offsetHeight}px`);
    new ResizeObserver(setHeight).observe(block);
  }
  const sentinel = el('div', { class: 'sticky-sentinel', 'aria-hidden': 'true' });
  block.before(sentinel);
  new IntersectionObserver(([entry]) => {
    block.classList.toggle('is-stuck', !entry.isIntersecting && entry.boundingClientRect.top < TOPBAR);
  }, { rootMargin: `-${TOPBAR}px 0px 0px` }).observe(sentinel);
}

// ---------------------------------------------------------------- 下拉選單最後的「＋ 新增…」
export const ADD_OPTION = '__add__';
export const addOptionEl = (text) => el('option', { value: ADD_OPTION, text, class: 'add-option' });

/**
 * 選單選到「＋ 新增…」時：選單維持原本的選擇，改打開 open(done) 的新增視窗；
 * 新增完成後呼叫 done(value)：用 options()（若有）重建選項、選取新項目，並觸發 change。
 * 要在其他 change 監聽之前呼叫（選到「＋ 新增…」時不讓其他監聽看到這個值）。
 */
export function enableAddOption(select, { open, options }) {
  // 記住打開選單前的選擇（選到「＋ 新增…」時改回它）；焦點、滑鼠、鍵盤任一個先發生都記
  let prev = select.value;
  const remember = () => { if (select.value !== ADD_OPTION) prev = select.value; };
  for (const type of ['focus', 'pointerdown', 'keydown']) select.addEventListener(type, remember);
  select.addEventListener('change', (e) => {
    if (select.value !== ADD_OPTION) { prev = select.value; return; }
    e.stopImmediatePropagation();
    select.value = prev;
    open((value) => {
      if (options) select.replaceChildren(...options());
      select.value = String(value);
      prev = select.value;
      select.dispatchEvent(new Event('change', { bubbles: true }));
    });
  });
}

export function showFormError(form, message) {
  const box = form.querySelector('.form-error') || form.closest('dialog')?.querySelector('.form-error');
  if (!box) return;
  box.textContent = message || '';
  box.hidden = !message;
}

// ---------------------------------------------------------------- storage (僅作個人偏好，失敗不影響功能)
export function loadPref(key, fallback) {
  try {
    const raw = localStorage.getItem('ledger:' + key);
    return raw ? { ...fallback, ...JSON.parse(raw) } : fallback;
  } catch { return fallback; }
}
export function savePref(key, value) {
  try { localStorage.setItem('ledger:' + key, JSON.stringify(value)); } catch { /* ignore */ }
}

// ---------------------------------------------------------------- table helpers
export function renderPager(container, { page, pageSize, total, onPage }) {
  container.replaceChildren();
  if (total <= pageSize) return;
  const pages = Math.ceil(total / pageSize);
  const start = (page - 1) * pageSize + 1;
  const end = Math.min(total, page * pageSize);
  const prev = el('button', { type: 'button', class: 'icon-btn', 'aria-label': '上一頁', disabled: page <= 1 }, icon('left'));
  const next = el('button', { type: 'button', class: 'icon-btn', 'aria-label': '下一頁', disabled: page >= pages }, icon('right'));
  prev.addEventListener('click', () => onPage(page - 1));
  next.addEventListener('click', () => onPage(page + 1));
  container.append(
    el('span', { text: `第 ${fmt(start)}–${fmt(end)} 筆，共 ${fmt(total)} 筆` }),
    el('div', { class: 'pager-nav' }, prev, el('span', { class: 'page-ind', text: `${page} / ${pages}` }), next),
  );
}

export function updateSortHeaders(table, sort) {
  for (const th of $$('th[data-sort]', table)) {
    let ind = th.querySelector('.sort-ind');
    if (!ind) { ind = el('span', { class: 'sort-ind', 'aria-hidden': 'true' }); th.append(ind); }
    const active = th.dataset.sort === sort.key;
    ind.textContent = active ? (sort.dir === 'asc' ? '↑' : '↓') : '';
    th.setAttribute('aria-sort', active ? (sort.dir === 'asc' ? 'ascending' : 'descending') : 'none');
  }
}
