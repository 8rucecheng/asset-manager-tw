// 投資管理（原「股票交易」重做）：投資標的的數量增減紀錄。功能同「金流紀錄」：查詢、新增、編輯、刪除，
// 上方是動態資訊卡片（累積投資股票預備金、累積股票／基金損益，從最早累積到查詢條件的迄日；見 calc.js 的 investCards）。
// 金額記在金流紀錄（投資帳戶綁的銀行帳戶），這裡只記數量：正＝增加、負＝減少。
// 投資帳戶、投資增減類別、投資標的在「設定」頁的「投資」區管理；表單選單最後的「＋ 新增…」打開同一個新增視窗。
// 對應的金流紀錄（關聯金流、算損益用）：依投資增減類別在設定頁的「對應的金流紀錄」，列出那些收支類別的金流紀錄
// （投資帳戶有綁銀行帳戶時只列該帳戶的；已被其他投資紀錄選過的不列）勾選；一筆金流紀錄只能對應一筆投資紀錄。
import { api } from './api.js';
import { store, reload } from './store.js';
import {
  TARGET_KINDS, TARGET_KIND_LABEL, CURRENCIES, CURRENCY_INFO, CATEGORY_DEFAULT_SIGN, byDateDesc, filterInvestRecords, quantityUnit,
  currencyOf, holdingPositions, positionSideLabel, positionCost, investCards, INVEST_CARD_ZONES, INVEST_MAJORS, majorKeyOf,
} from './calc.js';
import {
  $, $$, el, icon, fmt, fmtSigned, pnlNode, parseNum, todayStr, presetRange, matchPreset,
  toast, wireDialog, showFormError, renderPager, updateSortHeaders, pinOnScroll,
  enableAddOption, addOptionEl,
} from './util.js';
import { openInvestAccountForm, openInvestCategoryForm, openTargetForm, cashCategoryNames } from './settings.js';
import { openBankRecordForm } from './bank.js';
import { MultiSelect } from './multiselect.js';
import { splitCard } from './cards.js';
import { toastDeleted } from './changes.js';

const PAGE_SIZE = 50;
const KIND_KEYS = TARGET_KINDS.map((k) => k.key);
// 類型、投資增減類別、投資帳戶、投資標的（id 字串）都是多選陣列，空陣列＝全部；
// holding：範圍是「持倉明細」（改列一列一個持倉的彙總表；其他條件篩的是持倉裡的紀錄，見 renderInvestResults）
const emptyFilter = (kind = []) => ({ holding: false, kind, from: '', to: '', category: [], account: [], target: [], q: '' });

const state = {
  filter: emptyFilter(),
  sort: { key: 'date', dir: 'desc' },
  page: 1,
};
// 連續輸入時沿用上一筆的日期／投資帳戶／類別
const memory = { date: '', accountId: null, categoryId: null };
let editing = null;
// 表單裡勾選的對應金流紀錄（id）；搜尋字
let cashSelected = new Set();
let cashQuery = '';

let form, F, dlg, filterForm, catSelect, accSelect, targetSelect;

const accountById = (id) => store.investAccounts.find((a) => a.id === Number(id));
const categoryById = (id) => store.investCategories.find((c) => c.id === Number(id));
const targetById = (id) => store.targets.find((t) => t.id === Number(id));
const kindOf = (t) => t?.kind || 'stock';
/** 類型條件是否包含這個類型（沒選＝全部） */
const inKinds = (kind) => !state.filter.kind.length || state.filter.kind.includes(kind);
/** 依固定順序整理類型；全部都選等於全部 */
const normaliseKinds = (list) => {
  const out = KIND_KEYS.filter((k) => list.includes(k));
  return out.length === KIND_KEYS.length ? [] : out;
};
// 數量：股數多半是整數，基金單位數可能有小數（最多 4 位）
const nfQty = new Intl.NumberFormat('zh-TW', { maximumFractionDigits: 4 });
const fmtQty = (n) => nfQty.format(n);
const fmtSignedQty = (n) => (n > 0 ? '+' : n < 0 ? '-' : '') + nfQty.format(Math.abs(n));
const sortedTargets = () => [...store.targets].sort((a, b) => a.name.localeCompare(b.name, 'zh-Hant'));
const targetLabel = (t) => (t.code ? `${t.name}（${t.code}）` : t.name);
// 金流紀錄 id → 紀錄（store 重新載入後重建）
let bankMapSource = null;
let bankMap = new Map();
function bankRecordMap() {
  if (bankMapSource !== store.bankRecords) {
    bankMapSource = store.bankRecords;
    bankMap = new Map(store.bankRecords.map((r) => [r.id, r]));
  }
  return bankMap;
}
const cashRecordsOf = (r) => (r.cash_ids || []).map((id) => bankRecordMap().get(id)).filter(Boolean);
// 全部持倉（store 重新載入後重算）；positions＝目前查詢條件下列出的持倉
let positionsSource = null;
let allPositions = [];
function currentPositions() {
  if (positionsSource !== store.investRecords) {
    positionsSource = store.investRecords;
    allPositions = holdingPositions(store.investRecords);
  }
  return allPositions;
}
let positions = [];
let holdingSort = 'desc'; // 持倉明細依最後交易日期排序
/** 金額依幣別加總：「+1,234、-US$5」 */
function cashTotalText(list) {
  const sums = new Map();
  for (const c of list) sums.set(currencyOf(c), (sums.get(currencyOf(c)) || 0) + c.amount);
  return [...sums].map(([cur, n]) => `${fmtSigned(n, cur)}${sums.size > 1 || cur !== 'TWD' ? ` ${CURRENCY_INFO[cur]?.label || cur}` : ''}`).join('、');
}
const amountClass = (n) => (n > 0 ? 'amt-pos' : n < 0 ? 'amt-neg' : '');

export function initInvest() {
  dlg = $('#dlg-invest-record');
  form = $('#form-invest-record');
  F = form.elements;
  filterForm = $('#invest-filter');
  wireDialog(dlg);

  // ---- 範圍：全部紀錄／持倉明細
  $('#invest-view').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-holding]');
    if (!btn) return;
    state.filter.holding = btn.dataset.holding === '1';
    applyFilterChange();
  });

  // ---- 類型（可多選）：按類型切換勾選，按「全部」清除
  $('#invest-kind').replaceChildren(...['', ...KIND_KEYS].map((k) =>
    el('button', {
      type: 'button', 'data-kind': k, 'aria-pressed': 'false', text: k ? TARGET_KIND_LABEL[k] : '全部',
      title: k ? `${TARGET_KIND_LABEL[k]}（可多選，再按一次取消）` : '不限類型',
    })));
  $('#invest-kind').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-kind]');
    if (btn) toggleKind(btn.dataset.kind);
  });

  // ---- 查詢列：投資增減類別、投資帳戶、投資標的為多選下拉
  const onPick = (key) => (values) => {
    state.filter[key] = values;
    state.page = 1;
    renderInvestResults();
  };
  catSelect = new MultiSelect($('#invest-cat-ms'), { labelId: 'invest-f-cat-label', allText: '全部類別', unit: '項', onChange: onPick('category') });
  accSelect = new MultiSelect($('#invest-acc-ms'), { labelId: 'invest-f-acc-label', allText: '全部帳戶', unit: '個', onChange: onPick('account') });
  targetSelect = new MultiSelect($('#invest-target-ms'), {
    labelId: 'invest-f-target-label', allText: '全部標的', unit: '個', groupSelect: true, columns: 2, onChange: onPick('target'),
  });
  filterForm.addEventListener('input', (e) => {
    const { name, value } = e.target;
    if (!(name in state.filter)) return;
    state.filter[name] = value;
    state.page = 1;
    renderInvestResults();
  });
  filterForm.addEventListener('submit', (e) => e.preventDefault());
  filterForm.addEventListener('click', (e) => {
    const preset = e.target.closest('[data-preset]');
    if (preset) {
      Object.assign(state.filter, presetRange(preset.dataset.preset));
      applyFilterChange();
    }
    if (e.target.closest('[data-action="reset"]')) {
      state.filter = emptyFilter(); // 全部清掉（含類型）
      applyFilterChange();
    }
  });

  // ---- 排序
  $('#invest-holding-table thead').addEventListener('click', (e) => {
    if (!e.target.closest('th[data-sort]')) return;
    holdingSort = holdingSort === 'desc' ? 'asc' : 'desc';
    renderHoldingTable();
  });
  $('#invest-table thead').addEventListener('click', (e) => {
    const th = e.target.closest('th[data-sort]');
    if (!th) return;
    const key = th.dataset.sort;
    state.sort = { key, dir: state.sort.key === key && state.sort.dir === 'desc' ? 'asc' : 'desc' };
    renderTable();
  });

  // ---- 表單：選單最後的「＋ 新增…」打開「設定」頁的新增視窗，存檔後選好新項目（要比下面的 change 監聽先加）
  $('#invest-add').addEventListener('click', () => openForm(null));
  enableAddOption(F.account_id, {
    open: (done) => openInvestAccountForm(null, { onSaved: (a) => done(a.id) }),
    options: accountOptions,
  });
  enableAddOption(F.target_id, {
    open: (done) => openTargetForm(null, { onSaved: (t) => done(t.id) }),
    options: targetOptions,
  });
  $('#invest-cat-chips').addEventListener('change', () => applyCategorySign(0));
  $('#invest-cat-chips').addEventListener('click', (e) => {
    if (!e.target.closest('[data-add-category]')) return;
    openInvestCategoryForm(null, {
      onSaved: (cat) => { setCategory(cat.id); applyCategorySign(0, cat.sign); pruneCash(); renderCashPicker(); },
    });
  });
  F.target_id.addEventListener('change', updateQuantityHint);
  F.quantity.addEventListener('input', updateQuantityHint);
  F.quantity.addEventListener('change', normaliseQuantity);
  form.addEventListener('change', (e) => { if (e.target.name === 'sign') updateQuantityHint(); });
  form.addEventListener('submit', onSubmit);

  // ---- 對應的金流紀錄：換類別時拿掉不在新類別對應範圍的勾選（原本就對應好的保留）；換帳戶／標的／日期時重排
  $('#invest-cat-chips').addEventListener('change', () => { pruneCash(); renderCashPicker(); });
  for (const name of ['account_id', 'target_id', 'date']) F[name].addEventListener('change', renderCashPicker);
  $('#invest-cash-list').addEventListener('change', (e) => {
    const id = Number(e.target.value);
    if (e.target.checked) cashSelected.add(id);
    else cashSelected.delete(id);
    e.target.closest('.cash-opt')?.classList.toggle('on', e.target.checked);
    updateCashSum();
  });
  const q = $('#invest-cash-q');
  q.addEventListener('input', () => { cashQuery = q.value; renderCashPicker(); });
  q.addEventListener('keydown', (e) => { if (e.key === 'Enter') e.preventDefault(); }); // 不要送出表單
  $('#invest-cash-add').addEventListener('click', addCashRecord);

  syncChoices();
  // 查詢區塊往下捲動時固定在上方；高度給列表欄位標題接在下面
  pinOnScroll($('#invest-sticky'), '--invest-sticky-h');
}

function applyFilterChange() {
  state.page = 1;
  renderInvest();
}

function toggleKind(kind) {
  const list = state.filter.kind;
  if (!kind) {
    if (!list.length) return;
    state.filter.kind = [];
  } else {
    state.filter.kind = normaliseKinds(list.includes(kind) ? list.filter((k) => k !== kind) : [...list, kind]);
  }
  // 投資標的只保留所選類型的標的
  state.filter.target = state.filter.target.filter((id) => inKinds(kindOf(targetById(id))));
  applyFilterChange();
}

// ================================================================ render
export function renderInvest() {
  syncChoices();
  syncFilterForm();
  renderInvestResults();
  if (dlg.open) renderCashPicker(); // 例如在疊上去的視窗新增了金流紀錄、改了類別的對應
}

let choicesSignature = '';
/** 「設定」頁的投資帳戶、投資增減類別、投資標的有變動時，重建選項，並拿掉查詢條件裡已經不存在的項目 */
function syncChoices() {
  const signature = JSON.stringify([store.investAccounts, store.investCategories,
    store.targets.map((t) => [t.id, t.name, t.code, t.kind])]);
  if (signature === choicesSignature) return;
  choicesSignature = signature;
  // 新增／編輯表單的類別 chips：依投資增減大項類別（含自訂的）分組，最後是「＋ 新增類別」；重建時保留目前選的類別
  const checked = $('input[name="category_id"]:checked', form)?.value;
  const groups = INVEST_MAJORS.map((g) => ({ ...g, cats: store.investCategories.filter((c) => majorKeyOf(c) === g.key) }))
    .filter((g) => g.cats.length);
  const ungrouped = store.investCategories.filter((c) => !groups.some((g) => g.cats.includes(c))); // 舊版伺服器沒有大項類別
  if (ungrouped.length) groups.push({ key: '', label: '', cats: ungrouped });
  $('#invest-cat-chips').replaceChildren(el('div', { class: 'chip-groups' },
    ...groups.map((g) => el('div', { class: 'chip-group' },
      el('span', { class: 'chip-group-label', text: g.label }),
      el('div', { class: 'chips' }, ...g.cats.map((c) => el('label', {},
        el('input', { type: 'radio', name: 'category_id', value: String(c.id) }),
        el('span', { text: c.name })))))),
    el('div', { class: 'chip-group' },
      el('span', { class: 'chip-group-label' }),
      el('div', { class: 'chips' },
        el('button', { type: 'button', class: 'chip-add', 'data-add-category': '', text: '＋ 新增類別' })))));
  setCategory(checked);
  catSelect.setGroups(groups.map((g) => ({
    label: g.label || '投資增減類別', items: g.cats.map((c) => ({ value: String(c.id), label: c.name })),
  })));
  accSelect.setGroups([{ label: '投資帳戶', items: store.investAccounts.map((a) => ({ value: String(a.id), label: a.name })) }]);
  const keep = (list, items) => list.filter((id) => items.some((x) => String(x.id) === id));
  state.filter.category = keep(state.filter.category, store.investCategories);
  state.filter.account = keep(state.filter.account, store.investAccounts);
  state.filter.target = keep(state.filter.target, store.targets);
}

function syncFilterForm() {
  for (const btn of $$('[data-holding]', filterForm)) {
    const on = (btn.dataset.holding === '1') === state.filter.holding;
    btn.classList.toggle('active', on);
    btn.setAttribute('aria-pressed', String(on));
  }
  const kinds = state.filter.kind;
  for (const btn of $$('[data-kind]', filterForm)) {
    const k = btn.dataset.kind;
    const on = k ? kinds.includes(k) : !kinds.length;
    btn.classList.toggle('active', on);
    btn.setAttribute('aria-pressed', String(on));
  }
  // 投資標的：只列所選類型的標的，依類型分組、依名稱排序
  const groups = TARGET_KINDS.filter((k) => inKinds(k.key))
    .map((k) => ({ label: k.label, items: sortedTargets().filter((t) => kindOf(t) === k.key) }))
    .filter((g) => g.items.length);
  targetSelect.setAllText(kinds.length === 1 ? `全部${TARGET_KIND_LABEL[kinds[0]]}` : '全部標的');
  targetSelect.setGroups(groups.map((g) => ({
    label: g.label, items: g.items.map((t) => ({ value: String(t.id), label: targetLabel(t) })),
  })));
  targetSelect.setValue(state.filter.target);
  catSelect.setValue(state.filter.category);
  accSelect.setValue(state.filter.account);
  for (const name of ['from', 'to', 'q']) {
    const input = filterForm.elements[name];
    if (input.value !== state.filter[name]) input.value = state.filter[name];
  }
}

let filtered = [];

/**
 * 動態資訊卡片：股票區（累積投資股票預備金、累積股票總損益、累積股票做多損益、累積股票做空損益）、
 * 基金區（累積基金總損益），每張依幣別分列。從最早的紀錄累積到查詢條件的「迄日」（沒填＝到今天）；
 * 起日與其他條件不影響。滑過卡片看算式。
 */
function renderInvestCards() {
  const box = $('#invest-cards');
  if (!store.loaded || !store.investRecordsLoaded) { box.replaceChildren(); return; }
  const { to } = state.filter;
  const cards = investCards(store.banks, store.bankRecords, store.investRecords, to);
  const period = to ? `累積到 ${to}` : '累積到今天';
  const used = (l) => l.count || l.cost;
  const card = (key) => {
    const it = cards[key];
    const tips = CURRENCIES.filter((cur) => used(it.lines[cur])).map((cur) => {
      const l = it.lines[cur];
      const label = CURRENCY_INFO[cur].label;
      if (!it.pnl) return `${label}：${fmt(l.count)} 筆，合計 ${fmtSigned(l.sum, cur)}`;
      return `${label}：金流 ${fmtSigned(l.cash, cur)}（${fmt(l.count)} 筆）＋ 還持有的成本 ${fmt(l.cost, cur)} ＝ ${fmtSigned(l.sum, cur)}`;
    });
    return splitCard({
      compact: true,
      label: it.label,
      dot: it.color,
      lines: (cur) => ({
        value: it.pnl ? pnlNode(it.lines[cur].sum, 'span', cur) : fmtSigned(it.lines[cur].sum, cur),
        empty: !used(it.lines[cur]),
      }),
      title: [`${it.label}＝${it.desc}（${period}）`, ...tips,
        it.issues ? `有 ${fmt(it.issues)} 個持倉算不出成本（增加的紀錄沒有對應金流），沒有算進去` : null].filter(Boolean).join('\n'),
    });
  };
  box.replaceChildren(...INVEST_CARD_ZONES.map((zone) =>
    el('section', { class: 'cat-zone', style: { '--n': String(zone.items.length) }, 'aria-label': zone.label },
      el('div', { class: 'panel-head' }, el('span', { class: 'panel-title', text: zone.label })),
      el('div', { class: 'zone-cards' }, ...zone.items.map(card)))));
}

function renderInvestResults() {
  renderInvestCards();
  const matched = filterInvestRecords(store.investRecords, state.filter);
  const holdingMode = state.filter.holding;
  $('#invest-table').hidden = holdingMode;
  $('#invest-holding-table').hidden = !holdingMode;
  $('#invest-pager').hidden = holdingMode;
  const preset = matchPreset(state.filter.from, state.filter.to);
  for (const btn of $$('[data-preset]', filterForm)) btn.classList.toggle('active', btn.dataset.preset === preset);
  const period = state.filter.from || state.filter.to
    ? `${state.filter.from || '最早'} ~ ${state.filter.to || '最新'}` : '全部期間';

  // ---- 持倉明細：一列一個持倉；持倉裡（出清之後）至少一筆紀錄符合查詢條件才列
  if (holdingMode) {
    const ids = new Set(matched.map((r) => r.id));
    positions = currentPositions().filter((p) => p.records.some((r) => ids.has(r.id)));
    $('#invest-meta').replaceChildren(
      el('span', {}, '持倉 ', el('strong', { text: fmt(positions.length) }), ' 個'),
      el('span', {}, '投資標的 ', el('strong', { text: fmt(new Set(positions.map((p) => p.target_id)).size) }), ' 個'),
      el('span', { text: period }));
    renderHoldingTable();
    return;
  }
  filtered = matched;

  // ---- 結果摘要：筆數、涉及幾個投資標的；只有一個標的時加上數量淨增減
  const targetIds = new Set(filtered.map((r) => r.target_id));
  const parts = [
    el('span', {}, '符合條件 ', el('strong', { text: fmt(filtered.length) }), ' 筆'),
    el('span', {}, '投資標的 ', el('strong', { text: fmt(targetIds.size) }), ' 個'),
  ];
  if (targetIds.size === 1) {
    const net = filtered.reduce((s, r) => s + r.quantity, 0);
    parts.push(el('span', {}, `${filtered[0].target} 數量淨增減 `,
      el('strong', { class: net > 0 ? 'amt-pos' : net < 0 ? 'amt-neg' : '', text: fmtSignedQty(net) }),
      ` ${quantityUnit(filtered[0].target_kind)}`));
  }
  parts.push(el('span', { text: period }));
  $('#invest-meta').replaceChildren(...parts);
  renderTable();
}

function renderTable() {
  const { key, dir } = state.sort;
  const mul = dir === 'asc' ? -1 : 1;
  const rows = [...filtered].sort((a, b) => {
    if (key === 'quantity' && a.quantity !== b.quantity) return (b.quantity - a.quantity) * mul;
    return byDateDesc(a, b) * mul;
  });
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  state.page = Math.min(state.page, pages);
  const pageRows = rows.slice((state.page - 1) * PAGE_SIZE, state.page * PAGE_SIZE);

  const tbody = $('#invest-table tbody');
  if (!pageRows.length) {
    const msg = !store.investRecordsLoaded ? '請重新啟動「資產管理工具」後再使用。'
      : !store.investRecords.length ? '還沒有任何投資紀錄，按「新增紀錄」開始記錄' : '沒有符合條件的紀錄';
    tbody.replaceChildren(el('tr', {}, el('td', { colspan: '8', class: 'empty-row', text: store.loaded ? msg : '載入中…' })));
  } else {
    tbody.replaceChildren(...pageRows.map(rowNode));
  }
  updateSortHeaders($('#invest-table'), state.sort);
  renderPager($('#invest-pager'), {
    page: state.page, pageSize: PAGE_SIZE, total: rows.length,
    onPage: (p) => { state.page = p; renderTable(); },
  });
}

function rowNode(r) {
  const edit = el('button', { type: 'button', class: 'icon-btn', 'aria-label': '編輯', title: '編輯' }, icon('edit'));
  const del = el('button', { type: 'button', class: 'icon-btn danger', 'aria-label': '刪除', title: '刪除' }, icon('trash'));
  edit.addEventListener('click', () => openForm(r));
  del.addEventListener('click', () => removeRecord(r));
  const tr = el('tr', {},
    el('td', { class: 'date', text: r.date }),
    el('td', { text: r.account }),
    el('td', {}, el('span', { class: 'tag', text: r.category })),
    targetCell(r),
    el('td', { class: 'wide' + (r.description ? '' : ' muted'), text: r.description || '—' }),
    el('td', { class: 'num ' + (r.quantity > 0 ? 'amt-pos' : r.quantity < 0 ? 'amt-neg' : '') },
      fmtSignedQty(r.quantity), el('span', { class: 'qty-unit', text: quantityUnit(r.target_kind) })),
    cashCell(r),
    el('td', { class: 'actions' }, el('div', { class: 'row-actions' }, edit, del)));
  tr.addEventListener('dblclick', () => openForm(r));
  return tr;
}

/** 投資標的（後面小字是代號） */
const targetCell = (x) => el('td', {}, el('span', { class: 'target-name', text: x.target }),
  x.target_code ? el('span', { class: 'target-code', text: x.target_code }) : null);

// ---------------------------------------------------------------- 持倉明細表
function renderHoldingTable() {
  const mul = holdingSort === 'asc' ? -1 : 1;
  const rows = [...positions].sort((a, b) =>
    (a.last_date === b.last_date ? a.target.localeCompare(b.target, 'zh-Hant') : a.last_date < b.last_date ? mul : -mul));
  const tbody = $('#invest-holding-table tbody');
  if (!rows.length) {
    const msg = !store.investRecordsLoaded ? '請重新啟動「資產管理工具」後再使用。'
      : !currentPositions().length ? '目前沒有持有任何投資標的' : '沒有符合條件的持倉';
    tbody.replaceChildren(el('tr', {}, el('td', { colspan: '7', class: 'empty-row', text: store.loaded ? msg : '載入中…' })));
  } else {
    tbody.replaceChildren(...rows.map(positionRow));
  }
  updateSortHeaders($('#invest-holding-table'), { key: 'date', dir: holdingSort });
}

function positionRow(p) {
  const unit = quantityUnit(p.target_kind);
  return el('tr', { title: `${p.target}：最後一次出清之後 ${fmt(p.records.length)} 筆紀錄` },
    el('td', { class: 'date', text: p.last_date }),
    el('td', { text: p.account }),
    el('td', {}, el('span', { class: 'tag', text: positionSideLabel(p.side) })),
    targetCell(p),
    el('td', { class: 'num' }, fmtQty(p.quantity), el('span', { class: 'qty-unit', text: unit })),
    ...costCells(p, unit));
}

/** 單位成本、累積持有總成本（移動平均成本法，見 calc.js 的 positionCost）；滑過總成本看逐筆計算 */
function costCells(p, unit) {
  const cost = positionCost(p.records, cashRecordsOf);
  if (cost.issue) return [1, 2].map(() => el('td', { class: 'num muted', text: '—', title: cost.issue }));
  const cur = cost.currency;
  const money = (n) => `${CURRENCY_INFO[cur]?.symbol || ''} ${fmt(n, cur)}`;
  const steps = cost.steps.map((s) =>
    `${s.date}　${fmtSignedQty(s.quantity)} ${unit}　成本 ${fmtSigned(s.change, cur)} → ${fmt(s.total, cur)}`);
  return [
    el('td', { class: 'num', title: `累積持有總成本 ${fmt(cost.total, cur)} ÷ 累積持有 ${fmtQty(p.quantity)} ${unit}` }, money(cost.unit)),
    el('td', { class: 'num', title: ['逐筆計算（增倉加上付出的錢；減倉扣掉單位成本×數量；其他增減不改總成本）：', ...steps].join('\n') }, money(cost.total)),
  ];
}

/** 對應金流：金額合計（幣別不同分開列），兩筆以上註明筆數；滑過看每一筆 */
const cashCell = (r) => cashListCell(cashRecordsOf(r));
function cashListCell(list) {
  if (!list.length) return el('td', { class: 'num muted', text: '—', title: '沒有對應的金流紀錄' });
  const total = list.reduce((s, c) => s + c.amount, 0);
  return el('td', {
    class: 'num cash-cell',
    title: list.map((c) => `${c.date} ${c.category} ${c.description || ''} ${fmtSigned(c.amount, currencyOf(c))}`).join('\n'),
  },
  el('span', { class: amountClass(total), text: cashTotalText(list) }),
  list.length > 1 ? el('span', { class: 'qty-unit', text: `${list.length} 筆` }) : null);
}

// ================================================================ form
/** 投資帳戶選單：依設定的順序（括號裡是資金進出的銀行帳戶），最後是「＋ 新增投資帳戶…」 */
function accountOptions() {
  const bankName = (a) => store.banks.find((b) => b.id === a.bank_id)?.name;
  return [
    el('option', { value: '', text: '請選擇投資帳戶', disabled: true }),
    ...store.investAccounts.map((a) => el('option', { value: String(a.id), text: bankName(a) ? `${a.name}（${bankName(a)}）` : a.name })),
    addOptionEl('＋ 新增投資帳戶…'),
  ];
}

/** 投資標的選單：依類型分組、依名稱排序，最後是「＋ 新增投資標的…」 */
function targetOptions() {
  const groups = TARGET_KINDS.map((k) => ({ label: k.label, items: sortedTargets().filter((t) => kindOf(t) === k.key) }))
    .filter((g) => g.items.length);
  const option = (t) => el('option', { value: String(t.id), text: targetLabel(t) });
  return [
    el('option', { value: '', text: '請選擇投資標的', disabled: true }),
    ...(groups.length > 1
      ? groups.map((g) => el('optgroup', { label: g.label }, ...g.items.map(option)))
      : groups.flatMap((g) => g.items.map(option))),
    addOptionEl('＋ 新增投資標的…'),
  ];
}

/** 新增時預設的投資帳戶：只篩選一個就用它 → 上次用的 → 第一個 */
function defaultAccountId() {
  if (state.filter.account.length === 1) return Number(state.filter.account[0]);
  if (accountById(memory.accountId)) return memory.accountId;
  return store.investAccounts[0]?.id ?? '';
}

function setCategory(id) {
  for (const input of $$('input[name="category_id"]', form)) input.checked = input.value === String(id ?? '');
}
const currentCategory = () => categoryById($('input[name="category_id"]:checked', form)?.value);
function setSign(sign) {
  for (const input of $$('input[name="sign"]', form)) input.checked = Number(input.value) === sign;
  updateQuantityHint();
}
/** 目前的正負號：1、-1，還沒選是 0 */
function currentSign() {
  return Number($('input[name="sign"]:checked', form)?.value) || 0;
}
/**
 * 依目前的類別設定增／減：固定正負號的類別直接選好並鎖住；「不限定」的類別用 fallback（0＝不選，要自己選）。
 * sign：剛新增、還沒載入設定的類別，直接給它的正負號。
 */
function applyCategorySign(fallback, sign = currentCategory()?.sign ?? 0) {
  const toggle = $('.sign-toggle', form);
  for (const input of $$('input[name="sign"]', form)) input.disabled = Boolean(sign);
  toggle.classList.toggle('locked', Boolean(sign));
  toggle.title = sign ? `「${currentCategory()?.name || ''}」固定是${sign > 0 ? '增加（＋）' : '減少（－）'}` : '';
  setSign(sign || fallback);
}
function normaliseQuantity() {
  const n = parseNum(F.quantity.value);
  if (n != null && n < 0) {
    F.quantity.value = String(Math.abs(n));
    if (!currentCategory()?.sign) setSign(-1); // 固定正負號的類別不跟著輸入的負號改
  }
  updateQuantityHint();
}
function updateQuantityHint() {
  const hint = $('#invest-qty-hint');
  const target = targetById(F.target_id.value);
  const unit = quantityUnit(kindOf(target));
  const n = parseNum(F.quantity.value);
  const locked = Boolean(currentCategory()?.sign);
  if (n == null || Number.isNaN(n)) {
    hint.textContent = locked ? `輸入數量（${unit}）；這個類別的增／減是固定的。` : `輸入數量（${unit}），用左側切換增加（＋）或減少（－）。`;
    return;
  }
  if (!currentSign() && n !== 0) { hint.textContent = '請用左側選擇增加（＋）或減少（－）。'; return; }
  const currency = target ? `（${TARGET_KIND_LABEL[kindOf(target)]}・${CURRENCY_INFO[target.currency]?.label || target.currency}）` : '';
  hint.textContent = `將記錄為 ${target ? target.name + ' ' : ''}${fmtSignedQty(currentSign() * Math.abs(n))} ${unit}${currency}`;
}

// ---------------------------------------------------------------- 對應的金流紀錄
/** 目前類別「對應的金流紀錄」的收支類別名稱 */
const allowedCash = () => new Set(cashCategoryNames(currentCategory()));

/** 換類別時：不在新類別對應範圍、也不是原本就對應好的勾選拿掉 */
function pruneCash() {
  const allowed = allowedCash();
  const before = new Set(editing?.cash_ids || []);
  const map = bankRecordMap();
  cashSelected = new Set([...cashSelected].filter((id) => before.has(id) || allowed.has(map.get(id)?.category)));
}

/**
 * 列出可選的金流紀錄：勾選的排最前面；其他是類別對應範圍內、沒被其他投資紀錄選過、
 * （投資帳戶有綁銀行帳戶時）同一個銀行帳戶的金流紀錄，明細內容有投資標的名稱的排前面，再依日期接近排序。
 */
function renderCashPicker() {
  const cat = currentCategory();
  const allowed = allowedCash();
  const map = bankRecordMap();
  const msg = $('#invest-cash-msg');
  const list = $('#invest-cash-list');
  const q = $('#invest-cash-q');
  const taken = new Set(store.investRecords.filter((r) => r.id !== editing?.id).flatMap((r) => r.cash_ids || []));
  const bankId = accountById(F.account_id.value)?.bank_id;
  const target = targetById(F.target_id.value);
  const day = Date.parse(F.date.value) || Date.now();
  const selected = [...cashSelected].map((id) => map.get(id)).filter(Boolean)
    .sort((a, b) => a.date.localeCompare(b.date) || a.id - b.id);
  const pool = allowed.size ? store.bankRecords.filter((r) => allowed.has(r.category) && !taken.has(r.id)
    && !cashSelected.has(r.id) && (!bankId || r.bank_id === bankId)) : [];
  const words = cashQuery.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const hay = (r) => `${r.date} ${r.category} ${r.description} ${r.bank} ${r.amount}`.toLowerCase();
  const named = (r) => (target && r.description.includes(target.name) ? 0 : 1);
  const candidates = pool.filter((r) => words.every((w) => hay(r).includes(w)))
    .sort((a, b) => named(a) - named(b) || Math.abs(Date.parse(a.date) - day) - Math.abs(Date.parse(b.date) - day) || b.id - a.id);
  const LIMIT = 100;

  // 說明：沒選類別／類別沒設定對應／沒有可選的
  msg.replaceChildren();
  if (!cat) msg.append('先選投資增減類別，才會列出可以對應的金流紀錄。');
  else if (!allowed.size) {
    const setup = el('button', { type: 'button', class: 'btn link sm', text: `設定「${cat.name}」的對應…` });
    setup.addEventListener('click', () => openInvestCategoryForm(cat, { onSaved: () => renderCashPicker() }));
    msg.append(`「${cat.name}」沒有設定對應的金流紀錄（例如配股沒有金流）。`, setup);
  } else if (!pool.length) {
    msg.append(`沒有可選的「${[...allowed].join('、')}」金流紀錄${bankId ? `（${store.banks.find((b) => b.id === bankId)?.name || ''}）` : ''}；`
      + '已被其他投資紀錄選過的不列出。可以用下面的「＋ 新增金流紀錄…」新增。');
  }
  msg.hidden = !msg.childNodes.length;
  q.hidden = pool.length <= 6;
  if (q.hidden && cashQuery) { cashQuery = ''; q.value = ''; }

  const option = (r, checked) => el('label', { class: 'cash-opt' + (checked ? ' on' : '') },
    el('input', { type: 'checkbox', value: String(r.id), checked }),
    el('span', { class: 'cash-date', text: r.date }),
    el('span', { class: 'tag', text: r.category }),
    el('span', { class: 'cash-desc', text: r.description || '—', title: r.description || null }),
    el('span', { class: 'cash-bank', text: r.bank }),
    el('span', { class: 'cash-amt ' + amountClass(r.amount), text: fmtSigned(r.amount, currencyOf(r)) }));
  const rows = [...selected.map((r) => option(r, true)), ...candidates.slice(0, LIMIT).map((r) => option(r, false))];
  if (words.length && !candidates.length) rows.push(el('p', { class: 'cash-none', text: '沒有符合搜尋的金流紀錄' }));
  if (candidates.length > LIMIT) rows.push(el('p', { class: 'cash-none', text: `還有 ${fmt(candidates.length - LIMIT)} 筆，請用搜尋縮小範圍` }));
  list.replaceChildren(...rows);
  list.hidden = !rows.length;
  $('#invest-cash-add').hidden = !allowed.size;
  $('#invest-cash-hint').textContent = allowed.size
    ? `列出「${[...allowed].join('、')}」${bankId ? '、同一個銀行帳戶' : ''}、還沒被其他投資紀錄選過的金流紀錄；可多選。`
    : '';
  updateCashSum();
}

function updateCashSum() {
  const list = [...cashSelected].map((id) => bankRecordMap().get(id)).filter(Boolean);
  $('#invest-cash-sum').textContent = list.length ? `已選 ${fmt(list.length)} 筆，合計 ${cashTotalText(list)}` : '';
}

/** 「＋ 新增金流紀錄…」：疊一個新增金流紀錄的視窗（日期、銀行帳戶、收支類別先帶好），存檔後勾選它 */
function addCashRecord() {
  const allowed = [...allowedCash()];
  const sign = currentSign() || currentCategory()?.sign || 0;
  // 增加多半是付錢（投入）、減少多半是收錢（回收）：先挑方向相符的收支類別
  const fits = allowed.filter((name) => {
    const s = CATEGORY_DEFAULT_SIGN[name];
    return !sign || !s || s === -sign;
  });
  const target = targetById(F.target_id.value);
  openBankRecordForm({
    date: F.date.value,
    bank_id: accountById(F.account_id.value)?.bank_id,
    category: fits[0] || allowed[0],
    description: F.description.value.trim() || (target ? target.name : ''),
  }, {
    onSaved: (record) => {
      if (allowedCash().has(record.category)) cashSelected.add(record.id);
      renderCashPicker();
    },
  });
}

function openForm(record) {
  editing = record;
  form.reset();
  showFormError(form, '');
  $('#dlg-invest-record-title').textContent = record ? '編輯投資紀錄' : '新增投資紀錄';
  for (const btn of $$('[data-new-only]', form)) btn.hidden = Boolean(record);
  F.account_id.replaceChildren(...accountOptions());
  F.account_id.value = String(record ? record.account_id : defaultAccountId());
  F.target_id.replaceChildren(...targetOptions());
  // 新增時：只篩選一個投資標的就預設它，否則要自己選
  F.target_id.value = record ? String(record.target_id) : state.filter.target.length === 1 ? state.filter.target[0] : '';
  F.date.value = record ? record.date : (memory.date || todayStr());
  const categoryId = record ? record.category_id
    : categoryById(memory.categoryId) ? memory.categoryId : store.investCategories[0]?.id;
  setCategory(categoryId);
  F.description.value = record ? record.description : '';
  if (record) {
    F.quantity.value = String(Math.abs(record.quantity));
    applyCategorySign(record.quantity > 0 ? 1 : record.quantity < 0 ? -1 : 0);
  } else {
    applyCategorySign(0);
  }
  cashSelected = new Set(record?.cash_ids || []);
  cashQuery = '';
  $('#invest-cash-q').value = '';
  renderCashPicker();
  if (!dlg.open) dlg.showModal();
  (!F.account_id.value ? F.account_id : !F.target_id.value ? F.target_id : F.quantity).focus();
}

async function onSubmit(e) {
  e.preventDefault();
  const action = e.submitter?.value || 'save';
  const fail = (msg, field) => { showFormError(form, msg); field?.focus(); };
  showFormError(form, '');

  const date = F.date.value;
  if (!date) return fail('請選擇交易日期', F.date);
  const account = accountById(F.account_id.value);
  if (!account) return fail('請選擇投資帳戶（沒有的話從選單最後的「＋ 新增投資帳戶…」新增）', F.account_id);
  const target = targetById(F.target_id.value);
  if (!target) return fail('請選擇投資標的（沒有的話從選單最後的「＋ 新增投資標的…」新增）', F.target_id);
  const category = currentCategory();
  if (!category) return fail('請選擇投資增減類別');
  const quantity = parseNum(F.quantity.value);
  if (quantity == null || Number.isNaN(quantity)) return fail('請輸入增減數量', F.quantity);
  if (!currentSign() && quantity !== 0) return fail('請選擇「＋ 增」或「－ 減」', $('input[name="sign"]', form));

  const buttons = $$('button[type="submit"]', form);
  buttons.forEach((b) => { b.disabled = true; });
  try {
    const payload = {
      date,
      account_id: account.id,
      category_id: category.id,
      target_id: target.id,
      description: F.description.value.trim(),
      quantity: Math.round(currentSign() * Math.abs(quantity) * 1e4) / 1e4,
      cash_ids: [...cashSelected],
    };
    if (editing) await api.updateInvestRecord(editing.id, payload);
    else await api.createInvestRecord(payload);
    Object.assign(memory, { date, accountId: account.id, categoryId: category.id });
    // 剛存的紀錄被查詢條件擋住時，把它的類型／帳戶／標的／類別加進條件，才看得到它
    if (!inKinds(kindOf(target))) state.filter.kind = normaliseKinds([...state.filter.kind, kindOf(target)]);
    const addTo = (key, id) => {
      if (state.filter[key].length && !state.filter[key].includes(String(id))) state.filter[key] = [...state.filter[key], String(id)];
    };
    addTo('account', account.id);
    addTo('target', target.id);
    addTo('category', category.id);
    const wasEditing = Boolean(editing);
    await reload();
    toast(wasEditing ? '已更新紀錄' : '已新增紀錄');
    if (action === 'next' && !wasEditing) openForm(null);
    else dlg.close();
  } catch (err) {
    showFormError(form, err.message);
  } finally {
    buttons.forEach((b) => { b.disabled = false; });
  }
}

/** 直接刪除（對應的金流紀錄本身不會刪除），提示訊息上可以「復原」 */
async function removeRecord(r) {
  try {
    const { change } = await api.deleteInvestRecord(r.id);
    await reload();
    toastDeleted(`已刪除 ${r.date} ${r.target} ${r.category}`, change);
  } catch (err) {
    toast(err.message, 'error');
  }
}
