// 異動紀錄（設定頁「異動紀錄」頁籤）：每次新增、修改、刪除的改前與改後內容，新到舊；可以復原。
// 一次操作一列；AI 一次寫入的多筆收成一列，展開看每一筆，可以整批復原，也可以只復原其中一筆。
// 紀錄由伺服器記在資料庫（app/changes.py）；undoChange 也給刪除後提示訊息上的「復原」用。
import { api } from './api.js';
import { reload } from './store.js';
import { $, el, fmt, toast, confirmDialog, renderPager } from './util.js';

const PAGE = 50;
const state = { q: '', source: '', date_from: '', date_to: '', page: 1 };
let loading = 0; // 只採用最後一次查詢的結果

/** 復原一次操作（key：只復原其中一項）；之後又改過時先問。復原後重新載入全部資料 */
export async function undoChange(batch, key = '') {
  try {
    let r = await api.undoChange(batch, { key });
    if (!r.ok) {
      const ok = await confirmDialog({
        title: '之後又改過', okText: '復原',
        message: '下面的內容在那之後又改過；復原後，後來的修改會不見。確定要復原嗎？',
        details: r.conflicts.map((c) => [c.title, c.changed]),
      });
      if (!ok) return;
      r = await api.undoChange(batch, { key, force: true });
    }
    await reload();
    toast('已復原');
  } catch (err) {
    toast(err.message, 'error');
  }
}

/** 刪除後的提示：「已刪除紀錄　復原」（change＝伺服器回傳的異動編號） */
export const toastDeleted = (message, change) => toast(message, 'ok',
  change ? { text: '復原', onClick: () => undoChange(change) } : null);

const visible = () => !$('#page-settings').hidden && !$('#set-zone-changes').hidden;

export function initChanges() {
  let timer;
  const bind = (id, key, wait = 0) => $(id).addEventListener('input', (e) => {
    state[key] = e.target.value.trim();
    state.page = 1;
    clearTimeout(timer);
    timer = setTimeout(renderChanges, wait);
  });
  bind('#chg-source', 'source');
  bind('#chg-from', 'date_from');
  bind('#chg-to', 'date_to');
  bind('#chg-q', 'q', 250);
}

/** 頁籤顯示時才查；切到這個頁籤、資料有變動時都會呼叫 */
export async function renderChanges() {
  if (!visible()) return;
  const mine = ++loading;
  const { page, ...filter } = state;
  const box = $('#chg-list');
  try {
    const r = await api.changes({ ...filter, limit: PAGE, offset: (page - 1) * PAGE });
    if (mine !== loading) return;
    if (!r.ops.length && page > 1) { state.page = 1; renderChanges(); return; }
    $('#chg-since').textContent = `從 ${r.since.slice(0, 10)} 開始記錄，更早的異動沒有紀錄。`;
    box.replaceChildren(...(r.ops.length ? days(r.ops) : [el('p', {
      class: 'set-empty', text: Object.values(filter).some(Boolean) ? '沒有符合條件的異動紀錄。' : '還沒有異動紀錄。之後新增、修改、刪除的內容都會列在這裡。',
    })]));
    renderPager($('#chg-pager'), { page, pageSize: PAGE, total: r.total, onPage: (p) => { state.page = p; renderChanges(); } });
  } catch (err) {
    if (mine === loading) box.replaceChildren(el('p', { class: 'set-empty', text: err.message }));
  }
}

/** 依日期分段 */
function days(ops) {
  const out = [];
  for (const op of ops) {
    const day = op.at.slice(0, 10);
    if (out.at(-1)?.dataset.day !== day) {
      out.push(el('section', { class: 'chg-day', 'data-day': day }, el('h3', { text: day }), el('ul', { class: 'chg-ops' })));
    }
    out.at(-1).lastChild.append(opRow(op));
  }
  return out;
}

const ACT_CLASS = { 新增: 'add', 修改: 'edit', 刪除: 'del' };
const actBadge = (action) => el('span', { class: `chg-act ${ACT_CLASS[action] || ''}`, text: action });

/** 右邊的「復原」；已經復原的只標示 */
function undoCell(op, item, label) {
  if (item ? item.undone : op.undone) return el('span', { class: 'chg-undone', text: '已復原' });
  if (!op.can_undo) return null;
  return el('button', { type: 'button', class: 'btn link sm', text: label, onclick: () => undoChange(op.batch, item?.key) });
}

function itemBody(item) {
  return el('div', { class: 'chg-item' },
    el('div', { class: 'chg-title' }, actBadge(item.action), item.label ? el('span', { class: 'chg-kind', text: item.label }) : null,
      el('span', { text: item.title })),
    ...item.fields.map((f) => el('div', { class: 'chg-field' }, el('span', { class: 'chg-label', text: f.label }),
      f.text != null ? el('span', { text: f.text })
        : el('span', {}, el('del', { text: f.before }), ' → ', el('ins', { text: f.after })))));
}

/** 一批多筆的標題，例如「新增 3 筆金流紀錄、1 筆投資紀錄」 */
function batchTitle(items) {
  const counts = new Map();
  for (const it of items) {
    const by = counts.get(it.action) || counts.set(it.action, new Map()).get(it.action);
    by.set(it.label, (by.get(it.label) || 0) + 1);
  }
  return [...counts].map(([action, by]) => [actBadge(action),
    el('span', { text: [...by].map(([label, n]) => `${fmt(n)} 筆${label}`).join('、') })]).flat();
}

function opRow(op) {
  const many = op.items.length > 1;
  return el('li', { class: 'chg-op' + (op.undone ? ' undone' : '') },
    el('time', { text: op.at.slice(11, 16), title: op.at }),
    el('span', { class: 'cur-badge chg-source' + (op.source === 'AI' ? ' ai' : ''), text: op.source }),
    el('div', { class: 'chg-main' },
      op.undo ? el('div', { class: 'chg-undo-note', text: '復原之前的異動：' }) : null,
      many
        ? el('details', {}, el('summary', {}, ...batchTitle(op.items)),
          el('ul', { class: 'chg-items' }, ...op.items.map((it) => el('li', { class: it.undone ? 'undone' : null },
            itemBody(it), undoCell(op, it, '復原')))))
        : itemBody(op.items[0])),
    undoCell(op, null, many ? '整批復原' : '復原') || el('span'));
}
