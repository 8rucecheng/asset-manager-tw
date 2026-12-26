// 多選下拉選單：按鈕顯示已選摘要；展開後是分組的核取方塊，可整組勾選。沒有勾選＝全部（查詢列）。
// 放在對話框裡時（例如設定頁「對應的金流紀錄」），展開的面板改用固定定位，不會被對話框裁掉或撐出捲軸。
import { el, icon } from './util.js';

let uid = 0;

export class MultiSelect {
  /**
   * @param {HTMLElement} host 放元件的容器
   * @param {object} o
   *   labelId     欄位標題的 id（螢幕閱讀器念「標題＋已選摘要」）
   *   allText     沒有勾選時顯示的文字
   *   unit        摘要「… 等 N 項」的單位
   *   groupSelect 每組標題附核取方塊，可整組勾選
   *   columns     展開面板的欄數
   *   hint        面板上方的說明
   *   textLimit   摘要直接列名稱的字數上限，超過就「第一項 等 N 項」
   *   addText, onAdd  面板最下面的「＋ 新增…」按鈕：按下時收起面板並呼叫 onAdd
   *   onChange(values) 勾選改變時呼叫，values 依選項順序
   */
  constructor(host, {
    labelId, allText = '全部', unit = '項', groupSelect = false, columns = 1, hint = '可多選，不勾＝全部', textLimit = 10,
    addText, onAdd, onChange,
  }) {
    const id = `ms${++uid}`;
    Object.assign(this, { allText, unit, groupSelect, textLimit, onChange, groups: [], selected: new Set(), signature: '' });

    this.text = el('span', { class: 'ms-text', id: `${id}-text` });
    this.button = el('button', {
      type: 'button', class: 'ms-btn', 'aria-expanded': 'false', 'aria-controls': `${id}-panel`,
      'aria-labelledby': labelId ? `${labelId} ${id}-text` : null,
    }, this.text, icon('down'));
    this.list = el('div', { class: 'ms-groups', style: { '--cols': String(columns) } });
    this.clearBtn = el('button', { type: 'button', class: 'btn link sm', text: '清除勾選' });
    this.addBtn = addText ? el('button', { type: 'button', class: 'ms-add', text: addText }) : null;
    this.panel = el('div', { class: 'ms-panel', id: `${id}-panel`, hidden: true },
      el('div', { class: 'ms-head' }, el('span', { class: 'ms-hint', text: hint }), this.clearBtn),
      this.list, this.addBtn);
    this.root = el('div', { class: 'ms' }, this.button, this.panel);
    host.replaceChildren(this.root);

    this.button.addEventListener('click', () => (this.isOpen ? this.close() : this.open()));
    this.button.addEventListener('keydown', (e) => {
      if (e.key !== 'ArrowDown') return;
      e.preventDefault();
      this.open();
      this.list.querySelector('input')?.focus();
    });
    this.root.addEventListener('keydown', (e) => {
      if (e.key !== 'Escape' || !this.isOpen) return;
      e.preventDefault();
      e.stopPropagation();
      this.close();
      this.button.focus();
    });
    // 點到或 Tab 到元件以外的地方就收起
    this.onOutside = (e) => { if (!this.root.contains(e.target)) this.close(); };
    // 對話框裡（固定定位）：對話框捲動或視窗改變大小時收起，免得面板和按鈕分開
    this.onMove = (e) => { if (!this.panel.contains(e.target)) this.close(); };
    this.addBtn?.addEventListener('click', () => {
      this.close();
      onAdd?.();
    });
    this.list.addEventListener('change', (e) => this.onCheck(e.target));
    this.clearBtn.addEventListener('click', () => {
      this.selected.clear();
      this.syncChecks();
      this.emit();
    });
  }

  get isOpen() { return !this.panel.hidden; }

  /** 目前勾選的值（依選項順序） */
  get value() {
    return this.groups.flatMap((g) => g.items.map((it) => it.value)).filter((v) => this.selected.has(v));
  }

  /** 選項：[{ label, items: [{ value, label, color? }] }]；內容沒變就不重建（展開中勾選不會跳動） */
  setGroups(groups) {
    const signature = JSON.stringify(groups.map((g) => [g.label, g.items.map((it) => [it.value, it.label, it.color])]));
    if (signature === this.signature) return;
    this.signature = signature;
    this.groups = groups;
    this.list.replaceChildren(...groups.map((g, gi) => el('div', { class: 'ms-group', role: 'group', 'aria-label': g.label },
      this.groupSelect && g.items.length > 1
        ? el('label', { class: 'ms-opt ms-group-head', title: `整組勾選「${g.label}」` },
          el('input', { type: 'checkbox', 'data-group': String(gi) }), el('span', { text: g.label }))
        : el('div', { class: 'ms-group-title', text: g.label }),
      ...g.items.map((it) => el('label', { class: 'ms-opt' },
        el('input', { type: 'checkbox', value: it.value }),
        it.color ? el('i', { class: 'dot', style: { background: it.color } }) : null,
        el('span', { text: it.label }))))));
    this.syncChecks();
    this.updateText();
  }

  setValue(values) {
    this.selected = new Set(values);
    this.syncChecks();
    this.updateText();
  }

  setAllText(text) {
    this.allText = text;
    this.updateText();
  }

  open() {
    if (this.isOpen) return;
    this.panel.hidden = false;
    this.button.setAttribute('aria-expanded', 'true');
    this.root.classList.add('open');
    this.panel.classList.toggle('fixed', Boolean(this.root.closest('dialog')));
    this.place();
    document.addEventListener('pointerdown', this.onOutside, true);
    document.addEventListener('focusin', this.onOutside, true);
    if (this.panel.classList.contains('fixed')) {
      document.addEventListener('scroll', this.onMove, true);
      window.addEventListener('resize', this.onMove);
    }
  }

  close() {
    if (!this.isOpen) return;
    this.panel.hidden = true;
    this.button.setAttribute('aria-expanded', 'false');
    this.root.classList.remove('open');
    document.removeEventListener('pointerdown', this.onOutside, true);
    document.removeEventListener('focusin', this.onOutside, true);
    document.removeEventListener('scroll', this.onMove, true);
    window.removeEventListener('resize', this.onMove);
  }

  /** 面板不超出視窗右緣；高度最多到視窗底部（對話框裡下方不夠高時改往上開） */
  place() {
    const p = this.panel;
    if (p.classList.contains('fixed')) {
      const b = this.button.getBoundingClientRect();
      const vw = document.documentElement.clientWidth;
      Object.assign(p.style, { top: `${b.bottom + 6}px`, left: `${b.left}px`, minWidth: `${b.width}px`, maxHeight: '' });
      const r = p.getBoundingClientRect();
      if (r.right > vw - 8) p.style.left = `${Math.max(8, vw - 8 - r.width)}px`;
      const below = window.innerHeight - b.bottom - 18;
      const above = b.top - 18;
      if (r.height > below && above > below) {
        const h = Math.min(r.height, above);
        Object.assign(p.style, { top: `${b.top - 6 - h}px`, maxHeight: `${h}px` });
      } else {
        p.style.maxHeight = `${Math.max(120, below)}px`;
      }
      return;
    }
    p.style.left = '0px';
    p.style.maxHeight = '';
    const r = p.getBoundingClientRect();
    const vw = document.documentElement.clientWidth;
    const shift = Math.min(0, vw - 8 - r.right);
    p.style.left = `${Math.max(shift, 8 - r.left)}px`;
    p.style.maxHeight = `${Math.max(180, window.innerHeight - r.top - 12)}px`;
  }

  onCheck(input) {
    if (input.dataset.group != null) {
      for (const it of this.groups[Number(input.dataset.group)].items) {
        if (input.checked) this.selected.add(it.value);
        else this.selected.delete(it.value);
      }
    } else if (input.checked) this.selected.add(input.value);
    else this.selected.delete(input.value);
    this.syncChecks();
    this.emit();
  }

  emit() {
    this.updateText();
    this.onChange?.(this.value);
  }

  syncChecks() {
    for (const input of this.list.querySelectorAll('input')) {
      if (input.dataset.group != null) {
        const items = this.groups[Number(input.dataset.group)].items;
        const n = items.filter((it) => this.selected.has(it.value)).length;
        input.checked = n === items.length;
        input.indeterminate = n > 0 && n < items.length;
      } else {
        input.checked = this.selected.has(input.value);
      }
    }
  }

  /** 摘要：一兩項直接列名稱（整組勾選顯示「組名（整組）」），太長就「第一項 等 N 項」 */
  updateText() {
    const all = this.groups.flatMap((g) => g.items);
    const chosen = all.filter((it) => this.selected.has(it.value));
    const partial = chosen.length > 0 && chosen.length < all.length;
    let text = this.allText;
    if (partial) {
      const tokens = [];
      for (const g of this.groups) {
        const picked = g.items.filter((it) => this.selected.has(it.value));
        if (this.groupSelect && g.items.length > 1 && picked.length === g.items.length) tokens.push(`${g.label}（整組）`);
        else tokens.push(...picked.map((it) => it.label));
      }
      const joined = tokens.join('、');
      text = joined.length <= this.textLimit ? joined : `${tokens[0]} 等 ${chosen.length} ${this.unit}`;
    }
    this.text.textContent = text;
    this.button.title = partial ? `已選：${chosen.map((it) => it.label).join('、')}` : '';
    this.button.classList.toggle('has-value', partial);
    this.clearBtn.disabled = this.selected.size === 0;
  }
}
