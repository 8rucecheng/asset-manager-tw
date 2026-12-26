// 「設定」頁的「備份」頁籤：匯出備份、匯入。
// 匯出備份：「一鍵匯出全部（.zip）」按下去就匯出，不跳對話框。伺服器在匯出位置寫一個「帳務備份-日期-時間.zip」
// （金流紀錄＋投資管理的 Excel＋CSV＋資料說明），並在檔案總管選取它（app/export_backup.py）。
// 匯出位置顯示在區塊裡（預設 data\exports；「選擇資料夾…」由伺服器在電腦上開出選擇視窗），選好就記住。
// 匯入：選匯出備份的 .zip（不用解壓縮）或 .xlsx（裡面的帳務紀錄.xlsx、填好的匯入範本）→ 伺服器先檢查整份檔案（不改資料），
// 對話框列出「目前 → 匯入後」的筆數與有問題的列；沒有問題、勾選「我了解…」後才匯入（伺服器先備份資料庫，再取代全部資料）。
import { api } from './api.js';
import { reload } from './store.js';
import { $, el, fmt, toast, wireDialog, showFormError, loadPref, savePref } from './util.js';

export function initBackup() {
  initExport();
  initImport();
}

function initExport() {
  const panel = $('#set-export');
  const pathBox = $('#export-path');
  const pickBtn = $('#export-pick');
  const hint = $('#export-hint');
  const resetBtn = $('#export-reset');
  const goBtn = $('#settings-export');
  let defaultDir = '';
  let chosen = loadPref('export', { dir: '' }).dir || ''; // 空字串＝預設位置

  const render = () => {
    pathBox.textContent = chosen || defaultDir || 'data\\exports';
    resetBtn.hidden = !chosen;
  };
  const choose = (dir) => {
    chosen = dir === defaultDir ? '' : dir;
    savePref('export', { dir: chosen });
    hint.textContent = '';
    render();
  };
  // 匯出中或選擇資料夾的視窗開著時，先停用這一區的按鈕
  const run = async (message, task) => {
    showFormError(panel, '');
    hint.textContent = message;
    pickBtn.disabled = goBtn.disabled = resetBtn.disabled = true;
    try {
      await task();
    } catch (err) {
      hint.textContent = '';
      showFormError(panel, err.message);
    } finally {
      pickBtn.disabled = goBtn.disabled = resetBtn.disabled = false;
    }
  };

  render();
  api.exportLocation().then((r) => { defaultDir = r.default; render(); }).catch(() => { /* 顯示 data\exports */ });

  goBtn.addEventListener('click', () => run('匯出中…', async () => {
    const r = await api.exportBackup(chosen);
    hint.textContent = `已匯出：${r.path || r.folder}`;
    toast(`已匯出金流紀錄 ${fmt(r.count)} 筆、投資紀錄 ${fmt(r.invest_count ?? 0)} 筆`);
  }));

  pickBtn.addEventListener('click', () => run('已在電腦上開出「選擇資料夾」視窗；沒看到的話，請看工作列。', async () => {
    const { path } = await api.pickFolder(chosen || defaultDir);
    hint.textContent = '';
    if (path) choose(path);
  }));

  resetBtn.addEventListener('click', () => { showFormError(panel, ''); choose(''); });
}

/** 檔案內容 → base64（不含 data: 開頭） */
const readAsBase64 = (file) => new Promise((resolve, reject) => {
  const reader = new FileReader();
  reader.onload = () => resolve(String(reader.result).split(',', 2)[1] || '');
  reader.onerror = () => reject(new Error('讀不到這個檔案，請重新選擇'));
  reader.readAsDataURL(file);
});

const SHOWN_ISSUES = 100;
const issueText = (x) => `「${x.sheet}」${x.row ? `第 ${x.row} 列` : ''}：${x.message}`;

function issueBox(kind, title, list) {
  return el('div', { class: `import-issues${kind === 'warn' ? ' warn' : ''}` },
    el('h4', { text: title }),
    el('ul', {}, ...list.slice(0, SHOWN_ISSUES).map((x) => el('li', { text: issueText(x) }))),
    list.length > SHOWN_ISSUES ? el('p', { class: 'more', text: `還有 ${fmt(list.length - SHOWN_ISSUES)} 個沒有列出。` }) : null);
}

/** 目前 → 匯入後的筆數 */
function summaryTable(r) {
  const keys = Object.keys(r.labels);
  return el('table', { class: 'import-table' },
    el('thead', {}, el('tr', {},
      el('th', { text: '項目' }), el('th', { class: 'num', text: '目前' }), el('th', {}), el('th', { class: 'num', text: '匯入後' }))),
    el('tbody', {}, ...keys.map((k) => {
      const now = r.current?.[k] ?? 0;
      const after = r.counts?.[k] ?? 0;
      const cls = after === 0 && now > 0 ? 'cleared' : after !== now ? 'changed' : '';
      return el('tr', { class: cls },
        el('td', { text: r.labels[k] }),
        el('td', { class: 'num', text: fmt(now) }),
        el('td', { class: 'arrow', text: '→' }),
        el('td', { class: 'num after', text: fmt(after) }));
    })));
}

function initImport() {
  const dlg = $('#dlg-import');
  wireDialog(dlg);
  const fileInput = $('#import-file');
  const status = $('#import-status');
  const summary = $('#import-summary');
  const issues = $('#import-issues');
  const ackRow = $('#import-ack-row');
  const ack = $('#import-ack');
  const go = $('#import-go');
  let data = null;
  let fileName = '';
  let busy = false;

  const setBusy = (on) => {
    busy = on;
    go.disabled = on || !data || !ack.checked;
    ack.disabled = on;
  };

  $('#import-pick').addEventListener('click', () => { fileInput.value = ''; fileInput.click(); });

  fileInput.addEventListener('change', async () => {
    const file = fileInput.files[0];
    if (!file) return;
    fileName = file.name;
    data = null;
    ack.checked = false;
    ackRow.hidden = true;
    summary.replaceChildren();
    issues.replaceChildren();
    showFormError(dlg, '');
    status.textContent = `正在檢查「${fileName}」…`;
    setBusy(true);
    if (!dlg.open) dlg.showModal();
    try {
      const content = await readAsBase64(file);
      const r = await api.importPreview(content);
      if (r.errors.length) {
        status.textContent = `「${fileName}」有 ${fmt(r.errors.length)} 個問題，沒辦法匯入；${/\.zip$/i.test(fileName) ? '請解壓縮、修改裡面的帳務紀錄.xlsx，再直接選那個 .xlsx' : '請修改後再選一次檔案'}（目前的資料沒有任何變動）。`;
        issues.replaceChildren(issueBox('error', '要修改的地方', r.errors),
          ...(r.warnings.length ? [issueBox('warn', '提醒（不影響匯入）', r.warnings)] : []));
      } else {
        data = content;
        status.textContent = `檢查完成，「${fileName}」可以匯入。匯入後，工具裡的資料會變成：`;
        summary.replaceChildren(summaryTable(r));
        issues.replaceChildren(...(r.warnings.length ? [issueBox('warn', '提醒（不影響匯入）', r.warnings)] : []));
        ackRow.hidden = false;
      }
    } catch (err) {
      status.textContent = `「${fileName}」沒辦法匯入（目前的資料沒有任何變動）。`;
      showFormError(dlg, err.message);
    } finally {
      setBusy(false);
    }
  });

  ack.addEventListener('change', () => { go.disabled = busy || !data || !ack.checked; });

  go.addEventListener('click', async () => {
    if (!data || !ack.checked) return;
    showFormError(dlg, '');
    status.textContent = '匯入中…（先備份資料庫，再寫入檔案內容）';
    setBusy(true);
    try {
      const r = await api.importApply(data);
      data = null;
      dlg.close();
      await reload();
      const c = r.counts;
      toast(`已從「${fileName}」匯入：金流紀錄 ${fmt(c.bank_records)} 筆、投資紀錄 ${fmt(c.invest_records)} 筆、`
        + `銀行帳戶 ${fmt(c.banks)} 個（匯入前的資料已備份到 data\\backups）`);
    } catch (err) {
      status.textContent = '匯入失敗，目前的資料沒有變動。';
      showFormError(dlg, err.message);
    } finally {
      setBusy(false);
    }
  });

  // 檢查或匯入中，不讓對話框被關掉
  dlg.addEventListener('cancel', (e) => { if (busy) e.preventDefault(); });
  dlg.addEventListener('close', () => { data = null; });
}
