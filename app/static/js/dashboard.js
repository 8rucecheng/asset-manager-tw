// 資產儀表板：折線圖類型（月份／年份）、起訖期間、核選項目；一張折線圖，主座標軸（左）＋副座標軸（右）。
// 項目＝金流紀錄的動態資訊卡片（各期加總，預設主軸）＋金流紀錄的各銀行帳戶累積餘額（同固定資訊卡片，各期期末，預設副軸）
//     ＋投資管理的動態資訊卡片（各期期末累積，預設副軸）。
import { store } from './store.js';
import {
  DASH_ITEMS, CARD_ITEMS, OUTFLOW_ITEMS, CURRENCIES, CURRENCY_INFO, BASE_CURRENCY, SETTINGS_REV,
  buildPeriods, dashboardSeries, bankDashItems, dataDateRange,
} from './calc.js';
import { LineChart } from './linechart.js';
import { $, $$, el, ym, fmt, loadPref, savePref, pinOnScroll } from './util.js';

const now = new Date();
const thisYear = now.getFullYear();
const DEFAULTS = {
  type: 'month',
  currency: BASE_CURRENCY, // 法幣單位
  monthFrom: ym(new Date(thisYear, now.getMonth() - 11, 1)),
  monthTo: ym(now),
  yearFrom: String(thisYear - 4),
  yearTo: String(thisYear),
  checked: DASH_ITEMS.map((it) => it.key),
  known: DASH_ITEMS.map((it) => it.key), // 看過的項目；「設定」頁新增（或改名）的類別不在裡面，第一次出現時預設勾選
  axis: {}, // 項目 key → 'left'／'right'（自己切換過的；沒有就用 DASH_ITEMS 的預設）
  itemsVersion: 3, // 項目調整過就重設勾選與座標軸，新項目預設勾選
};
const PRESETS = {
  month: [['6m', '近6個月'], ['12m', '近12個月'], ['ytd', '今年'], ['all', '全部']],
  year: [['5y', '近5年'], ['10y', '近10年'], ['all', '全部']],
};

let prefs;
let chart;
let items = []; // 目前可以勾選的折線項目（各銀行帳戶只有所選法幣單位的）；syncSettingsUI 更新
/** 項目畫在哪一個座標軸：自己切換過的優先，否則用預設（各期加總主軸、期末累積副軸） */
const axisOf = (it) => (prefs.axis[it.key] === 'left' || prefs.axis[it.key] === 'right' ? prefs.axis[it.key] : it.axis);

export function initDashboard() {
  prefs = loadPref('dashboard', DEFAULTS);
  if (!['month', 'year'].includes(prefs.type)) prefs.type = 'month';
  if (!Array.isArray(prefs.checked) || prefs.itemsVersion !== DEFAULTS.itemsVersion) {
    prefs.checked = DEFAULTS.checked;
    prefs.known = DEFAULTS.known;
    prefs.axis = {};
    prefs.itemsVersion = DEFAULTS.itemsVersion;
  }
  if (!Array.isArray(prefs.known)) prefs.known = DEFAULTS.known;
  if (!prefs.axis || typeof prefs.axis !== 'object') prefs.axis = {};

  // 法幣單位、核選項目的選項跟著「設定」頁變動（syncSettingsUI）
  $('#dash-currency').addEventListener('change', (e) => { prefs.currency = e.target.value; commit(); });
  $('.check-panel').addEventListener('change', (e) => {
    if (e.target.type !== 'checkbox') return;
    if (e.target.checked) prefs.checked = [...new Set([...prefs.checked, e.target.value])];
    else prefs.checked = prefs.checked.filter((k) => k !== e.target.value);
    commit();
  });
  // 每個項目後面的「主／副」：切換畫在主座標軸（左）或副座標軸（右）
  $('.check-panel').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-axis-for]');
    if (!btn) return;
    const it = items.find((x) => x.key === btn.dataset.axisFor);
    if (!it) return;
    prefs.axis[it.key] = axisOf(it) === 'right' ? 'left' : 'right';
    commit();
  });

  $('#dash-type').addEventListener('change', (e) => { prefs.type = e.target.value; commit(); });
  $('#dash-from-month').addEventListener('change', (e) => { if (e.target.value) { prefs.monthFrom = e.target.value; commit(); } });
  $('#dash-to-month').addEventListener('change', (e) => { if (e.target.value) { prefs.monthTo = e.target.value; commit(); } });
  $('#dash-from-year').addEventListener('change', (e) => { prefs.yearFrom = e.target.value; commit(); });
  $('#dash-to-year').addEventListener('change', (e) => { prefs.yearTo = e.target.value; commit(); });
  $('#dash-presets').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-preset]');
    if (!btn) return;
    applyPreset(btn.dataset.preset);
    commit();
  });

  chart = new LineChart($('#chart-main'), { height: 380 });
  pinOnScroll($('#dash-sticky')); // 查詢條件往下捲動時固定在主選單下方
}

function commit() {
  savePref('dashboard', prefs);
  renderDashboard();
}

let uiSignature = '';
/** 「設定」頁的幣別、收支類別、銀行帳戶，或法幣單位有變動時，重建法幣單位選單與核選項目；新出現的項目預設勾選 */
function syncSettingsUI() {
  if (!CURRENCIES.includes(prefs.currency)) prefs.currency = BASE_CURRENCY;
  const bankItems = bankDashItems(store.banks, prefs.currency);
  const signature = JSON.stringify([SETTINGS_REV, bankItems.map((it) => it.key), prefs.currency]);
  if (signature === uiSignature) return;
  uiSignature = signature;
  const inGroup = (group) => DASH_ITEMS.filter((it) => it.group === group);
  items = [...inGroup('flow'), ...bankItems, ...inGroup('invest')];
  $('#dash-currency').replaceChildren(...CURRENCIES.map((c) => el('option', { value: c, text: CURRENCY_INFO[c].label })));
  const fresh = items.map((it) => it.key).filter((k) => !prefs.known.includes(k));
  if (fresh.length) {
    prefs.checked = [...new Set([...prefs.checked, ...fresh])];
    prefs.known = [...prefs.known, ...fresh];
    savePref('dashboard', prefs);
  }
  $('#dash-group-bank').hidden = !bankItems.length; // 這個幣別沒有銀行帳戶
  for (const group of ['flow', 'bank', 'invest']) {
    $(`#dash-checks-${group}`).replaceChildren(...items.filter((it) => it.group === group).map((it) =>
      el('div', { class: 'check-item' },
        el('label', { class: 'check-chip' },
          el('input', { type: 'checkbox', value: it.key, checked: prefs.checked.includes(it.key) }),
          el('span', { style: { '--series': it.color } }, el('i', { class: 'key' }), it.label)),
        el('button', { type: 'button', class: 'axis-btn', 'data-axis-for': it.key }))));
  }
}

/** 「主／副」按鈕與項目色條（副軸是虛線，各銀行帳戶是點線）跟著目前的設定 */
function syncAxisButtons() {
  for (const btn of $$('[data-axis-for]', $('.check-panel'))) {
    const it = items.find((x) => x.key === btn.dataset.axisFor);
    if (!it) continue;
    const right = axisOf(it) === 'right';
    btn.textContent = right ? '副' : '主';
    btn.classList.toggle('right', right);
    btn.setAttribute('aria-label', `${it.label}：${right ? '副座標軸（右）' : '主座標軸（左）'}，按一下切換`);
    btn.title = `畫在${right ? `副座標軸（右，${it.dotted ? '點線' : '虛線'}）` : '主座標軸（左）'}；按一下改成${right ? '主座標軸' : '副座標軸'}`;
    btn.previousElementSibling.querySelector('span').classList.toggle(it.dotted ? 'dotted' : 'dashed', right);
  }
}

function dataYears() {
  const { min, max } = dataDateRange(store.bankRecords, store.investRecords);
  return {
    min: min ? Number(min.slice(0, 4)) : thisYear,
    max: Math.max(thisYear, max ? Number(max.slice(0, 4)) : thisYear),
    minMonth: min ? min.slice(0, 7) : ym(now),
    maxMonth: max && max.slice(0, 7) > ym(now) ? max.slice(0, 7) : ym(now),
  };
}

function presetValues(preset) {
  const d = dataYears();
  switch (preset) {
    case '6m': return { monthFrom: ym(new Date(thisYear, now.getMonth() - 5, 1)), monthTo: ym(now) };
    case '12m': return { monthFrom: ym(new Date(thisYear, now.getMonth() - 11, 1)), monthTo: ym(now) };
    case 'ytd': return { monthFrom: `${thisYear}-01`, monthTo: ym(now) };
    case '5y': return { yearFrom: String(thisYear - 4), yearTo: String(thisYear) };
    case '10y': return { yearFrom: String(thisYear - 9), yearTo: String(thisYear) };
    case 'all': return prefs.type === 'year'
      ? { yearFrom: String(d.min), yearTo: String(d.max) }
      : { monthFrom: d.minMonth, monthTo: d.maxMonth };
    default: return {};
  }
}
function applyPreset(preset) {
  Object.assign(prefs, presetValues(preset));
}
function activePreset() {
  for (const [key] of PRESETS[prefs.type]) {
    const v = presetValues(key);
    const match = prefs.type === 'year'
      ? v.yearFrom === prefs.yearFrom && v.yearTo === prefs.yearTo
      : v.monthFrom === prefs.monthFrom && v.monthTo === prefs.monthTo;
    if (match) return key;
  }
  return '';
}

function syncControls() {
  const isYear = prefs.type === 'year';
  $('#dash-type').value = prefs.type;
  $('#dash-from-label').textContent = isYear ? '起始年' : '起始月份';
  $('#dash-to-label').textContent = isYear ? '結束年' : '結束月份';
  $('#dash-from-month').hidden = isYear;
  $('#dash-to-month').hidden = isYear;
  $('#dash-from-year').hidden = !isYear;
  $('#dash-to-year').hidden = !isYear;

  const d = dataYears();
  const lo = Math.min(d.min, thisYear - 10, Number(prefs.yearFrom) || thisYear);
  const hi = Math.max(d.max, Number(prefs.yearTo) || thisYear);
  const years = [];
  for (let y = hi; y >= lo; y--) years.push(String(y));
  for (const id of ['#dash-from-year', '#dash-to-year']) {
    $(id).replaceChildren(...years.map((y) => el('option', { value: y, text: `${y}年` })));
  }
  $('#dash-from-year').value = prefs.yearFrom;
  $('#dash-to-year').value = prefs.yearTo;
  $('#dash-from-month').value = prefs.monthFrom;
  $('#dash-to-month').value = prefs.monthTo;

  const active = activePreset();
  $('#dash-presets').replaceChildren(...PRESETS[prefs.type].map(([key, label]) =>
    el('button', { type: 'button', 'data-preset': key, class: key === active ? 'active' : null, text: label })));
}

export function renderDashboard() {
  if (!chart) return;
  syncSettingsUI();
  syncAxisButtons();
  // 起訖顛倒時自動對調
  if (prefs.monthFrom > prefs.monthTo) [prefs.monthFrom, prefs.monthTo] = [prefs.monthTo, prefs.monthFrom];
  if (Number(prefs.yearFrom) > Number(prefs.yearTo)) [prefs.yearFrom, prefs.yearTo] = [prefs.yearTo, prefs.yearFrom];
  syncControls();

  const isYear = prefs.type === 'year';
  // 法幣單位：只計算該幣別的帳戶與交易，不做匯率換算
  const cur = prefs.currency;
  const curLabel = CURRENCY_INFO[cur].label;
  const periods = isYear ? buildPeriods('year', prefs.yearFrom, prefs.yearTo) : buildPeriods('month', prefs.monthFrom, prefs.monthTo);
  const data = dashboardSeries(prefs.type, periods, store, cur);
  const labels = periods.map((p) => p.label);
  const unit = isYear ? '年' : '月';
  $('#dash-currency').value = cur;

  const series = items.filter((it) => prefs.checked.includes(it.key))
    .map((it) => ({ key: it.key, name: it.label, color: it.color, values: data[it.key], axis: axisOf(it), dotted: it.dotted }));
  $('#dash-empty').hidden = series.length > 0;
  $('#chart-main-card').hidden = !series.length;
  $('#chart-main-card h2').textContent = `資產走勢（${curLabel}）`;
  const outflow = CARD_ITEMS.filter((it) => OUTFLOW_ITEMS.has(it.key)).map((it) => it.label);
  const dual = series.some((s) => s.axis === 'right') && series.some((s) => s.axis !== 'right');
  $('#chart-main-sub').textContent = `只算${curLabel}的帳戶與交易。金流紀錄的項目是每${unit}加總`
    + (outflow.length ? `（${outflow.join('、')}以支出金額正值呈現，其餘為淨額）` : '')
    + `；各銀行帳戶累積餘額是每${unit}期末的餘額（同金流紀錄固定資訊卡片）`
    + `；投資管理的項目是每${unit}期末的累積值（同投資管理動態資訊卡片，迄日＝該${unit}最後一天）。`
    + (dual ? '虛線與點線畫在右邊的副座標軸。' : '');
  chart.format = (v) => fmt(v, cur);
  if (series.length) chart.setData({ labels, series });
}
