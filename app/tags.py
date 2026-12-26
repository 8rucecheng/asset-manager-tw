#!/usr/bin/env python3
"""標籤：替金流紀錄的明細內容分類，用來統計明細（設定頁「金流 → 標籤管理」）。

一筆紀錄有哪些標籤：
  * 自動：標籤設了關鍵字，明細內容含有其中一個關鍵字的紀錄就有這個標籤（不分大小寫、全形半形）。
  * 個別調整：bank_record_tags 只存和自動結果不同的地方，mode 1＝另外加上、-1＝排除。
所以改關鍵字、改明細內容，標籤馬上跟著變，不必逐筆重寫。一筆紀錄可以有好幾個標籤。

比對規則和 static/js/calc.js 的 autoTags 相同（記帳表單輸入明細內容時即時顯示用）。
這個模組不 import server（原因同 changes.py）。
"""
from __future__ import annotations

import re
import sqlite3
import unicodedata

SCHEMA = """
-- 標籤（設定頁「標籤管理」）：統計明細用；keywords 一行一個關鍵字
CREATE TABLE IF NOT EXISTS tags (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    name     TEXT NOT NULL UNIQUE,
    keywords TEXT NOT NULL DEFAULT '',
    note     TEXT NOT NULL DEFAULT '',
    sort     INTEGER NOT NULL DEFAULT 0
);
-- 個別紀錄的標籤調整：只存和關鍵字自動結果不同的（1＝另外加上、-1＝排除）
CREATE TABLE IF NOT EXISTS bank_record_tags (
    record_id INTEGER NOT NULL REFERENCES bank_records(id) ON DELETE CASCADE,
    tag_id    INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    mode      INTEGER NOT NULL CHECK (mode IN (1, -1)),
    PRIMARY KEY (record_id, tag_id)
);
CREATE INDEX IF NOT EXISTS idx_bank_record_tags_tag ON bank_record_tags(tag_id);
"""
SEPARATORS = r"[、,，;；\r\n]+"  # 標籤、關鍵字的分隔符號，所以名稱裡不能有
NO_TAG = "不加標籤"  # 匯出的 Excel「標籤」欄：關鍵字有對到，但全部排除了（空白＝依關鍵字自動判斷）


def fold(text) -> str:
    return unicodedata.normalize("NFKC", str(text or "")).lower()


def split_list(value) -> list[str]:
    """「貓砂、飼料」或陣列 → 去掉空白與重複（不分大小寫）的清單。"""
    parts = value if isinstance(value, (list, tuple)) else re.split(SEPARATORS, str(value or ""))
    out, seen = [], set()
    for part in parts:
        word = str(part).strip()
        if word and fold(word) not in seen:
            seen.add(fold(word))
            out.append(word)
    return out


class Tagger:
    """讀一次標籤與個別調整，之後算每筆紀錄的標籤（依標籤的順序）。"""

    def __init__(self, conn: sqlite3.Connection, record_id: int | None = None):
        self.tags = [{"id": r[0], "name": r[1], "keywords": split_list(r[2]), "note": r[3]}
                     for r in conn.execute("SELECT id, name, keywords, note FROM tags ORDER BY sort, id")]
        self.words = {t["id"]: [fold(k) for k in t["keywords"]] for t in self.tags}
        self.name = {t["id"]: t["name"] for t in self.tags}
        self.modes: dict[int, dict[int, int]] = {}
        where, args = (" WHERE record_id = ?", (record_id,)) if record_id is not None else ("", ())
        for rid, tag, mode in conn.execute("SELECT record_id, tag_id, mode FROM bank_record_tags" + where, args):
            self.modes.setdefault(rid, {})[tag] = mode

    def auto(self, description) -> set[int]:
        text = fold(description)
        return {tag for tag, words in self.words.items() if any(w in text for w in words)}

    def of(self, record_id: int, description) -> list[int]:
        auto, modes = self.auto(description), self.modes.get(record_id, {})
        return [t["id"] for t in self.tags if modes.get(t["id"], 1 if t["id"] in auto else -1) == 1]

    def names(self, record_id: int, description) -> list[str]:
        return [self.name[i] for i in self.of(record_id, description)]


def set_tags(conn: sqlite3.Connection, record_id: int, description, wanted) -> None:
    """把這筆紀錄的標籤設成 wanted（標籤 id）：和自動結果相同的不存，不同的存成加上或排除。
    結果本來就對的標籤不動（之前的個別調整留著，異動紀錄也不會多出沒有意義的一列）。"""
    tagger = Tagger(conn, record_id)
    auto, now, wanted = tagger.auto(description), set(tagger.of(record_id, description)), set(wanted)
    for tag in now ^ wanted:
        if tag in tagger.modes.get(record_id, {}):
            conn.execute("DELETE FROM bank_record_tags WHERE record_id = ? AND tag_id = ?", (record_id, tag))
        if (tag in auto) != (tag in wanted):
            conn.execute("INSERT INTO bank_record_tags (record_id, tag_id, mode) VALUES (?, ?, ?)",
                         (record_id, tag, 1 if tag in wanted else -1))
