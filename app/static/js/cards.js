// 依幣別拆成三列（台幣／美金／日圓）的資訊卡，以及金額前的小字幣別符號
import { CURRENCIES, CURRENCY_INFO } from './calc.js';
import { el, fmt, fmtSigned } from './util.js';

/** 金額前加上小字幣別符號：NT$ 1,234 */
export function money(n, currency, { signed = false } = {}) {
  return [
    el('span', { class: 'unit', text: CURRENCY_INFO[currency].symbol }),
    signed ? fmtSigned(n, currency) : fmt(n, currency),
  ];
}

/**
 * 三幣別資訊卡。
 * lines(currency) 回傳 { value: Node|string, note?: string, empty?: boolean }，
 * empty 的列會淡化顯示（該幣別沒有資料）。
 * 傳入 onClick 時整張卡是按鈕（可切換篩選）。
 * compact：精簡版，不顯示筆數欄與註腳，改放在滑鼠提示裡。
 */
export function splitCard({ label, dot, lines, foot, onClick, active = false, title, compact = false }) {
  const tips = [];
  const body = [
    el('div', { class: 'card-label' }, dot ? el('span', { class: 'dot', style: { background: dot } }) : null, label),
    el('div', { class: 'cur-lines' }, ...CURRENCIES.map((cur) => {
      const line = lines(cur);
      const value = line.value instanceof Node ? line.value : document.createTextNode(String(line.value));
      if (compact && line.note) tips.push(`${CURRENCY_INFO[cur].label} ${line.note}`);
      return el('div', { class: 'cur-line' + (line.empty ? ' empty' : '') },
        el('span', { class: 'cur', text: CURRENCY_INFO[cur].label }),
        el('span', { class: 'val' }, value),
        compact ? null : el('span', { class: 'note', text: line.note || '' }));
    })),
    foot && !compact ? el('div', { class: 'card-sub', text: foot }) : null,
  ];
  const tooltip = [title, compact ? foot : null, tips.length ? tips.join('、') : null].filter(Boolean).join('\n');
  const cls = 'card split' + (compact ? ' compact' : '');
  if (!onClick) return el('div', { class: cls, title: tooltip || null }, ...body);
  const card = el('button', { type: 'button', class: cls + (active ? ' active' : ''), 'aria-pressed': String(active), title: tooltip || null }, ...body);
  card.addEventListener('click', onClick);
  return card;
}

/** 結果摘要列中依幣別分開的金額：NT$ +61,719 · US$ +210.34（只列出有資料的幣別） */
export function inlineByCurrency(sums, render = (sum, cur) => money(sum, cur, { signed: true })) {
  const parts = CURRENCIES.filter((c) => sums[c].count > 0);
  if (!parts.length) return [el('strong', { text: '0' })];
  return parts.flatMap((cur, i) => [i ? ' · ' : null, el('strong', {}, ...[render(sums[cur].sum, cur)].flat())]).filter(Boolean);
}
