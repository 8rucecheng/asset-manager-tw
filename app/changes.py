#!/usr/bin/env python3
"""異動紀錄：記下每次新增、修改、刪除的改前與改後內容，並可復原（設定頁「異動紀錄」）。

怎麼記：由資料庫的觸發程序（trigger）寫進 change_log，跟資料的修改在同一個交易裡，所以網頁、AI（MCP）、
其他程式不管從哪裡改都記得到，修改失敗撤回時紀錄也一起撤回。
  * change_context（只有一列）：目前這個交易的來源（web／ai）與批次編號。server.Connection 在第一次寫入前填好、
    commit 前清掉；沒有填的（其他程式直接改資料庫）用「負的秒數」當批次，來源顯示「其他程式」。
  * muted > 0 時不記：整份匯入、類別改名帶動的紀錄改名、資料庫升級。整份匯入另外記一列摘要（log_event）。
  * 只調整順序（sort）不算異動。

顯示與復原以「項目」為單位：投資紀錄對應的金流、投資增減類別對應的收支類別，算在它所屬的那筆裡。
復原本身也是一次異動，所以可以再復原。整份匯入之前的異動不能復原（編號已經換過），要用匯入前的資料庫備份。

這個模組不 import server（server 以 __main__ 執行時會變成兩份）；錯誤用 ChangeError，由呼叫端轉成 API 錯誤。
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager

SCHEMA = """
-- 異動紀錄（設定頁「異動紀錄」；app/changes.py）：由觸發程序寫入，before／after 是改前、改後的內容（JSON）
CREATE TABLE IF NOT EXISTS change_log (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    batch     INTEGER NOT NULL,               -- 同一次操作的編號；負數＝其他程式直接改的（秒數）
    at        TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    source    TEXT,                           -- web＝網頁、ai＝AI（MCP）、script＝工具附的程式、NULL＝其他程式
    tbl       TEXT NOT NULL,
    row_key   TEXT NOT NULL,                  -- 編號；對應表是「編號:編號」，幣別是代碼
    action    TEXT NOT NULL,                  -- insert／update／delete；import／rebuild 是整批重建的摘要
    before    TEXT,
    after     TEXT,
    undone_by INTEGER,                        -- 被哪一批復原了
    undo_of   INTEGER                         -- 這一列是在復原哪一列
);
CREATE INDEX IF NOT EXISTS idx_change_log_batch ON change_log(batch);
CREATE TABLE IF NOT EXISTS change_context (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    last_batch INTEGER NOT NULL DEFAULT 0,
    batch      INTEGER,                       -- 目前這個交易的批次；沒有在寫入時是 NULL
    source     TEXT,
    muted      INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
INSERT OR IGNORE INTO change_context (id) VALUES (1);
"""


class ChangeError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


class Spec:
    """一張要記的表。cols：看有沒有改的欄位；quiet：一起存、但只改它不算異動；snap：另外存的名稱（之後改名、刪除也看得懂）。"""

    def __init__(self, label: str, cols: dict, quiet=(), snap: dict | None = None, key=("id",)):
        self.label, self.cols, self.quiet, self.snap, self.key = label, cols, tuple(quiet), snap or {}, key

    @property
    def stored(self) -> tuple:
        return (*self.cols, *self.quiet)


def _name(table: str, col: str, what: str = "name") -> str:
    return f"(SELECT {what} FROM {table} WHERE id = {{r}}.{col})"


SPECS = {
    "bank_records": Spec("金流紀錄", {
        "date": "交易日期", "bank_id": "銀行帳戶名稱", "category": "收支類別", "description": "明細內容", "amount": "收支金額",
    }, ("id", "created_at", "updated_at"), {
        "bank": _name("banks", "bank_id"), "currency": _name("banks", "bank_id", "currency"),
        "category_id": "(SELECT id FROM categories WHERE name = {r}.category)"}),
    "investment_records": Spec("投資紀錄", {
        "date": "交易日期", "account_id": "投資帳戶", "category_id": "投資增減類別", "target_id": "投資標的",
        "description": "明細內容", "quantity": "增減數量",
    }, ("id", "created_at", "updated_at"), {
        "account": _name("investment_accounts", "account_id"), "category": _name("investment_categories", "category_id"),
        "target": _name("investment_targets", "target_id")}),
    "investment_record_links": Spec("對應的金流", {"record_id": "投資紀錄", "bank_record_id": "金流紀錄"}, (), {
        "cash": "(SELECT date || ' ' || category || ' ' || description FROM bank_records WHERE id = {r}.bank_record_id)",
        "cash_amount": _name("bank_records", "bank_record_id", "amount"),
        "currency": "(SELECT b.currency FROM bank_records x JOIN banks b ON b.id = x.bank_id WHERE x.id = {r}.bank_record_id)",
        "invest": "(SELECT x.date || ' ' || t.name || ' ' || c.name FROM investment_records x"
                  " JOIN investment_targets t ON t.id = x.target_id JOIN investment_categories c ON c.id = x.category_id"
                  " WHERE x.id = {r}.record_id)"}, key=("record_id", "bank_record_id")),
    "banks": Spec("銀行帳戶", {"name": "名稱", "currency": "幣別", "is_broker": "股票交割帳戶"}, ("id", "sort", "created_at")),
    "categories": Spec("收支類別", {
        "name": "名稱", "grp": "計算方式", "major_id": "大項類別", "zone": "分區", "sign": "正負號", "color": "卡片顏色", "note": "說明",
    }, ("id", "sort"), {"major": _name("major_categories", "major_id")}),
    "currencies": Spec("幣別", {"code": "代碼", "label": "名稱", "symbol": "符號", "decimals": "小數位數"}, ("sort",), key=("code",)),
    "major_categories": Spec("大項類別", {"kind": "種類", "name": "名稱", "rule": "計算方式", "note": "說明"}, ("id", "sort")),
    "investment_accounts": Spec("投資帳戶", {"name": "名稱", "bank_id": "銀行帳戶", "note": "說明"},
                                ("id", "sort", "created_at"), {"bank": _name("banks", "bank_id")}),
    "investment_categories": Spec("投資增減類別", {
        "name": "名稱", "grp": "計算方式", "major_id": "大項類別", "sign": "正負號", "note": "說明",
    }, ("id", "sort"), {"major": _name("major_categories", "major_id")}),
    "investment_category_links": Spec("對應的收支類別", {"invest_category_id": "投資增減類別", "category_id": "收支類別"}, (), {
        "invest": _name("investment_categories", "invest_category_id"), "cash": _name("categories", "category_id")},
        key=("invest_category_id", "category_id")),
    "investment_targets": Spec("投資標的", {"name": "名稱", "code": "代號", "kind": "類型", "currency": "幣別", "note": "說明"},
                               ("id", "created_at")),
    "tags": Spec("標籤", {"name": "名稱", "keywords": "關鍵字", "note": "說明"}, ("id", "sort")),
    "bank_record_tags": Spec("個別標籤調整", {"record_id": "金流紀錄", "tag_id": "標籤", "mode": "加上或排除"}, (), {
        "tag": _name("tags", "tag_id")}, key=("record_id", "tag_id")),
}
# 對應表的一列算在哪個項目裡：(主要的表, 欄位), (那筆在同一批被新增／刪除、而主要的那筆沒有動時算在它裡面)
LINKS = {"investment_record_links": (("investment_records", "record_id"), ("bank_records", "bank_record_id")),
         "investment_category_links": (("investment_categories", "invest_category_id"), ("categories", "category_id")),
         "bank_record_tags": (("bank_records", "record_id"), ("tags", "tag_id"))}
SOURCES = {"web": "網頁", "ai": "AI", "script": "工具程式"}
ACTIONS = {"insert": "新增", "update": "修改", "delete": "刪除"}
RULES = {"general": "收支", "transfer": "轉帳", "stock": "於股市", "fund": "於基金", "loan": "借貸",
         "add": "增倉", "reduce": "減倉", "short_add": "做空增倉", "short_reduce": "做空減倉", "other": "其他增減"}
ZONES = {"income": "收入", "expense": "支出", "other": "其他", "borrow": "向別人借入", "lend": "借出給別人"}
KINDS = {"stock": "股票", "etf": "ETF", "fund": "基金", "bond": "債券", "other": "其他"}


# ================================================================ 觸發程序

def _trigger_sql(table: str) -> dict[str, str]:
    spec = SPECS[table]

    def snapshot(r: str) -> str:
        parts = [f"'{c}', {r}.{c}" for c in spec.stored] + [f"'{k}', {sql.format(r=r)}" for k, sql in spec.snap.items()]
        return f"json_object({', '.join(parts)})"

    def body(action: str, r: str, before: str, after: str) -> str:
        key = " || ':' || ".join(f"{r}.{k}" for k in spec.key)
        return ("BEGIN INSERT INTO change_log (batch, source, tbl, row_key, action, before, after)"
                " SELECT COALESCE(batch, -CAST(strftime('%s', 'now') AS INTEGER)), source,"
                f" '{table}', {key}, '{action}', {before}, {after} FROM change_context WHERE muted = 0; END")

    changed = " OR ".join(f"OLD.{c} IS NOT NEW.{c}" for c in spec.cols)
    return {
        f"log_{table}_insert": f"CREATE TRIGGER log_{table}_insert AFTER INSERT ON {table} "
                               + body("insert", "NEW", "NULL", snapshot("NEW")),
        f"log_{table}_update": f"CREATE TRIGGER log_{table}_update AFTER UPDATE ON {table} WHEN {changed} "
                               + body("update", "NEW", snapshot("OLD"), snapshot("NEW")),
        f"log_{table}_delete": f"CREATE TRIGGER log_{table}_delete AFTER DELETE ON {table} "
                               + body("delete", "OLD", snapshot("OLD"), "NULL"),
    }


def ensure_triggers(conn: sqlite3.Connection) -> None:
    """觸發程序和這一版的定義不同時才重建。"""
    have = {name: sql for name, sql in conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND name LIKE 'log\\_%' ESCAPE '\\'")}
    want = {name: sql for table in SPECS for name, sql in _trigger_sql(table).items()}
    for name in have:
        if have[name] != want.get(name):
            conn.execute(f"DROP TRIGGER {name}")
    for name, sql in want.items():
        if have.get(name) != sql:
            conn.execute(sql)


@contextmanager
def muted(conn: sqlite3.Connection):
    """這段期間的寫入不記到異動紀錄（在同一個交易裡用；失敗撤回時一起還原）。"""
    conn.execute("UPDATE change_context SET muted = muted + 1")
    yield
    conn.execute("UPDATE change_context SET muted = muted - 1")


def log_event(conn: sqlite3.Connection, action: str, before: dict, after: dict) -> None:
    """整批重建的摘要（action：import＝整份匯入、rebuild＝重新帶入投資紀錄）。"""
    conn.execute(
        "INSERT INTO change_log (batch, source, tbl, row_key, action, before, after)"
        " SELECT COALESCE(batch, -CAST(strftime('%s', 'now') AS INTEGER)), source, '', '', ?, ?, ? FROM change_context",
        (action, json.dumps(before, ensure_ascii=False), json.dumps(after, ensure_ascii=False)))


def note_renamed(conn: sqlite3.Connection, category_id: int, count: int) -> None:
    """收支類別改名時一起改掉的金流紀錄筆數（逐筆不記），補在這次的異動上。"""
    conn.execute("UPDATE change_log SET after = json_set(after, '$.renamed', ?) WHERE tbl = 'categories' AND row_key = ?"
                 " AND action = 'update' AND batch = (SELECT batch FROM change_context)", (count, str(category_id)))


# ================================================================ 整理成「項目」

def _load(row: sqlite3.Row) -> dict:
    return {**dict(row), "before": json.loads(row["before"]) if row["before"] else None,
            "after": json.loads(row["after"]) if row["after"] else None}


def _items(rows: list[dict]) -> list[dict]:
    """同一批的列 → 項目（依發生順序）：[{key, tbl, row_key, rows}]。對應表的列併到它所屬的那筆。"""
    main = {(r["tbl"], r["row_key"]) for r in rows if r["tbl"] not in LINKS}
    items: dict[str, dict] = {}
    for r in rows:
        tbl, key = r["tbl"], r["row_key"]
        if tbl in LINKS:
            data = r["after"] or r["before"]
            owners = [(t, str(data[col])) for t, col in LINKS[tbl]]
            tbl, key = owners[1] if owners[0] not in main and owners[1] in main else owners[0]
        name = f"{tbl}:{key}"
        items.setdefault(name, {"key": name, "tbl": tbl, "row_key": key, "rows": []})["rows"].append(r)
    return list(items.values())


def _own(item: dict) -> list[dict]:
    return [r for r in item["rows"] if r["tbl"] == item["tbl"]]


def _net(item: dict) -> tuple[dict | None, dict | None]:
    own = _own(item)
    return (own[0]["before"], own[-1]["after"]) if own else (None, None)


# ================================================================ 顯示

class Shown:
    """把存的值變成畫面上的文字。"""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.currency = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT code, label, decimals FROM currencies")}

    def money(self, x, code) -> str:
        if x is None:
            return ""
        places = 2 if self.currency.get(code, ("", 0))[1] == 2 or round(x, 2) != int(x) else 0
        return ("+" if x > 0 else "-" if x < 0 else "") + f"{abs(x):,.{places}f}"

    @staticmethod
    def qty(x) -> str:
        text = f"{abs(x):,.4f}".rstrip("0").rstrip(".")
        return ("+" if x > 0 else "-" if x < 0 else "") + text

    def value(self, tbl: str, col: str, d: dict) -> str:
        v = d.get(col)
        if col == "bank_id":
            return d.get("bank") or ""
        if tbl == "investment_records" and col in ("account_id", "category_id", "target_id"):
            return d.get(col[:-3]) or ""
        if col == "major_id":
            return d.get("major") or "（預設大項）"
        if col == "amount":
            return self.money(v, d.get("currency"))
        if col == "quantity":
            return self.qty(v)
        if col == "is_broker":
            return "是" if v else "否"
        if col == "sign":
            words = ("＋ 增", "－ 減") if tbl == "investment_categories" else ("＋ 收", "－ 支")
            return {1: words[0], -1: words[1]}.get(v, "不限定")
        if col in ("grp", "rule"):
            return RULES.get(v, v or "")
        if col == "zone":
            return ZONES.get(v, "")
        if col == "color":
            return f"顏色 {v[1:]}" if v else ""
        if col == "currency":
            return self.currency.get(v, (v,))[0] or ""
        if col == "keywords":
            return "、".join((v or "").split("\n")) if v else ""
        if tbl == "investment_targets" and col == "kind":
            return KINDS.get(v, v or "")
        if tbl == "major_categories" and col == "kind":
            return {"flow": "收支", "invest": "投資增減"}.get(v, v)
        return "" if v is None else str(v)

    def title(self, tbl: str, d: dict) -> str:
        if tbl == "bank_records":
            parts = (d["date"], d.get("bank"), d["category"], self.money(d["amount"], d.get("currency")), d["description"])
        elif tbl == "investment_records":
            parts = (d["date"], d.get("account"), d.get("category"), d.get("target"), self.qty(d["quantity"]), d["description"])
        elif tbl == "currencies":
            parts = (d["label"], d["code"])
        else:
            parts = (d["name"],)
        return "　".join(str(p) for p in parts if p not in (None, ""))

    def snapshot(self, tbl: str, row_key: str) -> dict | None:
        """只動到對應、沒動到本身的項目：用目前的內容當標題；已經刪掉的用最後一次記下的。"""
        spec = SPECS[tbl]
        cols = ", ".join([f"r.{c}" for c in spec.stored] + [f"{sql.format(r='r')} AS {k}" for k, sql in spec.snap.items()])
        row = self.conn.execute(f"SELECT {cols} FROM {tbl} r WHERE r.{spec.key[0]} = ?", (row_key,)).fetchone()
        if row:
            return dict(row)
        old = self.conn.execute("SELECT COALESCE(after, before) FROM change_log WHERE tbl = ? AND row_key = ?"
                                " ORDER BY id DESC LIMIT 1", (tbl, row_key)).fetchone()
        return json.loads(old[0]) if old and old[0] else None

    def link(self, r: dict, owner: str) -> str:
        d = r["after"] or r["before"]
        if r["tbl"] == "investment_category_links":
            return d.get("cash" if owner == "investment_categories" else "invest") or "（已刪除）"
        if owner == "bank_records":
            return d.get("invest") or "（已刪除的投資紀錄）"
        if not d.get("cash"):
            return "（已刪除的金流紀錄）"
        return f"{d['cash'].strip()} {self.money(d.get('cash_amount'), d.get('currency'))}"

    def item(self, item: dict) -> dict:
        tbl, spec = item["tbl"], SPECS[item["tbl"]]
        before, after = _net(item)
        action = "update" if (before and after) or not _own(item) else "insert" if after else "delete"
        data = after or before or self.snapshot(tbl, item["row_key"])
        fields = []
        if before and after:
            for col, label in spec.cols.items():
                old, new = self.value(tbl, col, before), self.value(tbl, col, after)
                if old != new:
                    fields.append({"label": label, "before": old or "（空白）", "after": new or "（空白）"})
            if after.get("renamed"):
                fields.append({"label": "一起改名", "text": f"{after['renamed']:,} 筆金流紀錄"})
        links: dict[str, int] = {}
        tagged: dict[str, int] = {}
        for r in item["rows"]:
            if r["tbl"] == "bank_record_tags" and r["action"] in ("insert", "delete"):
                d, step = r["after"] or r["before"], 1 if r["action"] == "insert" else -1
                if tbl == "tags":  # 刪除標籤（或復原）時一起動到的個別調整：只列筆數
                    tagged["個別調整"] = tagged.get("個別調整", 0) + step
                else:  # 加上＝1、排除＝-1；拿掉一列就反過來
                    text = d.get("tag") or "（已刪除的標籤）"
                    tagged[text] = tagged.get(text, 0) + step * d["mode"]
            elif r["tbl"] != tbl and r["action"] in ("insert", "delete"):
                text = self.link(r, tbl)
                links[text] = links.get(text, 0) + (1 if r["action"] == "insert" else -1)
        if tbl == "tags":
            fields += [{"label": text, "text": f"{'一起恢復' if n > 0 else '一起刪除'} {abs(n):,} 筆紀錄的加上或排除"}
                       for text, n in tagged.items() if n]
        elif action != "delete":  # 紀錄整筆刪除時，標籤當然一起不見，不用列
            for word, names in (("加上", [t for t, n in tagged.items() if n > 0]), ("拿掉", [t for t, n in tagged.items() if n < 0])):
                if names:
                    fields.append({"label": "標籤", "text": f"{word} {'、'.join(names)}"})
        name = {"investment_records": "對應的金流", "bank_records": "對應的投資紀錄",
                "investment_categories": "對應的收支類別", "categories": "對應的投資增減類別"}.get(tbl, "")
        for text, n in links.items():
            if n:
                fields.append({"label": name, "text": ("加上 " if n > 0 else "拿掉 ") + text})
        kind = {"flow": "收支大項類別", "invest": "投資增減大項類別"}.get((data or {}).get("kind")) if tbl == "major_categories" else None
        return {"key": item["key"], "action": ACTIONS[action], "label": kind or spec.label,
                "title": self.title(tbl, data) if data else "（內容已不存在）", "fields": fields,
                "undone": all(r["undone_by"] for r in item["rows"])}


def _last_import(conn) -> int:
    return conn.execute("SELECT COALESCE(MAX(id), 0) FROM change_log WHERE action = 'import'").fetchone()[0]


def _event(row: dict) -> dict:
    """整批重建的摘要列。"""
    before, after = row["before"], row["after"]
    names = after.pop("labels", {})
    backup = after.pop("backup", None)
    changed = [f"{names.get(k, k)} {before.get(k, 0):,} → {v:,}" for k, v in after.items() if before.get(k, 0) != v]
    title = "整份匯入（重建）" if row["action"] == "import" else "依金流紀錄重新帶入投資紀錄"
    fields = [{"label": "筆數", "text": "、".join(changed) if changed else "和之前相同"}]
    if backup:
        fields.append({"label": "要復原", "text": f"用備份 data\\backups\\{backup}"})
    return {"key": "", "action": "匯入" if row["action"] == "import" else "重建", "label": "", "title": title, "fields": fields,
            "undone": False}


def list_changes(conn: sqlite3.Connection, *, q: str = "", source: str = "", date_from: str = "", date_to: str = "",
                 limit: int = 50, offset: int = 0) -> dict:
    """一次操作一筆，新到舊。q 比對改前、改後的內容（日期、名稱、明細、金額…），空白隔開的都要符合。"""
    where, params = [], []
    for word in q.replace(",", "").split():
        pattern = "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append("batch IN (SELECT l.batch FROM change_log l, json_each(json_array(json(COALESCE(l.before, '{}')),"
                     " json(COALESCE(l.after, '{}')))) side, json_each(side.value) v WHERE v.value LIKE ? ESCAPE '\\')")
        params.append(pattern)
    if source == "other":
        where.append("(source IS NULL OR source NOT IN ('web', 'ai'))")
    elif source:
        where.append("source = ?"), params.append(source)
    if date_from:
        where.append("at >= ?"), params.append(date_from)
    if date_to:
        where.append("at < date(?, '+1 day')"), params.append(date_to)
    cond = (" WHERE " + " AND ".join(where)) if where else ""
    total = conn.execute(f"SELECT COUNT(DISTINCT batch) FROM change_log{cond}", params).fetchone()[0]
    batches = [r[0] for r in conn.execute(
        f"SELECT batch FROM change_log{cond} GROUP BY batch ORDER BY MAX(id) DESC LIMIT ? OFFSET ?", (*params, limit, offset))]
    barrier, shown, ops = _last_import(conn), Shown(conn), []
    for batch in batches:
        rows = [_load(r) for r in conn.execute("SELECT * FROM change_log WHERE batch = ? ORDER BY id", (batch,))]
        event = next((r for r in rows if r["action"] not in ACTIONS), None)
        items = [_event(event)] if event else [shown.item(i) for i in _items(rows)]
        ops.append({"batch": batch, "at": rows[-1]["at"], "source": SOURCES.get(rows[0]["source"], "其他程式"),
                    "undo": any(r["undo_of"] for r in rows), "items": items, "undone": all(i["undone"] for i in items),
                    "can_undo": not event and rows[0]["id"] > barrier})
    return {"total": total, "ops": ops, "since": conn.execute("SELECT started_at FROM change_context").fetchone()[0]}


# ================================================================ 復原

def _same(a, b) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) < 1e-9
    return a == b


def _current(conn, r: dict) -> dict | None:
    spec = SPECS[r["tbl"]]
    keys = r["row_key"].split(":")
    row = conn.execute(f"SELECT {', '.join(spec.stored)} FROM {r['tbl']} WHERE "
                       + " AND ".join(f"{k} = ?" for k in spec.key), keys).fetchone()
    return dict(row) if row else None


def _category_name(conn, d: dict) -> str:
    """金流紀錄存的是類別名稱：那個類別之後改名了就用現在的名稱。"""
    if d.get("category_id") and not conn.execute("SELECT 1 FROM categories WHERE name = ?", (d["category"],)).fetchone():
        row = conn.execute("SELECT name FROM categories WHERE id = ?", (d["category_id"],)).fetchone()
        return row[0] if row else d["category"]
    return d["category"]


def _values(conn, tbl: str, d: dict) -> dict:
    out = {c: d.get(c) for c in SPECS[tbl].stored}
    if tbl == "bank_records":
        out["category"] = _category_name(conn, d)
    return out


def _conflicts(conn, items: list[dict], shown: Shown) -> list[dict]:
    """之後又被改過的項目（復原會蓋掉之後的修改）：[{title, changed: 又改過的欄位}]。"""
    out = []
    for item in items:
        own = _own(item)
        before, after = _net(item)
        if not own or not after:
            continue
        now = _current(conn, own[-1])
        if not now:
            continue  # 已經刪除的在 _revert 擋下
        want, old = _values(conn, item["tbl"], after), before and _values(conn, item["tbl"], before)
        cols = [c for c in SPECS[item["tbl"]].cols if not old or not _same(old[c], want[c])]
        later = [SPECS[item["tbl"]].cols[c] for c in cols if not _same(now[c], want[c])]
        if not before:  # 復原新增＝刪除：之後才加上的對應也會不見
            for link, owners in LINKS.items():
                for tbl, col in owners:
                    if tbl == item["tbl"]:
                        mine = {r["row_key"] for r in item["rows"] if r["tbl"] == link}
                        keys = " || ':' || ".join(SPECS[link].key)
                        extra = {x[0] for x in conn.execute(f"SELECT {keys} FROM {link} WHERE {col} = ?", (item["row_key"],))} - mine
                        if extra:
                            later.append(SPECS[link].label if tbl == owners[0][0] or link == "bank_record_tags" else "對應")
        if later:
            out.append({"title": shown.title(item["tbl"], after), "changed": "、".join(later)})
    return out


def _revert(conn, r: dict) -> None:
    tbl, spec = r["tbl"], SPECS[r["tbl"]]
    where = " AND ".join(f"{k} = ?" for k in spec.key)
    now = _current(conn, r)
    if r["action"] == "insert":
        if now:
            conn.execute(f"DELETE FROM {tbl} WHERE {where}", r["row_key"].split(":"))
        elif tbl not in LINKS:
            raise ChangeError(400, f"這筆{spec.label}之後已經刪除了，不用復原")
    elif r["action"] == "delete":
        if now and tbl == "bank_record_tags":  # 之後又調整過這個標籤：改回當時的
            conn.execute(f"DELETE FROM {tbl} WHERE {where}", r["row_key"].split(":"))
        elif now:
            if tbl in LINKS:
                return
            raise ChangeError(400, f"這筆{spec.label}已經在了，不用復原")
        values = _values(conn, tbl, r["before"])
        try:
            conn.execute(f"INSERT INTO {tbl} ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})", list(values.values()))
        except sqlite3.IntegrityError:
            if tbl == "investment_record_links":
                raise ChangeError(400, "它原本對應的金流紀錄，現在已經對應到其他投資紀錄，不能復原") from None
            raise ChangeError(400, f"現在已經有同名的{spec.label}，不能復原；請先改掉其中一個的名稱") from None
    else:
        if not now:
            raise ChangeError(400, f"這筆{spec.label}之後已經刪除了；要先復原那次刪除")
        old, new = _values(conn, tbl, r["before"]), _values(conn, tbl, r["after"])
        cols = [c for c in spec.cols if not _same(old[c], new[c])]
        stamp = ", updated_at = datetime('now', 'localtime')" if "updated_at" in spec.quiet else ""
        if cols:
            try:
                conn.execute(f"UPDATE {tbl} SET {', '.join(f'{c} = ?' for c in cols)}{stamp} WHERE {where}",
                             (*(old[c] for c in cols), *r["row_key"].split(":")))
            except sqlite3.IntegrityError:
                raise ChangeError(400, f"現在已經有同名的{spec.label}，不能復原；請先改掉其中一個的名稱") from None
        if tbl == "categories" and "name" in cols:  # 改名時一起改掉的金流紀錄，也一起改回來
            with muted(conn):
                count = conn.execute("UPDATE bank_records SET category = ? WHERE category = ?", (old["name"], now["name"])).rowcount
            note_renamed(conn, now["id"], count)


def _check(conn) -> None:
    """復原後的資料要合理：對得到各自的設定、方向符合類別的正負號。"""
    # 紀錄或標籤之後已經刪除的個別標籤調整沒有意義，不用因此擋下復原
    conn.execute("DELETE FROM bank_record_tags WHERE record_id NOT IN (SELECT id FROM bank_records)"
                 " OR tag_id NOT IN (SELECT id FROM tags)")
    bad: dict[tuple, int] = {}
    for table, _rowid, parent, _fk in conn.execute("PRAGMA foreign_key_check").fetchall():
        bad[(table, parent)] = bad.get((table, parent), 0) + 1
    for (table, parent), n in bad.items():
        child, owner = SPECS[table].label, SPECS[parent].label
        raise ChangeError(400, f"不能復原：會有 {n} 筆「{child}」找不到它的{owner}（{owner}已經刪除，或還有資料在使用它）")
    for sql, message in (
            ("SELECT category, COUNT(*) FROM bank_records WHERE category NOT IN (SELECT name FROM categories) GROUP BY category",
             "不能復原：有 {n} 筆金流紀錄用的收支類別「{name}」不存在（類別已經刪除，或還有紀錄在使用它）"),
            ("SELECT c.name, COUNT(*) FROM bank_records r JOIN categories c ON c.name = r.category WHERE r.amount * c.sign < 0"
             " GROUP BY c.name", "不能復原：收支類別「{name}」會有 {n} 筆金流紀錄和它的正負號不符"),
            ("SELECT c.name, COUNT(*) FROM investment_records r JOIN investment_categories c ON c.id = r.category_id"
             " WHERE r.quantity * c.sign < 0 GROUP BY c.name", "不能復原：投資增減類別「{name}」會有 {n} 筆投資紀錄和它的正負號不符"),
            ("SELECT m.name, COUNT(*) FROM (SELECT major_id, grp FROM categories UNION ALL SELECT major_id, grp FROM"
             " investment_categories) c JOIN major_categories m ON m.id = c.major_id WHERE c.grp <> m.rule GROUP BY m.name",
             "不能復原：大項類別「{name}」底下有 {n} 個類別的計算方式和它不同"),
            ("SELECT currency, COUNT(*) FROM (SELECT currency FROM banks UNION ALL SELECT currency FROM investment_targets)"
             " WHERE currency NOT IN (SELECT code FROM currencies) GROUP BY currency",
             "不能復原：還有 {n} 個銀行帳戶或投資標的使用幣別「{name}」")):
        row = conn.execute(sql).fetchone()
        if row:
            raise ChangeError(400, message.format(name=row[0], n=row[1]))


def undo(conn: sqlite3.Connection, batch: int, key: str = "", force: bool = False) -> dict:
    """復原一次操作（key 給項目時只復原那一項）。之後又改過時先回傳 conflicts、不動資料；force 才蓋掉。
    呼叫端負責交易（成功 commit、丟例外時 rollback）；回傳 {"ok", "count"} 或 {"ok": False, "conflicts": [...]}。"""
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("PRAGMA defer_foreign_keys = ON")  # 一批裡互相對應的列，順序不拘；最後由 _check 檢查
    rows = [_load(r) for r in conn.execute("SELECT * FROM change_log WHERE batch = ? ORDER BY id", (batch,))]
    if not rows:
        raise ChangeError(404, "找不到這筆異動紀錄")
    if any(r["action"] not in ACTIONS for r in rows):
        raise ChangeError(400, "整批重建不能在這裡復原，請用當時的資料庫備份還原")
    if rows[0]["id"] < _last_import(conn):
        raise ChangeError(400, "這筆異動在整份匯入之前，編號已經換過，不能復原；請用匯入前的資料庫備份")
    items = [i for i in _items(rows) if (not key or i["key"] == key) and not all(r["undone_by"] for r in i["rows"])]
    if not items:
        raise ChangeError(400, "這筆異動已經復原過了")
    conflicts = _conflicts(conn, items, Shown(conn))
    if conflicts and not force:
        return {"ok": False, "conflicts": conflicts}
    todo = sorted((r for i in items for r in i["rows"] if not r["undone_by"]), key=lambda r: -r["id"])
    for r in todo:
        _revert(conn, r)
    _check(conn)
    new = conn.execute("SELECT batch FROM change_context").fetchone()[0]
    for r in todo:
        conn.execute("UPDATE change_log SET undone_by = ? WHERE id = ?", (new, r["id"]))
        conn.execute("UPDATE change_log SET undo_of = ? WHERE batch = ? AND tbl = ? AND row_key = ? AND undo_of IS NULL",
                     (r["id"], new, r["tbl"], r["row_key"]))
        if r["undo_of"]:  # 復原「復原」：原本那筆又生效了
            conn.execute("UPDATE change_log SET undone_by = NULL WHERE id = ?", (r["undo_of"],))
    return {"ok": True, "count": len(items)}
