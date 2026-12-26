// 全部資料都在記憶體裡（個人帳務量不大），每次異動後重新載入並重畫
import { api } from './api.js';
import { applySettings } from './calc.js';

export const store = {
  loaded: false,
  banks: [], // 依「設定」頁的順序
  bankRecords: [],
  targets: [], // 投資標的（投資管理的選項），依名稱排序
  investAccounts: [], // 投資帳戶種類（設定頁），依設定的順序
  investCategories: [], // 投資增減類別（設定頁），依設定的順序
  investRecords: [], // 投資紀錄（「投資管理」頁：投資標的的數量增減），依日期新到舊
};

const listeners = new Set();
export const onChange = (fn) => listeners.add(fn);

export async function reload() {
  // 幣別、收支類別、投資帳戶、投資增減類別、投資標的（設定頁）；舊版伺服器沒有這些 API 時沿用預設值（頁面上方會提示重新啟動）
  const [settings, targets, investRecords, banks, bankRecords] = await Promise.all([
    api.settings().catch(() => null), api.targets().catch(() => null), api.investRecords().catch(() => null),
    api.banks(), api.bankRecords(),
  ]);
  if (settings) applySettings(settings);
  Object.assign(store, {
    loaded: true, targetsLoaded: Boolean(targets), targets: targets || [], banks, bankRecords,
    investLoaded: Boolean(settings?.invest_accounts),
    investAccounts: settings?.invest_accounts || [], investCategories: settings?.invest_categories || [],
    investRecordsLoaded: Boolean(investRecords), investRecords: investRecords || [],
  });
  for (const fn of listeners) fn();
}
