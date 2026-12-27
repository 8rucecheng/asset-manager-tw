// 設定頁分四個頁籤（showSettingsZone 切換；網址 #settings/flow、#settings/invest、#settings/backup）：
//   金流：銀行帳戶種類管理、收支大項類別（預設的固定；可新增自訂的）、收支類別管理、標籤管理、幣別管理
//   投資：投資帳戶種類管理、投資增減大項類別（同上）、投資增減類別管理、投資標的管理
//   備份：匯出備份、匯入（金流紀錄＋投資管理；backup.js）
//   異動紀錄：每次新增、修改、刪除的內容，可以復原（changes.js）
// 各種管理都是同一套操作：區塊右上「＋ 新增…」與每列的 ✎ 打開對話框新增／編輯，↑ ↓ 調整順序，🗑 刪除（會再確認）。
// 每次異動都存到伺服器後 reload()，所有頁籤（含選項）跟著重畫。
// 新增視窗也從各表單選單最後的「＋ 新增…」打開（openBankForm 等的 opts.onSaved 把新項目交回表單選取）。
import { api } from './api.js';
import { store, reload } from './store.js';
import {
  CURRENCY_LIST, CURRENCIES, CURRENCY_INFO, BASE_CURRENCY, CATEGORY_LIST, CATEGORY_COLOR,
  GROUPS, GROUP_LABEL, ZONES, ZONE_LABEL, LOAN_SIDES, LOAN_SIDE_LABEL, PALETTE, paletteVar, TARGET_KINDS,
  INVEST_GROUPS, FLOW_MAJORS, INVEST_MAJORS, MAJOR_LABEL, majorKeyOf, majorRule, TAGS,
  currencyOf, guessCurrency, bankBalances, quantityUnit, splitKeywords, matchKeywords, tagTotals,
} from './calc.js';
import {
  $, $$, el, icon, fmt, toast, confirmDialog, wireDialog, showFormError, enableAddOption, addOptionEl,
} from './util.js';
import { inlineByCurrency } from './cards.js';
import { MultiSelect } from './multiselect.js';
import { initBackup } from './backup.js';
import { initChanges, renderChanges } from './changes.js';

const SIGN_LABEL = { 1: '＋ 收', [-1]: '－ 支', 0: '不限定' };
const INVEST_SIGN_LABEL = { 1: '＋ 增', [-1]: '－ 減', 0: '不限定' };
const currencyOptions = () => CURRENCIES.map((c) => el('option', { value: c, text: CURRENCY_INFO[c].label }));
/** 幣別選單：最後是「＋ 新增幣別…」 */
export const currencyOptionsWithAdd = () => [...currencyOptions(), addOptionEl('＋ 新增幣別…')];
/** 幣別選單選到「＋ 新增幣別…」時打開新增幣別的視窗，存檔後選取新幣別 */
export const enableAddCurrency = (select) => enableAddOption(select, {
  open: (done) => openCurrencyForm(null, { onSaved: (c) => done(c.code) }),
  options: currencyOptionsWithAdd,
});
/** 銀行帳戶選單（記帳表單、投資帳戶）：全部帳戶（依幣別分組），最後是「＋ 新增銀行帳戶…」 */
export function bankOptionsWithAdd() {
  const groups = CURRENCIES.map((c) => ({ c, banks: store.banks.filter((b) => currencyOf(b) === c) }))
    .filter((g) => g.banks.length);
  const option = (b) => el('option', { value: String(b.id), text: b.name });
  return [
    el('option', { value: '', text: '請選擇銀行帳戶', disabled: true }),
    ...(groups.length > 1
      ? groups.map((g) => el('optgroup', { label: CURRENCY_INFO[g.c].label }, ...g.banks.map(option)))
      : groups.flatMap((g) => g.banks.map(option))),
    addOptionEl('＋ 新增銀行帳戶…'),
  ];
}
/** 依 key 計數：Map(key → 筆數) */
const countBy = (list, key) => list.reduce((m, x) => m.set(key(x), (m.get(key(x)) || 0) + 1), new Map());

const iconBtn = (name, label, { danger = false, disabled = false, title = label, onClick } = {}) => {
  const btn = el('button', {
    type: 'button', class: 'icon-btn' + (danger ? ' danger' : ''), 'aria-label': label, title, disabled,
  }, icon(name));
  if (onClick) btn.addEventListener('click', onClick);
  return btn;
};

/** 對話框送出：存檔期間停用按鈕；成功就重新載入並關閉對話框，回傳存好的項目；失敗時在對話框顯示錯誤，回傳 null */
async function saveDialog(form, dlg, save) {
  const buttons = $$('button[type="submit"]', form);
  buttons.forEach((b) => { b.disabled = true; });
  try {
    const saved = await save();
    await reload();
    dlg.close();
    return saved;
  } catch (err) {
    showFormError(form, err.message);
    return null;
  } finally {
    buttons.forEach((b) => { b.disabled = false; });
  }
}

/** 上移／下移按鈕：order 是整份清單目前的順序，回傳交換後的新順序給 save */
function moveButtons(name, order, index, from, to, save) {
  const move = async (delta) => {
    const next = [...order];
    [next[index], next[index + delta]] = [next[index + delta], next[index]];
    try {
      await save(next);
      await reload();
    } catch (err) { toast(err.message, 'error'); }
  };
  return [
    iconBtn('up', `${name} 上移`, { title: '上移', disabled: index <= from, onClick: () => move(-1) }),
    iconBtn('down', `${name} 下移`, { title: '下移', disabled: index >= to, onClick: () => move(1) }),
  ];
}

// ================================================================ 「金流」「投資」兩個頁籤
const ZONES_IN_ORDER = ['flow', 'invest', 'backup', 'changes'];
let currentZone = 'flow';

/**
 * 切換設定頁的頁籤（main.js 的 route 呼叫）。section 是網址 #settings/ 後面那段：
 * 頁籤（flow／invest）就切過去；管理區塊（例如 banks）就切到它所在的頁籤（之後 route 再捲到該區塊）；
 * 沒有（主選單點「設定」）就維持上次的頁籤。
 */
export function showSettingsZone(section) {
  if (ZONES_IN_ORDER.includes(section)) currentZone = section;
  else if (section) {
    const zone = $(`#page-settings [data-section="${section}"]`)?.closest('.set-zone');
    if (zone) currentZone = zone.dataset.zone;
  }
  for (const tab of $$('#page-settings .set-tabs [role="tab"]')) {
    const on = tab.dataset.zone === currentZone;
    tab.setAttribute('aria-selected', String(on));
    tab.tabIndex = on ? 0 : -1;
  }
  for (const zone of $$('#page-settings .set-zone')) zone.hidden = zone.dataset.zone !== currentZone;
  // 右側的設定目錄：標示目前頁籤的那一組
  for (const nav of $$('#page-settings .set-index [data-zone]')) nav.classList.toggle('current', nav.dataset.zone === currentZone);
  renderChanges(); // 顯示「異動紀錄」時才會查
}

/** 頁籤列可用 ← → 切換（跟一般頁籤元件一樣） */
function initZoneTabs() {
  const bar = $('#page-settings .set-tabs');
  bar.addEventListener('keydown', (e) => {
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
    const tabs = [...$$('[role="tab"]', bar)];
    const i = tabs.indexOf(document.activeElement);
    if (i < 0) return;
    e.preventDefault();
    const next = tabs[(i + (e.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length];
    next.focus();
    location.hash = next.getAttribute('href');
  });
}

export function initSettings() {
  initZoneTabs();
  initMajors();
  initBanks();
  initCategories();
  initTags();
  initCurrencies();
  initInvestAccounts();
  initInvestCategories();
  initTargets();
  initBackup();
  initChanges();
}

export function renderSettings() {
  renderBankList();
  renderMajorLists();
  renderCategoryList();
  renderTagList();
  renderCurrencyList();
  renderInvestAccountList();
  renderInvestCategoryList();
  renderTargetList();
  renderChanges();
}

// ================================================================ 銀行帳戶種類管理
let bankDlg;
let bankForm;
let editingBank = null;
let bankCurrencyTouched = false;
let bankOpts = {};
let bankDefaultCurrency = BASE_CURRENCY;

function initBanks() {
  bankDlg = $('#dlg-bank');
  bankForm = $('#form-bank');
  wireDialog(bankDlg);
  const F = bankForm.elements;
  $('#bank-add-account').addEventListener('click', () => openBankForm(null));
  enableAddCurrency(F.currency);
  // 新增時，還沒自己選幣別就依名稱猜（例如「甲銀行(美金)」→ 美金）；名稱看不出幣別時用預設的幣別
  F.name.addEventListener('input', () => {
    if (!editingBank && !bankCurrencyTouched) {
      const guessed = guessCurrency(F.name.value);
      F.currency.value = guessed !== BASE_CURRENCY ? guessed : bankDefaultCurrency;
    }
    updateBankHint();
  });
  F.currency.addEventListener('change', () => { bankCurrencyTouched = true; updateBankHint(); });
  bankForm.addEventListener('submit', onBankSubmit);
}

/** 編輯有紀錄的帳戶時改幣別：提醒紀錄的金額會改用新幣別計算（數字不換算） */
function updateBankHint() {
  const F = bankForm.elements;
  const count = editingBank ? store.bankRecords.filter((r) => r.bank_id === editingBank.id).length : 0;
  const changed = editingBank && F.currency.value !== currencyOf(editingBank);
  $('#bank-form-hint').textContent = count && changed
    ? `注意：這個帳戶有 ${fmt(count)} 筆紀錄，改成${CURRENCY_INFO[F.currency.value].label}後，這些紀錄都會當成${CURRENCY_INFO[F.currency.value].label}計算（金額數字不會換算）。`
    : '股票交割帳戶：它的「轉帳」＋「借貸」類別合計，計入資產儀表板「股票累積」的「累積投資股票預備金」。';
}

/**
 * 新增／編輯銀行帳戶的視窗。
 * opts.currency：新增時預設的幣別；opts.onSaved(bank)：存檔後呼叫（記帳表單用來選取新帳戶）。
 */
export function openBankForm(bank, opts = {}) {
  editingBank = bank;
  bankOpts = opts;
  bankDefaultCurrency = CURRENCIES.includes(opts.currency) ? opts.currency : BASE_CURRENCY;
  bankCurrencyTouched = false;
  bankForm.reset();
  showFormError(bankForm, '');
  const F = bankForm.elements;
  F.currency.replaceChildren(...currencyOptionsWithAdd());
  $('#dlg-bank-title').textContent = bank ? `編輯銀行帳戶「${bank.name}」` : '新增銀行帳戶';
  F.name.value = bank ? bank.name : '';
  F.currency.value = bank ? currencyOf(bank) : bankDefaultCurrency;
  F.is_broker.checked = Boolean(bank?.is_broker);
  updateBankHint();
  bankDlg.showModal();
  F.name.focus();
}

async function onBankSubmit(e) {
  e.preventDefault();
  const F = bankForm.elements;
  const fail = (msg, field) => { showFormError(bankForm, msg); field?.focus(); };
  showFormError(bankForm, '');
  const name = F.name.value.trim();
  if (!name) return fail('請輸入銀行帳戶名稱', F.name);
  if (store.banks.some((b) => b.name === name && b.id !== editingBank?.id)) return fail(`已經有名為「${name}」的銀行帳戶`, F.name);
  const payload = { name, currency: F.currency.value, is_broker: F.is_broker.checked };
  const buttons = $$('button[type="submit"]', bankForm);
  buttons.forEach((b) => { b.disabled = true; });
  try {
    const saved = editingBank ? await api.updateBank(editingBank.id, payload) : await api.createBank(payload);
    await reload();
    toast(editingBank ? '已更新銀行帳戶' : `已新增銀行帳戶「${name}」`);
    bankDlg.close();
    bankOpts.onSaved?.(saved);
  } catch (err) {
    showFormError(bankForm, err.message);
  } finally {
    buttons.forEach((b) => { b.disabled = false; });
  }
}

/** 依幣別分組列出；↑ ↓ 在同幣別內調整順序（存的是全部帳戶的順序） */
function renderBankList() {
  const panel = $('#set-banks');
  const box = $('#bank-groups');
  const stats = new Map(bankBalances(store.banks, store.bankRecords).map((b) => [b.bank.id, b]));
  const groups = CURRENCIES.map((cur) => ({ cur, banks: store.banks.filter((b) => currencyOf(b) === cur) })).filter((g) => g.banks.length);
  if (!groups.length) {
    box.replaceChildren(el('p', { class: 'set-empty', text: store.loaded ? '還沒有任何銀行帳戶。' : '載入中…' }));
    return;
  }
  const order = groups.flatMap((g) => g.banks.map((b) => b.id));
  box.replaceChildren(...groups.map(({ cur, banks }) => {
    const first = order.indexOf(banks[0].id);
    const last = order.indexOf(banks[banks.length - 1].id);
    const label = CURRENCY_INFO[cur].label;
    return el('section', { class: 'set-group', 'aria-label': `${label}帳戶` },
      el('div', { class: 'set-group-head' },
        el('h3', {}, `${label}帳戶`, el('span', { class: 'set-group-count', text: `${banks.length} 個` }))),
      el('ul', { class: 'bank-list set-list' }, ...banks.map((bank) => {
        const { count, balance, lastDate } = stats.get(bank.id);
        const investUsers = store.investAccounts.filter((a) => a.bank_id === bank.id).map((a) => a.name);
        const edit = iconBtn('edit', `編輯 ${bank.name}`, { title: '編輯（名稱、幣別、股票交割帳戶）', onClick: () => openBankForm(bank) });
        const del = iconBtn('trash', `刪除 ${bank.name}`, {
          danger: true, disabled: count > 0 || investUsers.length > 0,
          title: count ? `還有 ${fmt(count)} 筆紀錄，不能刪除（可以改名）`
            : investUsers.length ? `投資帳戶「${investUsers.join('、')}」使用中，不能刪除（可以改名）` : '刪除',
          onClick: () => removeBank(bank, panel),
        });
        const note = [
          count ? `餘額 ${CURRENCY_INFO[cur].symbol} ${fmt(balance, cur)}・最近 ${lastDate}` : '',
          investUsers.length ? `投資帳戶：${investUsers.join('、')}` : '',
        ].filter(Boolean).join('・');
        return el('li', {},
          el('span', { class: 'set-name', text: bank.name }),
          bank.is_broker ? el('span', { class: 'cur-badge broker', text: '股票交割', title: '轉帳＋借貸類別計入累積投資股票預備金' }) : null,
          el('span', { class: 'set-note', text: note, title: note || null }),
          el('span', { class: 'bank-count', text: count ? `${fmt(count)} 筆` : '無紀錄' }),
          el('span', { class: 'set-actions' },
            ...moveButtons(bank.name, order, order.indexOf(bank.id), first, last, (ids) => api.orderBanks(ids)), edit, del));
      })));
  }));
}

async function removeBank(bank, panel) {
  const ok = await confirmDialog({
    title: '刪除銀行帳戶',
    message: `確定要刪除「${bank.name}」嗎？`,
    details: [['幣別', CURRENCY_INFO[currencyOf(bank)]?.label || bank.currency], ['紀錄', '無']],
  });
  if (!ok) return;
  try {
    await api.deleteBank(bank.id);
    showFormError(panel, '');
    await reload();
    toast(`已刪除銀行帳戶「${bank.name}」`);
  } catch (err) { showFormError(panel, err.message); }
}

// ================================================================ 收支大項類別、投資增減大項類別
// 預設的大項綁著計算規則，不能改（見使用說明「為什麼預設大項類別是固定的」）；
// 自訂的大項可以新增、編輯、刪除、↑ ↓ 排序，要選一個計算方式（套用哪一個預設大項的規則）。
// 底下有類別的自訂大項不能刪除，也不能換計算方式（伺服器也會檢查）。
const MAJOR_KIND = {
  flow: { label: '收支大項類別', majors: () => FLOW_MAJORS, rules: () => GROUPS, cats: () => CATEGORY_LIST, list: '#major-flow-list', panel: '#set-major-flow' },
  invest: { label: '投資增減大項類別', majors: () => INVEST_MAJORS, rules: () => INVEST_GROUPS, cats: () => store.investCategories, list: '#major-invest-list', panel: '#set-major-invest' },
};
let majorDlg;
let majorForm;
let editingMajor = null;
let majorKind = 'flow';
let majorOpts = {};

function initMajors() {
  majorDlg = $('#dlg-major');
  majorForm = $('#form-major');
  wireDialog(majorDlg);
  majorForm.elements.rule.addEventListener('change', syncMajorForm);
  majorForm.addEventListener('submit', onMajorSubmit);
  $('#major-flow-add').addEventListener('click', () => openMajorForm('flow', null));
  $('#major-invest-add').addEventListener('click', () => openMajorForm('invest', null));
}

function syncMajorForm() {
  const rule = MAJOR_KIND[majorKind].rules().find((g) => g.key === majorForm.elements.rule.value);
  $('#major-rule-hint').textContent = rule ? rule.desc : '自訂的大項類別照所選預設大項的規則計算，例如「保險」選「收支」，底下的類別就和收支一樣各自一張動態資訊卡片。';
}

/** 新增／編輯自訂大項類別的視窗。kind：flow／invest；opts.onSaved(major)：存檔後呼叫（類別表單用來選取新大項） */
export function openMajorForm(kind, major, opts = {}) {
  majorKind = kind;
  editingMajor = major;
  majorOpts = opts;
  majorForm.reset();
  showFormError(majorForm, '');
  const K = MAJOR_KIND[kind];
  const F = majorForm.elements;
  $('#dlg-major-title').textContent = major ? `編輯${K.label}「${major.label}」` : `新增${K.label}`;
  F.rule.replaceChildren(el('option', { value: '', text: '請選擇計算方式', disabled: true }),
    ...K.rules().map((g) => el('option', { value: g.key, text: `同「${g.label}」${g.card ? `：${g.card}` : ''}` })));
  F.name.value = major ? major.label : '';
  F.rule.value = major ? major.rule : '';
  F.note.value = major ? major.note || '' : '';
  const used = major ? K.cats().filter((c) => majorKeyOf(c) === major.key).length : 0;
  F.rule.disabled = used > 0;
  $('#major-used-hint').textContent = used
    ? `底下有 ${fmt(used)} 個類別，不能換計算方式（要換，先把這些類別換到其他大項）。` : '';
  syncMajorForm();
  majorDlg.showModal();
  F.name.focus();
}

async function onMajorSubmit(e) {
  e.preventDefault();
  const F = majorForm.elements;
  const K = MAJOR_KIND[majorKind];
  const fail = (msg, field) => { showFormError(majorForm, msg); field?.focus(); };
  showFormError(majorForm, '');
  const name = F.name.value.trim();
  if (!name) return fail('請輸入大項類別名稱', F.name);
  if (K.majors().some((m) => m.label === name && m.key !== editingMajor?.key)) return fail(`已經有名為「${name}」的${K.label}`, F.name);
  if (!F.rule.value) return fail('請選擇計算方式', F.rule);
  const payload = { kind: majorKind, name, rule: F.rule.value, note: F.note.value.trim() };
  const editing = editingMajor;
  const saved = await saveDialog(majorForm, majorDlg,
    () => (editing ? api.updateMajor(editing.id, payload) : api.createMajor(payload)));
  if (!saved) return;
  toast(editing ? `已更新${K.label}` : `已新增${K.label}「${name}」`);
  majorOpts.onSaved?.({ ...saved, key: `m${saved.id}` });
}

async function removeMajor(kind, m) {
  const K = MAJOR_KIND[kind];
  const ok = await confirmDialog({
    title: `刪除${K.label}`,
    message: `確定要刪除「${m.label}」嗎？`,
    details: [['計算方式', `同「${MAJOR_LABEL[m.rule]}」`], ['說明', m.note || '—'], ['底下的類別', '無']],
  });
  if (!ok) return;
  try {
    await api.deleteMajor(m.id);
    showFormError($(K.panel), '');
    await reload();
    toast(`已刪除${K.label}「${m.label}」`);
  } catch (err) { showFormError($(K.panel), err.message); }
}

/** 大項類別一列：名稱、預設／計算方式、數量方向、底下的類別、說明；自訂的有 ↑ ↓ ✎ 🗑 */
function majorRow(kind, m, customOrder) {
  const names = MAJOR_KIND[kind].cats().filter((c) => majorKeyOf(c) === m.key).map((c) => c.name);
  const sign = kind === 'invest' ? (m.sign ? INVEST_SIGN_LABEL[m.sign] : '正負號各類別自訂') : '';
  const index = customOrder.indexOf(m.id);
  return el('li', { class: 'major-row' + (m.builtin ? ' builtin' : '') },
    el('div', { class: 'major-line' },
      el('span', { class: 'set-name', text: m.label }),
      m.builtin
        ? el('span', { class: 'cur-badge fixed-badge', text: '預設', title: '預設的大項類別綁著計算規則，不能編輯或刪除' })
        : el('span', { class: 'cur-badge', text: `計算方式：${MAJOR_LABEL[m.rule]}`, title: `照「${MAJOR_LABEL[m.rule]}」的規則計算` }),
      sign ? el('span', { class: 'cur-badge sign-badge', text: sign, title: '這個大項的類別的數量方向' }) : null,
      el('span', { class: 'major-items' + (names.length ? '' : ' none'), text: names.length ? names.join('、') : '目前沒有類別' }),
      el('span', { class: 'bank-count', text: `${names.length} 個類別` }),
      m.builtin ? el('span', { class: 'set-actions' }) : el('span', { class: 'set-actions' },
        ...moveButtons(m.label, customOrder, index, 0, customOrder.length - 1, (ids) => api.orderMajors(kind, ids)),
        iconBtn('edit', `編輯 ${m.label}`, { title: '編輯（名稱、計算方式、說明）', onClick: () => openMajorForm(kind, m) }),
        iconBtn('trash', `刪除 ${m.label}`, {
          danger: true, disabled: names.length > 0,
          title: names.length ? `底下還有 ${names.length} 個類別，不能刪除（先把類別換到其他大項）` : '刪除',
          onClick: () => removeMajor(kind, m),
        }))),
    el('p', { class: 'major-desc', text: m.builtin ? m.desc : [m.note, m.desc].filter(Boolean).join('　') }));
}

function renderMajorLists() {
  for (const kind of ['flow', 'invest']) {
    const K = MAJOR_KIND[kind];
    const customOrder = K.majors().filter((m) => !m.builtin).map((m) => m.id);
    $(K.list).replaceChildren(...K.majors().map((m) => majorRow(kind, m, customOrder)));
  }
}

/** 類別表單的大項類別選單：預設、自訂分組，最後是「＋ 新增大項類別…」 */
function majorOptionsWithAdd(kind) {
  const majors = MAJOR_KIND[kind].majors();
  const option = (m) => el('option', { value: m.key, text: m.label });
  const custom = majors.filter((m) => !m.builtin);
  return [
    ...(kind === 'invest' ? [el('option', { value: '', text: '請選擇大項類別', disabled: true })] : []),
    ...(custom.length
      ? [el('optgroup', { label: '預設' }, ...majors.filter((m) => m.builtin).map(option)), el('optgroup', { label: '自訂' }, ...custom.map(option))]
      : majors.map(option)),
    addOptionEl('＋ 新增大項類別…'),
  ];
}
const findMajor = (kind, key) => MAJOR_KIND[kind].majors().find((m) => m.key === key);

// ================================================================ 收支類別管理
let catDlg;
let catForm;
let editingCat = null;
let catOpts = {};
let catSignTouched = false;

function initCategories() {
  catDlg = $('#dlg-category');
  catForm = $('#form-category');
  wireDialog(catDlg);
  const F = catForm.elements;
  F.group.replaceChildren(...majorOptionsWithAdd('flow'));
  // 大項類別選單最後的「＋ 新增大項類別…」：打開新增大項類別的視窗，存檔後選取它（要在 syncCategoryForm 之前掛上）
  enableAddOption(F.group, {
    open: (done) => openMajorForm('flow', null, { onSaved: (m) => done(m.key) }),
    options: () => majorOptionsWithAdd('flow'),
  });
  F.zone.replaceChildren(...ZONES.map((z) => el('option', { value: z.key, text: `${z.label}區` })));
  F.side.replaceChildren(...LOAN_SIDES.map((s) => el('option', { value: s.key, text: s.label, title: s.desc })));
  $('#cat-colors').replaceChildren(...PALETTE.map((c, i) =>
    el('label', { class: 'swatch', title: `顏色 ${i + 1}` },
      el('input', { type: 'radio', name: 'color', value: c, 'aria-label': `顏色 ${i + 1}` }),
      el('span', { style: { '--sw': paletteVar(c) } }))));

  $('#cat-add').addEventListener('click', () => openCategoryForm(null));
  F.group.addEventListener('change', syncCategoryForm);
  // 換卡片分區時，還沒自己選過正負號就跟著分區（收入＋、支出－、其他不限定）
  F.zone.addEventListener('change', () => {
    if (!catSignTouched) setRadio('sign', ZONES.find((z) => z.key === F.zone.value)?.sign ?? 0);
  });
  catForm.addEventListener('change', (e) => { if (e.target.name === 'sign') catSignTouched = true; });
  catForm.addEventListener('submit', onCategorySubmit);
}

const setRadio = (name, value) => {
  for (const input of $$(`input[name="${name}"]`, catForm)) input.checked = input.value === String(value);
};

/** 新類別預設用目前最少用到的顏色（於股市金額、於基金金額固定用 c4、c7） */
function suggestColor(excludeId = null) {
  const used = new Map([['c4', 1], ['c7', 1]]);
  for (const c of CATEGORY_LIST) {
    if (c.group === 'general' && c.id !== excludeId) used.set(c.color, (used.get(c.color) || 0) + 1);
  }
  return PALETTE.reduce((best, c) => ((used.get(c) || 0) < (used.get(best) || 0) ? c : best), PALETTE[0]);
}

/** 依所選大項類別的計算方式，顯示卡片分區／借貸項目／顏色 */
function syncCategoryForm() {
  const F = catForm.elements;
  const rule = majorRule(F.group.value);
  for (const node of $$('.general-only', catForm)) node.hidden = rule !== 'general';
  for (const node of $$('.loan-only', catForm)) node.hidden = rule !== 'loan';
  $('#cat-group-hint').textContent = findMajor('flow', F.group.value)?.desc || '';
}

/**
 * 新增／編輯收支類別的視窗。
 * opts.group：新增時預設的收支大項類別；opts.onSaved(category)：存檔後呼叫（記帳表單用來選取新類別）
 */
export function openCategoryForm(cat, opts = {}) {
  editingCat = cat;
  catOpts = opts;
  catSignTouched = Boolean(cat);
  catForm.reset();
  showFormError(catForm, '');
  const F = catForm.elements;
  $('#dlg-category-title').textContent = cat ? `編輯收支類別「${cat.name}」` : '新增收支類別';
  F.name.value = cat ? cat.name : '';
  F.group.replaceChildren(...majorOptionsWithAdd('flow'));
  F.group.value = cat ? majorKeyOf(cat) : findMajor('flow', opts.group) ? opts.group : 'general';
  F.zone.value = cat?.group === 'general' && cat.zone ? cat.zone : 'expense';
  F.side.value = cat?.group === 'loan' && cat.zone === 'lend' ? 'lend' : 'borrow';
  setRadio('sign', cat ? cat.sign : -1);
  setRadio('color', cat?.color && PALETTE.includes(cat.color) ? cat.color : suggestColor(cat?.id));
  F.note.value = cat ? cat.note : '';
  const count = cat ? store.bankRecords.filter((r) => r.category === cat.name).length : 0;
  $('#cat-rename-hint').textContent = count ? `這個類別有 ${fmt(count)} 筆紀錄；改名後，這些紀錄會一起改成新名稱。` : '';
  syncCategoryForm();
  catDlg.showModal();
  F.name.focus();
}

async function onCategorySubmit(e) {
  e.preventDefault();
  const F = catForm.elements;
  const fail = (msg, field) => { showFormError(catForm, msg); field?.focus(); };
  showFormError(catForm, '');
  const name = F.name.value.trim();
  if (!name) return fail('請輸入類別名稱', F.name);
  const other = CATEGORY_LIST.find((c) => c.name === name && c.id !== editingCat?.id);
  if (other) return fail(`已經有名為「${name}」的收支類別（在「${MAJOR_LABEL[majorKeyOf(other)]}」大項）`, F.name);
  const rule = majorRule(F.group.value);
  if (!rule) return fail('請選擇收支大項類別', F.group);
  const general = rule === 'general';
  const payload = {
    name,
    group: F.group.value,
    zone: general ? F.zone.value : rule === 'loan' ? F.side.value : null,
    sign: Number(F.sign.value || 0),
    color: general ? F.color.value || null : null,
    note: F.note.value.trim(),
  };
  const buttons = $$('button[type="submit"]', catForm);
  buttons.forEach((b) => { b.disabled = true; });
  try {
    let saved;
    if (editingCat) {
      saved = await api.updateCategory(editingCat.id, payload);
      await reload();
      toast(saved.renamed ? `已更新；${fmt(saved.renamed)} 筆紀錄一起改成「${name}」` : '已更新收支類別');
    } else {
      saved = await api.createCategory(payload);
      await reload();
      toast(`已新增收支類別「${name}」`);
    }
    catDlg.close();
    catOpts.onSaved?.(saved);
  } catch (err) {
    showFormError(catForm, err.message);
  } finally {
    buttons.forEach((b) => { b.disabled = false; });
  }
}

function renderCategoryList() {
  const panel = $('#set-categories');
  const counts = countBy(store.bankRecords, (r) => r.category);
  const order = CATEGORY_LIST.map((c) => c.id);
  $('#cat-groups').replaceChildren(...FLOW_MAJORS.map((g) => {
    const cats = CATEGORY_LIST.filter((c) => majorKeyOf(c) === g.key);
    const first = order.indexOf(cats[0]?.id);
    const last = order.indexOf(cats[cats.length - 1]?.id);
    return el('section', { class: 'set-group', 'aria-label': `收支大項類別：${g.label}` },
      el('div', { class: 'set-group-head' },
        el('h3', {}, g.label, el('span', { class: 'set-group-count', text: `${cats.length} 個` })),
        el('span', { class: 'set-group-desc', text: g.desc })),
      cats.length
        ? el('ul', { class: 'bank-list set-list' }, ...cats.map((c) => {
          const count = counts.get(c.name) || 0;
          const index = order.indexOf(c.id);
          const edit = iconBtn('edit', `編輯 ${c.name}`, {
            title: c.group === 'loan' ? '編輯（改名、收支大項類別、借貸項目、正負號、說明）' : '編輯（改名、收支大項類別、卡片分區、正負號、顏色、說明）',
            onClick: () => openCategoryForm(c),
          });
          const del = iconBtn('trash', `刪除 ${c.name}`, {
            danger: true, disabled: count > 0,
            title: count ? `還有 ${fmt(count)} 筆紀錄，不能刪除（可以改名）` : '刪除',
            onClick: () => removeCategory(c, panel),
          });
          return el('li', {},
            el('span', { class: 'dot', style: { background: CATEGORY_COLOR[c.name] || 'var(--text-3)' } }),
            el('span', { class: 'set-name', text: c.name }),
            c.group === 'general' ? el('span', { class: 'cur-badge', text: `${ZONE_LABEL[c.zone] || '其他'}區`, title: '動態資訊卡片的分區' }) : null,
            c.group === 'loan' ? el('span', {
              class: 'cur-badge', text: LOAN_SIDE_LABEL[c.zone === 'lend' ? 'lend' : 'borrow'], title: '借貸項目：金流紀錄頁「借貸」固定資訊卡片的哪一項',
            }) : null,
            el('span', { class: 'cur-badge sign-badge', text: SIGN_LABEL[c.sign] ?? '不限定', title: c.sign ? '這個類別的紀錄只能是' + (c.sign > 0 ? '收入（＋）' : '支出（－）') : '每筆紀錄自己選收入或支出' }),
            el('span', { class: 'set-note', text: c.note || '', title: c.note || null }),
            el('span', { class: 'bank-count', text: count ? `${fmt(count)} 筆` : '無紀錄' }),
            el('span', { class: 'set-actions' },
              ...moveButtons(c.name, order, index, first, last, (ids) => api.orderCategories(ids)), edit, del));
        }))
        : el('p', { class: 'set-empty', text: '這個大項目前沒有類別。' }));
  }));
}

async function removeCategory(c, panel) {
  const ok = await confirmDialog({
    title: '刪除收支類別',
    message: `確定要刪除「${c.name}」嗎？`,
    details: [['收支大項類別', MAJOR_LABEL[majorKeyOf(c)]], ['正負號', SIGN_LABEL[c.sign] ?? '不限定'], ['紀錄', '無']],
  });
  if (!ok) return;
  try {
    await api.deleteCategory(c.id);
    showFormError(panel, '');
    await reload();
    toast(`已刪除收支類別「${c.name}」`);
  } catch (err) { showFormError(panel, err.message); }
}

// ================================================================ 標籤管理（統計明細）
// 標籤設關鍵字，明細內容含有其中一個的紀錄自動有這個標籤（伺服器算好放在紀錄的 tag_ids）；個別紀錄在記帳表單另外加上或拿掉。
// 刪除標籤不影響紀錄本身，所以有紀錄在用也可以刪除。
let tagDlg;
let tagForm;
let editingTag = null;
let tagOpts = {};

function initTags() {
  tagDlg = $('#dlg-tag');
  tagForm = $('#form-tag');
  wireDialog(tagDlg);
  $('#tag-add').addEventListener('click', () => openTagForm(null));
  tagForm.elements.keywords.addEventListener('input', renderTagPreview);
  tagForm.addEventListener('submit', onTagSubmit);
}

/** 輸入關鍵字時，馬上列出會對到幾筆、最常見的是哪些明細 */
function renderTagPreview() {
  const keywords = splitKeywords(tagForm.elements.keywords.value);
  const box = $('#tag-preview');
  box.hidden = !keywords.length;
  if (!keywords.length) return;
  const hits = store.bankRecords.filter((r) => matchKeywords(r.description, keywords));
  // 依明細內容歸類（去掉數字、括號裡的字、頭尾的符號，例如每月的薪水算同一種），由多到少
  const kindOf = (text) => text.replace(/[（(][^()（）]*[)）]/g, '').replace(/[\d/~～.*\-]+/g, '')
    .replace(/^[\s+＋、,]+|[\s+＋、,]+$/g, '') || text;
  const kinds = [...countBy(hits, (r) => kindOf(r.description))]
    .sort((a, b) => b[1] - a[1]);
  const none = keywords.filter((k) => !hits.some((r) => matchKeywords(r.description, [k])));
  box.replaceChildren(
    el('p', {}, '符合的明細 ', el('strong', { text: fmt(hits.length) }), ' 筆'),
    kinds.length ? el('ul', {}, ...kinds.slice(0, 8).map(([text, n]) => el('li', {}, el('span', { text }), el('span', { text: `${fmt(n)} 筆` })))) : '',
    kinds.length > 8 ? el('p', { class: 'more', text: `還有 ${fmt(kinds.length - 8)} 種明細` }) : '',
    none.length && hits.length ? el('p', { class: 'more', text: `目前沒有對到：${none.join('、')}` }) : '');
}

/** 新增／編輯標籤的視窗。opts.onSaved(tag)：存檔後呼叫（記帳表單用來選取新標籤） */
export function openTagForm(tag, opts = {}) {
  editingTag = tag;
  tagOpts = opts;
  tagForm.reset();
  showFormError(tagForm, '');
  const F = tagForm.elements;
  $('#dlg-tag-title').textContent = tag ? `編輯標籤「${tag.name}」` : '新增標籤';
  F.name.value = tag ? tag.name : '';
  F.keywords.value = tag ? tag.keywords.join('、') : '';
  F.note.value = tag ? tag.note : '';
  renderTagPreview();
  tagDlg.showModal();
  F.name.focus();
}

async function onTagSubmit(e) {
  e.preventDefault();
  const F = tagForm.elements;
  showFormError(tagForm, '');
  const name = F.name.value.trim();
  if (!name) { showFormError(tagForm, '請輸入標籤名稱'); F.name.focus(); return; }
  const payload = { name, keywords: splitKeywords(F.keywords.value), note: F.note.value.trim() };
  const editing = editingTag;
  const saved = await saveDialog(tagForm, tagDlg, () => (editing ? api.updateTag(editing.id, payload) : api.createTag(payload)));
  if (!saved) return;
  toast(editing ? '已更新標籤' : `已新增標籤「${name}」`);
  tagOpts.onSaved?.(saved);
}

/** 單一清單（依設定的順序）：名稱、關鍵字、合計（依幣別分開）、筆數（按了到金流紀錄看明細） */
function renderTagList() {
  const panel = $('#set-tags');
  const box = $('#tag-box');
  if (!TAGS.length) {
    box.replaceChildren(el('p', { class: 'set-empty', text: store.loaded ? '還沒有任何標籤。按右上的「新增標籤」，輸入名稱和關鍵字，馬上就能看到統計。' : '載入中…' }));
    return;
  }
  const totals = tagTotals(store.bankRecords);
  const order = TAGS.map((t) => t.id);
  box.replaceChildren(el('ul', { class: 'bank-list set-list tag-list' }, ...TAGS.map((t, index) => {
    const sums = totals.get(t.id);
    const count = CURRENCIES.reduce((n, cur) => n + sums[cur].count, 0);
    const words = t.keywords.join('、');
    const show = el('button', { type: 'button', class: 'btn link sm', text: `${fmt(count)} 筆`, title: `到「金流紀錄」看「${t.name}」的明細` });
    show.addEventListener('click', () => document.dispatchEvent(new CustomEvent('show-tag', { detail: t.id })));
    return el('li', {},
      el('span', { class: 'set-name', text: t.name }),
      el('span', { class: 'set-note', text: [words ? `關鍵字：${words}` : '沒有關鍵字（只有個別加上的紀錄）', t.note].filter(Boolean).join('・'), title: [words, t.note].filter(Boolean).join('\n') || null }),
      el('span', { class: 'tag-sum' }, ...(count ? inlineByCurrency(sums) : [])),
      el('span', { class: 'bank-count' }, count ? show : '無紀錄'),
      el('span', { class: 'set-actions' },
        ...moveButtons(t.name, order, index, 0, order.length - 1, (ids) => api.orderTags(ids)),
        iconBtn('edit', `編輯 ${t.name}`, { title: '編輯（名稱、關鍵字、說明）', onClick: () => openTagForm(t) }),
        iconBtn('trash', `刪除 ${t.name}`, { danger: true, title: '刪除', onClick: () => removeTag(t, count, panel) })));
  })));
}

async function removeTag(t, count, panel) {
  const ok = await confirmDialog({
    title: '刪除標籤',
    message: `確定要刪除「${t.name}」嗎？金流紀錄本身不受影響，只是不再有這個標籤。`,
    details: [['關鍵字', t.keywords.join('、') || '—'], ['紀錄', `${fmt(count)} 筆`]],
  });
  if (!ok) return;
  try {
    await api.deleteTag(t.id);
    showFormError(panel, '');
    await reload();
    toast(`已刪除標籤「${t.name}」`);
  } catch (err) { showFormError(panel, err.message); }
}

// ================================================================ 投資帳戶種類管理
// 放投資的帳戶（證券戶、複委託、基金平台…），只記投資標的的增減，所以沒有自己的幣別（看各投資標的）。
// 每個投資帳戶要選一個銀行帳戶（資金進出用）。單一清單，↑ ↓ 調整順序。
// 「投資管理」的紀錄存的是 id，改名不影響紀錄；有投資紀錄的不能刪除。
let accDlg;
let accForm;
let editingAcc = null;
let accOpts = {};

function initInvestAccounts() {
  accDlg = $('#dlg-invest-account');
  accForm = $('#form-invest-account');
  wireDialog(accDlg);
  const F = accForm.elements;
  $('#inv-acc-add').addEventListener('click', () => openInvestAccountForm(null));
  // 銀行帳戶選單最後的「＋ 新增銀行帳戶…」：打開新增銀行帳戶的視窗，存檔後選取新帳戶
  enableAddOption(F.bank_id, {
    open: (done) => openBankForm(null, { onSaved: (bank) => done(bank.id) }),
    options: bankOptionsWithAdd,
  });
  // 選好銀行帳戶後，清掉之前「請選擇銀行帳戶」的錯誤訊息
  F.bank_id.addEventListener('change', () => showFormError(accForm, ''));
  accForm.addEventListener('submit', onInvestAccountSubmit);
}

/** 新增／編輯投資帳戶的視窗。opts.onSaved(account)：存檔後呼叫（之後的投資表單用來選取新帳戶） */
export function openInvestAccountForm(acc, opts = {}) {
  editingAcc = acc;
  accOpts = opts;
  accForm.reset();
  showFormError(accForm, '');
  const F = accForm.elements;
  F.bank_id.replaceChildren(...bankOptionsWithAdd());
  $('#dlg-invest-account-title').textContent = acc ? `編輯投資帳戶「${acc.name}」` : '新增投資帳戶';
  F.name.value = acc ? acc.name : '';
  F.bank_id.value = acc && store.banks.some((b) => b.id === acc.bank_id) ? String(acc.bank_id) : '';
  F.note.value = acc ? acc.note : '';
  accDlg.showModal();
  F.name.focus();
}

async function onInvestAccountSubmit(e) {
  e.preventDefault();
  const F = accForm.elements;
  const fail = (msg, field) => { showFormError(accForm, msg); field?.focus(); };
  showFormError(accForm, '');
  const name = F.name.value.trim();
  if (!name) return fail('請輸入投資帳戶名稱', F.name);
  if (store.investAccounts.some((a) => a.name === name && a.id !== editingAcc?.id)) return fail(`已經有名為「${name}」的投資帳戶`, F.name);
  const bankId = Number(F.bank_id.value);
  if (!store.banks.some((b) => b.id === bankId)) return fail('請選擇銀行帳戶（沒有的話從選單最後的「＋ 新增銀行帳戶…」新增）', F.bank_id);
  const payload = { name, bank_id: bankId, note: F.note.value.trim() };
  const editing = editingAcc;
  const saved = await saveDialog(accForm, accDlg,
    () => (editing ? api.updateInvestAccount(editing.id, payload) : api.createInvestAccount(payload)));
  if (!saved) return;
  toast(editing ? '已更新投資帳戶' : `已新增投資帳戶「${name}」`);
  accOpts.onSaved?.(saved);
}

/** 單一清單（依設定的順序），↑ ↓ 調整順序 */
function renderInvestAccountList() {
  const panel = $('#set-invest-accounts');
  const box = $('#inv-acc-box');
  if (!store.investLoaded) {
    box.replaceChildren(el('p', { class: 'set-empty', text: store.loaded ? '請重新啟動「資產管理工具」後再使用。' : '載入中…' }));
    return;
  }
  const list = store.investAccounts;
  if (!list.length) {
    box.replaceChildren(el('p', { class: 'set-empty', text: '還沒有任何投資帳戶。按右上的「新增投資帳戶」新增，例如證券戶、複委託、基金平台。' }));
    return;
  }
  const order = list.map((a) => a.id);
  const counts = countBy(store.investRecords, (r) => r.account_id);
  box.replaceChildren(el('ul', { class: 'bank-list set-list' }, ...list.map((a, index) => {
    const bank = bankOf(a);
    const count = counts.get(a.id) || 0;
    return el('li', {},
      el('span', { class: 'set-name', text: a.name }),
      bank
        ? el('span', { class: 'cur-badge', text: bank.name, title: `銀行帳戶：${bank.name}` })
        : el('span', { class: 'cur-badge missing', text: '未選銀行帳戶', title: '按 ✎ 編輯，選擇銀行帳戶' }),
      el('span', { class: 'set-note', text: a.note || '', title: a.note || null }),
      el('span', { class: 'bank-count', text: count ? `${fmt(count)} 筆紀錄` : '無紀錄' }),
      el('span', { class: 'set-actions' },
        ...moveButtons(a.name, order, index, 0, order.length - 1, (ids) => api.orderInvestAccounts(ids)),
        iconBtn('edit', `編輯 ${a.name}`, { title: '編輯（名稱、銀行帳戶、說明）', onClick: () => openInvestAccountForm(a) }),
        iconBtn('trash', `刪除 ${a.name}`, {
          danger: true, disabled: count > 0, title: count ? `還有 ${fmt(count)} 筆投資紀錄，不能刪除（可以改名）` : '刪除',
          onClick: () => removeInvestAccount(a, panel),
        })));
  })));
}

/** 投資帳戶選的銀行帳戶（舊資料沒選時是 undefined） */
const bankOf = (a) => store.banks.find((b) => b.id === a.bank_id);

async function removeInvestAccount(a, panel) {
  const ok = await confirmDialog({
    title: '刪除投資帳戶',
    message: `確定要刪除「${a.name}」嗎？`,
    details: [['銀行帳戶', bankOf(a)?.name || '未選'], ['說明', a.note || '—'], ['投資紀錄', '無']],
  });
  if (!ok) return;
  try {
    await api.deleteInvestAccount(a.id);
    showFormError(panel, '');
    await reload();
    toast(`已刪除投資帳戶「${a.name}」`);
  } catch (err) { showFormError(panel, err.message); }
}

// ================================================================ 投資增減類別管理
// 投資增加／減少的原因（買進、賣出、配股…）。每個類別選一個投資增減大項類別（決定持倉與成本怎麼算），依大項分組列出。
// 正負號同收支類別：＋ 增／－ 減 固定方向，不限定每筆自己選；增倉、減倉、做空增倉、做空減倉的正負號跟著大項，只有其他增減自己選。
// 「對應的金流紀錄」（選填，多選）：「於股市」「於基金」組的收支類別；「投資管理」新增／編輯這個類別的紀錄時，
// 從這些類別的金流紀錄挑選對應的金流（關聯金流、算損益用）。
// 「投資管理」的紀錄存的是 id，改名不影響紀錄；有投資紀錄的不能刪除。
let icatDlg;
let icatForm;
let editingIcat = null;
let icatOpts = {};
let icatCashSelect;
/** 「對應的金流紀錄」可以選的收支大項類別 */
const CASH_GROUPS = ['stock', 'fund'];

/** 投資增減類別「對應的金流紀錄」的收支類別名稱（依收支類別的順序；已刪除或換組的不算） */
export const cashCategoryNames = (icat) => (icat?.cash_category_ids || [])
  .map((id) => CATEGORY_LIST.find((c) => c.id === id))
  .filter((c) => c && CASH_GROUPS.includes(c.group)).map((c) => c.name);

function initInvestCategories() {
  icatDlg = $('#dlg-invest-category');
  icatForm = $('#form-invest-category');
  wireDialog(icatDlg);
  $('#inv-cat-add').addEventListener('click', () => openInvestCategoryForm(null));
  // 多選下拉，最後是「＋ 新增收支類別…」：新增後（在「於股市」「於基金」組的話）直接勾選
  icatCashSelect = new MultiSelect($('#inv-cat-cash-ms'), {
    labelId: 'inv-cat-cash-label', allText: '不設定', unit: '項', groupSelect: true,
    hint: '可多選，不勾＝不設定', textLimit: 30, addText: '＋ 新增收支類別…',
    onAdd: () => openCategoryForm(null, {
      group: 'stock',
      onSaved: (c) => {
        syncCashCategoryOptions();
        if (CASH_GROUPS.includes(c.group)) icatCashSelect.setValue([...icatCashSelect.value, String(c.id)]);
      },
    }),
  });
  const F = icatForm.elements;
  F.group.replaceChildren(...majorOptionsWithAdd('invest'));
  enableAddOption(F.group, {
    open: (done) => openMajorForm('invest', null, { onSaved: (m) => done(m.key) }),
    options: () => majorOptionsWithAdd('invest'),
  });
  F.group.addEventListener('change', () => { showFormError(icatForm, ''); syncInvestCategoryForm(); });
  icatForm.addEventListener('submit', onInvestCategorySubmit);
}

/** 依大項類別顯示說明；固定正負號的大項鎖住正負號 */
function syncInvestCategoryForm() {
  const F = icatForm.elements;
  const group = findMajor('invest', F.group.value);
  $('#inv-cat-group-hint').textContent = group ? group.desc : '增倉、減倉、做空增倉、做空減倉（和照它們計算的自訂大項）的正負號固定；其他增減的正負號自己選。';
  const radios = $$('input[name="sign"]', icatForm);
  for (const input of radios) {
    input.disabled = Boolean(group?.sign);
    if (group?.sign) input.checked = input.value === String(group.sign);
  }
  $('.chips', $('#inv-cat-sign-label').parentElement).classList.toggle('locked', Boolean(group?.sign));
  $('#inv-cat-sign-hint').textContent = group?.sign
    ? `「${group.label}」的類別固定是${group.sign > 0 ? '增加（＋）' : '減少（－）'}。`
    : '＋ 增／－ 減：這個類別的紀錄只能是增加／減少；不限定：每筆自己選。';
}

/** 「對應的金流紀錄」的選項：計算方式是「於股市」「於基金」的收支類別，依大項類別分組 */
function syncCashCategoryOptions() {
  icatCashSelect.setGroups(FLOW_MAJORS.filter((m) => CASH_GROUPS.includes(m.rule)).map((m) => ({
    label: m.label,
    items: CATEGORY_LIST.filter((c) => majorKeyOf(c) === m.key).map((c) => ({ value: String(c.id), label: c.name })),
  })).filter((g) => g.items.length));
}

/** 新增／編輯投資增減類別的視窗。新增時正負號不預選，一定要自己選。opts.onSaved(category)：存檔後呼叫 */
export function openInvestCategoryForm(cat, opts = {}) {
  editingIcat = cat;
  icatOpts = opts;
  icatForm.reset();
  showFormError(icatForm, '');
  const F = icatForm.elements;
  $('#dlg-invest-category-title').textContent = cat ? `編輯投資增減類別「${cat.name}」` : '新增投資增減類別';
  F.name.value = cat ? cat.name : '';
  F.group.replaceChildren(...majorOptionsWithAdd('invest'));
  F.group.value = cat && findMajor('invest', majorKeyOf(cat)) ? majorKeyOf(cat) : findMajor('invest', opts.group) ? opts.group : '';
  for (const input of $$('input[name="sign"]', icatForm)) input.checked = Boolean(cat) && input.value === String(cat.sign);
  syncInvestCategoryForm();
  syncCashCategoryOptions();
  icatCashSelect.close();
  icatCashSelect.setValue((cat?.cash_category_ids || []).map(String));
  F.note.value = cat ? cat.note : '';
  icatDlg.showModal();
  F.name.focus();
}

async function onInvestCategorySubmit(e) {
  e.preventDefault();
  const F = icatForm.elements;
  const fail = (msg, field) => { showFormError(icatForm, msg); field?.focus(); };
  showFormError(icatForm, '');
  const name = F.name.value.trim();
  if (!name) return fail('請輸入類別名稱', F.name);
  if (store.investCategories.some((c) => c.name === name && c.id !== editingIcat?.id)) return fail(`已經有名為「${name}」的投資增減類別`, F.name);
  const group = findMajor('invest', F.group.value);
  if (!group) return fail('請選擇投資增減大項類別', F.group);
  const sign = group.sign || (F.sign.value === '' ? null : Number(F.sign.value));
  if (sign === null) return fail('請選擇正負號（＋ 增、－ 減或不限定）', $('input[name="sign"]', icatForm));
  const payload = {
    name, group: group.key, sign, note: F.note.value.trim(), cash_category_ids: icatCashSelect.value.map(Number),
  };
  const editing = editingIcat;
  const saved = await saveDialog(icatForm, icatDlg,
    () => (editing ? api.updateInvestCategory(editing.id, payload) : api.createInvestCategory(payload)));
  if (!saved) return;
  toast(editing ? '已更新投資增減類別' : `已新增投資增減類別「${name}」`);
  icatOpts.onSaved?.(saved);
}

/** 依投資增減大項類別分組（同收支類別管理）；↑ ↓ 只在同一個大項裡調整順序 */
function renderInvestCategoryList() {
  const panel = $('#set-invest-categories');
  const box = $('#inv-cat-box');
  if (!store.investLoaded) {
    box.replaceChildren(el('p', { class: 'set-empty', text: store.loaded ? '請重新啟動「資產管理工具」後再使用。' : '載入中…' }));
    return;
  }
  const list = store.investCategories;
  const order = list.map((c) => c.id);
  const counts = countBy(store.investRecords, (r) => r.category_id);
  box.replaceChildren(...INVEST_MAJORS.map((g) => {
    const cats = list.filter((c) => majorKeyOf(c) === g.key);
    const first = order.indexOf(cats[0]?.id);
    const last = order.indexOf(cats[cats.length - 1]?.id);
    return el('section', { class: 'set-group', 'aria-label': `投資增減大項類別：${g.label}` },
      el('div', { class: 'set-group-head' },
        el('h3', {}, g.label, el('span', { class: 'set-group-count', text: `${cats.length} 個` })),
        el('span', { class: 'set-group-desc', text: g.desc })),
      cats.length
        ? el('ul', { class: 'bank-list set-list' }, ...cats.map((c) => {
          const cash = cashCategoryNames(c);
          const index = order.indexOf(c.id);
          return el('li', {},
            el('span', { class: 'set-name', text: c.name }),
            el('span', {
              class: 'cur-badge sign-badge', text: INVEST_SIGN_LABEL[c.sign] ?? '不限定',
              title: c.sign ? `這個類別的紀錄只能是${c.sign > 0 ? '增加（＋）' : '減少（－）'}` : '每筆紀錄自己選增加或減少',
            }),
            el('span', {
              class: 'set-cash' + (cash.length ? '' : ' none'), text: cash.length ? `金流：${cash.join('、')}` : '金流：不設定',
              title: cash.length ? `對應的金流紀錄：${cash.join('、')}` : '沒有設定對應的金流紀錄（例如配股沒有金流）',
            }),
            el('span', { class: 'set-note', text: c.note || '', title: c.note || null }),
            el('span', { class: 'bank-count', text: counts.get(c.id) ? `${fmt(counts.get(c.id))} 筆` : '無紀錄' }),
            el('span', { class: 'set-actions' },
              ...moveButtons(c.name, order, index, first, last, (ids) => api.orderInvestCategories(ids)),
              iconBtn('edit', `編輯 ${c.name}`, { title: '編輯（名稱、大項類別、正負號、對應的金流紀錄、說明）', onClick: () => openInvestCategoryForm(c) }),
              iconBtn('trash', `刪除 ${c.name}`, {
                danger: true, disabled: counts.has(c.id),
                title: counts.has(c.id) ? `還有 ${fmt(counts.get(c.id))} 筆投資紀錄，不能刪除（可以改名）` : '刪除',
                onClick: () => removeInvestCategory(c, panel),
              })));
        }))
        : el('p', { class: 'set-empty', text: g.key === 'other' ? '這個大項目前沒有類別（例如配股、基金管理費）。' : '這個大項目前沒有類別。' }));
  }));
}

async function removeInvestCategory(c, panel) {
  const ok = await confirmDialog({
    title: '刪除投資增減類別',
    message: `確定要刪除「${c.name}」嗎？`,
    details: [['大項類別', MAJOR_LABEL[majorKeyOf(c)] || '—'], ['正負號', INVEST_SIGN_LABEL[c.sign] ?? '不限定'],
      ['對應的金流紀錄', cashCategoryNames(c).join('、') || '不設定'],
      ['說明', c.note || '—'], ['投資紀錄', '無']],
  });
  if (!ok) return;
  try {
    await api.deleteInvestCategory(c.id);
    showFormError(panel, '');
    await reload();
    toast(`已刪除投資增減類別「${c.name}」`);
  } catch (err) { showFormError(panel, err.message); }
}

// ================================================================ 投資標的管理
// 「投資管理」紀錄的投資標的。依類型分組、依名稱排序（數量多，不用 ↑ ↓），可搜尋。
// 投資紀錄存的是 id，改名後紀錄直接顯示新名稱。
let targetDlg;
let targetForm;
let editingTarget = null;
let targetOpts = {};
let targetQuery = '';

function initTargets() {
  targetDlg = $('#dlg-target');
  targetForm = $('#form-target');
  wireDialog(targetDlg);
  targetForm.elements.kind.replaceChildren(...TARGET_KINDS.map((k) => el('option', { value: k.key, text: k.label })));
  $('#target-add').addEventListener('click', () => openTargetForm(null));
  enableAddCurrency(targetForm.elements.currency);
  $('#target-search').addEventListener('input', (e) => {
    targetQuery = e.target.value.trim().toLowerCase();
    renderTargetList();
  });
  targetForm.addEventListener('submit', onTargetSubmit);
}

/**
 * 新增／編輯投資標的的視窗。
 * opts.currency：新增時預設的幣別；opts.onSaved(target)：存檔後呼叫（投資管理表單用來選取新標的）。
 */
export function openTargetForm(target, opts = {}) {
  editingTarget = target;
  targetOpts = opts;
  targetForm.reset();
  showFormError(targetForm, '');
  const F = targetForm.elements;
  F.currency.replaceChildren(...currencyOptionsWithAdd());
  $('#dlg-target-title').textContent = target ? `編輯投資標的「${target.name}」` : '新增投資標的';
  F.name.value = target ? target.name : '';
  F.code.value = target ? target.code : '';
  F.kind.value = target ? target.kind : 'stock';
  F.currency.value = target && CURRENCIES.includes(target.currency) ? target.currency
    : CURRENCIES.includes(opts.currency) ? opts.currency : BASE_CURRENCY;
  F.note.value = target ? target.note : '';
  const count = target ? store.investRecords.filter((r) => r.target_id === target.id).length : 0;
  $('#target-rename-hint').textContent = count ? `這個投資標的有 ${fmt(count)} 筆投資紀錄；改名後，這些紀錄會一起顯示新名稱。` : '';
  targetDlg.showModal();
  F.name.focus();
}

async function onTargetSubmit(e) {
  e.preventDefault();
  const F = targetForm.elements;
  const fail = (msg, field) => { showFormError(targetForm, msg); field?.focus(); };
  showFormError(targetForm, '');
  const name = F.name.value.trim();
  if (!name) return fail('請輸入投資標的名稱', F.name);
  if (store.targets.some((t) => t.name === name && t.id !== editingTarget?.id)) return fail(`已經有名為「${name}」的投資標的`, F.name);
  const payload = { name, code: F.code.value.trim(), kind: F.kind.value, currency: F.currency.value, note: F.note.value.trim() };
  const buttons = $$('button[type="submit"]', targetForm);
  buttons.forEach((b) => { b.disabled = true; });
  try {
    let saved;
    if (editingTarget) {
      saved = await api.updateTarget(editingTarget.id, payload);
      await reload();
      toast('已更新投資標的');
    } else {
      saved = await api.createTarget(payload);
      await reload();
      toast(`已新增投資標的「${name}」`);
    }
    targetDlg.close();
    targetOpts.onSaved?.(saved);
  } catch (err) {
    showFormError(targetForm, err.message);
  } finally {
    buttons.forEach((b) => { b.disabled = false; });
  }
}

function renderTargetList() {
  const panel = $('#set-targets');
  const box = $('#target-groups');
  if (!store.targetsLoaded) {
    box.replaceChildren(el('p', { class: 'set-empty', text: store.loaded ? '請重新啟動「資產管理工具」後再使用。' : '載入中…' }));
    return;
  }
  // 筆數、目前持有數量看投資紀錄
  const counts = countBy(store.investRecords, (r) => r.target_id);
  const held = store.investRecords.reduce((m, r) => m.set(r.target_id, (m.get(r.target_id) || 0) + r.quantity), new Map());
  const nf = new Intl.NumberFormat('zh-TW', { maximumFractionDigits: 4 });
  const q = targetQuery;
  const match = (t) => !q || t.name.toLowerCase().includes(q) || t.code.toLowerCase().includes(q);
  const sorted = [...store.targets].sort((a, b) => a.name.localeCompare(b.name, 'zh-Hant'));
  const groups = TARGET_KINDS.map((k) => ({ ...k, items: sorted.filter((t) => (t.kind || 'stock') === k.key && match(t)) }))
    .filter((g) => g.items.length);
  if (!groups.length) {
    box.replaceChildren(el('p', { class: 'set-empty', text: q ? `沒有名稱或代號含「${q}」的投資標的。` : '還沒有任何投資標的。' }));
    return;
  }
  box.replaceChildren(...groups.map((g) =>
    el('section', { class: 'set-group', 'aria-label': g.label },
      el('div', { class: 'set-group-head' },
        el('h3', {}, g.label, el('span', { class: 'set-group-count', text: `${g.items.length} 個` }))),
      el('ul', { class: 'bank-list set-list' }, ...g.items.map((t) => {
        const count = counts.get(t.id) || 0;
        const holding = Math.round((held.get(t.id) || 0) * 1e4) / 1e4;
        const edit = iconBtn('edit', `編輯 ${t.name}`, { title: '編輯（名稱、代號、類型、幣別、說明）', onClick: () => openTargetForm(t) });
        const del = iconBtn('trash', `刪除 ${t.name}`, {
          danger: true, disabled: count > 0,
          title: count ? `還有 ${fmt(count)} 筆投資紀錄，不能刪除（可以改名）` : '刪除',
          onClick: () => removeTarget(t, panel),
        });
        return el('li', {},
          el('span', { class: 'set-name', text: t.name }),
          t.code ? el('span', { class: 'cur-badge', text: t.code, title: '代號' }) : null,
          el('span', { class: 'cur-badge', text: CURRENCY_INFO[t.currency]?.label || t.currency, title: '幣別' }),
          holding ? el('span', {
            class: 'cur-badge broker', text: `持有 ${nf.format(holding)} ${quantityUnit(t.kind)}`, title: '投資紀錄的數量合計',
          }) : null,
          el('span', { class: 'set-note', text: t.note || '', title: t.note || null }),
          el('span', { class: 'bank-count', text: count ? `${fmt(count)} 筆紀錄` : '無紀錄' }),
          el('span', { class: 'set-actions' }, edit, del));
      })))));
}

async function removeTarget(t, panel) {
  const ok = await confirmDialog({
    title: '刪除投資標的',
    message: `確定要刪除「${t.name}」嗎？`,
    details: [['代號', t.code || '—'], ['幣別', CURRENCY_INFO[t.currency]?.label || t.currency], ['投資紀錄', '無']],
  });
  if (!ok) return;
  try {
    await api.deleteTarget(t.id);
    showFormError(panel, '');
    await reload();
    toast(`已刪除投資標的「${t.name}」`);
  } catch (err) { showFormError(panel, err.message); }
}

// ================================================================ 幣別管理
let curDlg;
let curForm;
let editingCur = null;
let curOpts = {};

const sampleAmount = (decimals) => (decimals === 2 ? '1,234.50' : '1,235');

function initCurrencies() {
  curDlg = $('#dlg-currency');
  curForm = $('#form-currency');
  wireDialog(curDlg);
  $('#cur-add').addEventListener('click', () => openCurrencyForm(null));
  curForm.addEventListener('input', (e) => {
    if (e.target.name === 'code') e.target.value = e.target.value.toUpperCase().replace(/[^A-Z]/g, '');
    updateCurrencyPreview();
  });
  curForm.addEventListener('submit', onCurrencySubmit);
}

function updateCurrencyPreview() {
  const F = curForm.elements;
  const symbol = F.symbol.value.trim() || '符號';
  $('#cur-preview').textContent = `金額顯示範例：${symbol} ${sampleAmount(F.decimals.checked ? 2 : 0)}`;
}

/** 新增／編輯幣別的視窗。opts.onSaved(currency)：存檔後呼叫（各幣別選單用來選取新幣別） */
export function openCurrencyForm(cur, opts = {}) {
  editingCur = cur;
  curOpts = opts;
  curForm.reset();
  showFormError(curForm, '');
  const F = curForm.elements;
  $('#dlg-currency-title').textContent = cur ? `編輯幣別「${cur.label}」` : '新增幣別';
  F.code.value = cur ? cur.code : '';
  F.code.disabled = Boolean(cur);
  $('#cur-code-hint').textContent = cur ? '代碼建立後不能修改。' : '英文 3 碼（國際代碼），例如 EUR、CNY、HKD。建立後不能修改。';
  F.label.value = cur ? cur.label : '';
  F.symbol.value = cur ? cur.symbol : '';
  F.decimals.checked = cur ? cur.decimals === 2 : false;
  updateCurrencyPreview();
  curDlg.showModal();
  (cur ? F.label : F.code).focus();
}

async function onCurrencySubmit(e) {
  e.preventDefault();
  const F = curForm.elements;
  const fail = (msg, field) => { showFormError(curForm, msg); field?.focus(); };
  showFormError(curForm, '');
  const code = F.code.value.trim().toUpperCase();
  const label = F.label.value.trim();
  const symbol = F.symbol.value.trim();
  if (!editingCur && !/^[A-Z]{3}$/.test(code)) return fail('代碼請輸入 3 個英文字母，例如 EUR', F.code);
  if (!editingCur && CURRENCIES.includes(code)) return fail(`已經有代碼 ${code} 的幣別`, F.code);
  if (!label) return fail('請輸入幣別名稱', F.label);
  if (!symbol) return fail('請輸入符號', F.symbol);
  const payload = { label, symbol, decimals: F.decimals.checked ? 2 : 0 };
  const buttons = $$('button[type="submit"]', curForm);
  buttons.forEach((b) => { b.disabled = true; });
  try {
    const saved = editingCur ? await api.updateCurrency(editingCur.code, payload) : await api.createCurrency({ code, ...payload });
    await reload();
    toast(editingCur ? '已更新幣別' : `已新增幣別「${label}」`);
    curDlg.close();
    curOpts.onSaved?.(saved);
  } catch (err) {
    showFormError(curForm, err.message);
  } finally {
    buttons.forEach((b) => { b.disabled = false; });
  }
}

function renderCurrencyList() {
  const panel = $('#set-currencies');
  const banks = countBy(store.banks, currencyOf);
  const targets = countBy(store.targets, currencyOf);
  const order = CURRENCY_LIST.map((c) => c.code);
  $('#cur-list').replaceChildren(...CURRENCY_LIST.map((c, index) => {
    const nBanks = banks.get(c.code) || 0;
    const nTargets = targets.get(c.code) || 0;
    const usage = [nBanks ? `${fmt(nBanks)} 個銀行帳戶` : '', nTargets ? `${fmt(nTargets)} 個投資標的` : '']
      .filter(Boolean).join('・');
    const isBase = c.code === BASE_CURRENCY;
    const why = isBase ? `${c.label}是預設幣別，不能刪除` : usage ? `還有 ${usage} 使用，不能刪除` : '刪除';
    const edit = iconBtn('edit', `編輯 ${c.label}`, { title: '編輯（名稱、符號、小數）', onClick: () => openCurrencyForm(c) });
    const del = iconBtn('trash', `刪除 ${c.label}`, {
      danger: true, disabled: isBase || Boolean(usage), title: why, onClick: () => removeCurrency(c, panel),
    });
    return el('li', {},
      el('span', { class: 'set-name', text: c.label }),
      el('span', { class: 'cur-badge', text: c.code, title: '代碼' }),
      isBase ? el('span', { class: 'cur-badge broker', text: '預設' }) : null,
      el('span', { class: 'set-note', text: `${c.symbol} ${sampleAmount(c.decimals)}${c.decimals === 2 ? '（固定兩位小數）' : ''}` }),
      el('span', { class: 'bank-count', text: usage || '未使用' }),
      el('span', { class: 'set-actions' },
        ...moveButtons(c.label, order, index, 0, order.length - 1, (codes) => api.orderCurrencies(codes)), edit, del));
  }));
}

async function removeCurrency(c, panel) {
  const ok = await confirmDialog({
    title: '刪除幣別',
    message: `確定要刪除「${c.label}」嗎？`,
    details: [['代碼', c.code], ['符號', c.symbol], ['使用中', '無']],
  });
  if (!ok) return;
  try {
    await api.deleteCurrency(c.code);
    showFormError(panel, '');
    await reload();
    toast(`已刪除幣別「${c.label}」`);
  } catch (err) { showFormError(panel, err.message); }
}
