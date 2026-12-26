// 輕量 SVG 折線圖：主座標軸（左）＋可選的副座標軸（右）、十字準線 + 提示框、圖例、線尾直接標示、數據表檢視。
// series 的 axis: 'right' 畫在副座標軸（虛線，dotted 的是點線；圖例與提示框註明「副軸」）；只有一種座標軸有線時，全部畫在左邊、都是實線。
import { el, svg, fmt } from './util.js';

const FONT = '12px system-ui, "Segoe UI", "Microsoft JhengHei", sans-serif';
const FONT_BOLD = '600 12px system-ui, "Segoe UI", "Microsoft JhengHei", sans-serif';
let measureCtx;
function textWidth(text, font = FONT) {
  measureCtx ??= document.createElement('canvas').getContext('2d');
  measureCtx.font = font;
  return measureCtx.measureText(text).width;
}

function niceNum(range, round) {
  const exp = Math.floor(Math.log10(range));
  const f = range / 10 ** exp;
  let nice;
  if (round) nice = f < 1.5 ? 1 : f < 3 ? 2 : f < 7 ? 5 : 10;
  else nice = f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10;
  return nice * 10 ** exp;
}

/** 刻度一律包含 0，金額的正負一眼可見 */
export function niceScale(min, max, maxTicks = 6) {
  min = Math.min(0, min);
  max = Math.max(0, max);
  if (min === max) max = 1;
  const step = niceNum(niceNum(max - min, false) / (maxTicks - 1), true);
  const lo = Math.floor(min / step) * step;
  const hi = Math.ceil(max / step) * step;
  const ticks = [];
  for (let v = lo; v <= hi + step / 2; v += step) ticks.push(Math.round(v / step) * step);
  return { lo, hi, ticks };
}

/** 軸刻度：一萬以上用「萬」，整條軸同一種寫法 */
export function axisLabel(v, maxAbs) {
  if (v === 0) return '0';
  if (maxAbs >= 10000) return `${fmt(v / 10000)}萬`;
  return fmt(v);
}

export class LineChart {
  constructor(root, { format = fmt, height = 320 } = {}) {
    this.root = root;
    this.format = format;
    this.height = height;
    this.data = null;
    this.index = null;
    this.legend = el('div', { class: 'chart-legend' });
    this.plot = el('div', { class: 'chart-plot', style: { height: `${height}px` } });
    this.tooltip = el('div', { class: 'chart-tooltip', hidden: true });
    this.plot.append(this.tooltip);
    this.toggle = el('button', { type: 'button', class: 'btn link sm', 'aria-expanded': 'false', text: '顯示數據表' });
    this.tableWrap = el('div', { class: 'chart-table', hidden: true });
    root.replaceChildren(this.legend, this.plot, el('div', { class: 'chart-foot' }, this.toggle), this.tableWrap);

    this.toggle.addEventListener('click', () => {
      const show = this.tableWrap.hidden;
      this.tableWrap.hidden = !show;
      this.toggle.textContent = show ? '隱藏數據表' : '顯示數據表';
      this.toggle.setAttribute('aria-expanded', String(show));
    });
    this.lastWidth = 0;
    new ResizeObserver(() => {
      const w = this.plot.clientWidth;
      if (w && w !== this.lastWidth) this.draw();
    }).observe(this.plot);
  }

  /** data = { labels: string[], series: [{ key, name, color, values: number[], axis?: 'left' | 'right', dotted?: boolean }] } */
  setData(data) {
    this.data = data;
    this.renderLegend();
    this.renderTable();
    this.draw();
  }

  /** 兩種座標軸都有線時才分主、副軸 */
  get dual() {
    const { series } = this.data;
    return series.some((s) => s.axis === 'right') && series.some((s) => s.axis !== 'right');
  }

  isRight(s) { return this.dual && s.axis === 'right'; }

  /** 圖例、提示框的線條樣式 class */
  keyClass(s) { return 'line-key' + (this.isRight(s) ? (s.dotted ? ' dotted' : ' dashed') : ''); }

  renderLegend() {
    const { series } = this.data;
    this.legend.replaceChildren(...series.map((s) => el('span', { class: 'item' },
      el('span', { class: this.keyClass(s), style: { '--line': s.color } }),
      s.name, this.isRight(s) ? el('span', { class: 'axis-note', text: '副軸' }) : null)));
  }

  renderTable() {
    const { labels, series } = this.data;
    const head = (s) => (this.isRight(s) ? `${s.name}（副軸）` : s.name);
    const table = el('table', { class: 'data-table' },
      el('thead', {}, el('tr', {}, el('th', { text: '期間' }), ...series.map((s) => el('th', { class: 'num', text: head(s) })))),
      el('tbody', {}, ...labels.map((label, i) => el('tr', {},
        el('td', { class: 'date', text: label }),
        ...series.map((s) => el('td', { class: 'num', text: this.format(s.values[i]) }))))));
    this.tableWrap.replaceChildren(table);
  }

  draw() {
    const W = this.plot.clientWidth;
    this.plot.querySelector('svg')?.remove();
    this.hideTooltip();
    if (!W || !this.data) return;
    this.lastWidth = W;
    const H = this.height;
    const { labels, series } = this.data;
    const n = labels.length;
    if (!n || !series.length) return;

    // ---- scales & margins（主座標軸在左；副座標軸在右，有副軸時不在線尾標示）
    const dual = this.dual;
    const axisOf = (list) => {
      let min = 0, max = 0;
      for (const s of list) for (const v of s.values) { if (v < min) min = v; if (v > max) max = v; }
      const scale = niceScale(min, max);
      const maxAbs = Math.max(Math.abs(scale.lo), Math.abs(scale.hi));
      return { scale, text: scale.ticks.map((t) => axisLabel(t, maxAbs)) };
    };
    const main = axisOf(dual ? series.filter((s) => s.axis !== 'right') : series);
    const sub = dual ? axisOf(series.filter((s) => s.axis === 'right')) : null;
    const scale = main.scale;
    const tickText = main.text;
    const left = Math.ceil(Math.max(...tickText.map((t) => textWidth(t)))) + 14;
    const xLabelW = Math.max(...labels.map((l) => textWidth(l))) + 16;

    // 4 條以內直接在線尾標示名稱與最後一期數值；空間不夠或互相重疊就交給圖例與提示框
    let endLabels = null;
    if (series.length <= 4 && !dual) {
      endLabels = series.map((s) => ({ s, name: s.name, value: this.format(s.values[n - 1]) }));
      const widest = Math.max(...endLabels.map((l) => textWidth(`${l.name} ${l.value}`, FONT_BOLD)));
      if (W - left - widest - 24 < 280) endLabels = null;
      else endLabels.width = Math.ceil(widest);
    }
    const top = dual ? 24 : 10; // 有副軸時上方留一列寫「主軸」「副軸」
    const bottom = 30;
    const ih = H - top - bottom;
    const yOn = (sc) => (v) => top + ih - ((v - sc.lo) / (sc.hi - sc.lo)) * ih;
    const yAt = yOn(scale);
    const yRight = sub ? yOn(sub.scale) : yAt;
    const ySeries = (s, v) => (this.isRight(s) ? yRight(v) : yAt(v));
    if (endLabels) {
      const ys = endLabels.map((l) => yAt(l.s.values[n - 1])).sort((a, b) => a - b);
      if (ys.some((y, i) => i && y - ys[i - 1] < 15)) endLabels = null;
    }
    const right = sub ? Math.ceil(Math.max(...sub.text.map((t) => textWidth(t)))) + 14
      : endLabels ? endLabels.width + 20 : Math.max(12, Math.ceil(xLabelW / 2));
    const iw = W - left - right;
    const xAt = (i) => left + (n === 1 ? iw / 2 : (i * iw) / (n - 1));

    const root = svg('svg', { width: W, height: H, role: 'img', 'aria-label': `折線圖，${n} 期，${series.map((s) => s.name).join('、')}。數值可在數據表中查看。` });

    // ---- grid + y axis
    const grid = svg('g');
    scale.ticks.forEach((t, k) => {
      const y = Math.round(yAt(t)) + 0.5;
      const line = svg('line', { x1: left, x2: left + iw, y1: y, y2: y, 'stroke-width': 1 });
      line.style.stroke = t === 0 ? 'var(--baseline)' : 'var(--grid)';
      const text = svg('text', { x: left - 8, y: y + 4, 'text-anchor': 'end' });
      text.textContent = tickText[k];
      grid.append(line, text);
    });
    // ---- 副座標軸：右側刻度（不畫格線，免得和主軸的格線混在一起），上方註明主軸、副軸
    if (sub) {
      sub.scale.ticks.forEach((t, k) => {
        const y = Math.round(yRight(t)) + 0.5;
        const tick = svg('line', { x1: left + iw, x2: left + iw + 4, y1: y, y2: y, 'stroke-width': 1 });
        tick.style.stroke = 'var(--baseline)';
        const text = svg('text', { x: left + iw + 8, y: y + 4, 'text-anchor': 'start' });
        text.textContent = sub.text[k];
        grid.append(tick, text);
      });
      const zero = Math.round(yRight(0)) + 0.5;
      if (Math.abs(zero - (Math.round(yAt(0)) + 0.5)) > 1) { // 副軸的 0 和主軸不在同一高度時，畫一條虛線
        const line = svg('line', { x1: left, x2: left + iw, y1: zero, y2: zero, 'stroke-width': 1, 'stroke-dasharray': '4 4' });
        line.style.stroke = 'var(--baseline)';
        grid.append(line);
      }
      for (const [x, anchor, label] of [[left - 8, 'end', '主軸'], [left + iw + 8, 'start', '副軸']]) {
        const text = svg('text', { x, y: 12, 'text-anchor': anchor, class: 'axis-title' });
        text.textContent = label;
        grid.append(text);
      }
    }
    // ---- x labels（從最後一期往回間隔顯示，確保最新一期一定有標籤）
    const maxLabels = Math.max(1, Math.floor(iw / xLabelW) + 1);
    const step = Math.max(1, Math.ceil(n / maxLabels));
    for (let i = n - 1; i >= 0; i -= step) {
      const text = svg('text', { x: xAt(i), y: H - 8, 'text-anchor': 'middle' });
      text.textContent = labels[i];
      grid.append(text);
    }
    root.append(grid);

    // ---- lines + markers
    const marks = svg('g');
    const showAllDots = n <= 12;
    for (const s of series) {
      const d = s.values.map((v, i) => `${i ? 'L' : 'M'}${xAt(i).toFixed(1)},${ySeries(s, v).toFixed(1)}`).join('');
      const path = svg('path', {
        d, fill: 'none', 'stroke-width': this.isRight(s) && s.dotted ? 2.5 : 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round',
        'stroke-dasharray': this.isRight(s) ? (s.dotted ? '0.5 5' : '7 4') : null,
      });
      path.style.stroke = s.color;
      marks.append(path);
      s.values.forEach((v, i) => {
        if (!showAllDots && i !== n - 1) return;
        const dot = svg('circle', { cx: xAt(i), cy: ySeries(s, v), r: 4, 'stroke-width': 2 });
        dot.style.fill = s.color;
        dot.style.stroke = 'var(--surface)';
        marks.append(dot);
      });
    }
    root.append(marks);

    if (endLabels) {
      for (const l of endLabels) {
        const text = svg('text', { x: xAt(n - 1) + 10, y: yAt(l.s.values[n - 1]) + 4, class: 'end-label' });
        const name = svg('tspan', { class: 'name' });
        name.textContent = `${l.name} `;
        const value = svg('tspan');
        value.textContent = l.value;
        text.append(name, value);
        root.append(text);
      }
    }

    // ---- hover layer
    const cross = svg('line', { y1: top, y2: top + ih, 'stroke-width': 1, visibility: 'hidden' });
    cross.style.stroke = 'var(--text-3)';
    const hoverDots = series.map((s) => {
      const c = svg('circle', { r: 5, 'stroke-width': 2, visibility: 'hidden' });
      c.style.fill = s.color;
      c.style.stroke = 'var(--surface)';
      return c;
    });
    const hit = svg('rect', {
      x: left - 12, y: top, width: iw + 24, height: ih, fill: 'transparent', class: 'hit',
      tabindex: '0', 'aria-label': '用左右方向鍵查看各期數值',
    });
    root.append(cross, ...hoverDots, hit);
    this.plot.prepend(root);

    const showAt = (i) => {
      this.index = i;
      const x = xAt(i);
      cross.setAttribute('x1', x); cross.setAttribute('x2', x);
      cross.setAttribute('visibility', 'visible');
      series.forEach((s, k) => {
        hoverDots[k].setAttribute('cx', x);
        hoverDots[k].setAttribute('cy', ySeries(s, s.values[i]));
        hoverDots[k].setAttribute('visibility', 'visible');
      });
      this.tooltip.replaceChildren(
        el('div', { class: 'tt-title', text: labels[i] }),
        ...series.map((s) => el('div', { class: 'tt-row' },
          el('span', { class: this.keyClass(s), style: { '--line': s.color } }),
          el('strong', { text: this.format(s.values[i]) }),
          el('span', { text: this.isRight(s) ? `${s.name}（副軸）` : s.name }))));
      this.tooltip.hidden = false;
      const tw = this.tooltip.offsetWidth;
      const leftPos = x + 14 + tw > W ? x - 14 - tw : x + 14;
      this.tooltip.style.left = `${Math.max(0, leftPos)}px`;
      this.tooltip.style.top = `${top + 4}px`;
    };
    this.hideTooltip = () => {
      this.tooltip.hidden = true;
      cross.setAttribute('visibility', 'hidden');
      hoverDots.forEach((c) => c.setAttribute('visibility', 'hidden'));
    };
    const indexFromEvent = (e) => {
      const px = e.clientX - root.getBoundingClientRect().left;
      const i = n === 1 ? 0 : Math.round(((px - left) / iw) * (n - 1));
      return Math.max(0, Math.min(n - 1, i));
    };
    hit.addEventListener('pointermove', (e) => showAt(indexFromEvent(e)));
    hit.addEventListener('pointerdown', (e) => showAt(indexFromEvent(e)));
    hit.addEventListener('pointerleave', () => this.hideTooltip());
    hit.addEventListener('focus', () => showAt(this.index ?? n - 1));
    hit.addEventListener('blur', () => this.hideTooltip());
    hit.addEventListener('keydown', (e) => {
      const map = { ArrowLeft: -1, ArrowRight: 1 };
      let i = this.index ?? n - 1;
      if (e.key in map) i += map[e.key];
      else if (e.key === 'Home') i = 0;
      else if (e.key === 'End') i = n - 1;
      else return;
      e.preventDefault();
      showAt(Math.max(0, Math.min(n - 1, i)));
    });
  }

  hideTooltip() {
    this.tooltip.hidden = true;
  }
}
