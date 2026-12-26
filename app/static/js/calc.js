// 純計算：不碰 DOM，方便檢查與測試
// 幣別規則：每家銀行、每個投資標的都有一種幣別，所有加總只在同一幣別內進行。
// 幣別與收支類別在「設定」頁管理（存在資料庫）：store.reload() 讀到後呼叫 applySettings()，
// 下面以 let 匯出的清單都會換成新的（ES module 的匯出是即時的，其他檔案讀到的就是最新值）。
// 載入前先用預設值（與 server.py 的 DEFAULT_CURRENCIES、DEFAULT_CATEGORIES 相同）。
import { round2, setCentsCurrencies } from './util.js';

/** 預設幣別（不能刪除；新增表單預設用它） */
export const BASE_CURRENCY = 'TWD';
/**
 * 收支大項類別（程式裡叫類別組 group）：預設五組，決定怎麼計算
 * （預設的不開放管理：每組綁著計算規則，原因見使用說明.md「為什麼預設大項類別是固定的」）。
 * 自訂的大項類別（設定頁新增）要選計算方式＝套用其中一組的規則；類別的 group 一律是計算方式，major_id 記自訂大項。
 * card：「計算方式」選單的選項後面寫的卡片結果（簡短版的 desc）
 */
export const GROUPS = [
  { key: 'general', label: '收支', card: '每個類別一張卡片', desc: '每個類別一張動態資訊卡片，依「卡片分區」放在收入、支出或其他區。' },
  { key: 'transfer', label: '轉帳', card: '不列卡片', desc: '自己的帳戶之間（包含換匯），不列卡片；股票交割帳戶的轉帳（和借貸）計入「累積投資股票預備金」。' },
  { key: 'stock', label: '於股市', card: '合計到「於股市金額」', desc: '合計成「於股市金額」卡片。' },
  { key: 'fund', label: '於基金', card: '合計到「於基金金額」', desc: '合計成「於基金金額」卡片。' },
  {
    key: 'loan', label: '借貸', card: '合計到借貸固定卡片',
    desc: '借錢與還錢：不列動態資訊卡片；依「借貸項目」合計在金流紀錄頁的「借貸」固定資訊卡片（向別人借入＝借入＋還出，借出給別人＝借出＋還入）。股票交割帳戶的借貸跟轉帳一樣計入「累積投資股票預備金」。',
  },
];
export const GROUP_LABEL = Object.fromEntries(GROUPS.map((g) => [g.key, g.label]));
/** 收支組類別在動態資訊卡片的分區；sign 是新增類別時建議的正負號 */
export const ZONES = [
  { key: 'income', label: '收入', sign: 1 },
  { key: 'expense', label: '支出', sign: -1 },
  { key: 'other', label: '其他', sign: 0 },
];
export const ZONE_LABEL = Object.fromEntries(ZONES.map((z) => [z.key, z.label]));
/** 借貸組類別的借貸項目（存在類別的 zone 欄）：金流紀錄頁「借貸」固定資訊卡片的兩個項目 */
export const LOAN_SIDES = [
  { key: 'borrow', label: '向別人借入', desc: '借進來的錢與還出去的錢（例如借入、還出）' },
  { key: 'lend', label: '借出給別人', desc: '借給別人的錢與別人還回來的錢（例如借出、還入）' },
];
export const LOAN_SIDE_LABEL = Object.fromEntries(LOAN_SIDES.map((s) => [s.key, s.label]));
/** 收支組類別的卡片顏色（style.css 的 --c1 ~ --c8） */
export const PALETTE = ['c1', 'c2', 'c3', 'c4', 'c5', 'c6', 'c7', 'c8'];
export const paletteVar = (c) => `var(--${PALETTE.includes(c) ? c : 'c8'})`;
/** 投資標的的類型（與 server.py 的 TARGET_KINDS 相同） */
export const TARGET_KINDS = [
  { key: 'stock', label: '股票' }, { key: 'etf', label: 'ETF' }, { key: 'fund', label: '基金' },
  { key: 'bond', label: '債券' }, { key: 'other', label: '其他' },
];
export const TARGET_KIND_LABEL = Object.fromEntries(TARGET_KINDS.map((k) => [k.key, k.label]));
/**
 * 投資增減大項類別：固定五個，決定持倉與成本怎麼算（與 server.py 的 INVEST_GROUP_INFO 相同；不開放管理）。
 * sign：這個大項的類別固定的數量方向（0＝由各類別自己設定）；short：歸在「股票做空」持倉；
 * cost：'add' 總成本加上對應金流付出的錢、'reduce' 總成本扣掉單位成本×數量、'keep' 總成本不變
 */
export const INVEST_GROUPS = [
  { key: 'add', label: '增倉', sign: 1, short: false, cost: 'add', desc: '做多股票、ETF、基金等的增加（買進、申購）。累積持有總成本加上對應金流付出的錢。' },
  { key: 'reduce', label: '減倉', sign: -1, short: false, cost: 'reduce', desc: '增倉部位的減少（賣出、贖回）。累積持有總成本扣掉「單位成本 × 減少的數量」，單位成本不變。' },
  { key: 'short_add', label: '做空增倉', sign: 1, short: true, cost: 'add', desc: '放空股票，歸在「股票做空」持倉。累積持有總成本加上付出的保證金。' },
  { key: 'short_reduce', label: '做空減倉', sign: -1, short: true, cost: 'reduce', desc: '回補（買回）放空的股票，算法同減倉。' },
  { key: 'other', label: '其他增減', sign: 0, short: false, cost: 'keep', desc: '不收付錢的數量變動，例如配股、基金管理費、減資。累積持有總成本不變：增加使單位成本下降，減少使單位成本上升。正負號由各類別自己設定。' },
];
export const INVEST_GROUP_LABEL = Object.fromEntries(INVEST_GROUPS.map((g) => [g.key, g.label]));
const INVEST_GROUP_INFO = Object.fromEntries(INVEST_GROUPS.map((g) => [g.key, g]));

/**
 * 大項類別清單（設定頁、表單、查詢條件的分組用）：預設的在前、自訂的依設定順序在後。
 * [{ key, label, rule, desc, builtin, id, note }]；key：預設大項是計算方式代碼，自訂大項是 'm' + 編號
 */
export let FLOW_MAJORS = [];
export let INVEST_MAJORS = [];
/** 大項 key → 名稱（收支、投資兩種的 key 不會重複） */
export let MAJOR_LABEL = {};
/** 類別屬於哪個大項（key）：自訂大項是 'm' + major_id，否則就是它的計算方式 */
export const majorKeyOf = (c) => (c?.major_id ? `m${c.major_id}` : c?.group);
/** 大項 key → 計算方式（預設大項的代碼） */
export const majorRule = (key) => [...FLOW_MAJORS, ...INVEST_MAJORS].find((m) => m.key === key)?.rule;
/** 投資區的合計卡片（整組類別的合計） */
const INVEST_ITEMS = [
  { key: 'stock', label: '於股市金額', group: 'stock', color: 'var(--c4)' },
  { key: 'fund', label: '於基金金額', group: 'fund', color: 'var(--c7)' },
];

export const DEFAULT_SETTINGS = {
  currencies: [
    { code: 'TWD', label: '台幣', symbol: 'NT$', decimals: 0 },
    { code: 'USD', label: '美金', symbol: 'US$', decimals: 2 },
    { code: 'JPY', label: '日圓', symbol: '¥', decimals: 0 },
  ],
  categories: [
    ['收入', 'general', 'income', 1, 'c1'], ['生活支出', 'general', 'expense', -1, 'c2'],
    ['奢侈支出', 'general', 'expense', -1, 'c3'], ['給父母', 'general', 'expense', -1, 'c5'],
    ['其他', 'general', 'other', 0, 'c6'],
    ['轉帳出', 'transfer', null, -1], ['轉帳入', 'transfer', null, 1],
    ['股票做多投入', 'stock', null, -1], ['股票做空投入', 'stock', null, -1], ['股票做多回收', 'stock', null, 1],
    ['股票做空回收', 'stock', null, 1], ['股票配息', 'stock', null, 1],
    ['基金投入', 'fund', null, -1], ['基金回收', 'fund', null, 1], ['基金配息', 'fund', null, 1],
    ['借入', 'loan', 'borrow', 1], ['還出', 'loan', 'borrow', -1], ['借出', 'loan', 'lend', -1], ['還入', 'loan', 'lend', 1],
  ].map(([name, group, zone, sign, color = null], i) => ({ id: i + 1, name, group, zone, sign, color, note: '' })),
  invest_categories: [],
  majors: [],
};

// ---------------------------------------------------------------- 幣別

/** [{ code, label, symbol, decimals }]，依設定的順序 */
export let CURRENCY_LIST = [];
/** ['TWD', 'USD', 'JPY', …] */
export let CURRENCIES = [];
/** { TWD: { code, label, symbol, decimals }, … } */
export let CURRENCY_INFO = {};

export const currencyOf = (r) => r?.currency || BASE_CURRENCY;
const CURRENCY_ALIASES = { USD: /美元|美金|USD/i, JPY: /日圓|日幣|日元|JPY/i };
/** 從銀行帳戶名稱猜幣別，例如「甲銀行(美金)」→ USD；猜不到就是預設幣別 */
export function guessCurrency(name) {
  const text = String(name || '');
  for (const c of CURRENCY_LIST) {
    if (c.code === BASE_CURRENCY) continue;
    if (CURRENCY_ALIASES[c.code]?.test(text) || text.includes(c.label) || text.toUpperCase().includes(c.code)) return c.code;
  }
  return BASE_CURRENCY;
}
/** { TWD: init(), USD: init(), … } */
const perCurrency = (init) => Object.fromEntries(CURRENCIES.map((c) => [c, init()]));

// ---------------------------------------------------------------- 收支類別

/** [{ id, name, group, zone, sign, color, note }]，依類別組、再依設定的順序 */
export let CATEGORY_LIST = [];
/** 表單與篩選用的分組（只列有類別的組）：[{ key, label, items: [名稱…] }] */
export let CATEGORY_GROUPS = [];
export let CATEGORIES = [];
export let STOCK_CATEGORIES = [];
export let FUND_CATEGORIES = [];
export let TRANSFER_CATEGORIES = [];
/** 累積投資股票預備金算進去的類別：轉帳組＋借貸組（只算股票交割帳戶的紀錄） */
export let RESERVE_CATEGORIES = [];
/** 「於股市」裡屬於做空的收支類別：對應到做空增倉／做空減倉投資增減類別的（都沒設定時，看名稱有沒有「做空」） */
export let SHORT_STOCK_CATEGORIES = [];
/** 投資增減類別 id → 投資增減大項類別 key */
let INVEST_CATEGORY_GROUP = {};
/** 金流紀錄頁「借貸」固定資訊卡片的項目：[{ key: 'borrow'|'lend', label, cats: [類別名稱…] }]（沒有類別的項目不列） */
export let LOAN_ITEMS = [];
/** 各類別的正負號：1＝固定收入、-1＝固定支出（記帳表單鎖住收／支，伺服器也會檢查）；0＝不限定（例如「其他」，每筆自己選） */
export let CATEGORY_DEFAULT_SIGN = {};
/**
 * 動態資訊卡片（也是儀表板「各期收支」的項目），顏色跟著項目走：
 * 收支組每個類別一張（key＝類別名稱）；於股市金額、於基金金額是整組合計；轉帳不列卡片（自己帳戶之間的移動）。
 */
export let CARD_ITEMS = [];
/** 動態資訊卡片的分區：收入／支出／其他／投資（項目為 CARD_ITEMS 的 key；沒有項目的分區不列） */
export let CARD_ZONES = [];
/** 類別標籤的顏色：收支組用自己的卡片色，股市／基金用該組的卡片色，轉帳用中性灰 */
export let CATEGORY_COLOR = {};
/** 儀表板上以「支出金額（正值）」呈現的項目（支出區的卡片） */
export let OUTFLOW_ITEMS = new Set();
/**
 * 儀表板的折線項目＝金流紀錄的動態資訊卡片（group flow，各期加總，預設主座標軸）
 *                  ＋投資管理的動態資訊卡片（group invest，各期期末的累積值，預設副座標軸）
 * 金流紀錄的「各銀行帳戶累積餘額」（group bank）跟著銀行帳戶與法幣單位變動，另由 bankDashItems 產生
 */
export let DASH_ITEMS = [];
/** 標籤（設定頁「標籤管理」，統計明細用）：[{ id, name, keywords: [文字], note }]，依設定的順序 */
export let TAGS = [];
/** 查詢條件「標籤」裡代表「沒有標籤」的值 */
export const NO_TAG = 'none';
/** 每套用一次設定就加一，畫面用它判斷選項要不要重建 */
export let SETTINGS_REV = 0;

/** 儀表板「各銀行帳戶累積餘額」的顏色數（style.css 的 --b1～--b6）；同幣別的帳戶更多時從頭輪用 */
const BANK_COLORS = 6;
/**
 * 儀表板的「金流紀錄－各銀行帳戶累積餘額」：同金流紀錄的固定資訊卡片，所選幣別的每個銀行帳戶一條線，兩個以上的帳戶再加「合計」。
 * key 用帳戶名稱而不是編號（匯入重建後編號會變）；線是點線（dotted），和投資管理的虛線分開。
 */
export function bankDashItems(banks, currency) {
  const own = banks.filter((b) => currencyOf(b) === currency);
  const item = (key, label, color, list) => ({ key, label, color, group: 'bank', axis: 'right', dotted: true, bankIds: list.map((b) => b.id) });
  return [
    ...(own.length > 1 ? [item(`bankTotal:${currency}`, `${CURRENCY_INFO[currency].label}合計`, 'var(--text)', own)] : []),
    ...own.map((b, i) => item(`bank:${b.name}`, b.name, `var(--b${(i % BANK_COLORS) + 1})`, [b])),
  ];
}

/**
 * 投資管理動態資訊卡片的項目（名稱、顏色；investCards 與儀表板共用）。
 * 顏色用 --i1～--i5，和金流紀錄的卡片色（--c1～--c8）分開，同一張折線圖裡才分得出來。
 */
export const INVEST_CARD_ITEMS = [
  { key: 'reserve', label: '累積投資股票預備金', color: 'var(--i1)' },
  { key: 'stockPnl', label: '累積股票總損益', color: 'var(--i2)' },
  { key: 'long', label: '累積股票做多損益', color: 'var(--i3)' },
  { key: 'short', label: '累積股票做空損益', color: 'var(--i4)' },
  { key: 'fundPnl', label: '累積基金總損益', color: 'var(--i5)' },
];
const INVEST_ITEM = Object.fromEntries(INVEST_CARD_ITEMS.map((it) => [it.key, it]));
/** 儀表板裡投資項目的 key（加前綴，免得和收支類別名稱撞名） */
const investDashKey = (key) => `invest:${key}`;

let settingsSignature = '';
/**
 * 套用「設定」頁的幣別、收支類別與投資增減類別（{ currencies, categories, invest_categories }，格式同 GET /api/settings）；
 * 內容沒變就不重算
 */
export function applySettings({ currencies, categories, invest_categories: investCategories = [], majors = [], tags = [] }) {
  const signature = JSON.stringify([currencies, categories, investCategories, majors, tags]);
  if (signature === settingsSignature) return;
  settingsSignature = signature;
  CURRENCY_LIST = currencies;
  CURRENCIES = currencies.map((c) => c.code);
  CURRENCY_INFO = Object.fromEntries(currencies.map((c) => [c.code, c]));
  setCentsCurrencies(currencies.filter((c) => c.decimals === 2).map((c) => c.code));

  TAGS = tags;
  CATEGORY_LIST = categories;
  const custom = (kind, info) => majors.filter((m) => m.kind === kind).map((m) => ({
    key: `m${m.id}`, label: m.name, rule: m.rule, builtin: false, id: m.id, note: m.note, sign: info[m.rule]?.sign ?? 0,
    desc: `計算方式同「${info[m.rule]?.label || m.rule}」：${info[m.rule]?.desc || ''}`,
  }));
  const flowInfo = Object.fromEntries(GROUPS.map((g) => [g.key, g]));
  FLOW_MAJORS = [...GROUPS.map((g) => ({ ...g, rule: g.key, builtin: true })), ...custom('flow', flowInfo)];
  INVEST_MAJORS = [...INVEST_GROUPS.map((g) => ({ ...g, rule: g.key, builtin: true })), ...custom('invest', INVEST_GROUP_INFO)];
  MAJOR_LABEL = Object.fromEntries([...FLOW_MAJORS, ...INVEST_MAJORS].map((m) => [m.key, m.label]));
  const inGroup = (key) => categories.filter((c) => c.group === key).map((c) => c.name);
  // 表單、查詢條件的分組依大項（自訂大項自成一組）；計算一律看 group（計算方式）
  CATEGORY_GROUPS = FLOW_MAJORS.map((m) => ({
    key: m.key, label: m.label, items: categories.filter((c) => majorKeyOf(c) === m.key).map((c) => c.name),
  })).filter((g) => g.items.length);
  CATEGORIES = CATEGORY_GROUPS.flatMap((g) => g.items);
  STOCK_CATEGORIES = inGroup('stock');
  FUND_CATEGORIES = inGroup('fund');
  TRANSFER_CATEGORIES = inGroup('transfer');
  RESERVE_CATEGORIES = [...TRANSFER_CATEGORIES, ...inGroup('loan')];
  LOAN_ITEMS = LOAN_SIDES.map((s) => ({
    key: s.key, label: s.label,
    cats: categories.filter((c) => c.group === 'loan' && (c.zone === 'lend' ? 'lend' : 'borrow') === s.key).map((c) => c.name),
  })).filter((it) => it.cats.length);
  CATEGORY_DEFAULT_SIGN = Object.fromEntries(categories.map((c) => [c.name, c.sign]));
  INVEST_CATEGORY_GROUP = Object.fromEntries(investCategories.filter((c) => c.group).map((c) => [c.id, c.group]));
  const shortIds = new Set(investCategories.filter((c) => INVEST_GROUP_INFO[c.group]?.short).flatMap((c) => c.cash_category_ids || []));
  const linkedShort = categories.filter((c) => c.group === 'stock' && shortIds.has(c.id)).map((c) => c.name);
  SHORT_STOCK_CATEGORIES = linkedShort.length ? linkedShort : STOCK_CATEGORIES.filter((c) => c.includes('做空'));

  const general = categories.filter((c) => c.group === 'general');
  CARD_ITEMS = [
    ...ZONES.flatMap((z) => general.filter((c) => (c.zone || 'other') === z.key)
      .map((c) => ({ key: c.name, label: c.name, cats: [c.name], color: paletteVar(c.color), zone: z.key }))),
    ...INVEST_ITEMS.map((it) => ({ key: it.key, label: it.label, cats: inGroup(it.group), color: it.color, zone: 'invest' }))
      .filter((it) => it.cats.length),
  ];
  CARD_ZONES = [...ZONES, { key: 'invest', label: '投資' }]
    .map((z) => ({ key: z.key, label: z.label, items: CARD_ITEMS.filter((it) => it.zone === z.key).map((it) => it.key) }))
    .filter((z) => z.items.length);
  CATEGORY_COLOR = Object.fromEntries(CATEGORIES.map((c) => {
    const item = CARD_ITEMS.find((it) => it.cats.includes(c));
    return [c, item ? item.color : 'var(--text-3)'];
  }));
  OUTFLOW_ITEMS = new Set(CARD_ITEMS.filter((it) => it.zone === 'expense').map((it) => it.key));
  DASH_ITEMS = [
    ...CARD_ITEMS.map((it) => ({ key: it.key, group: 'flow', axis: 'left', label: it.label, color: it.color })),
    ...INVEST_CARD_ITEMS.map((it) => ({ key: investDashKey(it.key), card: it.key, group: 'invest', axis: 'right', label: it.label, color: it.color })),
  ];
  SETTINGS_REV += 1;
}
applySettings(DEFAULT_SETTINGS);

export function byDateDesc(a, b) {
  if (a.date !== b.date) return a.date < b.date ? 1 : -1;
  return b.id - a.id;
}

// ---------------------------------------------------------------- 帳務管理（銀行紀錄）

/** 各銀行餘額（固定卡片，不受查詢條件影響）：該銀行全部紀錄的加總（所有收支類別都算） */
export function bankBalances(banks, records) {
  const map = new Map(banks.map((b) => [b.id, { bank: b, currency: currencyOf(b), balance: 0, count: 0, lastDate: '' }]));
  for (const r of records) {
    const entry = map.get(r.bank_id);
    if (!entry) continue;
    entry.balance += r.amount;
    entry.count += 1;
    if (r.date > entry.lastDate) entry.lastDate = r.date;
  }
  for (const entry of map.values()) entry.balance = round2(entry.balance);
  return [...map.values()];
}

// ---- 標籤：和 app/tags.py 相同的比對規則（紀錄的 tag_ids 由伺服器算好；這裡給表單輸入時即時顯示、設定頁預覽用）
const fold = (s) => String(s || '').normalize('NFKC').toLowerCase();
/** 「貓砂、飼料」→ ['貓砂', '飼料']（分隔符號、去重複的規則同伺服器） */
export function splitKeywords(text) {
  const seen = new Set();
  return String(text || '').split(/[、,，;；\r\n]+/).map((s) => s.trim())
    .filter((s) => s && !seen.has(fold(s)) && seen.add(fold(s)));
}
/** 明細內容有沒有含其中一個關鍵字 */
export function matchKeywords(description, keywords) {
  const text = fold(description);
  return keywords.some((k) => text.includes(fold(k)));
}
/** 每個標籤的合計，依幣別分開：Map(標籤 id → { TWD: { sum, count }, … }) */
export const tagTotals = (records) => new Map(TAGS.map((t) => [t.id, sumByCurrency(records.filter((r) => r.tag_ids?.includes(t.id)))]));

/** 幣別、收支類別、銀行帳戶名稱、標籤都是多選陣列，空陣列＝全部；標籤是「有其中一個」，NO_TAG＝沒有標籤的 */
export function filterBankRecords(records, f) {
  const q = (f.q || '').trim().toLowerCase();
  const toSet = (list, map = (v) => v) => (list?.length ? new Set(list.map(map)) : null);
  const curs = toSet(f.currency);
  const cats = toSet(f.category);
  const banks = toSet(f.bank, Number);
  const tags = toSet(f.tag);
  const tagged = (r) => (r.tag_ids?.length ? r.tag_ids.some((id) => tags.has(String(id))) : tags.has(NO_TAG));
  return records.filter((r) =>
    (!curs || curs.has(currencyOf(r))) &&
    (!f.from || r.date >= f.from) &&
    (!f.to || r.date <= f.to) &&
    (!cats || cats.has(r.category)) &&
    (!banks || banks.has(r.bank_id)) &&
    (!tags || tagged(r)) &&
    (!q || r.description.toLowerCase().includes(q)));
}

/** 加總與筆數，依幣別分開：{ TWD: { sum, count }, USD: …, JPY: … } */
/**
 * 投資紀錄（投資管理）的查詢：類型（投資標的的類型）、投資增減類別、投資帳戶、投資標的都是多選陣列（id 字串），
 * 空陣列＝全部；q 比對明細內容與投資標的名稱、代號。
 */
export function filterInvestRecords(records, f) {
  const q = (f.q || '').trim().toLowerCase();
  const toSet = (list) => (list?.length ? new Set(list.map(String)) : null);
  const kinds = toSet(f.kind);
  const cats = toSet(f.category);
  const accounts = toSet(f.account);
  const targets = toSet(f.target);
  return records.filter((r) =>
    (!kinds || kinds.has(r.target_kind || 'stock')) &&
    (!f.from || r.date >= f.from) &&
    (!f.to || r.date <= f.to) &&
    (!cats || cats.has(String(r.category_id))) &&
    (!accounts || accounts.has(String(r.account_id))) &&
    (!targets || targets.has(String(r.target_id))) &&
    (!q || r.description.toLowerCase().includes(q) || r.target.toLowerCase().includes(q)
      || (r.target_code || '').toLowerCase().includes(q)));
}

/**
 * 投資紀錄的投資增減大項類別（看它的投資增減類別）。
 * 舊版伺服器沒有大項類別時，照以前看名稱：有「做空」→ 做空增倉／做空減倉、有「減倉」→ 減倉、其他增加 → 增倉、其他減少 → 其他增減
 */
export function investGroupOf(r) {
  const group = INVEST_CATEGORY_GROUP[r.category_id];
  if (group) return group;
  const name = r.category || '';
  if (name.includes('做空')) return r.quantity < 0 ? 'short_reduce' : 'short_add';
  if (name.includes('減倉')) return 'reduce';
  return r.quantity > 0 ? 'add' : 'other';
}

/** 持倉的投資類別：做空增倉／做空減倉的紀錄＝股票做空；基金＝基金；股票、ETF＝股票做多；債券、其他用類型名稱 */
const POSITION_SIDE_LABEL = { long: '股票做多', short: '股票做空', fund: '基金' };
export function positionSide(r) {
  if (INVEST_GROUP_INFO[investGroupOf(r)]?.short) return 'short';
  const kind = r.target_kind || 'stock';
  if (kind === 'fund') return 'fund';
  return kind === 'stock' || kind === 'etf' ? 'long' : kind;
}
export const positionSideLabel = (side) => POSITION_SIDE_LABEL[side] || TARGET_KIND_LABEL[side] || side;

/**
 * 持倉明細（投資管理「持倉明細」）：用全部投資紀錄算，不受查詢條件影響。
 * 依投資帳戶＋投資標的＋投資類別分開（同一標的的做多、做空不互相抵銷）；每個持倉只看最後一次持有歸零（出清）
 * 之後的紀錄，持有數量不是 0 的才列。
 * 回傳 [{ key, side, quantity, last_date, records, account_id, account, target_id, target, target_code, target_kind }]
 */
export function holdingPositions(records) {
  const groups = new Map();
  for (const r of [...records].sort((a, b) => a.date.localeCompare(b.date) || a.id - b.id)) {
    const side = positionSide(r);
    const key = `${r.account_id}|${r.target_id}|${side}`;
    if (!groups.has(key)) groups.set(key, { key, side, list: [] });
    groups.get(key).list.push(r);
  }
  const zero = (n) => Math.abs(n) < 1e-6;
  const out = [];
  for (const { key, side, list } of groups.values()) {
    let sum = 0;
    let start = 0;
    list.forEach((r, i) => {
      sum = Math.round((sum + r.quantity) * 1e4) / 1e4;
      if (zero(sum)) start = i + 1;
    });
    if (zero(sum)) continue;
    const recs = list.slice(start);
    const last = recs[recs.length - 1];
    out.push({
      key, side, quantity: sum, last_date: last.date, records: recs,
      account_id: last.account_id, account: last.account, target_id: last.target_id, target: last.target,
      target_code: last.target_code, target_kind: last.target_kind || 'stock',
    });
  }
  return out;
}

/**
 * 持倉成本（移動平均成本法）：持倉裡（出清之後）的紀錄依日期逐筆計算，算法看投資增減大項類別：
 *   增倉、做空增倉：累積持有總成本 ＋＝ 這筆付出的錢（對應金流取正數）
 *   減倉、做空減倉：累積持有總成本 －＝ 單位成本 × 減少的數量（單位成本不變；賣出收回的錢不影響成本）
 *   其他增減（配股、基金管理費…）：總成本不變；配股使單位成本攤低，管理費使單位成本上升
 *   單位成本＝累積持有總成本 ÷ 累積持有
 * 例：買 100 股×100 元 → 單位成本 100、總成本 10,000；減倉賣 50 股×150 元 → 100、5,000；
 *     買 50 股×200 元 → 150、15,000；基金管理費扣 50 股 → 300、15,000。
 * cashOf(record) 回傳該筆對應的金流紀錄（有 amount、currency）。
 * 回傳 { total, unit, currency, steps: [{ date, quantity, change, total }] }；算不出來時回傳 { issue: 原因 }。
 */
export function positionCost(records, cashOf) {
  const currencies = new Set();
  let qty = 0;
  let total = 0;
  let paid = false;
  const steps = [];
  for (const r of records) {
    let change = 0;
    const cost = INVEST_GROUP_INFO[investGroupOf(r)]?.cost;
    if (cost === 'add') {
      const cash = cashOf(r);
      for (const c of cash) currencies.add(currencyOf(c));
      if (cash.length) paid = true;
      change = -cash.reduce((s, c) => s + c.amount, 0);
    } else if (cost === 'reduce' && qty > 0) {
      change = -(total / qty) * Math.abs(r.quantity);
    }
    total += change;
    qty = Math.round((qty + r.quantity) * 1e4) / 1e4;
    steps.push({ date: r.date, quantity: r.quantity, change, total });
  }
  if (!paid) return { issue: '增倉的紀錄沒有對應的金流紀錄，算不出成本' };
  if (currencies.size > 1) return { issue: '對應的金流紀錄有不同幣別，不相加' };
  if (!(total > 0) || !(qty > 0)) return { issue: '對應的金流不是付出的錢，算不出成本' };
  return { total, unit: total / qty, currency: [...currencies][0], steps };
}

// ---------------------------------------------------------------- 投資管理的動態資訊卡片

/** 分區與項目（key 對到 investCards 的回傳） */
export const INVEST_CARD_ZONES = [
  { key: 'stock', label: '股票', items: ['reserve', 'stockPnl', 'long', 'short'] },
  { key: 'fund', label: '基金', items: ['fundPnl'] },
];

/**
 * 持有成本，依投資類別（long／short／fund…）、幣別加總：某一天結束時還持有的持倉的「累積持有總成本」（同持倉明細）。
 * until：算到這天（含）為止，空的＝目前。投資紀錄與對應金流都只算這天以前的。
 * 回傳 { cost: { side: { 幣別: 成本 } }, count: { side: 持倉數 }, issues: { side: 算不出成本的持倉數 } }
 */
function heldCostBySide(investRecords, cashById, until = '') {
  const fits = (d) => !until || d <= until;
  const cashOf = (r) => (r.cash_ids || []).map((id) => cashById.get(id)).filter((c) => c && fits(c.date));
  const out = { cost: {}, count: {}, issues: {} };
  for (const p of holdingPositions(investRecords.filter((r) => fits(r.date)))) {
    const k = positionCost(p.records, cashOf);
    if (k.issue) { out.issues[p.side] = (out.issues[p.side] || 0) + 1; continue; }
    out.cost[p.side] ??= {};
    out.cost[p.side][k.currency] = (out.cost[p.side][k.currency] || 0) + k.total;
    out.count[p.side] = (out.count[p.side] || 0) + 1;
  }
  return out;
}

/**
 * 投資管理的動態資訊卡片，依幣別分開；從最早的紀錄累積到 to（查詢條件的迄日，空的＝到今天）：
 *   累積投資股票預備金＝股票交割帳戶的「轉帳」組＋「借貸」組類別合計（同資產儀表板）
 *   累積股票做多損益＝「於股市」組裡做空以外的類別（股票做多投入、股票做多回收、股票配息）合計
 *                     ＋ 迄日還持有的「股票做多」持倉的累積持有總成本（同持倉明細的移動平均成本）
 *   累積股票做空損益＝做空的類別（股票做空投入、股票做空回收）合計 ＋ 迄日還持有的「股票做空」持倉成本
 *   做空的類別＝對應到「做空增倉」「做空減倉」投資增減類別的收支類別（都沒設定時，看名稱有沒有「做空」）
 *   累積股票總損益＝累積股票做多損益＋累積股票做空損益
 *   累積基金總損益＝「於基金」組類別合計 ＋ 迄日還持有的「基金」持倉成本
 * 投入記成負數，所以「金流合計 ＋ 持有成本」＝把還持有的部分從投入裡扣掉：沒賣的部位不算賺賠（已實現損益）。
 * 回傳 { 項目 key: { label, color, desc, pnl, lines: { 幣別: { sum, count, cash, cost } }, issues } }
 */
export function investCards(banks, bankRecords, investRecords, to = '') {
  const upTo = (d) => !to || d <= to;
  const cashById = new Map(bankRecords.map((r) => [r.id, r]));
  const held = heldCostBySide(investRecords, cashById, to);
  const shortCats = SHORT_STOCK_CATEGORIES;
  const longCats = STOCK_CATEGORIES.filter((c) => !shortCats.includes(c));
  const plain = (records) => {
    const sums = sumByCurrency(records);
    return Object.fromEntries(CURRENCIES.map((cur) => [cur, { ...sums[cur], cash: sums[cur].sum, cost: 0 }]));
  };
  const pnl = (cats, sides) => {
    const cash = sumByCurrency(bankRecords.filter((r) => upTo(r.date) && cats.includes(r.category)));
    return Object.fromEntries(CURRENCIES.map((cur) => {
      const cost = round2(sides.reduce((s, side) => s + (held.cost[side]?.[cur] || 0), 0));
      return [cur, { cash: cash[cur].sum, count: cash[cur].count, cost, sum: round2(cash[cur].sum + cost) }];
    }));
  };
  const issues = (sides) => sides.reduce((s, side) => s + (held.issues[side] || 0), 0);
  const long = pnl(longCats, ['long']);
  const short = pnl(shortCats, ['short']);
  const both = Object.fromEntries(CURRENCIES.map((cur) => {
    const keys = ['cash', 'count', 'cost', 'sum'];
    return [cur, Object.fromEntries(keys.map((k) => [k, round2(long[cur][k] + short[cur][k])]))];
  }));
  return {
    reserve: {
      label: INVEST_ITEM.reserve.label, color: INVEST_ITEM.reserve.color, pnl: false,
      desc: '股票交割帳戶的「轉帳」＋「借貸」類別合計',
      lines: plain(brokerReserveRecords(banks, bankRecords).filter((r) => upTo(r.date))), issues: 0,
    },
    stockPnl: {
      label: INVEST_ITEM.stockPnl.label, color: INVEST_ITEM.stockPnl.color, pnl: true, desc: '累積股票做多損益＋累積股票做空損益',
      lines: both, issues: issues(['long', 'short']),
    },
    long: {
      label: INVEST_ITEM.long.label, color: INVEST_ITEM.long.color, pnl: true,
      desc: `${longCats.join('＋')} 的合計，加回還持有的「股票做多」持倉成本`,
      lines: long, issues: issues(['long']),
    },
    short: {
      label: INVEST_ITEM.short.label, color: INVEST_ITEM.short.color, pnl: true,
      desc: `${shortCats.join('＋')} 的合計，加回還持有的「股票做空」持倉成本`,
      lines: short, issues: issues(['short']),
    },
    fundPnl: {
      label: INVEST_ITEM.fundPnl.label, color: INVEST_ITEM.fundPnl.color, pnl: true,
      desc: `「於基金」類別（${FUND_CATEGORIES.join('、')}）的合計，加回還持有的「基金」持倉成本`,
      lines: pnl(FUND_CATEGORIES, ['fund']), issues: issues(['fund']),
    },
  };
}

/** 投資標的的數量單位：股票、ETF 是「股」，其他是「單位」 */
export const quantityUnit = (kind) => (kind === 'stock' || kind === 'etf' ? '股' : '單位');

export function sumByCurrency(records, value = (r) => r.amount) {
  const out = perCurrency(() => ({ sum: 0, count: 0 }));
  for (const r of records) {
    const e = out[currencyOf(r)];
    if (!e) continue;
    e.sum += value(r);
    e.count += 1;
  }
  for (const c of CURRENCIES) out[c].sum = round2(out[c].sum);
  return out;
}

/** 動態卡片的加總，依幣別分開：{ 收入: { TWD: { sum, count }, … }, stock: …, fund: … } */
export function cardTotals(records) {
  return Object.fromEntries(CARD_ITEMS.map((it) => [it.key, sumByCurrency(records.filter((r) => it.cats.includes(r.category)))]));
}

// ---------------------------------------------------------------- 投資管理、資產儀表板共用

/** 累積投資股票預備金的紀錄：股票交割帳戶裡「轉帳」組＋「借貸」組類別的紀錄 */
export function brokerReserveRecords(banks, bankRecords) {
  const brokers = new Set(banks.filter((b) => b.is_broker).map((b) => b.id));
  const cats = new Set(RESERVE_CATEGORIES);
  return bankRecords.filter((r) => brokers.has(r.bank_id) && cats.has(r.category));
}

// ---------------------------------------------------------------- 資產儀表板

export const periodKey = (type, date) => (type === 'year' ? date.slice(0, 4) : date.slice(0, 7));

/** type = 'month'（from/to 為 YYYY-MM）或 'year'（YYYY） */
export function buildPeriods(type, from, to) {
  const periods = [];
  if (!from || !to) return periods;
  if (type === 'year') {
    for (let y = Number(from); y <= Number(to) && periods.length < 200; y++) periods.push({ key: String(y), label: `${y}年` });
    return periods;
  }
  let [y, m] = from.split('-').map(Number);
  const [ty, tm] = to.split('-').map(Number);
  while ((y < ty || (y === ty && m <= tm)) && periods.length < 1200) {
    const mm = String(m).padStart(2, '0');
    periods.push({ key: `${y}-${mm}`, label: `${y}/${mm}` });
    if (++m > 12) { m = 1; y += 1; }
  }
  return periods;
}

/**
 * 只計算所選幣別（法幣單位）的資料，不做匯率換算。
 * 金流紀錄的項目：銀行紀錄每期加總；支出區的類別（例如生活支出、奢侈支出、給父母）取正值（支出金額），其餘為淨額。
 * 各銀行帳戶累積餘額：每期期末的餘額＝該帳戶到該期最後一天為止全部紀錄的加總（算法同固定資訊卡片 bankBalances）。
 * 投資管理的項目：每期期末的累積值＝投資管理動態資訊卡片在「迄日＝該期最後一天」時的數字（investCards）。
 * 回傳 { 項目 key: 每期數值[] }（key 同 DASH_ITEMS、bankDashItems）
 */
export function dashboardSeries(type, periods, data, currency) {
  const { banks, bankRecords, investRecords = [] } = data;
  const n = periods.length;
  const index = new Map(periods.map((p, i) => [p.key, i]));
  const flow = Object.fromEntries(CARD_ITEMS.map((it) => [it.key, new Array(n).fill(0)]));
  const itemOf = Object.fromEntries(CARD_ITEMS.flatMap((it) => it.cats.map((c) => [c, it.key])));
  for (const r of bankRecords) {
    if (currencyOf(r) !== currency) continue;
    const i = index.get(periodKey(type, r.date));
    const item = itemOf[r.category];
    if (i !== undefined && item) flow[item][i] += OUTFLOW_ITEMS.has(item) ? -r.amount : r.amount;
  }
  const series = {};
  for (const it of CARD_ITEMS) series[it.key] = flow[it.key].map(round2);

  // 每個帳戶每期的增減；第一期以前的都併進第一期，再逐期累加就是期末餘額
  const change = new Map(banks.map((b) => [b.id, new Array(n).fill(0)]));
  for (const r of bankRecords) {
    const key = periodKey(type, r.date);
    const i = n && key < periods[0].key ? 0 : index.get(key);
    if (i !== undefined && change.has(r.bank_id)) change.get(r.bank_id)[i] += r.amount;
  }
  for (const it of bankDashItems(banks, currency)) {
    let balance = 0;
    series[it.key] = periods.map((_, i) => round2(balance += it.bankIds.reduce((sum, id) => sum + change.get(id)[i], 0)));
  }

  for (const it of INVEST_CARD_ITEMS) series[investDashKey(it.key)] = [];
  for (const p of periods) {
    // 該期最後一天：月份用 -31、年份用 -12-31（日期是 YYYY-MM-DD 字串，比大小就夠，不必是真的日期）
    const cards = investCards(banks, bankRecords, investRecords, type === 'year' ? `${p.key}-12-31` : `${p.key}-31`);
    for (const it of INVEST_CARD_ITEMS) series[investDashKey(it.key)].push(cards[it.key].lines[currency]?.sum ?? 0);
  }
  return series;
}

/** 所有資料（金流紀錄、投資紀錄）的最早與最晚日期，給儀表板「全部」使用 */
export function dataDateRange(bankRecords, investRecords = []) {
  const dates = [...bankRecords.map((r) => r.date), ...investRecords.map((r) => r.date)];
  let min = '';
  let max = '';
  for (const d of dates) {
    if (!min || d < min) min = d;
    if (!max || d > max) max = d;
  }
  return { min, max };
}
