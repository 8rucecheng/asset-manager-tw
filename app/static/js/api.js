// 與本地伺服器溝通
async function request(method, url, body) {
  const options = { method, headers: {} };
  if (body !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(url, options);
  } catch {
    throw new Error('無法連線到本地伺服器：資產管理工具可能已經關閉，請重新雙擊啟動檔「啟動資產管理工具」。');
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `請求失敗（${res.status}）`);
  return data;
}

/** 這版網頁需要的伺服器版本（對應 server.py 的 APP_VERSION） */
export const SERVER_VERSION = 24;

export const api = {
  ping: () => request('GET', '/api/ping'),
  /** 關閉資產管理工具（停止本地伺服器） */
  shutdown: () => request('POST', '/api/shutdown', {}),
  /**
   * 設定頁：{ currencies: [{ code, label, symbol, decimals }], categories: [{ id, name, group, zone, sign, color, note }],
   *          invest_accounts: [{ id, name, bank_id, note }], invest_categories: [{ id, name, group, major_id, sign, note, cash_category_ids }],
   *          majors: [{ id, kind, name, rule, note }], tags: [{ id, name, keywords: [文字], note }] }
   */
  settings: () => request('GET', '/api/settings'),
  createCurrency: (c) => request('POST', '/api/currencies', c),
  updateCurrency: (code, c) => request('PUT', `/api/currencies/${encodeURIComponent(code)}`, c),
  deleteCurrency: (code) => request('DELETE', `/api/currencies/${encodeURIComponent(code)}`),
  orderCurrencies: (codes) => request('POST', '/api/currencies/order', { codes }),
  /** 自訂的大項類別（kind：flow＝收支大項類別、invest＝投資增減大項類別；rule＝計算方式） */
  createMajor: (m) => request('POST', '/api/majors', m),
  updateMajor: (id, m) => request('PUT', `/api/majors/${id}`, m),
  deleteMajor: (id) => request('DELETE', `/api/majors/${id}`),
  orderMajors: (kind, ids) => request('POST', '/api/majors/order', { kind, ids }),
  /** 標籤（統計明細用）：{ name, keywords: [文字] 或「、」隔開的文字, note } */
  createTag: (t) => request('POST', '/api/tags', t),
  updateTag: (id, t) => request('PUT', `/api/tags/${id}`, t),
  deleteTag: (id) => request('DELETE', `/api/tags/${id}`),
  orderTags: (ids) => request('POST', '/api/tags/order', { ids }),
  createCategory: (c) => request('POST', '/api/categories', c),
  /** 回傳的 renamed＝改名時一起改掉的紀錄筆數 */
  updateCategory: (id, c) => request('PUT', `/api/categories/${id}`, c),
  deleteCategory: (id) => request('DELETE', `/api/categories/${id}`),
  orderCategories: (ids) => request('POST', '/api/categories/order', { ids }),
  /** 投資標的：[{ id, name, code, kind, currency, note }]，依名稱排序 */
  targets: () => request('GET', '/api/targets'),
  createTarget: (t) => request('POST', '/api/targets', t),
  updateTarget: (id, t) => request('PUT', `/api/targets/${id}`, t),
  deleteTarget: (id) => request('DELETE', `/api/targets/${id}`),
  orderBanks: (ids) => request('POST', '/api/banks/order', { ids }),
  /** 投資帳戶種類（設定頁「投資」區） */
  createInvestAccount: (a) => request('POST', '/api/invest-accounts', a),
  updateInvestAccount: (id, a) => request('PUT', `/api/invest-accounts/${id}`, a),
  deleteInvestAccount: (id) => request('DELETE', `/api/invest-accounts/${id}`),
  orderInvestAccounts: (ids) => request('POST', '/api/invest-accounts/order', { ids }),
  /** 投資增減類別（設定頁「投資」區） */
  createInvestCategory: (c) => request('POST', '/api/invest-categories', c),
  updateInvestCategory: (id, c) => request('PUT', `/api/invest-categories/${id}`, c),
  deleteInvestCategory: (id) => request('DELETE', `/api/invest-categories/${id}`),
  orderInvestCategories: (ids) => request('POST', '/api/invest-categories/order', { ids }),
  /**
   * 投資紀錄（「投資管理」頁）：[{ id, date, description, quantity, account_id, category_id, target_id,
   *   account, category, target, target_code, target_kind, currency }]，依日期新到舊
   */
  investRecords: () => request('GET', '/api/invest-records'),
  createInvestRecord: (r) => request('POST', '/api/invest-records', r),
  updateInvestRecord: (id, r) => request('PUT', `/api/invest-records/${id}`, r),
  deleteInvestRecord: (id) => request('DELETE', `/api/invest-records/${id}`),

  banks: () => request('GET', '/api/banks'),
  createBank: (bank) => request('POST', '/api/banks', bank),
  updateBank: (id, bank) => request('PUT', `/api/banks/${id}`, bank),
  deleteBank: (id) => request('DELETE', `/api/banks/${id}`),

  /** 金流紀錄：[{ id, date, category, description, amount, bank_id, bank, currency, tag_ids }]；存檔時 tag_ids＝這筆要有的全部標籤 */
  bankRecords: () => request('GET', '/api/bank-records'),
  createBankRecord: (record) => request('POST', '/api/bank-records', record),
  updateBankRecord: (id, record) => request('PUT', `/api/bank-records/${id}`, record),
  deleteBankRecord: (id) => request('DELETE', `/api/bank-records/${id}`),
  /** 一鍵匯出全部：在 folder（空＝預設位置）寫一個 .zip（Excel＋CSV＋資料說明），回傳 { path, files, count, invest_count, first, last } */
  exportBackup: (folder) => request('POST', '/api/export', { folder: folder || null }),
  /** 預設匯出位置 { default } */
  exportLocation: () => request('GET', '/api/export/location'),
  /** 在電腦上開出「選擇資料夾」視窗，回傳 { path }（取消時 path 為 null） */
  pickFolder: (initial) => request('POST', '/api/export/pick-folder', { initial: initial || null }),

  /** 匯入：檢查檔案（data＝.zip 或 .xlsx 檔案內容的 base64；不改資料）→ { errors, warnings, counts, current, labels } */
  importPreview: (data) => request('POST', '/api/import/preview', { data }),
  /** 匯入：伺服器先備份資料庫，再用檔案內容取代全部設定與紀錄 → { counts, labels } */
  importApply: (data) => request('POST', '/api/import/apply', { data }),

  /** 異動紀錄：{ q, source, date_from, date_to, limit, offset } → { total, since, ops: [{ batch, at, source, undo, undone, can_undo,
   *   items: [{ key, action, label, title, undone, fields: [{ label, before, after } 或 { label, text }] }] }] } */
  changes: (filter) => request('POST', '/api/changes', filter),
  /** 復原一次異動（key：只復原其中一項）→ { ok } 或 { ok: false, conflicts }（之後又改過；確認後帶 force） */
  undoChange: (batch, options) => request('POST', `/api/changes/${batch}/undo`, options),
};
