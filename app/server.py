#!/usr/bin/env python3
"""資產管理工具 — 本地伺服器。

只使用 Python 標準函式庫（http.server + sqlite3），不需要安裝任何套件。
資料存在專案資料夾的 data/ledger.db；啟動時與每天第一次修改前自動備份到 data/backups/（見 backup_db）。

用法：
    python app/server.py                 # 啟動並開啟瀏覽器
    python app/server.py --no-browser    # 只啟動伺服器
    python app/server.py --port 8800 --db D:/tmp/test.db
"""
from __future__ import annotations

import argparse
import base64
import contextvars
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
import webbrowser
from contextlib import closing
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import changes  # noqa: E402 — 異動紀錄
import tags  # noqa: E402 — 標籤

APP_ID = "ledger-tool"
# 前端會比對這個版本；不符代表執行中的是舊版伺服器，需要重新啟動
APP_VERSION = 24
APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
DEFAULT_DB = APP_DIR.parent / "data" / "ledger.db"
HOST = "127.0.0.1"
DEFAULT_PORT = 18765
KEEP_BACKUPS = 30

# ---- 收支類別與幣別：存在資料庫的 categories、currencies 表，在網頁的「設定」頁管理。
# 下面是預設值：第一次啟動新版時寫進資料庫（之後以資料庫為準）；tools/import_excel.py 也用這些預設值。
# 收支大項類別（程式裡叫「類別組」group／grp；預設五組，決定怎麼計算，與 static/js/calc.js 的 GROUPS 相同）。
# 預設的五組不能新增／改名／刪除：每組綁著程式裡的計算規則，原因見使用說明.md「為什麼預設大項類別是固定的」。
# 自己新增的大項類別存在 major_categories 表，要選一個「計算方式」（＝套用哪一個預設大項的規則）；
# 類別的 grp 一律存計算方式（預設大項的代碼），major_id 記它屬於哪個自訂大項（NULL＝預設大項），所以計算只看 grp。
CATEGORY_GROUP_INFO = (
    ("general", "收支"),    # 每個類別一張動態資訊卡片，依卡片分區放在收入／支出／其他
    ("transfer", "轉帳"),   # 自己的帳戶之間（包含換匯），不列卡片
    ("stock", "於股市"),    # 合計成「於股市金額」卡片
    ("fund", "於基金"),     # 合計成「於基金金額」卡片
    ("loan", "借貸"),       # 不列動態卡片；依借貸項目合計在金流紀錄頁的「借貸」固定卡片
)
GROUP_KEYS = tuple(k for k, _ in CATEGORY_GROUP_INFO)
ZONES = ("income", "expense", "other")  # 收支組類別在動態資訊卡片的分區：收入／支出／其他
LOAN_SIDES = ("borrow", "lend")  # 借貸組類別的借貸項目（也存在 zone 欄）：向別人借入／借出給別人
PALETTE = tuple(f"c{i}" for i in range(1, 9))  # 收支組類別的卡片顏色（style.css 的 --c1 ~ --c8）
# (名稱, 類別組, 卡片分區, 正負號, 顏色, 說明)；正負號 1＝固定收入（正數）、-1＝固定支出（負數）、0＝不限定（每筆自己選）
DEFAULT_CATEGORIES = (
    ("收入", "general", "income", 1, "c1", "收入（含存款利息）"),
    ("生活支出", "general", "expense", -1, "c2", "生活費"),
    ("奢侈支出", "general", "expense", -1, "c3", "個人消費，見常見明細內容"),
    ("給父母", "general", "expense", -1, "c5", "給父母的錢"),
    ("其他", "general", "other", 0, "c6", "不屬於上面四類的收支；期初餘額、Excel 差額校正也記在這裡"),
    ("轉帳出", "transfer", None, -1, None, "轉到自己的另一個帳戶（含換匯、存入股票交割帳戶）"),
    ("轉帳入", "transfer", None, 1, None, "從自己的另一個帳戶轉入（含換匯）"),
    ("股票做多投入", "stock", None, -1, None, "買進股票付出的錢（含手續費）"),
    ("股票做空投入", "stock", None, -1, None, "放空時付的保證金"),
    ("股票做多回收", "stock", None, 1, None, "賣出股票實收的錢（含賣出配股）"),
    ("股票做空回收", "stock", None, 1, None, "放空結算時退回的保證金＋盈虧"),
    ("股票配息", "stock", None, 1, None, "現金股利"),
    ("基金投入", "fund", None, -1, None, "買進基金（含變額年金保險）"),
    ("基金回收", "fund", None, 1, None, "賣出／贖回基金"),
    ("基金配息", "fund", None, 1, None, "基金配息"),
    ("借入", "loan", "borrow", 1, None, "向別人借錢，借到的錢進帳"),
    ("還出", "loan", "borrow", -1, None, "還錢給借我錢的人"),
    ("借出", "loan", "lend", -1, None, "借錢給別人"),
    ("還入", "loan", "lend", 1, None, "別人還我錢"),
)
CATEGORY_GROUPS = tuple((label, tuple(c[0] for c in DEFAULT_CATEGORIES if c[1] == key)) for key, label in CATEGORY_GROUP_INFO)
CATEGORIES = tuple(c[0] for c in DEFAULT_CATEGORIES)
# (代碼, 名稱, 符號, 小數位數)；小數位數 2＝固定顯示兩位小數，0＝有小數才顯示
DEFAULT_CURRENCIES = (("TWD", "台幣", "NT$", 0), ("USD", "美金", "US$", 2), ("JPY", "日圓", "¥", 0))
CURRENCIES = tuple(c[0] for c in DEFAULT_CURRENCIES)
BASE_CURRENCY = "TWD"  # 預設幣別：不能刪除
# 投資標的的類型（設定頁「投資標的管理」；與 static/js/settings.js 的 TARGET_KINDS 相同）
TARGET_KINDS = (("stock", "股票"), ("etf", "ETF"), ("fund", "基金"), ("bond", "債券"), ("other", "其他"))
TARGET_KIND_KEYS = tuple(k for k, _ in TARGET_KINDS)
# 投資增減大項類別（固定五個，決定持倉與成本怎麼算，與 static/js/calc.js 的 INVEST_GROUPS 相同；不開放管理）。
# (代碼, 名稱, 正負號)：增倉、減倉、做空增倉、做空減倉的數量方向固定；其他增減由各類別自己設定正負號
INVEST_GROUP_INFO = (
    ("add", "增倉", 1),             # 做多股票、ETF、基金等的增加：累積持有總成本加上對應金流付出的錢
    ("reduce", "減倉", -1),         # 減少：累積持有總成本扣掉「單位成本 × 減少的數量」
    ("short_add", "做空增倉", 1),   # 放空：持倉類別是「股票做空」；總成本加上付出的保證金
    ("short_reduce", "做空減倉", -1),  # 回補：股票做空的減少，同減倉
    ("other", "其他增減", 0),       # 不收付錢的數量變動（配股、管理費、減資）：總成本不變
)
INVEST_GROUP_KEYS = tuple(k for k, _, _ in INVEST_GROUP_INFO)
INVEST_GROUP_SIGN = {k: s for k, _, s in INVEST_GROUP_INFO}
# 建議的投資增減類別（匯入範本預先填好）：(名稱, 大項類別, 正負號, 對應的收支類別, 說明)
RECOMMENDED_INVEST_CATEGORIES = (
    ("股票做多增倉", "add", 1, ("股票做多投入", "股票配息"), "買進股票"),
    ("股票做多減倉", "reduce", -1, ("股票做多回收",), "賣出股票"),
    ("股票做空增倉", "short_add", 1, ("股票做空投入",), "放空股票"),
    ("股票做空減倉", "short_reduce", -1, ("股票做空回收",), "回補（買回）放空的股票"),
    ("股票配股", "other", 1, (), "股票股利，沒有金流"),
    ("基金增倉", "add", 1, ("基金投入", "基金配息"), "申購基金"),
    ("基金減倉", "reduce", -1, ("基金回收",), "贖回基金"),
    ("基金管理費", "other", -1, (), "從單位數扣的管理費，沒有金流"),
)

MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS banks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    currency    TEXT NOT NULL DEFAULT 'TWD',
    is_broker   INTEGER NOT NULL DEFAULT 0,   -- 股票交割帳戶（設定頁勾選）
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS bank_records (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    date        TEXT NOT NULL,
    category    TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    amount      REAL NOT NULL,
    bank_id     INTEGER NOT NULL REFERENCES banks(id),
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_bank_records_date ON bank_records(date);
-- 幣別（設定頁「幣別管理」）：代碼建立後不能改
CREATE TABLE IF NOT EXISTS currencies (
    code      TEXT PRIMARY KEY,               -- TWD、USD、JPY
    label     TEXT NOT NULL UNIQUE,           -- 台幣
    symbol    TEXT NOT NULL,                  -- NT$
    decimals  INTEGER NOT NULL DEFAULT 0,     -- 2＝固定顯示兩位小數，0＝有小數才顯示
    sort      INTEGER NOT NULL DEFAULT 0
);
-- 收支類別（設定頁「收支類別管理」）：紀錄存的是類別名稱，改名時一起改
CREATE TABLE IF NOT EXISTS categories (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    name   TEXT NOT NULL UNIQUE,
    grp    TEXT NOT NULL,                     -- 類別組：general／transfer／stock／fund
    zone   TEXT,                              -- 收支組的卡片分區：income／expense／other；借貸組的借貸項目：borrow／lend
    sign   INTEGER NOT NULL DEFAULT 0,        -- 紀錄的正負號：1 只能是正數、-1 只能是負數、0 不限定（存檔時檢查）
    color  TEXT,                              -- 收支組的卡片顏色 c1 ~ c8
    note   TEXT NOT NULL DEFAULT '',          -- 說明（匯出備份的資料說明用）
    sort   INTEGER NOT NULL DEFAULT 0,
    major_id INTEGER REFERENCES major_categories(id)  -- 自訂的收支大項類別（NULL＝預設大項，就是 grp）
);
-- 自訂的大項類別（設定頁「收支大項類別」「投資增減大項類別」）：要選計算方式（套用哪一個預設大項的規則）
CREATE TABLE IF NOT EXISTS major_categories (
    id    INTEGER PRIMARY KEY AUTOINCREMENT,
    kind  TEXT NOT NULL,                      -- flow＝收支大項類別、invest＝投資增減大項類別
    name  TEXT NOT NULL,
    rule  TEXT NOT NULL,                      -- 計算方式：flow 是 general／transfer／stock／fund／loan；invest 是 add／reduce／short_add／short_reduce／other
    note  TEXT NOT NULL DEFAULT '',
    sort  INTEGER NOT NULL DEFAULT 0,
    UNIQUE (kind, name)
);
-- 投資標的（設定頁「投資標的管理」）：投資紀錄存的是 id，改名不必連動
CREATE TABLE IF NOT EXISTS investment_targets (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    name      TEXT NOT NULL UNIQUE,           -- 名稱，例如 台積電
    code      TEXT NOT NULL DEFAULT '',       -- 代號，例如 2330、AAPL（選填）
    kind      TEXT NOT NULL DEFAULT 'stock',  -- 類型：stock／etf／fund／bond／other
    currency  TEXT NOT NULL DEFAULT 'TWD',
    note      TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
-- 投資帳戶（設定頁「投資帳戶種類管理」）：例如證券戶、複委託、基金平台；「投資管理」頁的紀錄用。
-- 只記投資標的的增減，沒有自己的幣別（幣別看各投資標的）
CREATE TABLE IF NOT EXISTS investment_accounts (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    name      TEXT NOT NULL UNIQUE,           -- 名稱，例如 甲證券
    bank_id   INTEGER REFERENCES banks(id),   -- 銀行帳戶（資金進出用的帳戶）。新增、編輯時必填
    note      TEXT NOT NULL DEFAULT '',
    sort      INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
-- 投資增減類別（設定頁「投資增減類別管理」）：例如買進、賣出、配股；「投資管理」頁的紀錄用
CREATE TABLE IF NOT EXISTS investment_categories (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    name   TEXT NOT NULL UNIQUE,
    grp    TEXT NOT NULL DEFAULT 'other',     -- 計算方式（預設的投資增減大項類別）：add／reduce／short_add／short_reduce／other
    sign   INTEGER NOT NULL DEFAULT 0,        -- 1 只能是增加、-1 只能是減少、0 不限定（同收支類別的正負號）
    note   TEXT NOT NULL DEFAULT '',
    sort   INTEGER NOT NULL DEFAULT 0,
    major_id INTEGER REFERENCES major_categories(id)  -- 自訂的投資增減大項類別（NULL＝預設大項，就是 grp）
);
-- 投資紀錄（「投資管理」頁）：投資標的的數量增減。金額記在金流紀錄（投資帳戶綁的銀行帳戶），這裡只記數量
CREATE TABLE IF NOT EXISTS investment_records (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    date        TEXT NOT NULL,
    account_id  INTEGER NOT NULL REFERENCES investment_accounts(id),
    category_id INTEGER NOT NULL REFERENCES investment_categories(id),
    target_id   INTEGER NOT NULL REFERENCES investment_targets(id),
    description TEXT NOT NULL DEFAULT '',
    quantity    REAL NOT NULL,                -- 增減數量（股數、單位數）：正＝增加、負＝減少
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_investment_records_date ON investment_records(date);
-- 投資增減類別「對應的金流紀錄」（設定頁）：這個類別的投資紀錄可以對應哪些收支類別的金流紀錄（只能選「於股市」「於基金」組）
CREATE TABLE IF NOT EXISTS investment_category_links (
    invest_category_id INTEGER NOT NULL REFERENCES investment_categories(id) ON DELETE CASCADE,
    category_id        INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
    PRIMARY KEY (invest_category_id, category_id)
);
-- 投資紀錄對應的金流紀錄（關聯金流、算損益用）：一筆金流紀錄只能對應一筆投資紀錄；任一邊刪除時對應一起拿掉
CREATE TABLE IF NOT EXISTS investment_record_links (
    record_id      INTEGER NOT NULL REFERENCES investment_records(id) ON DELETE CASCADE,
    bank_record_id INTEGER NOT NULL UNIQUE REFERENCES bank_records(id) ON DELETE CASCADE,
    PRIMARY KEY (record_id, bank_record_id)
);
"""

DB_PATH: Path = DEFAULT_DB


# ---------------------------------------------------------------- database

# 異動紀錄的來源：route() 處理網頁的修改時設成 web，mcp_server.py 設成 ai；沒有設定（None）就不標
change_source: contextvars.ContextVar = contextvars.ContextVar("change_source", default=None)
last_change: contextvars.ContextVar = contextvars.ContextVar("last_change", default=None)  # 剛存好的那批異動的編號
WRITE_SQL = re.compile(r"\s*(INSERT|UPDATE|DELETE|REPLACE)\b", re.IGNORECASE)


class Connection(sqlite3.Connection):
    """第一次寫入前，在 change_context 填好這次操作的來源與批次；commit 前清掉（都在同一個交易裡，見 changes.py）。"""

    tagged: int | None = None

    def _tag(self, sql: str) -> None:
        source = change_source.get()
        if self.tagged is not None or source is None or not WRITE_SQL.match(sql):
            return
        super().execute("UPDATE change_context SET last_batch = last_batch + 1, batch = last_batch + 1, source = ?", (source,))
        self.tagged = super().execute("SELECT batch FROM change_context").fetchone()[0]

    def execute(self, sql, *args):
        self._tag(sql)
        return super().execute(sql, *args)

    def executemany(self, sql, *args):
        self._tag(sql)
        return super().executemany(sql, *args)

    def commit(self):
        if self.tagged is not None:
            super().execute("UPDATE change_context SET batch = NULL, source = NULL")
        super().commit()
        if self.tagged is not None:
            last_change.set(self.tagged)
            self.tagged = None

    def rollback(self):
        super().rollback()
        self.tagged = None

    def __exit__(self, exc_type, exc, tb):  # 內建的 with 不會呼叫上面的 commit／rollback
        if exc_type is None:
            try:
                self.commit()
            except BaseException:
                self.rollback()
                raise
        else:
            self.rollback()
        return False


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10, factory=Connection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def guess_currency(name: str) -> str:
    if re.search(r"美元|美金|USD", name, re.IGNORECASE):
        return "USD"
    if re.search(r"日圓|日幣|日元|JPY", name, re.IGNORECASE):
        return "JPY"
    return "TWD"


def migrate(conn: sqlite3.Connection) -> None:
    """舊資料庫補上新欄位（只在欄位不存在時做一次）。
    銀行依名稱判斷外幣帳戶；股票交割帳戶要自己在設定頁勾選。
    舊的股票交易資料（stock_records、stock_positions 表）已由投資管理取代，空的表會刪掉。"""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(banks)")}
    if "currency" not in columns:
        conn.execute("ALTER TABLE banks ADD COLUMN currency TEXT NOT NULL DEFAULT 'TWD'")
        for bank_id, name in conn.execute("SELECT id, name FROM banks").fetchall():
            conn.execute("UPDATE banks SET currency = ? WHERE id = ?", (guess_currency(name), bank_id))
    if "is_broker" not in columns:
        conn.execute("ALTER TABLE banks ADD COLUMN is_broker INTEGER NOT NULL DEFAULT 0")
    if "sort" not in columns:  # 銀行帳戶的順序（設定頁 ↑ ↓），先照建立順序
        conn.execute("ALTER TABLE banks ADD COLUMN sort INTEGER NOT NULL DEFAULT 0")
        conn.execute("UPDATE banks SET sort = id")
    # 很舊的類別名稱：股息股利 → 股票配息（現金股利；重複執行也安全）
    conn.execute("UPDATE bank_records SET category = '股票配息' WHERE category = '股息股利'")
    # 投資帳戶加上銀行帳戶：之前把銀行帳戶名稱寫在「說明」的，改成選好該銀行帳戶、清掉說明。
    # 名稱完全相同優先；否則比對去掉結尾括號的名稱（說明「甲銀行」→ 銀行帳戶「甲銀行(台幣)」），只有一個符合才採用
    invest_columns = {row[1] for row in conn.execute("PRAGMA table_info(investment_accounts)")}
    if "bank_id" not in invest_columns:
        conn.execute("ALTER TABLE investment_accounts ADD COLUMN bank_id INTEGER REFERENCES banks(id)")
        banks = conn.execute("SELECT id, name FROM banks").fetchall()
        short = lambda name: re.sub(r"\s*[(（][^()（）]*[)）]\s*$", "", name)
        for account_id, note in conn.execute(
                "SELECT id, TRIM(note) FROM investment_accounts WHERE TRIM(note) <> ''").fetchall():
            matches = [b for b, name in banks if name == note] or [b for b, name in banks if short(name) == note]
            if len(matches) == 1:
                conn.execute("UPDATE investment_accounts SET bank_id = ?, note = '' WHERE id = ?", (matches[0], account_id))
    # 投資帳戶只記投資標的的增減，拿掉自己的幣別（SQLite 3.35 以前不能刪欄位：留著不用，新增時用預設值）
    if "currency" in invest_columns and sqlite3.sqlite_version_info >= (3, 35, 0):
        conn.execute("ALTER TABLE investment_accounts DROP COLUMN currency")
    # 投資增減類別加上大項類別：依名稱、正負號與對應的金流歸類（原本持倉與成本是看名稱裡的「做空」「減倉」）
    icat_columns = {row[1] for row in conn.execute("PRAGMA table_info(investment_categories)")}
    if "grp" not in icat_columns:
        conn.execute("ALTER TABLE investment_categories ADD COLUMN grp TEXT NOT NULL DEFAULT 'other'")
        linked = {r[0] for r in conn.execute("SELECT DISTINCT invest_category_id FROM investment_category_links")}
        for cat_id, name, sign in conn.execute("SELECT id, name, sign FROM investment_categories").fetchall():
            conn.execute("UPDATE investment_categories SET grp = ? WHERE id = ?",
                         (infer_invest_group(name, sign, cat_id in linked), cat_id))
    # 收支類別、投資增減類別加上自訂大項類別（預設都是 NULL＝屬於預設大項，計算不變）
    for table in ("categories", "investment_categories"):
        if "major_id" not in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN major_id INTEGER REFERENCES major_categories(id)")
    # 舊的股票交易資料（stock_positions 比照「股票損益」表、更早的 stock_records）已由投資管理取代：
    # 表是空的就刪掉（2026-12-19 確認和金流紀錄＋投資紀錄重複後已清空）；還有資料的留著不動，程式不再使用
    for table in ("stock_positions", "stock_records"):
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone() \
                and not conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
            conn.execute(f"DROP TABLE {table}")
    seed_settings(conn)
    # 資料庫版本（PRAGMA user_version）：1＝已加上借貸組。只做一次，之後刪掉借貸類別也不會再補回來
    if conn.execute("PRAGMA user_version").fetchone()[0] < 1:
        add_loan_categories(conn)
        conn.execute("PRAGMA user_version = 1")


def infer_invest_group(name: str, sign: int, has_links: bool) -> str:
    """舊的投資增減類別歸到大項類別（結果和原本看名稱的算法相同）：
    名稱有「做空」→ 做空增倉／做空減倉（依正負號）；名稱有「減倉」或有對應金流的減少 → 減倉；
    名稱有「增倉」或有對應金流的增加 → 增倉；其他（例如配股、管理費、不限定正負號的）→ 其他增減。"""
    if "做空" in name:
        return {1: "short_add", -1: "short_reduce"}.get(sign, "other")
    if sign == -1 and ("減倉" in name or has_links):
        return "reduce"
    if sign == 1 and ("增倉" in name or has_links):
        return "add"
    return "other"


def add_loan_categories(conn: sqlite3.Connection) -> None:
    """補上借貸組的預設類別（借入、還出、借出、還入）；名稱已經有的（不管在哪一組）就不補。"""
    sort = conn.execute("SELECT COALESCE(MAX(sort), -1) + 1 FROM categories WHERE grp = 'loan'").fetchone()[0]
    for name, grp, zone, sign, color, note in DEFAULT_CATEGORIES:
        if grp == "loan" and not conn.execute("SELECT 1 FROM categories WHERE name = ?", (name,)).fetchone():
            conn.execute("INSERT INTO categories (name, grp, zone, sign, color, note, sort) VALUES (?, ?, ?, ?, ?, ?, ?)",
                         (name, grp, zone, sign, color, note, sort))
            sort += 1


def seed_settings(conn: sqlite3.Connection) -> None:
    """幣別、收支類別表是空的（第一次啟動新版）時寫入預設值；資料裡用到、預設沒有的也補上，免得對不起來。"""
    if not conn.execute("SELECT 1 FROM currencies LIMIT 1").fetchone():
        rows = [(*c, i) for i, c in enumerate(DEFAULT_CURRENCIES)]
        used = {r[0] for r in conn.execute("SELECT currency FROM banks")}
        rows += [(code, code, code, 2, len(rows) + i) for i, code in enumerate(sorted(used - set(CURRENCIES)))]
        conn.executemany("INSERT INTO currencies (code, label, symbol, decimals, sort) VALUES (?, ?, ?, ?, ?)", rows)
    if not conn.execute("SELECT 1 FROM categories LIMIT 1").fetchone():
        rows = [(name, grp, zone, sign, color, note, sum(1 for c in DEFAULT_CATEGORIES[:i] if c[1] == grp))
                for i, (name, grp, zone, sign, color, note) in enumerate(DEFAULT_CATEGORIES)]
        used = [r[0] for r in conn.execute("SELECT DISTINCT category FROM bank_records ORDER BY category")]
        extra = [c for c in used if c not in CATEGORIES]
        general = sum(1 for c in DEFAULT_CATEGORIES if c[1] == "general")
        rows += [(name, "general", "other", 0, "c8", "", general + i) for i, name in enumerate(extra)]
        conn.executemany("INSERT INTO categories (name, grp, zone, sign, color, note, sort) VALUES (?, ?, ?, ?, ?, ?, ?)", rows)


def backup_before(tag: str) -> str:
    """大改資料庫前另存一份 backups/ledger-before-{tag}-時間.db（不佔每日備份的份數、不會被自動刪除）；回傳檔名。"""
    backup_dir = DB_PATH.parent / "backups"
    backup_dir.mkdir(exist_ok=True)
    target = backup_dir / f"{DB_PATH.stem}-before-{tag}-{datetime.now():%Y%m%d-%H%M%S}.db"
    partial = target.with_suffix(".partial")
    partial.unlink(missing_ok=True)
    with closing(sqlite3.connect(DB_PATH)) as src, closing(sqlite3.connect(partial)) as dst:
        src.backup(dst)
    partial.replace(target)
    return target.name


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    if DB_PATH.exists():
        with closing(connect()) as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            bank_columns = {r[1] for r in conn.execute("PRAGMA table_info(banks)")}
            invest_columns = {r[1] for r in conn.execute("PRAGMA table_info(investment_accounts)")}
            has_invest_accounts = "investment_accounts" in tables and bool(
                conn.execute("SELECT 1 FROM investment_accounts LIMIT 1").fetchone())
            db_version = conn.execute("PRAGMA user_version").fetchone()[0]
        # 第一次加上幣別、收支類別、投資標的表（或銀行帳戶的順序欄）之前，先留一份
        if "banks" in tables and ({"categories", "investment_targets"} - tables or "sort" not in bank_columns):
            backup_before("settings")
        # 投資帳戶加上銀行帳戶（會把說明裡的銀行帳戶名稱搬過去）、拿掉幣別之前，也先留一份
        drop_currency = "currency" in invest_columns and sqlite3.sqlite_version_info >= (3, 35, 0)
        if has_invest_accounts and ("bank_id" not in invest_columns or drop_currency):
            backup_before("invest-accounts")
        # 第一次加上借貸組的類別之前，也先留一份
        if "categories" in tables and db_version < 1:
            backup_before("loan")
        # 投資增減類別第一次加上大項類別之前，也先留一份
        if "investment_categories" in tables:
            with closing(connect()) as conn:
                icat_columns = {r[1] for r in conn.execute("PRAGMA table_info(investment_categories)")}
            if "grp" not in icat_columns:
                backup_before("invest-groups")
            elif "major_id" not in icat_columns:  # 第一次加上自訂大項類別之前，也先留一份
                backup_before("majors")
        # 第一次加上異動紀錄（資料表與觸發程序）之前，也先留一份
        if "banks" in tables and "change_log" not in tables:
            backup_before("change-log")
        # 第一次加上標籤之前，也先留一份
        elif "banks" in tables and "tags" not in tables:
            backup_before("tags")
    else:
        tables = set()
    # 第一次建立投資紀錄表（投資管理頁）：先留一份，建好後依金流紀錄帶入（invest_import.py）
    first_invest_records = "banks" in tables and "investment_records" not in tables
    if first_invest_records:
        backup_before("invest-records")
    # 第一次建立「對應的金流紀錄」表：先留一份，建好後設定預設的對應、把既有投資紀錄連到來源金流紀錄
    first_links = "investment_records" in tables and "investment_record_links" not in tables
    if first_links:
        backup_before("invest-links")
    with closing(connect()) as conn, conn:
        conn.executescript(SCHEMA + tags.SCHEMA + changes.SCHEMA)
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE change_context SET muted = 1")  # 升級資料庫的修改不記到異動紀錄
        migrate(conn)
        if first_invest_records:
            import invest_import
            conn.execute("SAVEPOINT invest_import")  # 帶入失敗只撤回帶入的部分，工具照常啟動
            try:
                result = invest_import.run(conn)
            except Exception:  # noqa: BLE001
                conn.execute("ROLLBACK TO invest_import")
                traceback.print_exc()
                print("把現有資料帶入投資管理時發生錯誤，沒有帶入；其他功能不受影響。")
            else:
                conn.execute("RELEASE invest_import")
                print(f"已依金流紀錄帶入投資管理：{result['records']} 筆")
                for note in result["notes"]:
                    print(f"  {note}")
        if first_links:
            import invest_import
            conn.execute("SAVEPOINT invest_links")  # 失敗只撤回對應的部分，工具照常啟動
            try:
                result = invest_import.link_existing(conn)
            except Exception:  # noqa: BLE001
                conn.execute("ROLLBACK TO invest_links")
                traceback.print_exc()
                print("設定投資紀錄對應的金流紀錄時發生錯誤，沒有設定；其他功能不受影響。")
            else:
                conn.execute("RELEASE invest_links")
                print(f"已設定投資增減類別對應的收支類別；投資紀錄對應到金流紀錄：{result['linked']} 筆")
        changes.ensure_triggers(conn)
        conn.execute("UPDATE change_context SET muted = 0")


_backup_lock = threading.Lock()
_backup_checked_on: str | None = None  # 這一天已經確認有備份，之後的寫入不必再檢查檔案


def backup_db() -> None:
    """每天一份資料庫備份 backups/ledger-YYYYMMDD.db，內容是「當天第一次修改前」的資料。

    伺服器啟動時、以及每次新增／修改／刪除前都會呼叫；當天已經有備份就直接略過。
    所以工具連續開著好幾天，每天第一次修改前仍會備份一份。
    只保留最近 KEEP_BACKUPS 份「檔名是日期」的每日備份；其他名稱的備份（例如手動做的
    ledger-before-….db）不佔份數，也不會被自動刪除。"""
    global _backup_checked_on
    today = f"{date.today():%Y%m%d}"
    if _backup_checked_on == today:
        return
    with _backup_lock:
        if _backup_checked_on == today:
            return
        if DB_PATH.exists():
            backup_dir = DB_PATH.parent / "backups"
            backup_dir.mkdir(exist_ok=True)
            target = backup_dir / f"{DB_PATH.stem}-{today}.db"
            if not target.exists():
                partial = target.with_suffix(".partial")  # 寫完才改名，避免留下不完整的備份
                partial.unlink(missing_ok=True)
                with closing(sqlite3.connect(DB_PATH)) as src, closing(sqlite3.connect(partial)) as dst:
                    src.backup(dst)
                partial.replace(target)
            daily = re.compile(rf"{re.escape(DB_PATH.stem)}-\d{{8}}")
            for old in sorted(p for p in backup_dir.glob("*.db") if daily.fullmatch(p.stem))[:-KEEP_BACKUPS]:
                old.unlink(missing_ok=True)
        _backup_checked_on = today


# ---------------------------------------------------------------- validation

class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def v_date(value, label: str = "交易日期") -> str:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ApiError(400, f"請輸入{label}（YYYY-MM-DD）")
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        raise ApiError(400, f"{label}不是有效的日期") from None
    return value


def v_number(value, label: str, *, optional=False, min_value=None):
    if value is None or value == "":
        if optional:
            return None
        raise ApiError(400, f"請輸入{label}")
    if isinstance(value, bool):
        raise ApiError(400, f"{label}必須是數字")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ApiError(400, f"{label}必須是數字") from None
    if not math.isfinite(number):
        raise ApiError(400, f"{label}必須是有限的數字")
    if min_value is not None and number < min_value:
        raise ApiError(400, f"{label}不可小於 {min_value:g}")
    return number


def v_text(value, label: str, *, required: bool, max_len: int) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ApiError(400, f"{label}必須是文字")
    value = value.strip()
    if required and not value:
        raise ApiError(400, f"請輸入{label}")
    if len(value) > max_len:
        raise ApiError(400, f"{label}最多 {max_len} 個字")
    return value


def require_body(body) -> dict:
    if not isinstance(body, dict):
        raise ApiError(400, "請求內容必須是 JSON 物件")
    return body


def v_currency(conn, value, default: str | None = None) -> str:
    """幣別必須是「設定」頁裡有的幣別。"""
    code = value or default
    if not isinstance(code, str) or not conn.execute("SELECT 1 FROM currencies WHERE code = ?", (code,)).fetchone():
        raise ApiError(400, "找不到選擇的幣別，請重新選擇（可能已在「設定」頁刪除）")
    return code


SIGN_WORD = {1: "收入（＋）", -1: "支出（－）"}


def ensure_category(conn, name: str, amount: float | None = None) -> None:
    """類別必須存在；給 amount 時，類別有固定正負號（＋ 收／－ 支）就檢查金額方向。"""
    row = conn.execute("SELECT sign FROM categories WHERE name = ?", (name,)).fetchone()
    if not row:
        raise ApiError(400, f"找不到收支類別「{name}」，請重新選擇（可能已在「設定」頁改名或刪除）")
    sign = row["sign"]
    if amount is not None and sign in SIGN_WORD and amount * sign < 0:
        raise ApiError(400, f"「{name}」固定是{SIGN_WORD[sign]}，金額不能是{SIGN_WORD[-sign]}；"
                            "方向不同的請改用其他類別（例如「其他」）")


# ---------------------------------------------------------------- handlers: banks

def bank_row(row: sqlite3.Row) -> dict:
    return {"id": row["id"], "name": row["name"], "currency": row["currency"], "is_broker": bool(row["is_broker"])}


def list_banks(_body):
    with closing(connect()) as conn:
        rows = conn.execute("SELECT id, name, currency, is_broker FROM banks ORDER BY sort, id").fetchall()
    return [bank_row(r) for r in rows]


def order_banks(body):
    """設定頁 ↑ ↓：ids 是全部銀行帳戶的新順序。"""
    ids = require_body(body).get("ids")
    with closing(connect()) as conn, conn:
        existing = {r[0] for r in conn.execute("SELECT id FROM banks")}
        if not isinstance(ids, list) or len(ids) != len(existing) or set(ids) != existing:
            raise ApiError(400, "銀行帳戶清單已變動，請重新整理頁面再試")
        conn.executemany("UPDATE banks SET sort = ? WHERE id = ?", [(i, b) for i, b in enumerate(ids)])
    return {"ok": True}


def v_flag(value) -> int:
    return 1 if value is True or value == 1 else 0


def create_bank(body):
    body = require_body(body)
    name = v_text(body.get("name"), "銀行帳戶名稱", required=True, max_len=50)
    is_broker = v_flag(body.get("is_broker"))
    with closing(connect()) as conn, conn:
        currency = v_currency(conn, body.get("currency"), guess_currency(name))
        if conn.execute("SELECT 1 FROM banks WHERE name = ?", (name,)).fetchone():
            raise ApiError(400, f"已經有名為「{name}」的銀行帳戶")
        sort = conn.execute("SELECT COALESCE(MAX(sort), -1) + 1 FROM banks").fetchone()[0]
        cur = conn.execute("INSERT INTO banks (name, currency, is_broker, sort) VALUES (?, ?, ?, ?)",
                           (name, currency, is_broker, sort))
        return {"id": cur.lastrowid, "name": name, "currency": currency, "is_broker": bool(is_broker)}


def update_bank(body, bank_id):
    body = require_body(body)
    name = v_text(body.get("name"), "銀行帳戶名稱", required=True, max_len=50)
    with closing(connect()) as conn, conn:
        row = conn.execute("SELECT currency, is_broker FROM banks WHERE id = ?", (bank_id,)).fetchone()
        if not row:
            raise ApiError(404, "找不到這個銀行帳戶")
        currency = v_currency(conn, body.get("currency"), row["currency"])
        is_broker = v_flag(body["is_broker"]) if "is_broker" in body else row["is_broker"]
        if conn.execute("SELECT 1 FROM banks WHERE name = ? AND id <> ?", (name, bank_id)).fetchone():
            raise ApiError(400, f"已經有名為「{name}」的銀行帳戶")
        conn.execute("UPDATE banks SET name = ?, currency = ?, is_broker = ? WHERE id = ?", (name, currency, is_broker, bank_id))
    return {"id": bank_id, "name": name, "currency": currency, "is_broker": bool(is_broker)}


def delete_bank(_body, bank_id):
    with closing(connect()) as conn, conn:
        count = conn.execute("SELECT COUNT(*) FROM bank_records WHERE bank_id = ?", (bank_id,)).fetchone()[0]
        if count:
            raise ApiError(400, f"這個銀行帳戶還有 {count} 筆紀錄，請先刪除或改到其他帳戶")
        used = [r[0] for r in conn.execute(
            "SELECT name FROM investment_accounts WHERE bank_id = ? ORDER BY sort, id", (bank_id,))]
        if used:
            raise ApiError(400, f"投資帳戶「{'、'.join(used)}」使用這個銀行帳戶，請先到「投資帳戶種類管理」改成其他銀行帳戶")
        cur = conn.execute("DELETE FROM banks WHERE id = ?", (bank_id,))
        if not cur.rowcount:
            raise ApiError(404, "找不到這個銀行帳戶")
    return {"ok": True}


# ---------------------------------------------------------------- handlers: bank records

BANK_RECORD_SELECT = """
SELECT r.id, r.date, r.category, r.description, r.amount, r.bank_id, b.name AS bank, b.currency
FROM bank_records r JOIN banks b ON b.id = r.bank_id
"""


def bank_record_row(row: sqlite3.Row, tagger: tags.Tagger) -> dict:
    return {**{k: row[k] for k in ("id", "date", "category", "description", "amount", "bank_id", "bank", "currency")},
            "tag_ids": tagger.of(row["id"], row["description"])}


def parse_bank_record(body) -> tuple:
    body = require_body(body)
    return (
        v_date(body.get("date")),
        v_text(body.get("category"), "收支類別", required=True, max_len=20),
        v_text(body.get("description"), "明細內容", required=False, max_len=200),
        v_number(body.get("amount"), "收支金額"),
        int(v_number(body.get("bank_id"), "銀行帳戶名稱")),
    )


def ensure_bank(conn, bank_id: int) -> None:
    if not conn.execute("SELECT 1 FROM banks WHERE id = ?", (bank_id,)).fetchone():
        raise ApiError(400, "找不到選擇的銀行帳戶，請重新選擇")


def list_bank_records(_body):
    with closing(connect()) as conn:
        rows = conn.execute(BANK_RECORD_SELECT + " ORDER BY r.date DESC, r.id DESC").fetchall()
        tagger = tags.Tagger(conn)
    return [bank_record_row(r, tagger) for r in rows]


def get_bank_record(conn, record_id: int) -> dict:
    row = conn.execute(BANK_RECORD_SELECT + " WHERE r.id = ?", (record_id,)).fetchone()
    if not row:
        raise ApiError(404, "找不到這筆紀錄")
    return bank_record_row(row, tags.Tagger(conn, record_id))


def save_record_tags(conn, record_id: int, description: str, value) -> None:
    """value＝這筆紀錄要有的標籤 id（全部列出）；None＝沒有給，個別調整維持不變。"""
    if value is None:
        return
    ids = v_id_list(value, "標籤")
    known = {r[0] for r in conn.execute("SELECT id FROM tags")}
    if set(ids) - known:
        raise ApiError(400, "找不到選擇的標籤，請重新選擇（可能已在「設定」頁刪除）")
    tags.set_tags(conn, record_id, description, ids)


def create_bank_record(body):
    values = parse_bank_record(body)
    with closing(connect()) as conn, conn:
        ensure_category(conn, values[1], values[3])
        ensure_bank(conn, values[4])
        cur = conn.execute(
            "INSERT INTO bank_records (date, category, description, amount, bank_id) VALUES (?, ?, ?, ?, ?)",
            values,
        )
        save_record_tags(conn, cur.lastrowid, values[2], body.get("tag_ids"))
        return get_bank_record(conn, cur.lastrowid)


def update_bank_record(body, record_id):
    values = parse_bank_record(body)
    with closing(connect()) as conn, conn:
        ensure_category(conn, values[1], values[3])
        ensure_bank(conn, values[4])
        cur = conn.execute(
            "UPDATE bank_records SET date = ?, category = ?, description = ?, amount = ?, bank_id = ?,"
            " updated_at = datetime('now', 'localtime') WHERE id = ?",
            (*values, record_id),
        )
        if not cur.rowcount:
            raise ApiError(404, "找不到這筆紀錄")
        save_record_tags(conn, record_id, values[2], body.get("tag_ids"))
        return get_bank_record(conn, record_id)


def delete_bank_record(_body, record_id):
    with closing(connect()) as conn, conn:
        cur = conn.execute("DELETE FROM bank_records WHERE id = ?", (record_id,))
        if not cur.rowcount:
            raise ApiError(404, "找不到這筆紀錄")
    return {"ok": True}


# ---------------------------------------------------------------- handlers: 設定（幣別、收支類別）

def currency_row(row: sqlite3.Row) -> dict:
    return {"code": row["code"], "label": row["label"], "symbol": row["symbol"], "decimals": row["decimals"]}


def category_row(row: sqlite3.Row) -> dict:
    return {"id": row["id"], "name": row["name"], "group": row["grp"], "zone": row["zone"], "sign": row["sign"],
            "color": row["color"], "note": row["note"], "major_id": row["major_id"]}


def major_row(row: sqlite3.Row) -> dict:
    return {k: row[k] for k in ("id", "kind", "name", "rule", "note")}


def major_rank(conn, kind: str):
    """排序用：預設大項依固定順序在前，自訂大項依設定的順序在後。回傳 f(類別 row) → 排序鍵。"""
    keys = GROUP_KEYS if kind == "flow" else INVEST_GROUP_KEYS
    rank = {k: i for i, k in enumerate(keys)}
    custom = {r[0]: len(keys) + i for i, r in enumerate(conn.execute(
        "SELECT id FROM major_categories WHERE kind = ? ORDER BY sort, id", (kind,)))}
    return lambda r: (custom.get(r["major_id"], len(keys) + len(custom)) if r["major_id"] else rank.get(r["grp"], len(keys)),
                      r["sort"], r["id"])


def read_settings(conn) -> dict:
    """幣別依設定的順序；收支類別依收支大項類別（預設的收支、轉帳、於股市、於基金、借貸，再來是自訂的）再依設定的順序；
    投資帳戶依設定的順序；投資增減類別依投資增減大項類別再依設定的順序；majors＝自訂的大項類別；tags＝標籤。"""
    currencies = conn.execute("SELECT * FROM currencies ORDER BY sort, code").fetchall()
    categories = sorted(conn.execute("SELECT * FROM categories").fetchall(), key=major_rank(conn, "flow"))
    accounts = conn.execute("SELECT * FROM investment_accounts ORDER BY sort, id").fetchall()
    invest_categories = sorted(conn.execute("SELECT * FROM investment_categories").fetchall(), key=major_rank(conn, "invest"))
    links = invest_category_links(conn)
    majors = conn.execute("SELECT * FROM major_categories ORDER BY kind, sort, id").fetchall()
    return {"currencies": [currency_row(r) for r in currencies], "categories": [category_row(r) for r in categories],
            "invest_accounts": [invest_account_row(r) for r in accounts],
            "invest_categories": [invest_category_row(r, links) for r in invest_categories],
            "majors": [major_row(r) for r in majors], "tags": tags.Tagger(conn).tags}


def get_settings(_body):
    with closing(connect()) as conn:
        return read_settings(conn)


def default_settings() -> dict:
    """預設的收支大項類別、投資增減大項類別、幣別與收支類別（格式同 read_settings；匯出備份讀到舊資料庫時用）。"""
    return {
        "groups": CATEGORY_GROUP_INFO,
        "invest_groups": INVEST_GROUP_INFO,
        "target_kinds": TARGET_KINDS,
        "currencies": [{"code": c, "label": l, "symbol": s, "decimals": d} for c, l, s, d in DEFAULT_CURRENCIES],
        "categories": [{"id": i, "name": n, "group": g, "zone": z, "sign": s, "color": c, "note": t}
                       for i, (n, g, z, s, c, t) in enumerate(DEFAULT_CATEGORIES, start=1)],
    }


def parse_currency_fields(body) -> tuple:
    label = v_text(body.get("label"), "幣別名稱", required=True, max_len=10)
    symbol = v_text(body.get("symbol"), "符號", required=True, max_len=6)
    decimals = 2 if body.get("decimals") in (2, "2") else 0
    return label, symbol, decimals


def create_currency(body):
    body = require_body(body)
    code = v_text(body.get("code"), "代碼", required=True, max_len=3).upper()
    if not re.fullmatch(r"[A-Z]{3}", code):
        raise ApiError(400, "代碼請輸入 3 個英文字母，例如 EUR")
    label, symbol, decimals = parse_currency_fields(body)
    with closing(connect()) as conn, conn:
        if conn.execute("SELECT 1 FROM currencies WHERE code = ?", (code,)).fetchone():
            raise ApiError(400, f"已經有代碼 {code} 的幣別")
        if conn.execute("SELECT 1 FROM currencies WHERE label = ?", (label,)).fetchone():
            raise ApiError(400, f"已經有名為「{label}」的幣別")
        sort = conn.execute("SELECT COALESCE(MAX(sort), -1) + 1 FROM currencies").fetchone()[0]
        conn.execute("INSERT INTO currencies (code, label, symbol, decimals, sort) VALUES (?, ?, ?, ?, ?)",
                     (code, label, symbol, decimals, sort))
    return {"code": code, "label": label, "symbol": symbol, "decimals": decimals}


def update_currency(body, code):
    label, symbol, decimals = parse_currency_fields(require_body(body))
    with closing(connect()) as conn, conn:
        if not conn.execute("SELECT 1 FROM currencies WHERE code = ?", (code,)).fetchone():
            raise ApiError(404, "找不到這個幣別")
        if conn.execute("SELECT 1 FROM currencies WHERE label = ? AND code <> ?", (label, code)).fetchone():
            raise ApiError(400, f"已經有名為「{label}」的幣別")
        conn.execute("UPDATE currencies SET label = ?, symbol = ?, decimals = ? WHERE code = ?", (label, symbol, decimals, code))
    return {"code": code, "label": label, "symbol": symbol, "decimals": decimals}


def delete_currency(_body, code):
    with closing(connect()) as conn, conn:
        row = conn.execute("SELECT label FROM currencies WHERE code = ?", (code,)).fetchone()
        if not row:
            raise ApiError(404, "找不到這個幣別")
        if code == BASE_CURRENCY:
            raise ApiError(400, f"{row['label']}是預設幣別，不能刪除")
        count = lambda table: conn.execute(f"SELECT COUNT(*) FROM {table} WHERE currency = ?", (code,)).fetchone()[0]  # noqa: E731
        used = "、".join(f"{n} {unit}" for n, unit in (
            (count("banks"), "個銀行帳戶"), (count("investment_targets"), "個投資標的")) if n)
        if used:
            raise ApiError(400, f"還有 {used}使用{row['label']}，不能刪除")
        conn.execute("DELETE FROM currencies WHERE code = ?", (code,))
    return {"ok": True}


def order_currencies(body):
    codes = require_body(body).get("codes")
    with closing(connect()) as conn, conn:
        existing = {r[0] for r in conn.execute("SELECT code FROM currencies")}
        if not isinstance(codes, list) or len(codes) != len(existing) or set(codes) != existing:
            raise ApiError(400, "幣別清單已變動，請重新整理頁面再試")
        conn.executemany("UPDATE currencies SET sort = ? WHERE code = ?", [(i, c) for i, c in enumerate(codes)])
    return {"ok": True}


def pick_color(conn, exclude_id: int | None = None) -> str:
    """新的收支組類別用目前最少用到的顏色（於股市金額、於基金金額固定用 c4、c7）。"""
    used = {"c4": 1, "c7": 1}
    for (color,) in conn.execute("SELECT color FROM categories WHERE grp = 'general' AND id IS NOT ?", (exclude_id,)):
        used[color] = used.get(color, 0) + 1
    return min(PALETTE, key=lambda c: (used.get(c, 0), PALETTE.index(c)))


def parse_category(body) -> dict:
    body = require_body(body)
    name = v_text(body.get("name"), "類別名稱", required=True, max_len=20)
    grp = body.get("group")
    if grp not in GROUP_KEYS:
        raise ApiError(400, "請選擇收支大項類別")
    sign = body.get("sign")
    if isinstance(sign, bool) or sign not in (1, -1, 0):
        raise ApiError(400, "正負號必須是「＋ 收」、「－ 支」或「不限定」")
    general = grp == "general"
    loan = grp == "loan"
    zone = body.get("zone") if general or loan else None
    if general and zone not in ZONES:
        raise ApiError(400, "請選擇卡片分區（收入、支出或其他）")
    if loan and zone not in LOAN_SIDES:
        raise ApiError(400, "請選擇借貸項目（向別人借入或借出給別人）")
    color = body.get("color") if general and body.get("color") in PALETTE else None
    note = v_text(body.get("note"), "說明", required=False, max_len=100)
    return {"name": name, "grp": grp, "zone": zone, "sign": int(sign), "color": color, "note": note}


def resolve_major(conn, kind: str, value) -> tuple[str | None, int | None]:
    """表單的大項類別：預設大項的代碼（例如 general）或自訂大項的「m編號」→ (計算方式, 自訂大項 id 或 None)。
    不認得時回傳 (None, None)，交給後面的檢查回報。"""
    keys = GROUP_KEYS if kind == "flow" else INVEST_GROUP_KEYS
    if value in keys:
        return value, None
    m = re.fullmatch(r"m(\d+)", str(value or ""))
    if m:
        row = conn.execute("SELECT id, rule FROM major_categories WHERE id = ? AND kind = ?", (int(m.group(1)), kind)).fetchone()
        if not row:
            raise ApiError(400, "找不到選擇的大項類別，請重新選擇（可能已在「設定」頁刪除）")
        return row["rule"], row["id"]
    return None, None


def next_sort(conn, table: str, grp: str, major_id) -> int:
    """同一個大項（預設大項看 grp、自訂大項看 major_id）的最後。"""
    if major_id:
        sql, args = f"SELECT COALESCE(MAX(sort), -1) + 1 FROM {table} WHERE major_id = ?", (major_id,)
    else:
        sql, args = f"SELECT COALESCE(MAX(sort), -1) + 1 FROM {table} WHERE grp = ? AND major_id IS NULL", (grp,)
    return conn.execute(sql, args).fetchone()[0]


def create_category(body):
    with closing(connect()) as conn, conn:
        rule, major_id = resolve_major(conn, "flow", require_body(body).get("group"))
        c = parse_category({**body, "group": rule})
        if conn.execute("SELECT 1 FROM categories WHERE name = ?", (c["name"],)).fetchone():
            raise ApiError(400, f"已經有名為「{c['name']}」的收支類別")
        if c["grp"] == "general" and not c["color"]:
            c["color"] = pick_color(conn)
        sort = next_sort(conn, "categories", c["grp"], major_id)
        cur = conn.execute(
            "INSERT INTO categories (name, grp, zone, sign, color, note, sort, major_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (c["name"], c["grp"], c["zone"], c["sign"], c["color"], c["note"], sort, major_id))
        return category_row(conn.execute("SELECT * FROM categories WHERE id = ?", (cur.lastrowid,)).fetchone())


def update_category(body, category_id):
    """改名時，已記的紀錄一起改成新名稱；換大項類別時排到新大項的最後。"""
    with closing(connect()) as conn, conn:
        rule, major_id = resolve_major(conn, "flow", require_body(body).get("group"))
        c = parse_category({**body, "group": rule})
        old = conn.execute("SELECT * FROM categories WHERE id = ?", (category_id,)).fetchone()
        if not old:
            raise ApiError(404, "找不到這個收支類別")
        if conn.execute("SELECT 1 FROM categories WHERE name = ? AND id <> ?", (c["name"], category_id)).fetchone():
            raise ApiError(400, f"已經有名為「{c['name']}」的收支類別")
        if c["grp"] == "general" and not c["color"]:
            c["color"] = old["color"] if old["color"] in PALETTE else pick_color(conn, category_id)
        if c["sign"] != old["sign"] and c["sign"] in SIGN_WORD:  # 改成固定正負號時，既有紀錄必須都符合
            against = conn.execute("SELECT COUNT(*) FROM bank_records WHERE category = ? AND amount * ? < 0",
                                   (old["name"], c["sign"])).fetchone()[0]
            if against:
                raise ApiError(400, f"「{old['name']}」有 {against} 筆紀錄是{SIGN_WORD[-c['sign']]}，不能固定成"
                                    f"{SIGN_WORD[c['sign']]}；請先修改這些紀錄，或選「不限定」")
        sort = old["sort"]
        if (c["grp"], major_id) != (old["grp"], old["major_id"]):
            sort = next_sort(conn, "categories", c["grp"], major_id)
        conn.execute("UPDATE categories SET name = ?, grp = ?, zone = ?, sign = ?, color = ?, note = ?, sort = ?, major_id = ?"
                     " WHERE id = ?", (c["name"], c["grp"], c["zone"], c["sign"], c["color"], c["note"], sort, major_id, category_id))
        renamed = 0
        if c["name"] != old["name"]:
            with changes.muted(conn):  # 逐筆改名不記，只在這次的異動上記筆數
                renamed = conn.execute("UPDATE bank_records SET category = ? WHERE category = ?", (c["name"], old["name"])).rowcount
            changes.note_renamed(conn, category_id, renamed)
        row = category_row(conn.execute("SELECT * FROM categories WHERE id = ?", (category_id,)).fetchone())
    return {**row, "renamed": renamed}


def delete_category(_body, category_id):
    with closing(connect()) as conn, conn:
        row = conn.execute("SELECT name FROM categories WHERE id = ?", (category_id,)).fetchone()
        if not row:
            raise ApiError(404, "找不到這個收支類別")
        count = conn.execute("SELECT COUNT(*) FROM bank_records WHERE category = ?", (row["name"],)).fetchone()[0]
        if count:
            raise ApiError(400, f"「{row['name']}」還有 {count} 筆紀錄，不能刪除；可以改名，或先把這些紀錄改成其他類別")
        conn.execute("DELETE FROM categories WHERE id = ?", (category_id,))
    return {"ok": True}


def order_categories(body):
    ids = require_body(body).get("ids")
    with closing(connect()) as conn, conn:
        existing = {r[0] for r in conn.execute("SELECT id FROM categories")}
        if not isinstance(ids, list) or len(ids) != len(existing) or set(ids) != existing:
            raise ApiError(400, "收支類別清單已變動，請重新整理頁面再試")
        conn.executemany("UPDATE categories SET sort = ? WHERE id = ?", [(i, c) for i, c in enumerate(ids)])
    return {"ok": True}


# ---------------------------------------------------------------- handlers: 標籤（設定頁「標籤管理」；規則見 tags.py）

def parse_tag(body) -> dict:
    """{name, keywords（陣列，或用「、」分開的文字）, note}；keywords 整理成一行一個。"""
    body = require_body(body)
    name = v_text(body.get("name"), "標籤名稱", required=True, max_len=20)
    if re.search(tags.SEPARATORS, name):  # 匯出的 Excel 用「、」把一筆紀錄的多個標籤隔開
        raise ApiError(400, "標籤名稱不能有「、」「,」「;」")
    if name == tags.NO_TAG:
        raise ApiError(400, f"「{name}」是匯出、匯入用的字，請換一個名稱")
    keywords = tags.split_list(body.get("keywords"))
    if any(len(k) > 50 for k in keywords):
        raise ApiError(400, "每個關鍵字最多 50 個字")
    if len(keywords) > 100:
        raise ApiError(400, "一個標籤最多 100 個關鍵字")
    return {"name": name, "keywords": "\n".join(keywords),
            "note": v_text(body.get("note"), "說明", required=False, max_len=100)}


def get_tag(conn, tag_id: int) -> dict:
    return next(t for t in tags.Tagger(conn, 0).tags if t["id"] == tag_id)


def ensure_new_tag_name(conn, name: str, exclude_id: int | None = None) -> None:
    """不能同名（不分大小寫、全形半形）。"""
    for tag_id, other in conn.execute("SELECT id, name FROM tags"):
        if tag_id != exclude_id and tags.fold(other) == tags.fold(name):
            raise ApiError(400, f"已經有名為「{other}」的標籤")


def insert_tag(conn, t: dict) -> int:
    ensure_new_tag_name(conn, t["name"])
    sort = conn.execute("SELECT COALESCE(MAX(sort), -1) + 1 FROM tags").fetchone()[0]
    return conn.execute("INSERT INTO tags (name, keywords, note, sort) VALUES (?, ?, ?, ?)",
                        (t["name"], t["keywords"], t["note"], sort)).lastrowid


def create_tag(body):
    t = parse_tag(body)
    with closing(connect()) as conn, conn:
        return get_tag(conn, insert_tag(conn, t))


def update_tag(body, tag_id):
    t = parse_tag(body)
    with closing(connect()) as conn, conn:
        if not conn.execute("SELECT 1 FROM tags WHERE id = ?", (tag_id,)).fetchone():
            raise ApiError(404, "找不到這個標籤")
        ensure_new_tag_name(conn, t["name"], tag_id)
        conn.execute("UPDATE tags SET name = ?, keywords = ?, note = ? WHERE id = ?", (t["name"], t["keywords"], t["note"], tag_id))
        return get_tag(conn, tag_id)


def delete_tag(_body, tag_id):
    """金流紀錄不受影響，只是不再有這個標籤（個別調整一起刪掉）。"""
    with closing(connect()) as conn, conn:
        if not conn.execute("DELETE FROM tags WHERE id = ?", (tag_id,)).rowcount:
            raise ApiError(404, "找不到這個標籤")
    return {"ok": True}


def order_tags(body):
    return order_rows("tags", require_body(body).get("ids"), "標籤")


# ---------------------------------------------------------------- handlers: 自訂的大項類別（設定頁「收支大項類別」「投資增減大項類別」）
# 預設大項（程式裡的類別組）固定；自訂大項要選計算方式（套用哪一個預設大項的規則）。底下有類別時不能刪除、不能換計算方式。

MAJOR_KINDS = {"flow": ("收支大項類別", CATEGORY_GROUP_INFO, "categories"),
               "invest": ("投資增減大項類別", tuple((k, label) for k, label, _ in INVEST_GROUP_INFO), "investment_categories")}


def parse_major(body, kind: str) -> dict:
    label, info, _ = MAJOR_KINDS[kind]
    name = v_text(body.get("name"), "大項類別名稱", required=True, max_len=20)
    builtin = {x for pair in info for x in pair}
    if name in builtin:
        raise ApiError(400, f"「{name}」是預設的{label}，請換一個名稱")
    rule = body.get("rule")
    if rule not in {k for k, _ in info}:
        raise ApiError(400, "請選擇計算方式（要套用哪一個預設大項的規則）")
    return {"name": name, "rule": rule, "note": v_text(body.get("note"), "說明", required=False, max_len=100)}


def major_used(conn, major_id: int, kind: str) -> int:
    return conn.execute(f"SELECT COUNT(*) FROM {MAJOR_KINDS[kind][2]} WHERE major_id = ?", (major_id,)).fetchone()[0]


def create_major(body):
    body = require_body(body)
    kind = body.get("kind")
    if kind not in MAJOR_KINDS:
        raise ApiError(400, "大項類別的種類不正確")
    m = parse_major(body, kind)
    with closing(connect()) as conn, conn:
        if conn.execute("SELECT 1 FROM major_categories WHERE kind = ? AND name = ?", (kind, m["name"])).fetchone():
            raise ApiError(400, f"已經有名為「{m['name']}」的{MAJOR_KINDS[kind][0]}")
        sort = conn.execute("SELECT COALESCE(MAX(sort), -1) + 1 FROM major_categories WHERE kind = ?", (kind,)).fetchone()[0]
        cur = conn.execute("INSERT INTO major_categories (kind, name, rule, note, sort) VALUES (?, ?, ?, ?, ?)",
                           (kind, m["name"], m["rule"], m["note"], sort))
        return major_row(conn.execute("SELECT * FROM major_categories WHERE id = ?", (cur.lastrowid,)).fetchone())


def update_major(body, major_id):
    """可以改名、改說明；底下還有類別時不能換計算方式（類別的卡片分區、正負號是照計算方式設的）。"""
    with closing(connect()) as conn, conn:
        old = conn.execute("SELECT * FROM major_categories WHERE id = ?", (major_id,)).fetchone()
        if not old:
            raise ApiError(404, "找不到這個大項類別")
        kind = old["kind"]
        m = parse_major(require_body(body), kind)
        if conn.execute("SELECT 1 FROM major_categories WHERE kind = ? AND name = ? AND id <> ?",
                        (kind, m["name"], major_id)).fetchone():
            raise ApiError(400, f"已經有名為「{m['name']}」的{MAJOR_KINDS[kind][0]}")
        used = major_used(conn, major_id, kind)
        if m["rule"] != old["rule"] and used:
            raise ApiError(400, f"「{old['name']}」底下還有 {used} 個類別，不能換計算方式；"
                                "請先把這些類別換到其他大項，或新增一個大項類別")
        conn.execute("UPDATE major_categories SET name = ?, rule = ?, note = ? WHERE id = ?",
                     (m["name"], m["rule"], m["note"], major_id))
        return major_row(conn.execute("SELECT * FROM major_categories WHERE id = ?", (major_id,)).fetchone())


def delete_major(_body, major_id):
    with closing(connect()) as conn, conn:
        row = conn.execute("SELECT * FROM major_categories WHERE id = ?", (major_id,)).fetchone()
        if not row:
            raise ApiError(404, "找不到這個大項類別")
        used = major_used(conn, major_id, row["kind"])
        if used:
            raise ApiError(400, f"「{row['name']}」底下還有 {used} 個類別，不能刪除；請先把這些類別換到其他大項")
        conn.execute("DELETE FROM major_categories WHERE id = ?", (major_id,))
    return {"ok": True}


def order_majors(body):
    """↑ ↓：ids 是同一種（kind）全部自訂大項類別的新順序。"""
    body = require_body(body)
    kind, ids = body.get("kind"), body.get("ids")
    with closing(connect()) as conn, conn:
        existing = {r[0] for r in conn.execute("SELECT id FROM major_categories WHERE kind = ?", (kind,))}
        if not isinstance(ids, list) or len(ids) != len(existing) or set(ids) != existing:
            raise ApiError(400, "大項類別清單已變動，請重新整理頁面再試")
        conn.executemany("UPDATE major_categories SET sort = ? WHERE id = ?", [(i, x) for i, x in enumerate(ids)])
    return {"ok": True}


# ---------------------------------------------------------------- handlers: 投資標的（設定頁「投資標的管理」）

def target_row(row: sqlite3.Row) -> dict:
    return {k: row[k] for k in ("id", "name", "code", "kind", "currency", "note")}


def list_targets(_body):
    with closing(connect()) as conn:
        rows = conn.execute("SELECT * FROM investment_targets ORDER BY name").fetchall()
    return [target_row(r) for r in rows]


def parse_target(conn, body) -> dict:
    body = require_body(body)
    kind = body.get("kind") or "stock"
    if kind not in TARGET_KIND_KEYS:
        raise ApiError(400, "請選擇類型")
    return {
        "name": v_text(body.get("name"), "投資標的名稱", required=True, max_len=50),
        "code": v_text(body.get("code"), "代號", required=False, max_len=20).upper(),
        "kind": kind,
        "currency": v_currency(conn, body.get("currency"), BASE_CURRENCY),
        "note": v_text(body.get("note"), "說明", required=False, max_len=100),
    }


def create_target(body):
    with closing(connect()) as conn, conn:
        t = parse_target(conn, body)
        if conn.execute("SELECT 1 FROM investment_targets WHERE name = ?", (t["name"],)).fetchone():
            raise ApiError(400, f"已經有名為「{t['name']}」的投資標的")
        cur = conn.execute("INSERT INTO investment_targets (name, code, kind, currency, note) VALUES (?, ?, ?, ?, ?)",
                           (t["name"], t["code"], t["kind"], t["currency"], t["note"]))
        return target_row(conn.execute("SELECT * FROM investment_targets WHERE id = ?", (cur.lastrowid,)).fetchone())


def update_target(body, target_id):
    """投資紀錄存的是 id，改名後直接顯示新名稱。"""
    with closing(connect()) as conn, conn:
        t = parse_target(conn, body)
        old = conn.execute("SELECT name FROM investment_targets WHERE id = ?", (target_id,)).fetchone()
        if not old:
            raise ApiError(404, "找不到這個投資標的")
        if conn.execute("SELECT 1 FROM investment_targets WHERE name = ? AND id <> ?", (t["name"], target_id)).fetchone():
            raise ApiError(400, f"已經有名為「{t['name']}」的投資標的")
        conn.execute("UPDATE investment_targets SET name = ?, code = ?, kind = ?, currency = ?, note = ? WHERE id = ?",
                     (t["name"], t["code"], t["kind"], t["currency"], t["note"], target_id))
        return target_row(conn.execute("SELECT * FROM investment_targets WHERE id = ?", (target_id,)).fetchone())


def delete_target(_body, target_id):
    with closing(connect()) as conn, conn:
        row = conn.execute("SELECT name FROM investment_targets WHERE id = ?", (target_id,)).fetchone()
        if not row:
            raise ApiError(404, "找不到這個投資標的")
        used = conn.execute("SELECT COUNT(*) FROM investment_records WHERE target_id = ?", (target_id,)).fetchone()[0]
        if used:
            raise ApiError(400, f"「{row['name']}」還有 {used} 筆投資紀錄，不能刪除；可以改名")
        conn.execute("DELETE FROM investment_targets WHERE id = ?", (target_id,))
    return {"ok": True}


# ---------------------------------------------------------------- handlers: 投資帳戶、投資增減類別（設定頁「投資」區）
# 投資紀錄存的是 id，改名不必連動；有投資紀錄用到的不能刪除。

def order_rows(table: str, ids, label: str) -> dict:
    """依 ids 的順序寫入 sort；ids 必須剛好是表裡全部的 id。"""
    with closing(connect()) as conn, conn:
        existing = {r[0] for r in conn.execute(f"SELECT id FROM {table}")}
        if not isinstance(ids, list) or len(ids) != len(existing) or set(ids) != existing:
            raise ApiError(400, f"{label}清單已變動，請重新整理頁面再試")
        conn.executemany(f"UPDATE {table} SET sort = ? WHERE id = ?", [(i, x) for i, x in enumerate(ids)])
    return {"ok": True}


def invest_account_row(row: sqlite3.Row) -> dict:
    return {k: row[k] for k in ("id", "name", "bank_id", "note")}


def v_invest_bank(conn, value) -> int:
    """投資帳戶的銀行帳戶：必填，要是「銀行帳戶種類管理」裡的帳戶。"""
    if isinstance(value, bool) or not str(value).strip().isdigit():
        raise ApiError(400, "請選擇銀行帳戶")
    bank_id = int(value)
    ensure_bank(conn, bank_id)
    return bank_id


def parse_invest_account(conn, body) -> dict:
    body = require_body(body)
    return {
        "name": v_text(body.get("name"), "投資帳戶名稱", required=True, max_len=50),
        "bank_id": v_invest_bank(conn, body.get("bank_id")),
        "note": v_text(body.get("note"), "說明", required=False, max_len=100),
    }


def create_invest_account(body):
    with closing(connect()) as conn, conn:
        a = parse_invest_account(conn, body)
        if conn.execute("SELECT 1 FROM investment_accounts WHERE name = ?", (a["name"],)).fetchone():
            raise ApiError(400, f"已經有名為「{a['name']}」的投資帳戶")
        sort = conn.execute("SELECT COALESCE(MAX(sort), -1) + 1 FROM investment_accounts").fetchone()[0]
        cur = conn.execute("INSERT INTO investment_accounts (name, bank_id, note, sort) VALUES (?, ?, ?, ?)",
                           (a["name"], a["bank_id"], a["note"], sort))
        return invest_account_row(conn.execute("SELECT * FROM investment_accounts WHERE id = ?", (cur.lastrowid,)).fetchone())


def update_invest_account(body, account_id):
    with closing(connect()) as conn, conn:
        a = parse_invest_account(conn, body)
        if not conn.execute("SELECT 1 FROM investment_accounts WHERE id = ?", (account_id,)).fetchone():
            raise ApiError(404, "找不到這個投資帳戶")
        if conn.execute("SELECT 1 FROM investment_accounts WHERE name = ? AND id <> ?", (a["name"], account_id)).fetchone():
            raise ApiError(400, f"已經有名為「{a['name']}」的投資帳戶")
        conn.execute("UPDATE investment_accounts SET name = ?, bank_id = ?, note = ? WHERE id = ?",
                     (a["name"], a["bank_id"], a["note"], account_id))
        return invest_account_row(conn.execute("SELECT * FROM investment_accounts WHERE id = ?", (account_id,)).fetchone())


def delete_invest_account(_body, account_id):
    with closing(connect()) as conn, conn:
        used = conn.execute("SELECT COUNT(*) FROM investment_records WHERE account_id = ?", (account_id,)).fetchone()[0]
        if used:
            raise ApiError(400, f"這個投資帳戶還有 {used} 筆投資紀錄，不能刪除；可以改名")
        if not conn.execute("DELETE FROM investment_accounts WHERE id = ?", (account_id,)).rowcount:
            raise ApiError(404, "找不到這個投資帳戶")
    return {"ok": True}


def order_invest_accounts(body):
    return order_rows("investment_accounts", require_body(body).get("ids"), "投資帳戶")


def invest_category_links(conn, category_id: int | None = None) -> dict:
    """投資增減類別 id → 對應的收支類別 id（「對應的金流紀錄」；只算「於股市」「於基金」組，依收支類別的順序）。"""
    links: dict = {}
    for icat, cat in conn.execute(
            "SELECT l.invest_category_id, l.category_id FROM investment_category_links l"
            " JOIN categories c ON c.id = l.category_id"
            " WHERE c.grp IN ('stock', 'fund') AND (? IS NULL OR l.invest_category_id = ?)"
            " ORDER BY CASE c.grp WHEN 'stock' THEN 0 ELSE 1 END, c.sort, c.id", (category_id, category_id)):
        links.setdefault(icat, []).append(cat)
    return links


def invest_category_row(row: sqlite3.Row, links: dict) -> dict:
    return {**{k: row[k] for k in ("id", "name", "sign", "note")}, "group": row["grp"], "major_id": row["major_id"],
            "cash_category_ids": links.get(row["id"], [])}


def get_invest_category(conn, category_id: int) -> dict:
    row = conn.execute("SELECT * FROM investment_categories WHERE id = ?", (category_id,)).fetchone()
    return invest_category_row(row, invest_category_links(conn, category_id))


def v_id_list(value, label: str) -> list[int]:
    """id 清單（去掉重複、保留順序）；沒給是空清單。"""
    if value is None or value == "":
        return []
    if not isinstance(value, list) or any(isinstance(x, bool) or not str(x).strip().isdigit() for x in value):
        raise ApiError(400, f"{label}的格式不正確，請重新整理頁面再試")
    return list(dict.fromkeys(int(x) for x in value))


def save_invest_category_links(conn, category_id: int, value) -> None:
    """「對應的金流紀錄」：只能選「於股市」「於基金」組的收支類別；整份換掉。"""
    ids = v_id_list(value, "對應的金流紀錄")
    if ids:
        ok = {r[0] for r in conn.execute(
            f"SELECT id FROM categories WHERE grp IN ('stock', 'fund') AND id IN ({','.join('?' * len(ids))})", ids)}
        if len(ok) != len(ids):
            raise ApiError(400, "對應的金流紀錄只能選「於股市」「於基金」的收支類別，請重新選擇（可能已在「設定」頁刪除或換組）")
    before = {r[0] for r in conn.execute(
        "SELECT category_id FROM investment_category_links WHERE invest_category_id = ?", (category_id,))}
    conn.executemany("DELETE FROM investment_category_links WHERE invest_category_id = ? AND category_id = ?",
                     [(category_id, c) for c in before - set(ids)])
    conn.executemany("INSERT INTO investment_category_links (invest_category_id, category_id) VALUES (?, ?)",
                     [(category_id, c) for c in ids if c not in before])


def parse_invest_category(body) -> dict:
    """大項類別必選；增倉、減倉、做空增倉、做空減倉的正負號跟著大項類別，其他增減才看 sign。"""
    body = require_body(body)
    grp = body.get("group")
    if grp not in INVEST_GROUP_KEYS:
        raise ApiError(400, "請選擇投資增減大項類別")
    sign = INVEST_GROUP_SIGN[grp] or body.get("sign")
    if isinstance(sign, bool) or sign not in (1, -1, 0):
        raise ApiError(400, "正負號必須是「＋ 增」、「－ 減」或「不限定」")
    return {
        "name": v_text(body.get("name"), "類別名稱", required=True, max_len=20),
        "grp": grp,
        "sign": int(sign),
        "note": v_text(body.get("note"), "說明", required=False, max_len=100),
    }


def create_invest_category(body):
    with closing(connect()) as conn, conn:
        rule, major_id = resolve_major(conn, "invest", require_body(body).get("group"))
        c = parse_invest_category({**body, "group": rule})
        if conn.execute("SELECT 1 FROM investment_categories WHERE name = ?", (c["name"],)).fetchone():
            raise ApiError(400, f"已經有名為「{c['name']}」的投資增減類別")
        sort = next_sort(conn, "investment_categories", c["grp"], major_id)
        cur = conn.execute("INSERT INTO investment_categories (name, grp, sign, note, sort, major_id) VALUES (?, ?, ?, ?, ?, ?)",
                           (c["name"], c["grp"], c["sign"], c["note"], sort, major_id))
        save_invest_category_links(conn, cur.lastrowid, body.get("cash_category_ids"))
        return get_invest_category(conn, cur.lastrowid)


def update_invest_category(body, category_id):
    """換大項類別時排到新大項的最後；改成固定正負號時，既有紀錄必須都符合。"""
    with closing(connect()) as conn, conn:
        rule, major_id = resolve_major(conn, "invest", require_body(body).get("group"))
        c = parse_invest_category({**body, "group": rule})
        old = conn.execute("SELECT * FROM investment_categories WHERE id = ?", (category_id,)).fetchone()
        if not old:
            raise ApiError(404, "找不到這個投資增減類別")
        if conn.execute("SELECT 1 FROM investment_categories WHERE name = ? AND id <> ?", (c["name"], category_id)).fetchone():
            raise ApiError(400, f"已經有名為「{c['name']}」的投資增減類別")
        if c["sign"] != old["sign"] and c["sign"] in INVEST_SIGN_WORD:
            against = conn.execute("SELECT COUNT(*) FROM investment_records WHERE category_id = ? AND quantity * ? < 0",
                                   (category_id, c["sign"])).fetchone()[0]
            if against:
                raise ApiError(400, f"「{old['name']}」有 {against} 筆紀錄是{INVEST_SIGN_WORD[-c['sign']]}，不能改成"
                                    f"{INVEST_SIGN_WORD[c['sign']]}的大項類別或正負號；請先修改這些紀錄")
        sort = old["sort"]
        if (c["grp"], major_id) != (old["grp"], old["major_id"]):
            sort = next_sort(conn, "investment_categories", c["grp"], major_id)
        conn.execute("UPDATE investment_categories SET name = ?, grp = ?, sign = ?, note = ?, sort = ?, major_id = ? WHERE id = ?",
                     (c["name"], c["grp"], c["sign"], c["note"], sort, major_id, category_id))
        if "cash_category_ids" in body:  # 沒給就不動（舊版網頁）
            save_invest_category_links(conn, category_id, body["cash_category_ids"])
        return get_invest_category(conn, category_id)


def delete_invest_category(_body, category_id):
    with closing(connect()) as conn, conn:
        used = conn.execute("SELECT COUNT(*) FROM investment_records WHERE category_id = ?", (category_id,)).fetchone()[0]
        if used:
            raise ApiError(400, f"這個投資增減類別還有 {used} 筆投資紀錄，不能刪除；可以改名")
        if not conn.execute("DELETE FROM investment_categories WHERE id = ?", (category_id,)).rowcount:
            raise ApiError(404, "找不到這個投資增減類別")
    return {"ok": True}


def order_invest_categories(body):
    return order_rows("investment_categories", require_body(body).get("ids"), "投資增減類別")


# ---------------------------------------------------------------- handlers: 投資紀錄（「投資管理」頁）

INVEST_RECORD_SELECT = """
SELECT r.id, r.date, r.description, r.quantity, r.account_id, r.category_id, r.target_id,
       a.name AS account, c.name AS category, t.name AS target, t.code AS target_code, t.kind AS target_kind,
       t.currency
FROM investment_records r
JOIN investment_accounts a ON a.id = r.account_id
JOIN investment_categories c ON c.id = r.category_id
JOIN investment_targets t ON t.id = r.target_id
"""
INVEST_RECORD_FIELDS = ("id", "date", "description", "quantity", "account_id", "category_id", "target_id",
                        "account", "category", "target", "target_code", "target_kind", "currency")
INVEST_SIGN_WORD = {1: "增加（＋）", -1: "減少（－）"}


def invest_record_links(conn, record_id: int | None = None) -> dict:
    """投資紀錄 id → 對應的金流紀錄 id（依金流紀錄的日期）。"""
    links: dict = {}
    for rec, bank_record in conn.execute(
            "SELECT l.record_id, l.bank_record_id FROM investment_record_links l"
            " JOIN bank_records b ON b.id = l.bank_record_id WHERE ? IS NULL OR l.record_id = ?"
            " ORDER BY b.date, b.id", (record_id, record_id)):
        links.setdefault(rec, []).append(bank_record)
    return links


def invest_record_row(row: sqlite3.Row, links: dict) -> dict:
    return {**{k: row[k] for k in INVEST_RECORD_FIELDS}, "cash_ids": links.get(row["id"], [])}


def save_invest_record_links(conn, record_id: int, category_id: int, value) -> None:
    """對應的金流紀錄（整份換掉）：要存在、沒有被其他投資紀錄選過；新選的要是這個投資增減類別
    「對應的金流紀錄」設定裡的收支類別（之前選好的，設定改了也保留）。"""
    ids = v_id_list(value, "對應的金流紀錄")
    before = {r[0] for r in conn.execute(
        "SELECT bank_record_id FROM investment_record_links WHERE record_id = ?", (record_id,))}
    if ids:
        marks = ",".join("?" * len(ids))
        found = {r["id"]: r for r in conn.execute(
            f"SELECT id, date, category, description FROM bank_records WHERE id IN ({marks})", ids)}
        if len(found) != len(ids):
            raise ApiError(400, "找不到選擇的金流紀錄（可能已在「金流紀錄」刪除），請重新選擇")
        taken = conn.execute(
            f"SELECT COUNT(*) FROM investment_record_links WHERE bank_record_id IN ({marks}) AND record_id <> ?",
            (*ids, record_id)).fetchone()[0]
        if taken:
            raise ApiError(400, f"有 {taken} 筆選擇的金流紀錄已經對應到其他投資紀錄，請重新選擇")
        allowed = {r[0] for r in conn.execute(
            "SELECT c.name FROM investment_category_links l JOIN categories c ON c.id = l.category_id"
            " WHERE l.invest_category_id = ?", (category_id,))}
        bad = [found[i] for i in ids if i not in before and found[i]["category"] not in allowed]
        if bad:
            cat = conn.execute("SELECT name FROM investment_categories WHERE id = ?", (category_id,)).fetchone()["name"]
            raise ApiError(400, f"{bad[0]['date']}「{bad[0]['description'] or bad[0]['category']}」是「{bad[0]['category']}」，"
                                f"不在「{cat}」對應的金流紀錄裡（可在「設定」頁的投資增減類別設定）")
    # 只動有變的，異動紀錄才不會多出沒改的對應
    conn.executemany("DELETE FROM investment_record_links WHERE record_id = ? AND bank_record_id = ?",
                     [(record_id, b) for b in before - set(ids)])
    conn.executemany("INSERT INTO investment_record_links (record_id, bank_record_id) VALUES (?, ?)",
                     [(record_id, b) for b in ids if b not in before])


def parse_invest_record(conn, body) -> tuple:
    """投資帳戶、投資增減類別、投資標的都要存在；類別有固定正負號（＋ 增／－ 減）就檢查數量方向。"""
    body = require_body(body)
    day = v_date(body.get("date"))
    quantity = v_number(body.get("quantity"), "增減數量")
    ids = {}
    for key, table, label in (("account_id", "investment_accounts", "投資帳戶"),
                              ("category_id", "investment_categories", "投資增減類別"),
                              ("target_id", "investment_targets", "投資標的")):
        value = body.get(key)
        if isinstance(value, bool) or not str(value).strip().isdigit():
            raise ApiError(400, f"請選擇{label}")
        ids[key] = int(value)
        if not conn.execute(f"SELECT 1 FROM {table} WHERE id = ?", (ids[key],)).fetchone():
            raise ApiError(400, f"找不到選擇的{label}，請重新選擇（可能已在「設定」頁刪除）")
    cat = conn.execute("SELECT name, sign FROM investment_categories WHERE id = ?", (ids["category_id"],)).fetchone()
    if cat["sign"] in INVEST_SIGN_WORD and quantity * cat["sign"] < 0:
        raise ApiError(400, f"「{cat['name']}」固定是{INVEST_SIGN_WORD[cat['sign']]}，數量不能是{INVEST_SIGN_WORD[-cat['sign']]}")
    description = v_text(body.get("description"), "明細內容", required=False, max_len=200)
    return (day, ids["account_id"], ids["category_id"], ids["target_id"], description, quantity)


def list_invest_records(_body):
    with closing(connect()) as conn:
        rows = conn.execute(INVEST_RECORD_SELECT + " ORDER BY r.date DESC, r.id DESC").fetchall()
        links = invest_record_links(conn)
    return [invest_record_row(r, links) for r in rows]


def get_invest_record(conn, record_id: int) -> dict:
    row = conn.execute(INVEST_RECORD_SELECT + " WHERE r.id = ?", (record_id,)).fetchone()
    if not row:
        raise ApiError(404, "找不到這筆投資紀錄")
    return invest_record_row(row, invest_record_links(conn, record_id))


def create_invest_record(body):
    with closing(connect()) as conn, conn:
        values = parse_invest_record(conn, body)
        cur = conn.execute(
            "INSERT INTO investment_records (date, account_id, category_id, target_id, description, quantity)"
            " VALUES (?, ?, ?, ?, ?, ?)", values)
        save_invest_record_links(conn, cur.lastrowid, values[2], require_body(body).get("cash_ids"))
        return get_invest_record(conn, cur.lastrowid)


def update_invest_record(body, record_id):
    with closing(connect()) as conn, conn:
        values = parse_invest_record(conn, body)
        cur = conn.execute(
            "UPDATE investment_records SET date = ?, account_id = ?, category_id = ?, target_id = ?, description = ?,"
            " quantity = ?, updated_at = datetime('now', 'localtime') WHERE id = ?", (*values, record_id))
        if not cur.rowcount:
            raise ApiError(404, "找不到這筆投資紀錄")
        if "cash_ids" in body:  # 沒給就不動（舊版網頁）
            save_invest_record_links(conn, record_id, values[2], body["cash_ids"])
        return get_invest_record(conn, record_id)


def delete_invest_record(_body, record_id):
    with closing(connect()) as conn, conn:
        if not conn.execute("DELETE FROM investment_records WHERE id = ?", (record_id,)).rowcount:
            raise ApiError(404, "找不到這筆投資紀錄")
    return {"ok": True}


# ---------------------------------------------------------------- handlers: 匯出備份（金流紀錄＋投資管理）

def default_export_dir() -> Path:
    return DB_PATH.parent / "exports"


def export_location(_body):
    """匯出備份區塊顯示的預設位置。"""
    return {"default": str(default_export_dir())}


_picker_lock = threading.Lock()


def pick_folder(body):
    """在這台電腦上開出 Windows 的「選擇資料夾」視窗（tkinter），回傳選到的資料夾；按取消時 path 為 null。
    伺服器只接受本機請求，所以視窗會開在使用者自己的螢幕上。"""
    initial = body.get("initial") if isinstance(body, dict) else None
    start = Path(initial) if isinstance(initial, str) and initial.strip() and Path(initial).is_dir() else default_export_dir()
    if not start.is_dir():
        start = DB_PATH.parent
    if not _picker_lock.acquire(blocking=False):
        raise ApiError(409, "選擇資料夾的視窗已經開著，請先在那個視窗選好或取消")
    result: dict = {}

    def run():  # Tk 的建立與關閉都在同一條執行緒
        try:
            import tkinter as tk
            from tkinter import filedialog

            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)  # 讓視窗出現在瀏覽器前面
            root.update()
            result["path"] = filedialog.askdirectory(parent=root, initialdir=str(start), mustexist=True,
                                                     title="選擇匯出備份的位置")
            root.destroy()
        except Exception as err:  # noqa: BLE001 — 例如沒有安裝 tkinter
            result["error"] = err

    try:
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join()
    finally:
        _picker_lock.release()
    if "error" in result:
        raise ApiError(500, f"無法開啟選擇資料夾的視窗：{result['error']}")
    path = result.get("path")
    return {"path": str(Path(path)) if isinstance(path, str) and path else None}


def show_in_explorer(path: Path) -> None:
    """在檔案總管打開檔案所在的資料夾，並選取這個檔案（打不開不影響匯出）。"""
    if os.name == "nt":
        try:
            subprocess.Popen(f'explorer /select,"{path}"')  # noqa: S603, S607 — 本機工具，路徑是剛寫好的檔案
        except OSError:
            pass


def export_bank_backup(body):
    """一鍵匯出全部：在指定位置（預設是資料檔旁的 exports\\）寫一個「帳務備份-日期-時間.zip」
    （金流紀錄與投資管理的 Excel＋CSV＋資料說明），並在檔案總管選取它。"""
    import export_backup  # 只在匯出時才載入

    folder = body.get("folder") if isinstance(body, dict) else None
    if folder:
        out_root = Path(v_text(folder, "匯出位置", required=True, max_len=500))
        if not out_root.is_absolute() or not out_root.is_dir():
            raise ApiError(400, f"找不到匯出位置「{out_root}」，請重新選擇資料夾")
    else:
        out_root = default_export_dir()
    try:
        result = export_backup.export(DB_PATH, out_root, default_settings())
    except OSError as err:
        raise ApiError(400, f"無法寫入「{out_root}」：{err.strerror or err}") from None
    path = result["path"]
    show_in_explorer(path)
    try:
        shown = path.relative_to(APP_DIR.parent)
    except ValueError:
        shown = path
    return {"path": str(shown), "folder": str(shown.parent), "files": result["files"], "count": result["count"],
            "invest_count": result["invest_count"], "first": result["first"], "last": result["last"]}


# ---------------------------------------------------------------- handlers: 匯入（用匯出備份的 .zip 或同格式的 Excel 重建整個工具）

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_IMPORT_BYTES = 30 * 1024 * 1024  # 匯入檔（base64 之前）的大小上限


class FileResponse:
    """回傳檔案（下載）而不是 JSON。"""

    def __init__(self, data: bytes, filename: str, content_type: str):
        self.data, self.filename, self.content_type = data, filename, content_type


def import_rules() -> dict:
    """匯入檢查用的固定規則（大項類別、卡片分區、顏色、類型）。"""
    return {"groups": CATEGORY_GROUP_INFO, "invest_groups": INVEST_GROUP_INFO, "palette": PALETTE,
            "target_kinds": TARGET_KINDS, "base_currency": BASE_CURRENCY}


def build_template_db(path: Path) -> None:
    """匯入範本用的空資料庫：預設的幣別、收支類別，加上建議的投資增減類別（含對應的收支類別）。"""
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript(SCHEMA + tags.SCHEMA)
        seed_settings(conn)
        ids = {name: i for i, name in conn.execute("SELECT id, name FROM categories")}
        for sort, (name, grp, sign, cash, note) in enumerate(RECOMMENDED_INVEST_CATEGORIES):
            icat = conn.execute("INSERT INTO investment_categories (name, grp, sign, note, sort) VALUES (?, ?, ?, ?, ?)",
                                (name, grp, sign, note, sort)).lastrowid
            conn.executemany("INSERT INTO investment_category_links (invest_category_id, category_id) VALUES (?, ?)",
                             [(icat, ids[c]) for c in cash if c in ids])


def template_bytes() -> bytes:
    import export_backup
    with tempfile.TemporaryDirectory() as tmp:
        db, out = Path(tmp) / "template.db", Path(tmp) / "template.xlsx"
        build_template_db(db)
        export_backup.write_template(out, export_backup.load(db, default_settings()))
        return out.read_bytes()


def import_template(_body):
    return FileResponse(template_bytes(), "帳務匯入範本.xlsx", XLSX_MIME)


def read_import_file(body) -> bytes:
    data = require_body(body).get("data")
    if not isinstance(data, str) or not data:
        raise ApiError(400, "請選擇要匯入的檔案")
    try:
        raw = base64.b64decode(data.split(",", 1)[-1], validate=True)
    except ValueError:
        raise ApiError(400, "檔案內容不正確，請重新選擇檔案") from None
    if len(raw) > MAX_IMPORT_BYTES:
        raise ApiError(413, "檔案太大，無法匯入")
    return raw


def check_import(raw: bytes) -> dict:
    """讀檔＋檢查（不改資料）；整份讀不了時丟 ApiError。"""
    import import_backup
    try:
        workbook = import_backup.read_workbook(raw)
        with closing(connect()) as conn:
            return import_backup.check(workbook, import_rules(), conn)
    except import_backup.ImportError_ as err:
        raise ApiError(400, str(err)) from None


def import_preview(body):
    """檢查要匯入的檔案：回傳目前與匯入後的筆數、有問題的列（errors 有東西就不能匯入）、提醒（warnings）。"""
    result = check_import(read_import_file(body))
    return {k: result[k] for k in ("errors", "warnings", "counts", "current", "labels")}


_import_lock = threading.Lock()


def apply_import(plan: dict) -> dict:
    """先備份資料庫，再用檔案內容取代全部設定與紀錄（同一個交易；失敗整個撤回）；異動紀錄只記一列摘要。"""
    import import_backup
    backup = backup_before("import")
    with closing(connect()) as conn, conn:
        before = import_backup.current_counts(conn)
        with changes.muted(conn):
            counts = import_backup.apply(conn, plan)
        labels = {key: label for key, _, label in import_backup.TABLES}
        changes.log_event(conn, "import", before, {**counts, "labels": labels, "backup": backup})
    return counts


def import_apply(body):
    raw = read_import_file(body)
    if not _import_lock.acquire(blocking=False):
        raise ApiError(409, "正在匯入中，請稍候")
    try:
        result = check_import(raw)
        if result["errors"]:
            first = result["errors"][0]
            where = f"「{first['sheet']}」" + (f"第 {first['row']} 列" if first["row"] else "")
            raise ApiError(400, f"檔案有 {len(result['errors'])} 個問題，沒有匯入。例如 {where}：{first['message']}")
        return {"ok": True, "counts": apply_import(result["plan"]), "labels": result["labels"]}
    finally:
        _import_lock.release()


# ---------------------------------------------------------------- handlers: 異動紀錄（設定頁「異動紀錄」；changes.py）

def list_changes(body):
    """{q, source, date_from, date_to, limit, offset} → {total, since, ops}；一次操作一筆，新到舊。"""
    body = require_body(body)
    source = body.get("source") or ""
    if source not in ("", "web", "ai", "other"):
        raise ApiError(400, "來源不正確")
    dates = {k: v_date(body[k], label) if body.get(k) else "" for k, label in (("date_from", "起日"), ("date_to", "迄日"))}
    page = {k: int(v_number(body.get(k, d), k, min_value=0)) for k, d in (("limit", 50), ("offset", 0))}
    with closing(connect()) as conn:
        return changes.list_changes(conn, q=v_text(body.get("q"), "關鍵字", required=False, max_len=100), source=source, **dates,
                                    limit=min(page["limit"], 200), offset=page["offset"])


def undo_change(body, batch):
    """復原一次操作；body.key＝只復原其中一項。之後又改過時回傳 {ok: false, conflicts}，確認後帶 force 再送一次。"""
    body = require_body(body or {})
    try:
        with closing(connect()) as conn, conn:
            return changes.undo(conn, batch, v_text(body.get("key"), "項目", required=False, max_len=100), body.get("force") is True)
    except changes.ChangeError as err:
        raise ApiError(err.status, err.message) from None


def ping(_body):
    return {"app": APP_ID, "ok": True, "version": APP_VERSION}


ROUTES = [
    ("GET", r"/api/ping", ping),
    ("GET", r"/api/settings", get_settings),
    ("POST", r"/api/currencies", create_currency),
    ("POST", r"/api/currencies/order", order_currencies),
    ("PUT", r"/api/currencies/([A-Z]{3})", update_currency),
    ("DELETE", r"/api/currencies/([A-Z]{3})", delete_currency),
    ("POST", r"/api/categories", create_category),
    ("POST", r"/api/categories/order", order_categories),
    ("PUT", r"/api/categories/(\d+)", update_category),
    ("DELETE", r"/api/categories/(\d+)", delete_category),
    ("POST", r"/api/tags", create_tag),
    ("POST", r"/api/tags/order", order_tags),
    ("PUT", r"/api/tags/(\d+)", update_tag),
    ("DELETE", r"/api/tags/(\d+)", delete_tag),
    ("POST", r"/api/majors", create_major),
    ("POST", r"/api/majors/order", order_majors),
    ("PUT", r"/api/majors/(\d+)", update_major),
    ("DELETE", r"/api/majors/(\d+)", delete_major),
    ("GET", r"/api/targets", list_targets),
    ("POST", r"/api/targets", create_target),
    ("PUT", r"/api/targets/(\d+)", update_target),
    ("DELETE", r"/api/targets/(\d+)", delete_target),
    ("POST", r"/api/invest-accounts", create_invest_account),
    ("POST", r"/api/invest-accounts/order", order_invest_accounts),
    ("PUT", r"/api/invest-accounts/(\d+)", update_invest_account),
    ("DELETE", r"/api/invest-accounts/(\d+)", delete_invest_account),
    ("POST", r"/api/invest-categories", create_invest_category),
    ("POST", r"/api/invest-categories/order", order_invest_categories),
    ("PUT", r"/api/invest-categories/(\d+)", update_invest_category),
    ("DELETE", r"/api/invest-categories/(\d+)", delete_invest_category),
    ("GET", r"/api/invest-records", list_invest_records),
    ("POST", r"/api/invest-records", create_invest_record),
    ("PUT", r"/api/invest-records/(\d+)", update_invest_record),
    ("DELETE", r"/api/invest-records/(\d+)", delete_invest_record),
    ("GET", r"/api/banks", list_banks),
    ("POST", r"/api/banks", create_bank),
    ("POST", r"/api/banks/order", order_banks),
    ("PUT", r"/api/banks/(\d+)", update_bank),
    ("DELETE", r"/api/banks/(\d+)", delete_bank),
    ("GET", r"/api/bank-records", list_bank_records),
    ("POST", r"/api/bank-records", create_bank_record),
    ("PUT", r"/api/bank-records/(\d+)", update_bank_record),
    ("DELETE", r"/api/bank-records/(\d+)", delete_bank_record),
    ("GET", r"/api/export/location", export_location),
    ("POST", r"/api/export/pick-folder", pick_folder),
    ("POST", r"/api/export", export_bank_backup),
    ("GET", r"/api/import/template", import_template),
    ("POST", r"/api/import/preview", import_preview),
    ("POST", r"/api/import/apply", import_apply),
    ("POST", r"/api/changes", list_changes),
    ("POST", r"/api/changes/(\d+)/undo", undo_change),
]
# 不會改資料的 POST，不觸發每日備份
READ_ONLY_HANDLERS = {export_bank_backup, pick_folder, import_preview, list_changes}


def route(method: str, path: str, body):
    matched_path = False
    for r_method, pattern, handler in ROUTES:
        m = re.fullmatch(pattern, path)
        if not m:
            continue
        matched_path = True
        if r_method == method:
            args = [int(g) if g.isdigit() else g for g in m.groups()]
            if method == "GET" or handler in READ_ONLY_HANDLERS:
                return handler(body, *args)
            backup_db()  # 每天第一次修改前先備份（當天已有備份就略過）
            change_source.set("web")
            last_change.set(None)
            result = handler(body, *args)
            if isinstance(result, dict) and last_change.get():
                result = {**result, "change": last_change.get()}  # 這次異動的編號：網頁的「復原」用
            return result
    if matched_path:
        raise ApiError(405, "不支援的操作")
    raise ApiError(404, "找不到這個 API")


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "LedgerTool/1.0"

    def log_message(self, fmt, *args):  # 保持主控台安靜，只印錯誤
        pass

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self.dispatch("PUT")

    def do_DELETE(self):
        self.dispatch("DELETE")

    # -- helpers
    def allowed_hosts(self) -> set:
        port = self.server.server_address[1]
        return {f"127.0.0.1:{port}", f"localhost:{port}"}

    def check_request_origin(self, method: str) -> None:
        """只接受本機頁面發出的請求，擋掉其他網站對 localhost 的偽造請求。"""
        if self.headers.get("Host", "") not in self.allowed_hosts():
            raise ApiError(403, "拒絕非本機的請求")
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc not in self.allowed_hosts():
            raise ApiError(403, "拒絕跨網站請求")
        if method in ("POST", "PUT"):
            ctype = self.headers.get("Content-Type", "")
            if not ctype.startswith("application/json"):
                raise ApiError(415, "請求內容必須是 JSON")

    def read_json(self, max_len: int = 1_000_000):
        length = int(self.headers.get("Content-Length") or 0)
        if length > max_len:
            raise ApiError(413, "請求內容太大")
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ApiError(400, "請求內容不是有效的 JSON") from None

    def send_bytes(self, status: int, data: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_file(self, file: FileResponse) -> None:
        """下載檔案：中文檔名用 RFC 5987 的 filename*。"""
        from urllib.parse import quote
        self.send_response(200)
        self.send_header("Content-Type", file.content_type)
        self.send_header("Content-Length", str(len(file.data)))
        self.send_header("Content-Disposition",
                         f"attachment; filename=\"template.xlsx\"; filename*=UTF-8''{quote(file.filename)}")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(file.data)

    def send_json(self, status: int, payload) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_bytes(status, data, "application/json; charset=utf-8")

    def serve_static(self, path: str) -> None:
        rel = unquote(path).lstrip("/") or "index.html"
        target = (STATIC_DIR / rel).resolve()
        if STATIC_DIR not in target.parents or not target.is_file():
            raise ApiError(404, "找不到檔案")
        ctype = MIME.get(target.suffix.lower(), "application/octet-stream")
        self.send_bytes(200, target.read_bytes(), ctype)

    def dispatch(self, method: str) -> None:
        path = urlparse(self.path).path
        try:
            if path == "/api/shutdown" and method == "POST":
                # 新版啟動程式用來關掉舊版（一樣只接受本機、JSON 請求）
                self.check_request_origin(method)
                self.send_json(200, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            elif path.startswith("/api/"):
                self.check_request_origin(method)
                big = path.startswith("/api/import/")  # 匯入檔以 base64 放在 JSON 裡
                body = self.read_json(MAX_IMPORT_BYTES * 2 if big else 1_000_000) if method in ("POST", "PUT") else None
                result = route(method, path, body)
                if isinstance(result, FileResponse):
                    self.send_file(result)
                else:
                    self.send_json(200, result)
            elif method == "GET":
                self.serve_static(path)
            else:
                raise ApiError(405, "不支援的操作")
        except ApiError as err:
            self.send_json(err.status, {"error": err.message})
        except Exception as err:  # noqa: BLE001 — 回報給前端，同時印在主控台
            traceback.print_exc()
            self.send_json(500, {"error": f"伺服器錯誤：{err}"})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64  # 等候中的連線上限；預設 5 個，瀏覽器同時載入很多檔案時可能被拒絕而整頁空白
    # Windows 的 SO_REUSEADDR 會讓兩個程式綁同一個埠，所以在 Windows 關掉
    allow_reuse_address = os.name != "nt"


def running_version(port: int):
    """這個埠上若是本工具，回傳它的版本（舊版沒有版本號時為 0）；不是本工具則回傳 None。"""
    try:
        with urllib.request.urlopen(f"http://{HOST}:{port}/api/ping", timeout=0.6) as res:
            data = json.loads(res.read().decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None
    return data.get("version", 0) if data.get("app") == APP_ID else None


def stop_old_server(port: int) -> bool:
    """請舊版伺服器自行關閉，並等它釋放連接埠。"""
    req = urllib.request.Request(f"http://{HOST}:{port}/api/shutdown", data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=2).close()
    except Exception:  # noqa: BLE001
        return False
    for _ in range(30):
        if running_version(port) is None:
            return True
        time.sleep(0.2)
    return False


# 用「啟動資產管理工具.bat」啟動時由 pythonw 執行，沒有主控台視窗：訊息改寫進 data/server.log，需要使用者處理的訊息另外跳出訊息框
NO_CONSOLE = False
LOG_MAX_BYTES = 1_000_000


def open_log() -> None:
    """沒有主控台時，把訊息與錯誤寫進資料檔旁的 server.log（超過 1 MB 就清空重寫）。"""
    log_path = DB_PATH.parent / "server.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        too_big = log_path.exists() and log_path.stat().st_size > LOG_MAX_BYTES
        log = open(log_path, "w" if too_big else "a", encoding="utf-8", buffering=1)  # noqa: SIM115 — 開到程式結束
    except OSError:
        return
    sys.stdout = sys.stderr = log
    print(f"==== {datetime.now():%Y-%m-%d %H:%M:%S} 啟動（無視窗）")


def alert(message: str) -> None:
    """印出訊息；沒有主控台時另外跳出 Windows 訊息框，不然使用者看不到。"""
    print(message)
    if NO_CONSOLE and os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, message, "資產管理工具", 0x30 | 0x10000)  # 警告圖示、顯示在最上層


def main() -> None:
    global DB_PATH, NO_CONSOLE
    NO_CONSOLE = sys.stdout is None
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="資產管理工具本地伺服器")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="SQLite 資料檔路徑")
    parser.add_argument("--no-browser", action="store_true", help="啟動後不自動開啟瀏覽器")
    args = parser.parse_args()
    DB_PATH = args.db.resolve()
    if NO_CONSOLE:
        open_log()

    httpd = None
    for port in range(args.port, args.port + 10):
        version = running_version(port)
        if version == APP_VERSION:
            url = f"http://{HOST}:{port}/"
            print(f"資產管理工具已經在執行中：{url}")
            if not args.no_browser:
                webbrowser.open(url)
            return
        if version is not None:
            print("偵測到舊版的資產管理工具正在執行，正在關閉並改用新版…")
            if not stop_old_server(port):
                alert("無法自動關閉舊版的資產管理工具。\n請重新開機（或在工作管理員結束 Python），再重新啟動。")
                sys.exit(1)
        try:
            httpd = Server((HOST, port), Handler)
            break
        except OSError:
            continue
    if httpd is None:
        alert("找不到可用的連接埠，請關閉其他程式後再試。")
        sys.exit(1)

    backup_db()  # 先備份既有資料再做資料庫升級（第一次啟動時沒有資料檔就略過）
    init_db()
    url = f"http://{HOST}:{httpd.server_address[1]}/"
    print("資產管理工具已啟動")
    print(f"  網址：{url}")
    print(f"  資料檔：{DB_PATH}")
    print("  在網頁右上角按「關閉」即可停止" + ("。" if NO_CONSOLE else "；也可以直接關閉這個視窗。"))
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, [url]).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


def run() -> None:
    """啟動檔的進入點：啟動失敗時把錯誤告訴使用者（沒有主控台時跳出訊息框）。"""
    try:
        main()
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        where = f"\n詳細錯誤記在 {DB_PATH.parent / 'server.log'}" if NO_CONSOLE else ""
        alert(f"資產管理工具啟動失敗。{where}")
        sys.exit(1)


if __name__ == "__main__":
    run()
