// 金流紀錄（原「帳務管理」）：查詢、新增、編輯、刪除、動態類別卡片、固定卡片（銀行帳戶餘額、借貸）
// 每家銀行有一種幣別，所有加總都只在同一幣別內計算。幣別、收支類別、銀行帳戶在「設定」頁管理（settings.js）。
// 新增／編輯表單的銀行帳戶名稱、收支類別、幣別，最後都有「＋ 新增…」，打開「設定」頁同一個新增視窗，存檔後自動選好。
import { api } from './api.js';
import { store, reload } from './store.js';
import {
  CATEGORIES, CATEGORY_GROUPS, CATEGORY_COLOR, CATEGORY_DEFAULT_SIGN, CARD_ITEMS, CARD_ZONES, LOAN_ITEMS, CURRENCIES, CURRENCY_INFO,
  BASE_CURRENCY, SETTINGS_REV, TAGS, NO_TAG, currencyOf, bankBalances, cardTotals, sumByCurrency, filterBankRecords, byDateDesc,
  matchKeywords, tagTotals,
} from './calc.js';
import {
  $, $$, el, icon, fmt, fmtSigned, round2, parseNum, todayStr, presetRange, matchPreset,
  toast, wireDialog, showFormError, renderPager, updateSortHeaders, pinOnScroll,
  enableAddOption,
} from './util.js';
import {
  openBankForm, openCategoryForm, openTagForm, currencyOptionsWithAdd, enableAddCurrency, bankOptionsWithAdd,
} from './settings.js';
import { money, splitCard, inlineByCurrency } from './cards.js';
import { toastDeleted } from './changes.js';
import { MultiSelect } from './multiselect.js';

const PAGE_SIZE = 50;
// 幣別、收支類別、銀行帳戶名稱（id 字串）、標籤（id 字串）都是多選陣列，空陣列＝全部
const emptyFilter = (currency = []) => ({ currency, from: '', to: '', category: [], bank: [], tag: [], q: '' });

const state = {
  filter: emptyFilter(),
  sort: { key: 'date', dir: 'desc' },
  page: 1,
};
// 連續輸入時沿用上一筆的日期／銀行／類別
const memory = { date: '', bankId: null, category: '生活支出' };
let editing = null;
// 從其他頁打開時的選項（openBankRecordForm）：prefill 預先填好的欄位、onSaved(record) 存檔後呼叫
let formOpts = {};

let form, F, dlg, filterForm, catSelect, bankSelect, tagSelect;
// 表單裡自己加上（true）或拿掉（false）的標籤：標籤 id → 要不要；沒有的依明細內容的關鍵字
let tagChoice = new Map();

const bankById = (id) => store.banks.find((b) => b.id === Number(id));
/** 幣別條件是否包含這個幣別（沒選＝全部） */
const inCurrencies = (cur) => !state.filter.currency.length || state.filter.currency.includes(cur);
/** 依固定順序整理幣別；三種都選等於全部 */
const normaliseCurrencies = (list) => {
  const out = CURRENCIES.filter((c) => list.includes(c));
  return out.length === CURRENCIES.length ? [] : out;
};

export function initBank() {
  dlg = $('#dlg-bank-record');
  form = $('#form-bank-record');
  F = form.elements;
  filterForm = $('#bank-filter');
  wireDialog(dlg);

  // 類別 chips、幣別按鈕與選單、收支類別下拉的選項跟著「設定」頁變動（syncSettingsUI）
  // 換類別：固定正負號的類別鎖住收／支；「不限定」的類別清掉選擇，每筆自己選
  $('#bank-cat-chips').addEventListener('change', () => applyCategorySign(0));
  // ---- 幣別（可多選）：按幣別切換勾選，按「全部」清除
  $('#bank-currency').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-currency]');
    if (btn) toggleCurrency(btn.dataset.currency);
  });

  // ---- 查詢列：收支類別、銀行帳戶名稱為多選下拉
  catSelect = new MultiSelect($('#bank-cat-ms'), {
    labelId: 'bank-f-cat-label', allText: '全部類別', unit: '項', groupSelect: true, columns: 2,
    onChange: (values) => {
      state.filter.category = values;
      applyFilterChange(); // 整頁重畫：上方「借貸」固定卡片的選取狀態也要跟著變
    },
  });
  bankSelect = new MultiSelect($('#bank-bank-ms'), {
    labelId: 'bank-f-bank-label', allText: '全部帳戶', unit: '個',
    onChange: (values) => {
      state.filter.bank = values;
      applyFilterChange();
    },
  });
  tagSelect = new MultiSelect($('#bank-tag-ms'), {
    labelId: 'bank-f-tag-label', allText: '全部', unit: '個', hint: '可多選（有其中一個就列出），不勾＝全部',
    onChange: (values) => {
      state.filter.tag = values;
      applyFilterChange();
    },
  });
  // 「設定 → 標籤管理」按筆數：清掉其他條件，只看這個標籤的明細
  document.addEventListener('show-tag', (e) => {
    state.filter = { ...emptyFilter(), tag: [String(e.detail)] };
    applyFilterChange();
    location.hash = '#bank/results';
  });
  filterForm.addEventListener('input', onFilterInput);
  filterForm.addEventListener('submit', (e) => e.preventDefault());
  filterForm.addEventListener('click', (e) => {
    const preset = e.target.closest('[data-preset]');
    if (preset) {
      Object.assign(state.filter, presetRange(preset.dataset.preset));
      applyFilterChange();
    }
    if (e.target.closest('[data-action="reset"]')) {
      state.filter = emptyFilter(); // 全部清掉（含幣別）
      applyFilterChange();
    }
  });

  // ---- 排序
  $('#bank-table thead').addEventListener('click', (e) => {
    const th = e.target.closest('th[data-sort]');
    if (!th) return;
    const key = th.dataset.sort;
    state.sort = { key, dir: state.sort.key === key && state.sort.dir === 'desc' ? 'asc' : 'desc' };
    renderTable();
  });

  // ---- 表單
  $('#bank-add').addEventListener('click', () => openForm(null));
  // 選單最後的「＋ 新增…」：打開「設定」頁的新增視窗，存檔後選好新項目（要比下面的 change 監聽先加）
  enableAddOption(F.bank_id, {
    open: (done) => openBankForm(null, { currency: formCurrency(), onSaved: (bank) => done(bank.id) }),
    options: bankOptionsWithAdd,
  });
  enableAddCurrency(F.currency);
  $('#bank-cat-chips').addEventListener('click', (e) => {
    if (!e.target.closest('[data-add-category]')) return;
    openCategoryForm(null, {
      onSaved: (cat) => { setCategory(cat.name); applyCategorySign(0, cat.sign); },
    });
  });
  // 標籤：按一下加上或拿掉；改明細內容時，沒有自己選過的跟著關鍵字變
  F.description.addEventListener('input', renderFormTags);
  $('#bank-tag-chips').addEventListener('change', (e) => {
    const id = Number(e.target.value);
    if (e.target.checked === autoTag(id)) tagChoice.delete(id);
    else tagChoice.set(id, e.target.checked);
  });
  $('#bank-tag-chips').addEventListener('click', (e) => {
    if (!e.target.closest('[data-add-tag]')) return;
    openTagForm(null, { onSaved: (tag) => { tagChoice.set(tag.id, true); renderFormTags(); } });
  });
  F.currency.addEventListener('change', onFormCurrencyChange); // 換幣別 → 銀行改成該幣別的銀行
  F.bank_id.addEventListener('change', onFormBankChange); // 選銀行 → 幣別跟著銀行
  F.amount.addEventListener('input', updateAmountHint);
  F.amount.addEventListener('change', normaliseAmount);
  form.addEventListener('change', (e) => { if (e.target.name === 'sign') updateAmountHint(); });
  form.addEventListener('submit', onSubmit);

  syncSettingsUI();
  // 查詢區塊往下捲動時固定在上方；高度給列表欄位標題接在下面
  pinOnScroll($('#bank-sticky'), '--bank-sticky-h');
}

const F_filter = (name) => filterForm.elements[name];

function onFilterInput(e) {
  const { name, value } = e.target;
  if (!(name in state.filter)) return;
  state.filter[name] = value;
  state.page = 1;
  renderBankResults();
}

function applyFilterChange() {
  state.page = 1;
  renderBank();
}

function toggleCurrency(currency) {
  const list = state.filter.currency;
  if (!currency) {
    if (!list.length) return;
    state.filter.currency = [];
  } else {
    state.filter.currency = normaliseCurrencies(list.includes(currency) ? list.filter((c) => c !== currency) : [...list, currency]);
  }
  // 銀行帳戶名稱只保留所選幣別的帳戶
  state.filter.bank = state.filter.bank.filter((id) => inCurrencies(currencyOf(bankById(id))));
  applyFilterChange();
}

// ================================================================ render
export function renderBank() {
  syncSettingsUI();
  renderBalances();
  syncFilterForm();
  renderBankResults();
}

let settingsRev = -1;
/** 「設定」頁的幣別、收支類別有變動時，重建選項，並拿掉查詢條件裡已經不存在的幣別／類別 */
function syncSettingsUI() {
  if (settingsRev === SETTINGS_REV) return;
  settingsRev = SETTINGS_REV;
  // 新增／編輯表單的類別 chips：依「收支／轉帳／於股市／於基金」分組，最後是「＋ 新增類別」；重建時保留目前選的類別
  const checkedCategory = $('input[name="category"]:checked', form)?.value;
  $('#bank-cat-chips').replaceChildren(...CATEGORY_GROUPS.map((g) =>
    el('div', { class: 'chip-group' },
      el('span', { class: 'chip-group-label', text: g.label }),
      el('div', { class: 'chips' }, ...g.items.map((c) =>
        el('label', {},
          el('input', { type: 'radio', name: 'category', value: c }),
          el('span', {}, el('i', { class: 'dot', style: { background: CATEGORY_COLOR[c] } }), c)))))),
  el('div', { class: 'chip-group' },
    el('span', { class: 'chip-group-label' }),
    el('div', { class: 'chips' },
      el('button', { type: 'button', class: 'chip-add', 'data-add-category': '', text: '＋ 新增類別' }))));
  setCategory(checkedCategory);
  // 查詢條件的幣別按鈕（「全部」＋各幣別）
  $('#bank-currency').replaceChildren(...['', ...CURRENCIES].map((c) =>
    el('button', {
      type: 'button', 'data-currency': c, 'aria-pressed': 'false', text: c ? CURRENCY_INFO[c].label : '全部',
      title: c ? `${CURRENCY_INFO[c].label}（可多選，再按一次取消）` : '不限幣別',
    })));
  catSelect.setGroups(CATEGORY_GROUPS.map((g) => ({
    label: g.label,
    items: g.items.map((c) => ({ value: c, label: c, color: CATEGORY_COLOR[c] })),
  })));
  const cur = F.currency.value;
  F.currency.replaceChildren(...currencyOptionsWithAdd());
  if (CURRENCIES.includes(cur)) F.currency.value = cur;
  state.filter.currency = normaliseCurrencies(state.filter.currency);
  state.filter.category = state.filter.category.filter((c) => CATEGORIES.includes(c));
  // 標籤：還沒設定任何標籤時，查詢條件不列出來
  $('#bank-f-tag').hidden = !TAGS.length;
  const tagItems = [...TAGS.map((t) => ({ value: String(t.id), label: t.name })), { value: NO_TAG, label: '（沒有標籤）' }];
  tagSelect.setGroups([{ label: '標籤', items: tagItems }]);
  state.filter.tag = TAGS.length ? state.filter.tag.filter((id) => tagItems.some((t) => t.value === id)) : [];
  if (dlg.open) renderFormTags();
}

/** 固定卡片：依幣別分組，每組附合計 */
function renderBalances() {
  const box = $('#bank-balances');
  if (!store.loaded) return;
  const balances = bankBalances(store.banks, store.bankRecords);
  if (!balances.length) {
    box.replaceChildren(el('div', { class: 'card-grid' },
      el('div', { class: 'card empty', text: '還沒有任何銀行帳戶。按「新增紀錄」時可以直接新增，或到「設定」頁的「銀行帳戶種類管理」建立。' })));
    return;
  }
  const groups = CURRENCIES.map((cur) => ({ cur, items: balances.filter((b) => b.currency === cur) })).filter((g) => g.items.length);
  box.replaceChildren(...groups.map(({ cur, items }) => {
    const total = round2(items.reduce((s, b) => s + b.balance, 0));
    // 每個幣別一個分區面板：標題（幣別＋符號）、合計、該幣別的銀行卡片
    return el('section', { class: 'balance-group', style: { '--n': String(items.length) }, 'aria-label': `${CURRENCY_INFO[cur].label}帳戶` },
      el('div', { class: 'panel-head' },
        el('span', { class: 'panel-title' }, CURRENCY_INFO[cur].label,
          el('span', { class: 'cur-symbol', text: CURRENCY_INFO[cur].symbol })),
        el('span', { class: 'panel-total' }, '合計 ', el('strong', {}, ...money(total, cur)))),
      el('div', { class: 'card-grid' }, ...items.map(({ bank, balance, count, lastDate }) => {
        const id = String(bank.id);
        const active = state.filter.bank.includes(id);
        const card = el('button', {
          type: 'button', class: 'card' + (active ? ' active' : ''), 'aria-pressed': String(active),
          title: active ? '再按一次取消篩選' : `篩選「${bank.name}」的紀錄（可多選）`,
        },
        el('div', { class: 'card-label' }, bank.name,
          bank.is_broker ? el('span', { class: 'mini-badge', text: '股票交割' }) : null),
        el('div', { class: 'card-value' }, ...money(balance, cur)),
        el('div', { class: 'card-sub' }, ...(count ? [`${fmt(count)} 筆`, el('br'), `最近 ${lastDate}`] : ['尚無紀錄'])));
        card.addEventListener('click', () => {
          // 加入／移除這家銀行；幣別條件沒包含它時，把它的幣別加進去
          if (!active && !inCurrencies(cur)) state.filter.currency = normaliseCurrencies([...state.filter.currency, cur]);
          state.filter.bank = active ? state.filter.bank.filter((x) => x !== id) : [...state.filter.bank, id];
          applyFilterChange();
        });
        return card;
      })));
  }), ...loanPanel());
}

/**
 * 「借貸」固定資訊卡片（不受查詢條件影響）：向別人借入＝該項目的類別合計（借入＋還出）、借出給別人＝該項目的類別合計（借出＋還入）。
 * 按卡片切換篩選這張卡的類別（同動態資訊卡片）。
 */
function loanPanel() {
  if (!LOAN_ITEMS.length) return [];
  const sel = state.filter.category;
  const cards = LOAN_ITEMS.map((it) => {
    const sums = sumByCurrency(store.bankRecords.filter((r) => it.cats.includes(r.category)));
    const active = it.cats.every((c) => sel.includes(c));
    return splitCard({
      label: it.label,
      lines: (cur) => ({ value: fmtSigned(sums[cur].sum, cur), note: `${fmt(sums[cur].count)} 筆`, empty: sums[cur].count === 0 }),
      foot: it.cats.join('＋'),
      active,
      title: active ? '再按一次取消篩選' : `篩選「${it.cats.join('、')}」的紀錄（可多選）`,
      onClick: () => {
        state.filter.category = active
          ? sel.filter((c) => !it.cats.includes(c))
          : CATEGORIES.filter((c) => sel.includes(c) || it.cats.includes(c));
        applyFilterChange();
      },
    });
  });
  return [el('section', { class: 'balance-group loan-group', style: { '--n': String(cards.length) }, 'aria-label': '借貸' },
    el('div', { class: 'panel-head' }, el('span', { class: 'panel-title', text: '借貸' })),
    el('div', { class: 'card-grid' }, ...cards))];
}

function syncFilterForm() {
  const curs = state.filter.currency;
  for (const btn of $$('[data-currency]', filterForm)) {
    const c = btn.dataset.currency;
    const on = c ? curs.includes(c) : !curs.length;
    btn.classList.toggle('active', on);
    btn.setAttribute('aria-pressed', String(on));
  }
  // 銀行帳戶名稱：只列所選幣別的帳戶，依幣別分組
  const groups = CURRENCIES.filter(inCurrencies)
    .map((c) => ({ c, banks: store.banks.filter((b) => currencyOf(b) === c) }))
    .filter((g) => g.banks.length);
  const ids = new Set(groups.flatMap((g) => g.banks.map((b) => String(b.id))));
  state.filter.bank = state.filter.bank.filter((id) => ids.has(id));
  bankSelect.setAllText(curs.length === 1 ? `全部${CURRENCY_INFO[curs[0]].label}帳戶` : '全部帳戶');
  bankSelect.setGroups(groups.map(({ c, banks }) => ({
    label: CURRENCY_INFO[c].label,
    items: banks.map((b) => ({ value: String(b.id), label: b.name })),
  })));
  bankSelect.setValue(state.filter.bank);
  catSelect.setValue(state.filter.category);
  tagSelect.setValue(state.filter.tag);
  for (const name of ['from', 'to', 'q']) {
    const input = F_filter(name);
    if (input.value !== state.filter[name]) input.value = state.filter[name];
  }
}

let filtered = [];

function renderBankResults() {
  filtered = filterBankRecords(store.bankRecords, state.filter);
  const preset = matchPreset(state.filter.from, state.filter.to);
  for (const btn of $$('[data-preset]', filterForm)) btn.classList.toggle('active', btn.dataset.preset === preset);

  // ---- 結果摘要（淨額依幣別分開）
  const period = state.filter.from || state.filter.to
    ? `${state.filter.from || '最早'} ~ ${state.filter.to || '最新'}` : '全部期間';
  $('#bank-meta').replaceChildren(
    el('span', {}, '符合條件 ', el('strong', { text: fmt(filtered.length) }), ' 筆'),
    el('span', {}, '淨額 ', ...inlineByCurrency(sumByCurrency(filtered))),
    el('span', { text: period }));

  // ---- 動態資訊卡片：分收入／支出／投資三區，精簡卡片，每張卡分台幣／美金／日圓三列
  //      （於股市金額、於基金金額是整組類別的合計；筆數與組成放在滑鼠提示）
  const totals = cardTotals(filtered);
  const card = (it) => {
    const sel = state.filter.category;
    const active = it.cats.every((c) => sel.includes(c));
    return splitCard({
      compact: true,
      label: it.label,
      dot: it.color,
      lines: (cur) => ({
        value: fmtSigned(totals[it.key][cur].sum, cur),
        note: `${fmt(totals[it.key][cur].count)} 筆`,
        empty: totals[it.key][cur].count === 0,
      }),
      foot: it.cats.length > 1 ? it.cats.join('＋') : null,
      active,
      title: active ? '再按一次取消篩選' : `篩選「${it.label}」（可多選）`,
      onClick: () => {
        // 加入／移除這張卡的類別（於股市金額、於基金金額是整組）
        state.filter.category = active
          ? sel.filter((c) => !it.cats.includes(c))
          : CATEGORIES.filter((c) => sel.includes(c) || it.cats.includes(c));
        applyFilterChange();
      },
    });
  };
  $('#bank-cat-cards').replaceChildren(...CARD_ZONES.map((zone) =>
    el('section', { class: 'cat-zone', style: { '--n': String(zone.items.length) }, 'aria-label': zone.label },
      el('div', { class: 'panel-head' }, el('span', { class: 'panel-title', text: zone.label })),
      el('div', { class: 'zone-cards' }, ...zone.items.map((key) => card(CARD_ITEMS.find((it) => it.key === key)))))), ...tagZone());

  renderTable();
}

/**
 * 動態資訊卡片的「標籤」區（有設定標籤時才有）：一個標籤一張，只列有紀錄的幣別，跟著查詢條件變動。
 * 一筆紀錄可以有好幾個標籤，所以各卡不能相加。點卡片切換「標籤」條件。
 */
function tagZone() {
  if (!TAGS.length) return [];
  const totals = tagTotals(filtered);
  const cards = TAGS.map((t) => {
    const id = String(t.id);
    const sums = totals.get(t.id);
    const count = CURRENCIES.reduce((n, cur) => n + sums[cur].count, 0);
    const active = state.filter.tag.includes(id);
    const card = el('button', {
      type: 'button', class: 'card tag-card' + (active ? ' active' : '') + (count ? '' : ' empty'), 'aria-pressed': String(active),
      title: `${active ? '再按一次取消篩選' : `篩選「${t.name}」（可多選）`}\n${fmt(count)} 筆`,
    }, el('span', { class: 'card-label', text: t.name }), el('span', { class: 'tag-sum' }, ...inlineByCurrency(sums)));
    card.addEventListener('click', () => {
      state.filter.tag = active ? state.filter.tag.filter((x) => x !== id) : [...state.filter.tag, id];
      applyFilterChange();
    });
    return card;
  });
  return [el('section', { class: 'cat-zone tag-zone', 'aria-label': '標籤' },
    el('div', { class: 'panel-head' }, el('span', { class: 'panel-title', text: '標籤' })),
    el('div', { class: 'tag-cards' }, ...cards))];
}

function renderTable() {
  const { key, dir } = state.sort;
  const mul = dir === 'asc' ? -1 : 1;
  const rows = [...filtered].sort((a, b) => {
    if (key === 'amount' && a.amount !== b.amount) return (b.amount - a.amount) * mul;
    return byDateDesc(a, b) * mul;
  });
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  state.page = Math.min(state.page, pages);
  const pageRows = rows.slice((state.page - 1) * PAGE_SIZE, state.page * PAGE_SIZE);

  const tbody = $('#bank-table tbody');
  if (!pageRows.length) {
    const curs = state.filter.currency;
    const hasAny = curs.length !== 1 || store.bankRecords.some((r) => currencyOf(r) === curs[0]);
    const msg = !store.bankRecords.length ? '還沒有任何紀錄，按「新增紀錄」開始記帳'
      : hasAny ? '沒有符合條件的紀錄' : `還沒有${CURRENCY_INFO[curs[0]].label}帳戶的紀錄`;
    tbody.replaceChildren(el('tr', {}, el('td', { colspan: '6', class: 'empty-row', text: store.loaded ? msg : '載入中…' })));
  } else {
    tbody.replaceChildren(...pageRows.map(rowNode));
  }
  updateSortHeaders($('#bank-table'), state.sort);
  renderPager($('#bank-pager'), {
    page: state.page, pageSize: PAGE_SIZE, total: rows.length,
    onPage: (p) => { state.page = p; renderTable(); },
  });
}

function rowNode(r) {
  const cur = currencyOf(r);
  const edit = el('button', { type: 'button', class: 'icon-btn', 'aria-label': '編輯', title: '編輯' }, icon('edit'));
  const del = el('button', { type: 'button', class: 'icon-btn danger', 'aria-label': '刪除', title: '刪除' }, icon('trash'));
  edit.addEventListener('click', () => openForm(r));
  del.addEventListener('click', () => removeRecord(r));
  const tr = el('tr', {},
    el('td', { class: 'date', text: r.date }),
    el('td', { text: r.bank }),
    el('td', {}, el('span', { class: 'tag' }, el('span', { class: 'dot', style: { background: CATEGORY_COLOR[r.category] } }), r.category)),
    el('td', { class: 'wide' + (r.description ? '' : ' muted') }, r.description || '—',
      ...TAGS.filter((t) => r.tag_ids?.includes(t.id)).map((t) => el('span', { class: 'rec-tag', text: t.name }))),
    el('td', { class: 'num ' + (r.amount > 0 ? 'amt-pos' : 'amt-neg') }, ...money(r.amount, cur, { signed: true })),
    el('td', { class: 'actions' }, el('div', { class: 'row-actions' }, edit, del)));
  tr.addEventListener('dblclick', () => openForm(r));
  return tr;
}

// ================================================================ form
/** 選中的是 selectedId，沒有就挑表單幣別的銀行 */
function fillBankSelect(selectedId) {
  F.bank_id.replaceChildren(...bankOptionsWithAdd());
  F.bank_id.value = String(pickBank(formCurrency(), selectedId));
  syncBankHint();
}

/** 某幣別要選的銀行：指定的 → 上次用的 → 第一家；該幣別還沒有帳戶就不選（提示用「＋ 新增銀行帳戶…」） */
function pickBank(cur, preferredId) {
  const banks = store.banks.filter((b) => currencyOf(b) === cur);
  const bank = banks.find((b) => b.id === preferredId) || banks.find((b) => b.id === memory.bankId) || banks[0];
  return bank ? bank.id : '';
}

/** 選了銀行 → 幣別跟著銀行 */
function onFormBankChange() {
  const bank = bankById(F.bank_id.value);
  if (bank) F.currency.value = currencyOf(bank);
  syncBankHint();
}

/** 換幣別 → 銀行帳戶名稱改成該幣別的帳戶（該幣別還沒有帳戶就不選） */
function onFormCurrencyChange() {
  const bank = bankById(F.bank_id.value);
  if (!bank || currencyOf(bank) !== formCurrency()) F.bank_id.value = String(pickBank(formCurrency(), null));
  syncBankHint();
}

/** 新增紀錄時預設的銀行：只篩選一家就用它 → 上次用、且符合篩選的銀行 → 符合篩選的第一家 → 上次用的銀行 */
function defaultBankId() {
  const picked = state.filter.bank;
  if (picked.length === 1) return Number(picked[0]);
  const fits = (b) => (picked.length ? picked.includes(String(b.id)) : inCurrencies(currencyOf(b)));
  const candidates = store.banks.filter(fits);
  // 幣別預設台幣：符合條件的銀行有台幣的，就只從台幣銀行挑
  const twd = candidates.filter((b) => currencyOf(b) === BASE_CURRENCY);
  const pool = twd.length ? twd : candidates;
  const last = pool.find((b) => b.id === memory.bankId);
  if (last) return last.id;
  return pool.length ? pool[0].id : memory.bankId;
}

/** 表單幣別還沒有銀行帳戶時，提示用選單最後的「＋ 新增銀行帳戶…」 */
function syncBankHint() {
  const cur = formCurrency();
  $('#bank-currency-hint').textContent = F.bank_id.value ? ''
    : `還沒有${CURRENCY_INFO[cur]?.label || cur}帳戶，請從選單最後的「＋ 新增銀行帳戶…」新增。`;
  updateAmountHint();
}

/** 表單選的幣別（預設台幣） */
function formCurrency() {
  return F.currency.value || BASE_CURRENCY;
}

function setCategory(category) {
  for (const input of $$('input[name="category"]', form)) input.checked = input.value === category;
}
/** 表單的標籤：依目前的明細內容，這個標籤的關鍵字有沒有對到 */
const autoTag = (id) => matchKeywords(F.description.value, TAGS.find((t) => t.id === id)?.keywords || []);
const formTags = () => TAGS.filter((t) => tagChoice.get(t.id) ?? autoTag(t.id)).map((t) => t.id);
function renderFormTags() {
  const on = new Set(formTags());
  const box = $('#bank-tag-chips');
  const signature = JSON.stringify(TAGS.map((t) => [t.id, t.name]));
  if (box.dataset.signature !== signature) { // 選項沒變就只更新勾選，輸入時不重建
    box.dataset.signature = signature;
    box.replaceChildren(...TAGS.map((t) => el('label', {},
      el('input', { type: 'checkbox', value: String(t.id) }), el('span', { text: t.name }))),
    el('button', { type: 'button', class: 'chip-add', 'data-add-tag': '', text: '＋ 新增標籤' }));
  }
  for (const input of $$('input', box)) input.checked = on.has(Number(input.value));
  $('#bank-tag-hint').hidden = !TAGS.length;
}
function setSign(sign) {
  for (const input of $$('input[name="sign"]', form)) input.checked = Number(input.value) === sign;
  updateAmountHint();
}
/** 目前的正負號：1、-1，還沒選是 0 */
function currentSign() {
  return Number(F.sign.value) || 0;
}
/** 類別的正負號（「設定」頁的收支類別）：1＝固定收入、-1＝固定支出、0＝不限定 */
function fixedSign(category = F.category.value) {
  return CATEGORY_DEFAULT_SIGN[category] ?? 0;
}
/**
 * 依目前的類別設定收／支：固定正負號的類別直接選好並鎖住，不能切換；
 * 「不限定」的類別（例如「其他」）用 fallback（0＝不選，要自己選）。
 * sign：剛新增、還沒載入設定的類別，直接給它的正負號。
 */
function applyCategorySign(fallback, sign = fixedSign()) {
  const toggle = $('.sign-toggle', form);
  for (const input of $$('input[name="sign"]', form)) input.disabled = Boolean(sign);
  toggle.classList.toggle('locked', Boolean(sign));
  toggle.title = sign ? `「${F.category.value}」固定是${sign > 0 ? '收入（＋）' : '支出（－）'}` : '';
  setSign(sign || fallback);
}
function normaliseAmount() {
  const n = parseNum(F.amount.value);
  if (n != null && n < 0) {
    F.amount.value = String(Math.abs(n));
    if (!fixedSign()) setSign(-1); // 固定正負號的類別不跟著輸入的負號改
  }
  updateAmountHint();
}
function updateAmountHint() {
  const cur = formCurrency();
  const n = parseNum(F.amount.value);
  const hint = $('#bank-amount-hint');
  const locked = fixedSign() !== 0;
  if (n == null || Number.isNaN(n)) {
    hint.textContent = locked ? '輸入金額；這個類別的收／支是固定的。' : '輸入金額，用左側切換收入（＋）或支出（－）。';
    return;
  }
  if (!currentSign() && n !== 0) { hint.textContent = '請用左側選擇收入（＋）或支出（－）。'; return; }
  let text = `將記錄為 ${fmtSigned(currentSign() * Math.abs(n), cur)} ${CURRENCY_INFO[cur].label}`;
  // 舊紀錄的方向和類別的固定正負號不同（類別後來才固定）：提醒存檔後會改方向
  if (editing && editing.category === F.category.value && editing.amount * currentSign() < 0) {
    text += `（原本是 ${fmtSigned(editing.amount, cur)}，「${F.category.value}」固定是${currentSign() > 0 ? '收入' : '支出'}）`;
  }
  hint.textContent = text;
}

/**
 * 從其他頁新增一筆金流紀錄（「投資管理」對應的金流紀錄用）：疊在原本的視窗上面。
 * prefill：{ date, bank_id, category, description } 預先填好；opts.onSaved(record)：存檔後呼叫
 */
export function openBankRecordForm(prefill = {}, opts = {}) {
  openForm(null, { ...opts, prefill });
}

function openForm(record, opts = {}) {
  editing = record;
  formOpts = opts;
  const pre = opts.prefill || {};
  form.reset();
  showFormError(form, '');
  $('#dlg-bank-record-title').textContent = record ? '編輯銀行紀錄' : '新增銀行紀錄';
  // 「儲存並新增下一筆」只在金流紀錄頁自己新增時有
  for (const btn of $$('[data-new-only]', form)) btn.hidden = Boolean(record) || Boolean(opts.onSaved);
  // 新增時預設台幣銀行（篩選條件只有其他幣別時用該幣別），幣別跟著銀行
  const bankId = record ? record.bank_id : bankById(pre.bank_id) ? Number(pre.bank_id) : defaultBankId();
  const bank = bankById(bankId);
  F.currency.value = record ? currencyOf(record) : bank ? currencyOf(bank) : BASE_CURRENCY;
  fillBankSelect(bankId);
  F.date.value = record ? record.date : (pre.date || memory.date || todayStr());
  // 上次用的類別在「設定」頁被改名或刪除時，改用第一個類別
  const category = record ? record.category
    : CATEGORIES.includes(pre.category) ? pre.category : (CATEGORIES.includes(memory.category) ? memory.category : CATEGORIES[0]);
  setCategory(category);
  F.description.value = record ? record.description : (pre.description || '');
  // 編輯：和關鍵字結果不同的，是之前自己加上或拿掉的
  tagChoice = new Map(record ? TAGS.map((t) => [t.id, record.tag_ids?.includes(t.id) ?? false]).filter(([id, on]) => on !== autoTag(id)) : []);
  renderFormTags();
  if (record) {
    F.amount.value = String(Math.abs(record.amount));
    applyCategorySign(record.amount > 0 ? 1 : record.amount < 0 ? -1 : 0);
  } else {
    applyCategorySign(0);
  }
  if (!dlg.open) dlg.showModal();
  (F.bank_id.value ? F.description : F.bank_id).focus();
}

async function onSubmit(e) {
  e.preventDefault();
  const action = e.submitter?.value || 'save';
  const fail = (msg, field) => { showFormError(form, msg); field?.focus(); };
  showFormError(form, '');

  const date = F.date.value;
  if (!date) return fail('請選擇交易日期', F.date);
  const category = F.category.value;
  if (!category) return fail('請選擇收支類別');
  const amount = parseNum(F.amount.value);
  if (amount == null || Number.isNaN(amount)) return fail('請輸入收支金額', F.amount);
  if (!currentSign() && amount !== 0) return fail('請選擇「＋ 收」或「－ 支」', $('input[name="sign"]', form));
  if (!bankById(F.bank_id.value)) return fail('請選擇銀行帳戶名稱（沒有的話從選單最後的「＋ 新增銀行帳戶…」新增）', F.bank_id);

  const buttons = $$('button[type="submit"]', form);
  buttons.forEach((b) => { b.disabled = true; });
  try {
    const bankId = F.bank_id.value;
    const payload = {
      date, category,
      description: F.description.value.trim(),
      amount: round2(currentSign() * Math.abs(amount)),
      bank_id: Number(bankId),
      tag_ids: formTags(),
    };
    const saved = editing ? await api.updateBankRecord(editing.id, payload) : await api.createBankRecord(payload);
    Object.assign(memory, { date, bankId: Number(bankId), category });
    // 剛存的紀錄被幣別或銀行條件擋住時，把它的幣別／銀行加進條件，才看得到它
    const savedCur = currencyOf(bankById(bankId));
    if (!inCurrencies(savedCur)) state.filter.currency = normaliseCurrencies([...state.filter.currency, savedCur]);
    if (state.filter.bank.length && !state.filter.bank.includes(String(bankId))) {
      state.filter.bank = [...state.filter.bank, String(bankId)];
    }
    const wasEditing = Boolean(editing);
    const opts = formOpts;
    await reload();
    toast(wasEditing ? '已更新紀錄' : '已新增紀錄');
    if (action === 'next' && !wasEditing && !opts.onSaved) openForm(null);
    else dlg.close();
    opts.onSaved?.(saved);
  } catch (err) {
    showFormError(form, err.message);
  } finally {
    buttons.forEach((b) => { b.disabled = false; });
  }
}

/** 直接刪除，提示訊息上可以「復原」（之後也可以在「設定 → 異動紀錄」復原） */
async function removeRecord(r) {
  // 「投資管理」有投資紀錄選了這筆當對應的金流：刪除後對應一起拿掉
  const invest = store.investRecords.find((x) => x.cash_ids?.includes(r.id));
  try {
    const { change } = await api.deleteBankRecord(r.id);
    await reload();
    toastDeleted(`已刪除 ${r.date} ${r.category}${invest ? `（和「${invest.target}」投資紀錄的對應也拿掉了）` : ''}`, change);
  } catch (err) {
    toast(err.message, 'error');
  }
}
