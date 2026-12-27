// 進入點：分頁切換、資料載入
import { reload, onChange } from './store.js';
import { api, SERVER_VERSION } from './api.js';
import { initBank, renderBank } from './bank.js';
import { initInvest, renderInvest } from './invest.js';
import { initDashboard, renderDashboard } from './dashboard.js';
import { initSettings, renderSettings, showSettingsZone } from './settings.js';
import { $, $$, el, toast, confirmDialog } from './util.js';

// bank＝金流紀錄、invest＝投資管理
const TABS = ['bank', 'invest', 'dashboard', 'settings'];
let currentTab = null;

/** 網址 #頁籤 或 #頁籤/區塊（例如 #settings/banks：設定頁的「銀行帳戶種類管理」；#settings/invest：設定頁的「投資」頁籤） */
function route() {
  const [raw, section] = location.hash.slice(1).split('/');
  const tab = TABS.includes(raw) ? raw : 'bank';
  if (currentTab && currentTab !== tab) window.scrollTo(0, 0);
  currentTab = tab;
  for (const t of TABS) $(`#page-${t}`).hidden = t !== tab;
  for (const a of $$('.tabs a')) a.setAttribute('aria-selected', String(a.dataset.tab === tab));
  document.title = `${$(`.tabs a[data-tab="${tab}"] span`).textContent.trim()}｜資產管理工具`;
  if (tab === 'dashboard') renderDashboard();
  if (tab === 'settings') showSettingsZone(section);
  if (section) $(`#page-${tab} [data-section="${section}"]`)?.scrollIntoView({ block: 'start' });
}

function renderAll() {
  renderBank();
  renderInvest();
  renderDashboard();
  renderSettings();
}

initBank();
initInvest();
initDashboard();
initSettings();
onChange(renderAll);
window.addEventListener('hashchange', route);
// 再點一次同一個區塊連結（網址沒變、不會觸發 hashchange）時，也捲到該區塊
document.addEventListener('click', (e) => {
  const link = e.target.closest('a[href^="#"]');
  if (link && link.getAttribute('href') === location.hash) route();
});
route();
renderAll();

function showFatal(message) {
  const box = $('#fatal');
  box.textContent = message;
  box.hidden = false;
}

// 網頁檔已更新但伺服器還是舊版時（沒有重新啟動），資料欄位會不齊、數字可能算錯，先提醒
api.ping().then((info) => {
  if (info.version !== SERVER_VERSION) {
    showFatal('程式已更新，但執行中的是舊版伺服器，數字可能不正確，「投資管理」與「設定」頁也無法使用。請重新雙擊啟動檔「啟動資產管理工具」，會自動關掉舊版、改用新版。');
  }
}).catch(() => {});

reload().catch((err) => showFatal(`資料載入失敗：${err.message}`));

// 主選單最右邊的「關閉」：停止本地伺服器（啟動後沒有命令視窗可以關，就靠這個）
$('#app-shutdown').addEventListener('click', async () => {
  const ok = await confirmDialog({
    title: '關閉資產管理工具',
    message: '關閉後這個網頁就不能再使用；要再使用時，重新雙擊啟動檔「啟動資產管理工具」。資料都已存好，不會遺失。',
    okText: '關閉',
  });
  if (!ok) return;
  try {
    await api.shutdown();
  } catch (err) {
    if (!err.message.startsWith('無法連線')) { toast(err.message, 'error'); return; }
  }
  window.removeEventListener('hashchange', route); // 頁面內容已換掉，不再切換分頁
  document.title = '已關閉｜資產管理工具';
  document.body.replaceChildren(el('div', { class: 'closed-page' },
    el('h1', { text: '資產管理工具已關閉' }),
    el('p', { text: '可以關掉這個分頁。要再使用時，重新雙擊啟動檔「啟動資產管理工具」。' })));
});
