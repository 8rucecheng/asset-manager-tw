#!/usr/bin/env python3
"""匯入：用「匯出備份」的壓縮檔（.zip）、裡面的帳務紀錄.xlsx，或填好的匯入範本（.xlsx）重建整個工具。

只用 Python 標準函式庫（zipfile＋xml 讀 Excel）。網頁「設定 → 備份 → 匯入」與 MCP（mcp_server.py）共用：
    read_workbook(檔案內容) → {頁名: [[儲存格值, …], …]}（.zip 會自動找出裡面的帳務紀錄.xlsx，不用先解壓縮）
    check(workbook, rules, conn) → {"plan", "errors", "warnings", "counts", "current"}（不改資料庫）
    apply(conn, plan)            → 清空全部設定與紀錄，依 plan 寫入（呼叫端負責交易與事先備份）

讀的頁（頁名、欄位名稱見 export_backup.py）：帳務明細、投資明細，以及「設定-」頁（兩個自訂大項類別頁、標籤頁可以沒有）。
帳戶餘額、投資持有，和帳務明細的幣別／帳戶餘額、投資明細的代號／類型／持有數量／對應金流／金流幣別都是算出來的，不讀。
每頁用欄位名稱找欄（前 5 列裡找標題列），所以欄位順序可以不同、可以多出其他欄。
"""
from __future__ import annotations

import io
import re
import sqlite3
import zipfile
import zlib
from datetime import date, timedelta
from xml.etree import ElementTree as ET

import export_backup as xb
import tags as tag_rules

MAX_UNZIPPED = 200 * 1024 * 1024  # 解壓後超過這個大小就不讀（避免壓縮炸彈）
MAX_ERRORS = 300
EPOCH = date(1899, 12, 30)
# 全形數字與符號 → 半形（Excel 裡手打的金額常有全形）
FULLWIDTH = str.maketrans("０１２３４５６７８９＋－，．　", "0123456789+-,. ")


class ImportError_(Exception):  # noqa: N801 — 和內建的 ImportError 分開
    """整份檔案讀不了（不是 Excel 或壓縮檔、壓縮檔裡沒有帳務紀錄.xlsx、少了必要的頁）。"""


WRONG_FILE = "這個檔案不能匯入。請選「匯出備份」的壓縮檔（.zip）、裡面的帳務紀錄.xlsx，或填好的匯入範本（.xlsx）。"


# ================================================================ 讀 Excel

def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(node, name: str):
    return [c for c in node if _local(c.tag) == name]


def _col_index(ref: str) -> int | None:
    m = re.match(r"([A-Z]+)", ref or "")
    if not m:
        return None
    n = 0
    for ch in m.group(1):
        n = n * 26 + ord(ch) - 64
    return n - 1


def _text_of(node) -> str:
    """<si> 或 <is>：純文字 <t>，或多段格式 <r><t>…</t></r>；注音標示 <rPh> 不算。"""
    parts = []
    for child in node:
        name = _local(child.tag)
        if name == "t":
            parts.append(child.text or "")
        elif name == "r":
            parts += [t.text or "" for t in child if _local(t.tag) == "t"]
    return "".join(parts)


def _open_zip(data: bytes) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ImportError_(WRONG_FILE) from None


def _entry_name(info: zipfile.ZipInfo) -> str:
    """壓縮檔裡的檔名（去掉資料夾）。有些壓縮程式（例如 Windows 檔案總管）把中文檔名存成系統編碼、沒有標示 UTF-8，
    zipfile 會當成 cp437 讀成亂碼，這裡還原成繁體中文。"""
    name = info.orig_filename
    if not info.flag_bits & 0x800:
        try:
            name = name.encode("cp437").decode("cp950")
        except UnicodeError:
            pass
    return re.split(r"[\\/]", name)[-1]


def _workbook_in_zip(z: zipfile.ZipFile) -> bytes:
    """從匯出備份的壓縮檔取出帳務紀錄.xlsx（放在哪一層資料夾都可以）；改過檔名時，只有一個 .xlsx 也認得。"""
    books = [(info, name) for info in z.infolist() for name in [_entry_name(info)]
             if name.lower().endswith(".xlsx") and not name.startswith(("~$", "._"))]  # ~$：Excel 開著時的暫存檔
    found = [b for b in books if b[1] == xb.XLSX_NAME] or books
    if not found:
        raise ImportError_(f"壓縮檔裡找不到「{xb.XLSX_NAME}」。請選「匯出備份」產生的 .zip，或直接選 .xlsx 檔。")
    if len(found) > 1:
        raise ImportError_(f"壓縮檔裡有 {len(found)} 個 Excel 檔，不知道要匯入哪一個。請解壓縮後，直接選要匯入的 .xlsx。")
    info = found[0][0]
    if info.flag_bits & 0x1:
        raise ImportError_("這個壓縮檔有密碼，讀不了。請先解壓縮，再選裡面的 .xlsx。")
    if info.file_size > MAX_UNZIPPED:
        raise ImportError_("檔案太大，無法匯入")
    try:
        return z.read(info)
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError):
        raise ImportError_("壓縮檔損壞，或用了不支援的壓縮方式。請重新匯出，或解壓縮後選裡面的 .xlsx。") from None


def read_workbook(data: bytes) -> dict[str, list[list]]:
    """data：匯出備份的 .zip，或 .xlsx 檔的內容（.xlsx 本身也是一種 zip，用裡面有沒有 xl/workbook.xml 分辨）。
    回傳 {頁名: 列的清單}；每列是儲存格值的清單（從 A 欄開始，空格是 None；數字是 float，文字是 str）。"""
    with _open_zip(data) as z:
        if "xl/workbook.xml" not in z.namelist():
            data = _workbook_in_zip(z)
    return _read_xlsx(data)


def _read_xlsx(data: bytes) -> dict[str, list[list]]:
    with _open_zip(data) as z:
        if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED:
            raise ImportError_("檔案太大，無法匯入")
        names = set(z.namelist())
        if "xl/workbook.xml" not in names:
            raise ImportError_(WRONG_FILE)
        rels = {}
        if "xl/_rels/workbook.xml.rels" in names:
            for rel in ET.fromstring(z.read("xl/_rels/workbook.xml.rels")):
                target = rel.get("Target", "")
                target = target.lstrip("/") if target.startswith("/") else f"xl/{target}"
                rels[rel.get("Id")] = (rel.get("Type", ""), target)
        shared: list[str] = []
        sst = next((t for kind, t in rels.values() if kind.endswith("/sharedStrings")), "xl/sharedStrings.xml")
        if sst in names:
            shared = [_text_of(si) for si in ET.fromstring(z.read(sst)) if _local(si.tag) == "si"]
        book = ET.fromstring(z.read("xl/workbook.xml"))
        sheets = {}
        for group in _children(book, "sheets"):
            for sheet in group:
                rid = next((v for k, v in sheet.attrib.items() if _local(k) == "id"), None)
                target = rels.get(rid, ("", ""))[1]
                if target in names:
                    sheets[sheet.get("name", "")] = _read_sheet(z.read(target), shared)
        return sheets


def _read_sheet(xml: bytes, shared: list[str]) -> list[list]:
    root = ET.fromstring(xml)
    rows: list[list] = []
    data = next((c for c in root if _local(c.tag) == "sheetData"), None)
    if data is None:
        return rows
    for row in data:
        if _local(row.tag) != "row":
            continue
        index = int(row.get("r")) - 1 if (row.get("r") or "").isdigit() else len(rows)
        while len(rows) < index:
            rows.append([])
        values: list = []
        for c in row:
            if _local(c.tag) != "c":
                continue
            col = _col_index(c.get("r", ""))
            col = len(values) if col is None else col
            kind = c.get("t", "n")
            v = next((x.text for x in c if _local(x.tag) == "v"), None)
            if kind == "s":
                value = shared[int(v)] if v is not None and v.isdigit() and int(v) < len(shared) else None
            elif kind == "inlineStr":
                node = next((x for x in c if _local(x.tag) == "is"), None)
                value = _text_of(node) if node is not None else None
            elif kind in ("str", "d"):
                value = v
            elif kind == "b":
                value = v == "1"
            elif kind == "e":
                value = None
            else:
                try:
                    value = float(v) if v not in (None, "") else None
                except ValueError:
                    value = v
            while len(values) < col:
                values.append(None)
            if col < len(values):
                values[col] = value
            else:
                values.append(value)
        rows.append(values)
    return rows


# ================================================================ 儲存格值

def blank(v) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def text(v) -> str:
    """文字欄：數字（例如代號 2330）去掉 .0。"""
    if v is None or isinstance(v, bool):
        return "" if v is None else ("是" if v else "")
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else repr(v)
    return str(v).strip()


def number(v):
    """數字欄；不是數字時回傳 None。接受千分位、全形、NT$ 等前綴。"""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).translate(FULLWIDTH).replace(",", "").replace(" ", "")
    s = re.sub(r"^[A-Za-z]*\$|^¥|^￥", "", s)
    try:
        x = float(s)
    except ValueError:
        return None
    return x if x == x and abs(x) != float("inf") else None


def day(v):
    """日期欄：Excel 日期（序號）或 2026-01-31、2026/1/31 這類文字；不是日期時回傳 None。"""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if 1 <= v < 2958466:
            return (EPOCH + timedelta(days=int(v))).isoformat()
        return None
    m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[ T].*)?", text(v).translate(FULLWIDTH))
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        return None


def id_list(v) -> list | None:
    """對應金流編號：一個數字，或用「、」「;」「,」隔開的數字；格式不對回傳 None。"""
    if blank(v):
        return []
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return [int(v)] if float(v).is_integer() and v > 0 else None
    parts = [p for p in re.split(r"[、;；,，\s]+", text(v).translate(FULLWIDTH)) if p]
    if not all(p.isdigit() and int(p) > 0 for p in parts):
        return None
    return [int(p) for p in parts]


def sign_of(v):
    """正負號欄：＋ 收、＋ 增、＋、正、增加…→ 1；－ 支、－ 減、－、負…→ -1；不限定、空白 → 0；看不懂 → None。"""
    s = text(v).translate(FULLWIDTH).replace(" ", "")
    if s in ("", "0", "不限定", "正負都有", "增減都有", "都可以"):
        return 0
    if s in ("1", "+1") or s[:1] == "+" or s[:1] in "正收增" or s.startswith("收入") or s.startswith("增加"):
        return 1
    if s in ("-1",) or s[:1] == "-" or s[:1] in "負支減" or s.startswith("支出") or s.startswith("減少"):
        return -1
    return None


def yes(v) -> bool:
    return v is True or text(v).lower() in ("是", "y", "yes", "true", "1", "v", "✓", "✔", "o", "○", "股票交割帳戶")


# ================================================================ 檢查

class Sheet:
    """一頁：找到標題列，依欄位名稱取值；逐列記下 Excel 的列號（錯誤訊息用）。"""

    def __init__(self, name: str, rows: list[list], key: str):
        self.name = name
        self.columns: dict[str, int] = {}
        self.rows: list[tuple[int, list]] = []
        for i, row in enumerate(rows[:5]):
            labels = [text(v) for v in row]
            if key in labels:
                self.columns = {label: j for j, label in enumerate(labels) if label}
                self.rows = [(n, r) for n, r in enumerate(rows[i + 1:], start=i + 2)]
                break

    @property
    def found(self) -> bool:
        return bool(self.columns)

    def get(self, row: list, column: str):
        j = self.columns.get(column)
        return row[j] if j is not None and j < len(row) else None

    def records(self, columns):
        """非空白的列：(列號, {欄位: 值})；只看 columns 這幾欄判斷空白。"""
        for n, row in self.rows:
            values = {c: self.get(row, c) for c in self.columns}
            if all(blank(values.get(c)) for c in columns):
                continue
            yield n, values


class Checker:
    def __init__(self):
        self.errors: list[dict] = []
        self.warnings: list[dict] = []

    def error(self, sheet: str, row: int | None, message: str) -> None:
        if len(self.errors) < MAX_ERRORS:
            self.errors.append({"sheet": sheet, "row": row, "message": message})

    def warn(self, sheet: str, row: int | None, message: str) -> None:
        if len(self.warnings) < MAX_ERRORS:
            self.warnings.append({"sheet": sheet, "row": row, "message": message})


def _limit(ck: Checker, sheet: str, n: int, label: str, value: str, max_len: int, *, required: bool) -> str:
    if required and not value:
        ck.error(sheet, n, f"{label}是空的")
    elif len(value) > max_len:
        ck.error(sheet, n, f"{label}「{value[:20]}…」超過 {max_len} 個字")
    return value[:max_len]


def check(workbook: dict, rules: dict, conn: sqlite3.Connection | None = None) -> dict:
    """檢查整份檔案，整理成 plan（不改資料庫）。rules＝server.import_rules()；conn 用來讀目前的筆數（可省略）。"""
    ck = Checker()
    sheets = {}
    missing = []
    for name, key in xb.IMPORT_SHEETS.items():
        sheet = Sheet(name, workbook.get(name, []), key)
        if not sheet.found:
            missing.append(name)
        sheets[name] = sheet
    if len(missing) == len(xb.IMPORT_SHEETS):
        raise ImportError_("檔案裡找不到「帳務明細」「設定-銀行帳戶」等頁。請選「匯出備份」的帳務紀錄.xlsx，"
                           "或從「下載匯入範本」填好的檔案（舊版匯出的檔案沒有「設定-」頁，請用新版重新匯出）。")
    for name in missing:
        if name not in xb.OPTIONAL_SHEETS:
            ck.error(name, None, f"找不到「{name}」頁（或第 1～5 列沒有「{xb.IMPORT_SHEETS[name]}」這個欄位名稱）")
    for name, sheet in sheets.items():
        if sheet.found:
            lost = [c for c in xb.IMPORT_REQUIRED[name] if c not in sheet.columns]
            if lost:
                ck.error(name, None, f"少了欄位：{'、'.join(lost)}")
    if ck.errors:
        return _result(ck, None, conn)

    plan = {k: [] for k in ("majors", "currencies", "banks", "categories", "tags", "invest_accounts", "invest_categories", "targets",
                            "bank_records", "invest_records")}
    # ---- 自訂的大項類別（兩頁）：名稱 → 計算方式（預設大項的代碼）
    customs = {"flow": {}, "invest": {}}
    for kind, S, info in (("flow", xb.SHEET_FLOW_MAJORS, list(rules["groups"])),
                          ("invest", xb.SHEET_INVEST_MAJORS, [(k, label) for k, label, _ in rules["invest_groups"]])):
        rule_by = {}
        for key, label in info:
            rule_by[key] = rule_by[label] = key
        for n, v in sheets[S].records(("大項類別", "計算方式")):
            name = _limit(ck, S, n, "大項類別", text(v["大項類別"]), 20, required=True)
            rule_text = text(v["計算方式"])
            rule = rule_by.get(re.sub(r"^同?「?(.*?)」?$", r"\1", rule_text))
            if not rule:
                ck.error(S, n, f"計算方式「{rule_text}」要是：" + "、".join(label for _, label in info))
            if name in rule_by:
                ck.error(S, n, f"「{name}」是預設的大項類別，不用列在這一頁")
                continue
            if name in customs[kind]:
                ck.error(S, n, f"大項類別「{name}」重複")
                continue
            customs[kind][name] = rule
            plan["majors"].append({"kind": kind, "name": name, "rule": rule,
                                   "note": _limit(ck, S, n, "說明", text(v.get("說明")), 100, required=False)})
    # ---- 幣別
    S = xb.SHEET_CURRENCIES
    cur_by = {}
    for n, v in sheets[S].records(("代碼", "名稱")):
        code = text(v["代碼"]).upper()
        label = _limit(ck, S, n, "名稱", text(v["名稱"]), 10, required=True)
        symbol = _limit(ck, S, n, "符號", text(v.get("符號")) or code, 6, required=True)
        decimals = number(v.get("小數位數"))
        if not re.fullmatch(r"[A-Z]{3}", code):
            ck.error(S, n, f"代碼「{code}」要是 3 個英文字母，例如 TWD、USD")
            continue
        if code in cur_by or any(c["label"] == label for c in plan["currencies"]):
            ck.error(S, n, f"幣別「{code} {label}」重複")
            continue
        c = {"code": code, "label": label, "symbol": symbol, "decimals": 2 if decimals == 2 else 0}
        plan["currencies"].append(c)
        cur_by[code] = cur_by[label] = code
    if rules["base_currency"] not in {c["code"] for c in plan["currencies"]}:
        ck.error(S, None, f"要有 {rules['base_currency']}（預設幣別）")

    def currency(sheet, n, v, label="幣別"):
        key = text(v)
        code = cur_by.get(key) or cur_by.get(key.upper())
        if not code:
            ck.error(sheet, n, f"{label}「{key}」不在「{xb.SHEET_CURRENCIES}」裡" if key else f"{label}是空的")
        return code

    # ---- 銀行帳戶
    S = xb.SHEET_BANKS
    bank_currency = {}
    for n, v in sheets[S].records(("銀行帳戶名稱",)):
        name = _limit(ck, S, n, "銀行帳戶名稱", text(v["銀行帳戶名稱"]), 50, required=True)
        code = currency(S, n, v.get("幣別"))
        if name in bank_currency:
            ck.error(S, n, f"銀行帳戶「{name}」重複")
            continue
        bank_currency[name] = code
        plan["banks"].append({"name": name, "currency": code, "is_broker": 1 if yes(v.get("股票交割帳戶")) else 0})

    # ---- 收支類別
    S = xb.SHEET_CATEGORIES
    group_by = {}
    for key, label in rules["groups"]:
        group_by[key] = group_by[label] = key
    zone_by = {}
    for key, label in xb.ZONE_LABEL:
        zone_by[key] = zone_by[label] = zone_by[f"{label}區"] = key
    loan_by = {}
    for key, label in xb.LOAN_LABEL:
        loan_by[key] = loan_by[label] = key
    loan_by.update({"借入": "borrow", "借出": "lend"})
    cat_sign = {}
    cat_group = {}
    for n, v in sheets[S].records(("收支類別",)):
        name = _limit(ck, S, n, "收支類別", text(v["收支類別"]), 20, required=True)
        major_text = text(v["收支大項類別"])
        major = major_text if major_text in customs["flow"] else None
        grp = customs["flow"][major] if major else group_by.get(major_text.replace("組", ""))
        if not grp:
            ck.error(S, n, f"收支大項類別「{major_text}」要是：" + "、".join(label for _, label in rules["groups"])
                           + "，或「設定-收支大項類別」頁的自訂大項")
        sign = sign_of(v.get("正負號"))
        if sign is None:
            ck.error(S, n, f"正負號「{text(v.get('正負號'))}」要是：＋ 收、－ 支 或 不限定")
        zone_text = text(v.get("卡片分區／借貸項目"))
        zone = None
        if grp == "general":
            zone = zone_by.get(zone_text) if zone_text else "other"
            if not zone:
                ck.error(S, n, f"「收支」大項的卡片分區「{zone_text}」要是：收入、支出 或 其他")
        elif grp == "loan":
            zone = loan_by.get(zone_text)
            if not zone:
                ck.error(S, n, f"「借貸」大項要填借貸項目（向別人借入 或 借出給別人），現在是「{zone_text}」")
        color = None
        color_text = text(v.get("卡片顏色")).lower().lstrip("c")
        if grp == "general" and color_text:
            if color_text.isdigit() and 1 <= int(color_text) <= len(rules["palette"]):
                color = rules["palette"][int(color_text) - 1]
            else:
                ck.error(S, n, f"卡片顏色「{text(v.get('卡片顏色'))}」要是 1～{len(rules['palette'])}（可留空）")
        note = _limit(ck, S, n, "說明", text(v.get("說明")), 100, required=False)
        if name in cat_sign:
            ck.error(S, n, f"收支類別「{name}」重複")
            continue
        cat_sign[name] = sign or 0
        cat_group[name] = grp
        plan["categories"].append({"name": name, "grp": grp, "major": major, "zone": zone, "sign": sign or 0,
                                   "color": color, "note": note})
    _pick_colors(plan["categories"], rules["palette"])

    # ---- 標籤（這一頁可以沒有）
    S = xb.SHEET_TAGS
    tag_names = {}  # 不分大小寫、全形半形：比對用的寫法 → 標籤名稱
    for n, v in sheets[S].records(("標籤",)):
        name = _limit(ck, S, n, "標籤", text(v["標籤"]), 20, required=True)
        if re.search(tag_rules.SEPARATORS, name) or name == tag_rules.NO_TAG:
            ck.error(S, n, f"標籤名稱「{name}」不能用：不能有「、」「,」「;」，也不能是「{tag_rules.NO_TAG}」")
        words = tag_rules.split_list(text(v.get("關鍵字")))
        if len(words) > 100 or any(len(w) > 50 for w in words):
            ck.error(S, n, f"標籤「{name}」的關鍵字太多或太長（最多 100 個，每個最多 50 個字）")
        if tag_rules.fold(name) in tag_names:
            ck.error(S, n, f"標籤「{name}」重複")
            continue
        tag_names[tag_rules.fold(name)] = name
        plan["tags"].append({"name": name, "keywords": "\n".join(words),
                             "note": _limit(ck, S, n, "說明", text(v.get("說明")), 100, required=False)})
    if not sheets[S].found and conn is not None and current_counts(conn)["tags"]:
        ck.warn(S, None, f"檔案沒有「{S}」頁（可能是加上標籤功能之前匯出的），匯入後目前的標籤會全部清掉")

    # ---- 投資標的
    S = xb.SHEET_TARGETS
    kind_by = {}
    for key, label in rules["target_kinds"]:
        kind_by[key] = kind_by[label] = kind_by[label.lower()] = key
    target_names = set()
    for n, v in sheets[S].records(("投資標的",)):
        name = _limit(ck, S, n, "投資標的", text(v["投資標的"]), 50, required=True)
        kind_text = text(v.get("類型"))
        kind = kind_by.get(kind_text) or kind_by.get(kind_text.lower()) if kind_text else "stock"
        if not kind:
            ck.error(S, n, f"類型「{kind_text}」要是：" + "、".join(label for _, label in rules["target_kinds"]))
        code = currency(S, n, v.get("幣別"))
        if name in target_names:
            ck.error(S, n, f"投資標的「{name}」重複")
            continue
        target_names.add(name)
        plan["targets"].append({
            "name": name, "code": _limit(ck, S, n, "代號", text(v.get("代號")).upper(), 20, required=False),
            "kind": kind, "currency": code, "note": _limit(ck, S, n, "說明", text(v.get("說明")), 100, required=False)})

    # ---- 投資帳戶
    S = xb.SHEET_ACCOUNTS
    account_names = set()
    for n, v in sheets[S].records(("投資帳戶",)):
        name = _limit(ck, S, n, "投資帳戶", text(v["投資帳戶"]), 50, required=True)
        bank = text(v.get("銀行帳戶名稱"))
        if bank not in bank_currency:
            ck.error(S, n, f"銀行帳戶「{bank}」不在「{xb.SHEET_BANKS}」裡" if bank else "銀行帳戶名稱是空的（每個投資帳戶要選一個銀行帳戶）")
        if name in account_names:
            ck.error(S, n, f"投資帳戶「{name}」重複")
            continue
        account_names.add(name)
        plan["invest_accounts"].append({"name": name, "bank": bank,
                                        "note": _limit(ck, S, n, "說明", text(v.get("說明")), 100, required=False)})

    # ---- 投資增減類別
    S = xb.SHEET_INVEST_CATEGORIES
    igroup_by, igroup_sign = {}, {}
    for key, label, sign in rules["invest_groups"]:
        igroup_by[key] = igroup_by[label] = key
        igroup_sign[key] = sign
    icat_sign, icat_cash = {}, {}
    for n, v in sheets[S].records(("投資增減類別",)):
        name = _limit(ck, S, n, "投資增減類別", text(v["投資增減類別"]), 20, required=True)
        major_text = text(v["投資增減大項類別"])
        major = major_text if major_text in customs["invest"] else None
        grp = customs["invest"][major] if major else igroup_by.get(major_text)
        if not grp:
            ck.error(S, n, f"投資增減大項類別「{major_text}」要是：" + "、".join(label for _, label, _ in rules["invest_groups"])
                           + "，或「設定-投資增減大項類別」頁的自訂大項")
        given = sign_of(v.get("正負號"))
        if given is None:
            ck.error(S, n, f"正負號「{text(v.get('正負號'))}」要是：＋ 增、－ 減 或 不限定")
        sign = given or 0
        if grp and igroup_sign[grp]:
            if not blank(v.get("正負號")) and given != igroup_sign[grp]:
                label = major or next(lb for k, lb, _ in rules["invest_groups"] if k == grp)
                ck.error(S, n, f"「{label}」的正負號固定是{'＋ 增' if igroup_sign[grp] > 0 else '－ 減'}，"
                               f"不能是「{text(v.get('正負號'))}」（可以留空）")
            sign = igroup_sign[grp]
        cash = [c for c in re.split(r"[、;；,，\n]+", text(v.get("對應的收支類別"))) if c.strip()]
        cash = [c.strip() for c in cash]
        for c in cash:
            if c not in cat_group:
                ck.error(S, n, f"對應的收支類別「{c}」不在「{xb.SHEET_CATEGORIES}」裡")
            elif cat_group[c] not in ("stock", "fund"):
                ck.error(S, n, f"對應的收支類別只能選「於股市」「於基金」大項的類別，「{c}」不是")
        if name in icat_sign:
            ck.error(S, n, f"投資增減類別「{name}」重複")
            continue
        icat_sign[name] = sign
        icat_cash[name] = set(cash)
        plan["invest_categories"].append({"name": name, "grp": grp, "major": major, "sign": sign, "cash": list(dict.fromkeys(cash)),
                                          "note": _limit(ck, S, n, "說明", text(v.get("說明")), 100, required=False)})

    # ---- 帳務明細（金流紀錄）
    S = xb.SHEET_DETAIL
    bank_ids = {}
    currency_label = {c["code"]: c["label"] for c in plan["currencies"]}
    for n, v in sheets[S].records(("交易日期", "收支類別", "銀行帳戶名稱", "收支金額")):
        rid = _record_id(ck, S, n, v.get("編號"), bank_ids)
        d = day(v["交易日期"])
        if not d:
            ck.error(S, n, f"交易日期「{text(v['交易日期'])}」不是日期（例：2026-01-31）")
        cat = text(v["收支類別"])
        if cat not in cat_sign:
            ck.error(S, n, f"收支類別「{cat}」不在「{xb.SHEET_CATEGORIES}」裡" if cat else "收支類別是空的")
        bank = text(v["銀行帳戶名稱"])
        if bank not in bank_currency:
            ck.error(S, n, f"銀行帳戶「{bank}」不在「{xb.SHEET_BANKS}」裡" if bank else "銀行帳戶名稱是空的")
        amount = number(v["收支金額"])
        if amount is None:
            ck.error(S, n, f"收支金額「{text(v['收支金額'])}」不是數字")
        else:
            amount = round(amount, 2)
            sign = cat_sign.get(cat, 0)
            if sign and amount * sign < 0:
                ck.error(S, n, f"「{cat}」固定是{'收入（＋）' if sign > 0 else '支出（－）'}，收支金額不能是 {xb.plain_number(amount)}")
        shown = text(v.get("幣別"))
        code = bank_currency.get(bank)
        if shown and code and shown not in (code, currency_label.get(code)):
            ck.warn(S, n, f"幣別「{shown}」和銀行帳戶「{bank}」的幣別（{currency_label.get(code, code)}）不同，以銀行帳戶為準")
        description = _limit(ck, S, n, "明細內容", text(v.get("明細內容")), 200, required=False)
        tag_text = text(v.get("標籤"))
        given = None  # 空白＝依關鍵字自動判斷
        if tag_text:
            given = []
            for word in ([] if tag_text == tag_rules.NO_TAG else tag_rules.split_list(tag_text)):
                name = tag_names.get(tag_rules.fold(word))
                if name:
                    given.append(name)
                else:
                    ck.error(S, n, f"標籤「{word}」不在「{xb.SHEET_TAGS}」裡")
        record = {"id": rid, "date": d, "category": cat, "description": description, "amount": amount, "bank": bank, "tags": given}
        plan["bank_records"].append(record)
        if rid is not None:
            bank_ids[rid] = record

    # ---- 投資明細（投資紀錄）
    S = xb.SHEET_INVEST
    invest_ids, used_cash = {}, {}
    for n, v in sheets[S].records(("交易日期", "投資增減類別", "投資標的", "投資帳戶", "增減數量")):
        rid = _record_id(ck, S, n, v.get("編號"), invest_ids)
        d = day(v["交易日期"])
        if not d:
            ck.error(S, n, f"交易日期「{text(v['交易日期'])}」不是日期（例：2026-01-31）")
        cat = text(v["投資增減類別"])
        if cat not in icat_sign:
            ck.error(S, n, f"投資增減類別「{cat}」不在「{xb.SHEET_INVEST_CATEGORIES}」裡" if cat else "投資增減類別是空的")
        target = text(v["投資標的"])
        if target not in target_names:
            ck.error(S, n, f"投資標的「{target}」不在「{xb.SHEET_TARGETS}」裡" if target else "投資標的是空的")
        account = text(v["投資帳戶"])
        if account not in account_names:
            ck.error(S, n, f"投資帳戶「{account}」不在「{xb.SHEET_ACCOUNTS}」裡" if account else "投資帳戶是空的")
        quantity = number(v["增減數量"])
        if quantity is None:
            ck.error(S, n, f"增減數量「{text(v['增減數量'])}」不是數字")
        else:
            quantity = round(quantity, 4)
            sign = icat_sign.get(cat, 0)
            if sign and quantity * sign < 0:
                ck.error(S, n, f"「{cat}」固定是{'增加（＋）' if sign > 0 else '減少（－）'}，增減數量不能是 {xb.plain_number(quantity)}")
        cash = id_list(v.get("對應金流編號"))
        if cash is None:
            ck.error(S, n, f"對應金流編號「{text(v.get('對應金流編號'))}」要是帳務明細的編號，多個用「、」隔開")
            cash = []
        for c in dict.fromkeys(cash):
            if c not in bank_ids:
                ck.error(S, n, f"對應金流編號 {c} 不在「{xb.SHEET_DETAIL}」的編號裡")
            elif c in used_cash:
                ck.error(S, n, f"帳務明細編號 {c} 已經對應到第 {used_cash[c]} 列（一筆金流只能對應一筆投資紀錄）")
            else:
                used_cash[c] = n
                linked = bank_ids[c]["category"]
                if cat in icat_cash and linked not in icat_cash[cat]:
                    ck.warn(S, n, f"對應的金流（編號 {c}）是「{linked}」，不在「{cat}」對應的收支類別裡；照樣匯入")
        description = _limit(ck, S, n, "明細內容", text(v.get("明細內容")), 200, required=False)
        record = {"id": rid, "date": d, "account": account, "category": cat, "target": target,
                  "description": description, "quantity": quantity, "cash": list(dict.fromkeys(cash))}
        plan["invest_records"].append(record)
        if rid is not None:
            invest_ids[rid] = record
    return _result(ck, plan, conn)


def _record_id(ck: Checker, sheet: str, n: int, value, seen: dict):
    """編號：可留空；有填要是不重複的正整數。"""
    if blank(value):
        return None
    x = number(value)
    if x is None or not float(x).is_integer() or x <= 0:
        ck.error(sheet, n, f"編號「{text(value)}」要是正整數（可留空）")
        return None
    x = int(x)
    if x in seen:
        ck.error(sheet, n, f"編號 {x} 重複")
        return None
    return x


def _pick_colors(categories: list[dict], palette) -> None:
    """沒填卡片顏色的「收支」大項類別：用目前最少用到的顏色（同 server.pick_color；於股市、於基金固定用 c4、c7）。"""
    used = {"c4": 1, "c7": 1}
    for c in categories:
        if c["grp"] == "general" and c["color"]:
            used[c["color"]] = used.get(c["color"], 0) + 1
    for c in categories:
        if c["grp"] == "general" and not c["color"]:
            c["color"] = min(palette, key=lambda p: (used.get(p, 0), palette.index(p)))
            used[c["color"]] = used.get(c["color"], 0) + 1


TABLES = (  # (計數的 key, 資料表, 顯示名稱)
    ("majors", "major_categories", "自訂的大項類別"),
    ("currencies", "currencies", "幣別"),
    ("banks", "banks", "銀行帳戶"),
    ("categories", "categories", "收支類別"),
    ("tags", "tags", "標籤"),
    ("invest_accounts", "investment_accounts", "投資帳戶"),
    ("invest_categories", "investment_categories", "投資增減類別"),
    ("targets", "investment_targets", "投資標的"),
    ("bank_records", "bank_records", "金流紀錄（帳務明細）"),
    ("invest_records", "investment_records", "投資紀錄（投資明細）"),
    ("links", "investment_record_links", "對應的金流"),
)


def current_counts(conn: sqlite3.Connection) -> dict:
    out = {}
    for key, table, _ in TABLES:
        try:
            out[key] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        except sqlite3.OperationalError:
            out[key] = 0
    return out


def _result(ck: Checker, plan: dict | None, conn) -> dict:
    counts = None
    if plan is not None:
        counts = {k: len(plan[k]) for k in plan}
        counts["links"] = sum(len(r["cash"]) for r in plan["invest_records"])
    return {"plan": plan if not ck.errors else None, "errors": ck.errors, "warnings": ck.warnings, "counts": counts,
            "current": current_counts(conn) if conn is not None else None,
            "labels": {key: label for key, _, label in TABLES}}


# ================================================================ 寫入

def apply(conn: sqlite3.Connection, plan: dict) -> dict:
    """清空全部設定與紀錄，依 plan 寫入；同一個交易裡做，失敗整個撤回（呼叫端負責）。
    帳務明細、投資明細有填編號的沿用編號，所以「匯出 → 匯入」後編號不變。"""
    for table in ("investment_record_links", "investment_records", "investment_category_links", "investment_categories",
                  "investment_accounts", "investment_targets", "bank_record_tags", "tags", "bank_records", "banks", "categories", "major_categories",
                  "currencies"):
        conn.execute(f"DELETE FROM {table}")
    try:
        conn.execute("DELETE FROM sqlite_sequence WHERE name <> 'change_log'")  # 流水號從頭（之後新增的接在匯入的最大編號後面）
    except sqlite3.OperationalError:
        pass
    conn.executemany("INSERT INTO currencies (code, label, symbol, decimals, sort) VALUES (?, ?, ?, ?, ?)",
                     [(c["code"], c["label"], c["symbol"], c["decimals"], i) for i, c in enumerate(plan["currencies"])])
    bank_id = {}
    for i, b in enumerate(plan["banks"]):
        bank_id[b["name"]] = conn.execute("INSERT INTO banks (name, currency, is_broker, sort) VALUES (?, ?, ?, ?)",
                                          (b["name"], b["currency"], b["is_broker"], i)).lastrowid
    major_id = {}
    for i, m in enumerate(plan["majors"]):
        major_id[(m["kind"], m["name"])] = conn.execute(
            "INSERT INTO major_categories (kind, name, rule, note, sort) VALUES (?, ?, ?, ?, ?)",
            (m["kind"], m["name"], m["rule"], m["note"], i)).lastrowid
    category_id = {}
    for i, c in enumerate(plan["categories"]):
        category_id[c["name"]] = conn.execute(
            "INSERT INTO categories (name, grp, zone, sign, color, note, sort, major_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (c["name"], c["grp"], c["zone"], c["sign"], c["color"], c["note"], i,
             major_id.get(("flow", c["major"])))).lastrowid
    tag_id = {}
    for i, t in enumerate(plan["tags"]):
        tag_id[t["name"]] = conn.execute("INSERT INTO tags (name, keywords, note, sort) VALUES (?, ?, ?, ?)",
                                         (t["name"], t["keywords"], t["note"], i)).lastrowid
    target_id = {}
    for t in plan["targets"]:
        target_id[t["name"]] = conn.execute(
            "INSERT INTO investment_targets (name, code, kind, currency, note) VALUES (?, ?, ?, ?, ?)",
            (t["name"], t["code"], t["kind"], t["currency"], t["note"])).lastrowid
    account_id = {}
    for i, a in enumerate(plan["invest_accounts"]):
        account_id[a["name"]] = conn.execute(
            "INSERT INTO investment_accounts (name, bank_id, note, sort) VALUES (?, ?, ?, ?)",
            (a["name"], bank_id[a["bank"]], a["note"], i)).lastrowid
    icat_id = {}
    for i, c in enumerate(plan["invest_categories"]):
        icat_id[c["name"]] = conn.execute(
            "INSERT INTO investment_categories (name, grp, sign, note, sort, major_id) VALUES (?, ?, ?, ?, ?, ?)",
            (c["name"], c["grp"], c["sign"], c["note"], i, major_id.get(("invest", c["major"])))).lastrowid
        conn.executemany("INSERT INTO investment_category_links (invest_category_id, category_id) VALUES (?, ?)",
                         [(icat_id[c["name"]], category_id[x]) for x in c["cash"]])
    # 有編號的先寫（沿用編號），沒編號的接在後面
    file_to_db = {}
    for r in sorted(plan["bank_records"], key=lambda r: r["id"] is None):
        cur = conn.execute("INSERT INTO bank_records (id, date, category, description, amount, bank_id) VALUES (?, ?, ?, ?, ?, ?)",
                           (r["id"], r["date"], r["category"], r["description"], r["amount"], bank_id[r["bank"]]))
        if r["id"] is not None:
            file_to_db[r["id"]] = cur.lastrowid
        if r["tags"] is not None:
            tag_rules.set_tags(conn, cur.lastrowid, r["description"], [tag_id[t] for t in r["tags"]])
    links = 0
    for r in sorted(plan["invest_records"], key=lambda r: r["id"] is None):
        rid = conn.execute(
            "INSERT INTO investment_records (id, date, account_id, category_id, target_id, description, quantity)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (r["id"], r["date"], account_id[r["account"]], icat_id[r["category"]], target_id[r["target"]],
             r["description"], r["quantity"])).lastrowid
        conn.executemany("INSERT INTO investment_record_links (record_id, bank_record_id) VALUES (?, ?)",
                         [(rid, file_to_db[c]) for c in r["cash"]])
        links += len(r["cash"])
    counts = {k: len(plan[k]) for k in plan}
    counts["links"] = links
    return counts
