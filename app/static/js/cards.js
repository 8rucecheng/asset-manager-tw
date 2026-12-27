// 右側資訊欄的區塊與資訊卡片，以及金額前的小字幣別符號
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
 * 右側資訊欄的一張資訊卡片：一列，左邊名稱、右邊金額；筆數、組成等細節放在滑鼠提示（title）。
 * amounts：每個元素一行（Node、字串或它們的陣列），通常一個幣別一行；空陣列顯示淡化的 0。
 * 傳入 onClick 時整張卡是按鈕（切換查詢條件）。
 */
export function infoCard({ label, dot, badge, amounts, title, active = false, onClick }) {
  const body = [
    el('span', { class: 'ic-name' }, dot ? el('span', { class: 'dot', style: { background: dot } }) : null,
      el('span', { class: 'ic-label', text: label }), badge ? el('span', { class: 'mini-badge', text: badge }) : null),
    el('span', { class: 'ic-amounts' }, ...(amounts.length ? amounts : ['0']).map((a) => el('span', { class: 'ic-amount' }, ...[a].flat()))),
  ];
  const cls = 'info-card' + (active ? ' active' : '') + (amounts.length ? '' : ' empty');
  if (!onClick) return el('div', { class: cls, title: title || null }, ...body);
  const card = el('button', { type: 'button', class: cls, 'aria-pressed': String(active), title: title || null }, ...body);
  card.addEventListener('click', onClick);
  return card;
}

/** 只列有資料的幣別，一個幣別一行：NT$ +61,719 */
export const amountLines = (sums, render = (s, cur) => money(s.sum, cur, { signed: true })) =>
  CURRENCIES.filter((cur) => sums[cur].count > 0).map((cur) => render(sums[cur], cur));

/**
 * 右側資訊欄的一個區塊：標題＋右邊小字說明（算的範圍），裡面分組列卡片。
 * groups：[{ label, total, cards }]，label、total（同一行靠右的合計）可以不給。日後要增加資訊，就多加一個區塊。
 */
export function infoSection({ title, note, tip, groups }) {
  return el('section', { class: 'info-section', 'aria-label': title },
    el('header', { class: 'info-head', title: tip || null }, el('h2', { text: title }), note ? el('span', { class: 'info-note', text: note }) : null),
    ...groups.map(({ label, total, cards }) => el('div', { class: 'info-group' },
      label ? el('div', { class: 'info-group-head' }, el('span', { text: label }),
        total ? el('span', { class: 'info-total' }, '合計 ', el('strong', {}, ...total)) : null) : null,
      el('div', { class: 'info-cards' }, ...cards))));
}

/** 結果摘要列中依幣別分開的金額：NT$ +61,719 · US$ +210.34（只列出有資料的幣別） */
export function inlineByCurrency(sums, render = (sum, cur) => money(sum, cur, { signed: true })) {
  const parts = CURRENCIES.filter((c) => sums[c].count > 0);
  if (!parts.length) return [el('strong', { text: '0' })];
  return parts.flatMap((cur, i) => [i ? ' · ' : null, el('strong', {}, ...[render(sums[cur].sum, cur)].flat())]).filter(Boolean);
}
