#!/usr/bin/env python3
"""資產管理工具的 MCP 伺服器：讓 AI（Claude Code、Claude Desktop 等）查詢資料、協助導入資料。

只用 Python 標準函式庫：用 stdio 傳 JSON-RPC（Model Context Protocol），直接讀寫資料庫（預設 data/ledger.db）。
檢查規則和網頁相同（共用 server.py 的檢查）；第一次修改前會先備份資料庫（data/backups/ledger-before-mcp-時間.db）。
網頁開著也可以用；AI 改完資料後，在網頁按 F5 重新整理就會看到。

    python app/mcp_server.py               # 由 AI 工具啟動（設定方式見使用說明「用 AI 協助導入資料（MCP）」）
    python app/mcp_server.py --db 其他.db
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import traceback
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import server  # noqa: E402
import tags as tag_rules  # noqa: E402
from server import ApiError  # noqa: E402

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "ledger-tool", "title": "資產管理工具", "version": str(server.APP_VERSION)}

GROUP_DESC = {  # 收支大項類別的算法（同 static/js/calc.js 的 GROUPS）
    "general": "一般收支：每個類別一張動態資訊卡片，依卡片分區（收入／支出／其他）放",
    "transfer": "自己的帳戶之間的移動（含換匯），不是收入也不是支出；股票交割帳戶的轉帳計入「累積投資股票預備金」",
    "stock": "股票的現金進出（買進、賣出、保證金、股利），合計成「於股市金額」",
    "fund": "基金的現金進出（申購、贖回、配息），合計成「於基金金額」",
    "loan": "借錢與還錢，依借貸項目（向別人借入／借出給別人）合計；股票交割帳戶的借貸也計入預備金",
}
INVEST_GROUP_DESC = {  # 投資增減大項類別的算法（同 static/js/calc.js 的 INVEST_GROUPS）
    "add": "做多股票、ETF、基金等的增加（買進、申購）；累積持有總成本加上對應金流付出的錢",
    "reduce": "減少（賣出、贖回）；累積持有總成本扣掉「單位成本 × 減少的數量」",
    "short_add": "放空股票，歸在「股票做空」持倉；成本加上付出的保證金",
    "short_reduce": "回補放空的股票，算法同減倉",
    "other": "不收付錢的數量變動（配股、基金管理費、減資）；累積持有總成本不變",
}
ZONE_TEXT = {"income": "收入", "expense": "支出", "other": "其他"}
LOAN_TEXT = {"borrow": "向別人借入", "lend": "借出給別人"}

INSTRUCTIONS = """這是使用者自己電腦上的「資產管理工具」（個人記帳與投資紀錄）。資料模型：
- 金流紀錄（帳務明細）：每筆是某個銀行帳戶的一筆收支。amount 帶正負號：錢進帳戶是正數、出帳戶是負數；單位是該帳戶的幣別。不同幣別不相加。
- 每筆金流紀錄有一個收支類別；收支類別屬於一個「收支大項類別」，大項決定怎麼計算：預設的有收支、轉帳、於股市、於基金、借貸，
  使用者也可以自訂大項類別（每個自訂大項照其中一個預設大項的規則計算）。
  收支類別有正負號規則：＋ 收的只能是正數、－ 支的只能是負數、不限定的都可以。期初餘額記成一筆「其他」類別的紀錄。
- 標籤：替金流紀錄的明細內容分類，用來統計明細；和收支類別無關，一筆可以有好幾個標籤（所以各標籤的合計不能相加）。
  標籤設了關鍵字，明細內容含有其中一個關鍵字的紀錄（新的、舊的）就自動有這個標籤；個別紀錄可以另外加上或排除。
- 投資紀錄（投資明細）：只記投資標的的數量增減（股數、單位數），增加是正數、減少是負數；錢記在金流紀錄。
  用 cash_ids 把投資紀錄對應到金流紀錄（一筆金流只能對應一筆投資紀錄），持倉成本與損益靠這個對應算出來。
  投資增減類別屬於「投資增減大項類別」（預設的增倉、減倉、做空增倉、做空減倉、其他增減，或照其中一個計算的自訂大項），決定持倉與成本怎麼算。
建議做法：
1. 先呼叫 get_overview，了解現有的銀行帳戶、類別、投資帳戶、投資標的；不要自己猜類別，不確定就問使用者。
2. 缺少的設定（銀行帳戶、類別、投資標的…）用 add_settings 新增，新增前先跟使用者確認名稱。
3. 新增紀錄前先用 list_bank_records 查看是否已經記過，再用 add_bank_records／add_investment_records 帶 dry_run: true 檢查，
   把結果（含 possible_duplicates）給使用者確認後，才不帶 dry_run 真正寫入。每次呼叫是一個交易：有一筆不對就整批不寫。
4. 要整份重建時用 import_backup_file（匯出備份的 .zip，或格式同裡面的帳務紀錄.xlsx 的 Excel 檔；會取代全部資料，一定要先給使用者看檢查結果並取得同意）。
5. 寫入後提醒使用者在網頁按 F5 重新整理。"""

_backed_up = False


# ================================================================ 共用

def connect() -> sqlite3.Connection:
    return server.connect()


def before_write() -> None:
    """這個 MCP 程序第一次修改資料前，另存一份資料庫備份；每天第一次修改前的每日備份也照做。"""
    global _backed_up
    server.backup_db()
    if not _backed_up and server.DB_PATH.exists():
        server.backup_before("mcp")
        _backed_up = True


def as_list(value, label: str) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ApiError(400, f"{label}要是陣列")
    return value


def lookup(conn, table: str, value, label: str) -> int:
    """名稱（或 id）→ id。"""
    if isinstance(value, int) and not isinstance(value, bool):
        if conn.execute(f"SELECT 1 FROM {table} WHERE id = ?", (value,)).fetchone():
            return value
        raise ApiError(400, f"找不到編號 {value} 的{label}")
    name = str(value or "").strip()
    row = conn.execute(f"SELECT id FROM {table} WHERE name = ?", (name,)).fetchone()
    if not row:
        raise ApiError(400, f"找不到{label}「{name}」（可用 get_overview 查看現有的，或用 add_settings 新增）" if name else f"請填{label}")
    return row[0]


def currency_code(conn, value) -> str:
    """幣別：代碼（TWD）或名稱（台幣）。"""
    text = str(value or "").strip()
    row = conn.execute("SELECT code FROM currencies WHERE code = ? OR label = ?", (text.upper(), text)).fetchone()
    if not row:
        raise ApiError(400, f"找不到幣別「{text}」（可用 add_settings 新增）" if text else "請填幣別")
    return row[0]


def sign_value(value, label: str = "正負號") -> int:
    if isinstance(value, bool):
        raise ApiError(400, f"{label}要是 1、-1 或 0")
    if isinstance(value, (int, float)) and value in (1, -1, 0):
        return int(value)
    import import_backup
    sign = import_backup.sign_of(value)
    if sign is None:
        raise ApiError(400, f"{label}要是 1（＋）、-1（－）或 0（不限定）")
    return sign


def builtin_info(kind: str) -> list:
    """預設大項：[(代碼, 名稱)]"""
    return list(server.CATEGORY_GROUP_INFO) if kind == "flow" else [(k, label) for k, label, _ in server.INVEST_GROUP_INFO]


def resolve_major(conn, kind: str, value) -> tuple[str, int | None]:
    """大項類別（預設大項的代碼或名稱，或自訂大項的名稱）→ (計算方式, 自訂大項 id 或 None)。"""
    text = str(value or "").strip()
    for key, label in builtin_info(kind):
        if text in (key, label):
            return key, None
    row = conn.execute("SELECT id, rule FROM major_categories WHERE kind = ? AND name = ?", (kind, text)).fetchone()
    if row:
        return row["rule"], row["id"]
    what = "收支大項類別" if kind == "flow" else "投資增減大項類別"
    raise ApiError(400, f"major（{what}）要是預設的" + "、".join(label for _, label in builtin_info(kind))
                   + "，或自訂的大項類別（可先在 add_settings 新增）")


def tag_ids(conn, value) -> list[int]:
    """標籤名稱 → id（不分大小寫、全形半形）。"""
    known = {tag_rules.fold(t["name"]): t["id"] for t in tag_rules.Tagger(conn, 0).tags}
    out = []
    for name in as_list(value, "tags"):
        if tag_rules.fold(name) not in known:
            raise ApiError(400, f"找不到標籤「{name}」（可用 get_overview 查看現有的，或用 add_settings 新增）")
        out.append(known[tag_rules.fold(name)])
    return out


def limit_offset(args) -> tuple[int, int]:
    limit = args.get("limit", 200)
    offset = args.get("offset", 0)
    if not isinstance(limit, int) or not 1 <= limit <= 5000:
        raise ApiError(400, "limit 要是 1～5000 的整數")
    if not isinstance(offset, int) or offset < 0:
        raise ApiError(400, "offset 要是 0 以上的整數")
    return limit, offset


def run_batch(items: list, label: str, handle) -> tuple[list, list]:
    """逐筆處理，收集每筆的錯誤（第幾筆＋原因）；handle(i, item) 回傳結果。"""
    results, errors = [], []
    for i, item in enumerate(items, start=1):
        try:
            if not isinstance(item, dict):
                raise ApiError(400, "每一筆要是物件")
            results.append(handle(i, item))
        except ApiError as err:
            errors.append(f"{label}第 {i} 筆：{err.message}")
    return results, errors


# ================================================================ 查詢

def get_overview(_args) -> dict:
    with closing(connect()) as conn:
        settings = server.read_settings(conn)
        cat_name = {c["id"]: c["name"] for c in settings["categories"]}
        banks = conn.execute(
            "SELECT b.id, b.name, b.currency, b.is_broker, COUNT(r.id) AS n, ROUND(COALESCE(SUM(r.amount), 0), 2) AS balance,"
            " MIN(r.date) AS first, MAX(r.date) AS last FROM banks b LEFT JOIN bank_records r ON r.bank_id = b.id"
            " GROUP BY b.id ORDER BY b.sort, b.id").fetchall()
        bank_name = {b["id"]: b["name"] for b in banks}
        targets = conn.execute(
            "SELECT t.name, t.code, t.kind, t.currency, t.note, COUNT(r.id) AS n, ROUND(COALESCE(SUM(r.quantity), 0), 4) AS holding"
            " FROM investment_targets t LEFT JOIN investment_records r ON r.target_id = t.id GROUP BY t.id ORDER BY t.name").fetchall()
        counts = {k: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for k, t in (
            ("bank_records", "bank_records"), ("investment_records", "investment_records"), ("links", "investment_record_links"))}
        span = conn.execute("SELECT MIN(date), MAX(date) FROM bank_records").fetchone()
        tagger = tag_rules.Tagger(conn)
        tagged: dict[int, int] = {}
        if tagger.tags:
            for rid, description in conn.execute("SELECT id, description FROM bank_records"):
                for t in tagger.of(rid, description):
                    tagged[t] = tagged.get(t, 0) + 1
    kinds = dict(server.TARGET_KINDS)
    invest_sign = dict(server.INVEST_GROUP_SIGN)

    def majors_of(kind, desc):
        """預設大項在前、自訂的在後：(計算方式, 名稱, 規則說明, 自訂大項 id)"""
        labels = dict(builtin_info(kind))
        out = [(key, label, desc[key], None) for key, label in builtin_info(kind)]
        out += [(m["rule"], m["name"], f"自訂的大項，照「{labels.get(m['rule'], m['rule'])}」計算：{desc.get(m['rule'], '')}"
                 + (f"（{m['note']}）" if m["note"] else ""), m["id"]) for m in settings["majors"] if m["kind"] == kind]
        return out

    def in_major(c, key, mid):
        return c.get("major_id") == mid if mid else (not c.get("major_id") and c["group"] == key)

    return {
        "database": str(server.DB_PATH),
        "counts": {**counts, "bank_records_from": span[0], "bank_records_to": span[1]},
        "currencies": [{"code": c["code"], "label": c["label"]} for c in settings["currencies"]],
        "banks": [{"name": b["name"], "currency": b["currency"], "is_broker": bool(b["is_broker"]), "records": b["n"],
                   "balance": b["balance"], "first_date": b["first"], "last_date": b["last"]} for b in banks],
        "category_majors": [{
            "major": label, "custom": mid is not None, "rule": rule_text,
            "categories": [{
                "name": c["name"], "sign": c["sign"],
                **({"zone": ZONE_TEXT.get(c["zone"] or "other")} if key == "general" else {}),
                **({"side": LOAN_TEXT.get("lend" if c["zone"] == "lend" else "borrow")} if key == "loan" else {}),
                "note": c["note"]} for c in settings["categories"] if in_major(c, key, mid)],
        } for key, label, rule_text, mid in majors_of("flow", GROUP_DESC)],
        "investment_category_majors": [{
            "major": label, "custom": mid is not None, "fixed_sign": invest_sign[key] or None, "rule": rule_text,
            "categories": [{"name": c["name"], "sign": c["sign"], "note": c["note"],
                            "cash_categories": [cat_name[i] for i in c["cash_category_ids"] if i in cat_name]}
                           for c in settings["invest_categories"] if in_major(c, key, mid)],
        } for key, label, rule_text, mid in majors_of("invest", INVEST_GROUP_DESC)],
        "tags": [{"name": t["name"], "keywords": t["keywords"], "note": t["note"], "records": tagged.get(t["id"], 0)}
                 for t in tagger.tags],
        "investment_accounts": [{"name": a["name"], "bank": bank_name.get(a["bank_id"]), "note": a["note"]}
                                for a in settings["invest_accounts"]],
        "investment_targets": [{"name": t["name"], "code": t["code"], "kind": kinds.get(t["kind"], t["kind"]),
                                "currency": t["currency"], "records": t["n"], "holding": t["holding"], "note": t["note"]}
                               for t in targets],
        "sign_rule": "sign：1＝只能是正數（收入、增加）、-1＝只能是負數（支出、減少）、0＝不限定",
    }


def list_bank_records(args) -> dict:
    limit, offset = limit_offset(args)
    where, params = [], []
    if args.get("date_from"):
        where.append("r.date >= ?"), params.append(server.v_date(args["date_from"], "date_from"))
    if args.get("date_to"):
        where.append("r.date <= ?"), params.append(server.v_date(args["date_to"], "date_to"))
    for key, column in (("banks", "b.name"), ("categories", "r.category")):
        names = as_list(args.get(key), key)
        if names:
            where.append(f"{column} IN ({','.join('?' * len(names))})"), params.extend(str(n) for n in names)
    if args.get("keyword"):
        where.append("r.description LIKE ?"), params.append(f"%{args['keyword']}%")
    if args.get("amount") is not None:
        where.append("ROUND(r.amount, 2) = ROUND(?, 2)"), params.append(server.v_number(args["amount"], "amount"))
    if args.get("only_unlinked_invest_cash"):
        where.append("r.category IN (SELECT name FROM categories WHERE grp IN ('stock', 'fund'))"
                     " AND r.id NOT IN (SELECT bank_record_id FROM investment_record_links)")
    sql_where = (" WHERE " + " AND ".join(where)) if where else ""
    order = "ASC" if args.get("order") == "asc" else "DESC"
    with closing(connect()) as conn:
        tagger, wanted = tag_rules.Tagger(conn), set(tag_ids(conn, args.get("tags")))
        if wanted:  # 標籤是算出來的（關鍵字＋個別調整），先找出有這些標籤的紀錄
            ids = [rid for rid, text in conn.execute("SELECT id, description FROM bank_records") if wanted & set(tagger.of(rid, text))]
            sql_where += (" AND " if sql_where else " WHERE ") + "r.id IN (SELECT value FROM json_each(?))"
            params.append(json.dumps(ids))
        total = conn.execute("SELECT COUNT(*) FROM bank_records r JOIN banks b ON b.id = r.bank_id" + sql_where, params).fetchone()[0]
        rows = conn.execute(
            "SELECT r.id, r.date, b.name AS bank, b.currency, r.category, r.amount, r.description, l.record_id AS invest_record_id"
            " FROM bank_records r JOIN banks b ON b.id = r.bank_id"
            " LEFT JOIN investment_record_links l ON l.bank_record_id = r.id" + sql_where
            + f" ORDER BY r.date {order}, r.id {order} LIMIT ? OFFSET ?", (*params, limit, offset)).fetchall()
    return {"total": total, "offset": offset, "records": [{**dict(r), "tags": tagger.names(r["id"], r["description"])} for r in rows]}


def list_investment_records(args) -> dict:
    limit, offset = limit_offset(args)
    where, params = [], []
    if args.get("date_from"):
        where.append("r.date >= ?"), params.append(server.v_date(args["date_from"], "date_from"))
    if args.get("date_to"):
        where.append("r.date <= ?"), params.append(server.v_date(args["date_to"], "date_to"))
    for key, column in (("accounts", "a.name"), ("categories", "c.name"), ("targets", "t.name")):
        names = as_list(args.get(key), key)
        if names:
            where.append(f"{column} IN ({','.join('?' * len(names))})"), params.extend(str(n) for n in names)
    if args.get("keyword"):
        where.append("(r.description LIKE ? OR t.name LIKE ? OR t.code LIKE ?)"), params.extend([f"%{args['keyword']}%"] * 3)
    sql_where = (" WHERE " + " AND ".join(where)) if where else ""
    order = "ASC" if args.get("order") == "asc" else "DESC"
    with closing(connect()) as conn:
        total = conn.execute(
            "SELECT COUNT(*) FROM investment_records r JOIN investment_accounts a ON a.id = r.account_id"
            " JOIN investment_categories c ON c.id = r.category_id JOIN investment_targets t ON t.id = r.target_id"
            + sql_where, params).fetchone()[0]
        rows = conn.execute(
            "SELECT r.id, r.date, a.name AS account, c.name AS category, t.name AS target, t.code AS target_code,"
            " t.currency, r.quantity, r.description FROM investment_records r"
            " JOIN investment_accounts a ON a.id = r.account_id JOIN investment_categories c ON c.id = r.category_id"
            " JOIN investment_targets t ON t.id = r.target_id" + sql_where
            + f" ORDER BY r.date {order}, r.id {order} LIMIT ? OFFSET ?", (*params, limit, offset)).fetchall()
        links = server.invest_record_links(conn)
    return {"total": total, "offset": offset,
            "records": [{**dict(r), "cash_ids": links.get(r["id"], [])} for r in rows]}


# ================================================================ 新增設定

def add_settings(args) -> dict:
    """依相依順序新增：幣別 → 銀行帳戶 → 收支大項類別 → 收支類別 → 標籤 → 投資標的 → 投資帳戶 → 投資增減大項類別 → 投資增減類別；
    同一個交易。"""
    dry_run = bool(args.get("dry_run"))
    created: dict[str, list] = {}
    errors: list[str] = []
    if not dry_run:
        before_write()
    with closing(connect()) as conn:
        def currency(i, c):
            code = server.v_text(c.get("code"), "代碼", required=True, max_len=3).upper()
            if len(code) != 3 or not code.isalpha():
                raise ApiError(400, "代碼要是 3 個英文字母，例如 EUR")
            label, symbol, decimals = server.parse_currency_fields(c)
            if conn.execute("SELECT 1 FROM currencies WHERE code = ? OR label = ?", (code, label)).fetchone():
                raise ApiError(400, f"已經有幣別 {code}／{label}")
            sort = conn.execute("SELECT COALESCE(MAX(sort), -1) + 1 FROM currencies").fetchone()[0]
            conn.execute("INSERT INTO currencies (code, label, symbol, decimals, sort) VALUES (?, ?, ?, ?, ?)",
                         (code, label, symbol, decimals, sort))
            return code

        def bank(i, b):
            name = server.v_text(b.get("name"), "銀行帳戶名稱", required=True, max_len=50)
            code = currency_code(conn, b.get("currency")) if b.get("currency") else server.guess_currency(name)
            if conn.execute("SELECT 1 FROM banks WHERE name = ?", (name,)).fetchone():
                raise ApiError(400, f"已經有名為「{name}」的銀行帳戶")
            sort = conn.execute("SELECT COALESCE(MAX(sort), -1) + 1 FROM banks").fetchone()[0]
            conn.execute("INSERT INTO banks (name, currency, is_broker, sort) VALUES (?, ?, ?, ?)",
                         (name, code, server.v_flag(b.get("is_broker")), sort))
            return name

        def major(kind):
            def handle(i, m):
                text = str(m.get("rule") or "").strip()
                rule = next((k for k, label in builtin_info(kind) if text in (k, label)), None)
                parsed = server.parse_major({"name": m.get("name"), "rule": rule, "note": m.get("note")}, kind)
                if conn.execute("SELECT 1 FROM major_categories WHERE kind = ? AND name = ?", (kind, parsed["name"])).fetchone():
                    raise ApiError(400, f"已經有名為「{parsed['name']}」的大項類別")
                sort = conn.execute("SELECT COALESCE(MAX(sort), -1) + 1 FROM major_categories WHERE kind = ?", (kind,)).fetchone()[0]
                conn.execute("INSERT INTO major_categories (kind, name, rule, note, sort) VALUES (?, ?, ?, ?, ?)",
                             (kind, parsed["name"], parsed["rule"], parsed["note"], sort))
                return parsed["name"]
            return handle

        def category(i, c):
            grp, major_id = resolve_major(conn, "flow", c.get("major"))
            zone = c.get("zone") or c.get("side")
            zone = {**{v: k for k, v in ZONE_TEXT.items()}, **{v: k for k, v in LOAN_TEXT.items()}}.get(zone, zone)
            if grp == "general" and not zone:
                zone = "other"
            body = {"name": c.get("name"), "group": grp, "zone": zone, "sign": sign_value(c.get("sign", 0)),
                    "color": c.get("color"), "note": c.get("note")}
            parsed = server.parse_category(body)
            if conn.execute("SELECT 1 FROM categories WHERE name = ?", (parsed["name"],)).fetchone():
                raise ApiError(400, f"已經有名為「{parsed['name']}」的收支類別")
            if grp == "general" and not parsed["color"]:
                parsed["color"] = server.pick_color(conn)
            sort = server.next_sort(conn, "categories", grp, major_id)
            conn.execute("INSERT INTO categories (name, grp, zone, sign, color, note, sort, major_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         (parsed["name"], grp, parsed["zone"], parsed["sign"], parsed["color"], parsed["note"], sort, major_id))
            return parsed["name"]

        def tag(i, t):
            parsed = server.parse_tag(t)
            server.insert_tag(conn, parsed)
            tagger = tag_rules.Tagger(conn, 0)
            tid = next(x["id"] for x in tagger.tags if x["name"] == parsed["name"])
            hits = sum(tid in tagger.auto(d) for (d,) in conn.execute("SELECT description FROM bank_records"))
            return {"name": parsed["name"], "matching_records": hits}

        def target(i, t):
            kind = t.get("kind") or "stock"
            kind = {label: key for key, label in server.TARGET_KINDS}.get(kind, kind)
            body = {**t, "kind": kind, "currency": currency_code(conn, t.get("currency") or server.BASE_CURRENCY)}
            parsed = server.parse_target(conn, body)
            if conn.execute("SELECT 1 FROM investment_targets WHERE name = ?", (parsed["name"],)).fetchone():
                raise ApiError(400, f"已經有名為「{parsed['name']}」的投資標的")
            conn.execute("INSERT INTO investment_targets (name, code, kind, currency, note) VALUES (?, ?, ?, ?, ?)",
                         (parsed["name"], parsed["code"], parsed["kind"], parsed["currency"], parsed["note"]))
            return parsed["name"]

        def account(i, a):
            body = {"name": a.get("name"), "bank_id": lookup(conn, "banks", a.get("bank"), "銀行帳戶"), "note": a.get("note")}
            parsed = server.parse_invest_account(conn, body)
            if conn.execute("SELECT 1 FROM investment_accounts WHERE name = ?", (parsed["name"],)).fetchone():
                raise ApiError(400, f"已經有名為「{parsed['name']}」的投資帳戶")
            sort = conn.execute("SELECT COALESCE(MAX(sort), -1) + 1 FROM investment_accounts").fetchone()[0]
            conn.execute("INSERT INTO investment_accounts (name, bank_id, note, sort) VALUES (?, ?, ?, ?)",
                         (parsed["name"], parsed["bank_id"], parsed["note"], sort))
            return parsed["name"]

        def invest_category(i, c):
            grp, major_id = resolve_major(conn, "invest", c.get("major"))
            parsed = server.parse_invest_category({"name": c.get("name"), "group": grp,
                                                   "sign": sign_value(c.get("sign", 0)), "note": c.get("note")})
            if conn.execute("SELECT 1 FROM investment_categories WHERE name = ?", (parsed["name"],)).fetchone():
                raise ApiError(400, f"已經有名為「{parsed['name']}」的投資增減類別")
            cash = [lookup(conn, "categories", n, "收支類別") for n in as_list(c.get("cash_categories"), "cash_categories")]
            sort = server.next_sort(conn, "investment_categories", grp, major_id)
            cid = conn.execute("INSERT INTO investment_categories (name, grp, sign, note, sort, major_id) VALUES (?, ?, ?, ?, ?, ?)",
                               (parsed["name"], grp, parsed["sign"], parsed["note"], sort, major_id)).lastrowid
            server.save_invest_category_links(conn, cid, cash)
            return parsed["name"]

        for key, label, handle in (("currencies", "幣別", currency), ("banks", "銀行帳戶", bank),
                                   ("category_majors", "收支大項類別", major("flow")), ("categories", "收支類別", category),
                                   ("tags", "標籤", tag),
                                   ("investment_targets", "投資標的", target), ("investment_accounts", "投資帳戶", account),
                                   ("investment_category_majors", "投資增減大項類別", major("invest")),
                                   ("investment_categories", "投資增減類別", invest_category)):
            done, errs = run_batch(as_list(args.get(key), key), label, handle)
            if done:
                created[key] = done
            errors += errs
        if errors or dry_run:
            conn.rollback()
        else:
            conn.commit()
    return finish(created, errors, dry_run)


def finish(created, errors, dry_run: bool) -> dict:
    if errors:
        return {"ok": False, "written": False, "errors": errors,
                "message": "有錯誤，這一批全部沒有寫入；修正後再送一次。"}
    return {"ok": True, "written": not dry_run, "dry_run": dry_run, "result": created,
            "message": "檢查通過，還沒有寫入（dry_run）。" if dry_run else "已寫入；請使用者在網頁按 F5 重新整理（寫錯可在「設定 → 異動紀錄」復原這一批）。"}


# ================================================================ 新增、修改、刪除紀錄

def bank_body(conn, r: dict) -> dict:
    return {"date": r.get("date"), "category": r.get("category"), "description": r.get("description"),
            "amount": r.get("amount"), "bank_id": lookup(conn, "banks", r.get("bank"), "銀行帳戶")}


def possible_duplicates(conn, values) -> list:
    """同一天、同一個銀行帳戶、同金額的既有紀錄（可能重複記）。"""
    d, _cat, _desc, amount, bank_id = values
    return [dict(r) for r in conn.execute(
        "SELECT id, date, category, amount, description FROM bank_records"
        " WHERE date = ? AND bank_id = ? AND ROUND(amount, 2) = ROUND(?, 2)", (d, bank_id, amount))]


def add_bank_records(args) -> dict:
    dry_run = bool(args.get("dry_run"))
    records = as_list(args.get("records"), "records")
    if not records:
        raise ApiError(400, "records 是空的")
    if not dry_run:
        before_write()
    dups = []
    with closing(connect()) as conn:
        def handle(i, r):
            values = server.parse_bank_record(bank_body(conn, r))
            server.ensure_category(conn, values[1], values[3])
            same = possible_duplicates(conn, values)
            if same:
                dups.append({"index": i, "existing": same})
            rid = conn.execute("INSERT INTO bank_records (date, category, description, amount, bank_id) VALUES (?, ?, ?, ?, ?)",
                               values).lastrowid
            server.save_record_tags(conn, rid, values[2], tag_ids(conn, r["tags"]) if r.get("tags") is not None else None)
            return {"index": i, "id": None if dry_run else rid, "date": values[0], "category": values[1], "amount": values[3]}
        created, errors = run_batch(records, "records ", handle)
        if errors or dry_run:
            conn.rollback()
        else:
            conn.commit()
    out = finish({"records": created}, errors, dry_run)
    if dups:
        out["possible_duplicates"] = dups
        out["duplicate_note"] = "這些筆和既有紀錄同一天、同帳戶、同金額，可能已經記過；請和使用者確認。"
    return out


def invest_body(conn, r: dict) -> dict:
    return {"date": r.get("date"), "quantity": r.get("quantity"), "description": r.get("description"),
            "account_id": lookup(conn, "investment_accounts", r.get("account"), "投資帳戶"),
            "category_id": lookup(conn, "investment_categories", r.get("category"), "投資增減類別"),
            "target_id": lookup(conn, "investment_targets", r.get("target"), "投資標的")}


def add_investment_records(args) -> dict:
    dry_run = bool(args.get("dry_run"))
    records = as_list(args.get("records"), "records")
    if not records:
        raise ApiError(400, "records 是空的")
    if not dry_run:
        before_write()
    with closing(connect()) as conn:
        def handle(i, r):
            values = server.parse_invest_record(conn, invest_body(conn, r))
            rid = conn.execute(
                "INSERT INTO investment_records (date, account_id, category_id, target_id, description, quantity)"
                " VALUES (?, ?, ?, ?, ?, ?)", values).lastrowid
            server.save_invest_record_links(conn, rid, values[2], as_list(r.get("cash_ids"), "cash_ids"))
            return {"index": i, "id": None if dry_run else rid, "date": values[0], "quantity": values[5],
                    "cash_ids": as_list(r.get("cash_ids"), "cash_ids")}
        created, errors = run_batch(records, "records ", handle)
        if errors or dry_run:
            conn.rollback()
        else:
            conn.commit()
    return finish({"records": created}, errors, dry_run)


def update_bank_record(args) -> dict:
    rid = args.get("id")
    if not isinstance(rid, int):
        raise ApiError(400, "請給要修改的 id")
    before_write()
    with closing(connect()) as conn, conn:
        old = conn.execute("SELECT r.*, b.name AS bank FROM bank_records r JOIN banks b ON b.id = r.bank_id WHERE r.id = ?",
                           (rid,)).fetchone()
        if not old:
            raise ApiError(404, f"找不到編號 {rid} 的金流紀錄")
        merged = {k: args.get(k, old[k]) for k in ("date", "category", "description", "amount", "bank")}
        values = server.parse_bank_record(bank_body(conn, merged))
        server.ensure_category(conn, values[1], values[3])
        conn.execute("UPDATE bank_records SET date = ?, category = ?, description = ?, amount = ?, bank_id = ?,"
                     " updated_at = datetime('now', 'localtime') WHERE id = ?", (*values, rid))
        server.save_record_tags(conn, rid, values[2], tag_ids(conn, args["tags"]) if args.get("tags") is not None else None)
        record = server.get_bank_record(conn, rid)
        return {"ok": True, "record": {**record, "tags": tag_rules.Tagger(conn, rid).names(rid, record["description"])}}


def update_investment_record(args) -> dict:
    rid = args.get("id")
    if not isinstance(rid, int):
        raise ApiError(400, "請給要修改的 id")
    before_write()
    with closing(connect()) as conn, conn:
        old = conn.execute(server.INVEST_RECORD_SELECT + " WHERE r.id = ?", (rid,)).fetchone()
        if not old:
            raise ApiError(404, f"找不到編號 {rid} 的投資紀錄")
        merged = {"date": args.get("date", old["date"]), "quantity": args.get("quantity", old["quantity"]),
                  "description": args.get("description", old["description"]),
                  "account": args.get("account", old["account"]), "category": args.get("category", old["category"]),
                  "target": args.get("target", old["target"])}
        values = server.parse_invest_record(conn, invest_body(conn, merged))
        conn.execute("UPDATE investment_records SET date = ?, account_id = ?, category_id = ?, target_id = ?, description = ?,"
                     " quantity = ?, updated_at = datetime('now', 'localtime') WHERE id = ?", (*values, rid))
        if "cash_ids" in args:
            server.save_invest_record_links(conn, rid, values[2], as_list(args["cash_ids"], "cash_ids"))
        return {"ok": True, "record": server.get_invest_record(conn, rid)}


def delete_records(args) -> dict:
    bank_ids = as_list(args.get("bank_record_ids"), "bank_record_ids")
    invest_ids = as_list(args.get("investment_record_ids"), "investment_record_ids")
    if not bank_ids and not invest_ids:
        raise ApiError(400, "請給要刪除的 bank_record_ids 或 investment_record_ids")
    ids = server.v_id_list(bank_ids, "bank_record_ids"), server.v_id_list(invest_ids, "investment_record_ids")
    before_write()
    with closing(connect()) as conn, conn:
        for table, wanted, label in (("bank_records", ids[0], "金流紀錄"), ("investment_records", ids[1], "投資紀錄")):
            if wanted:
                found = {r[0] for r in conn.execute(f"SELECT id FROM {table} WHERE id IN ({','.join('?' * len(wanted))})", wanted)}
                missing = [i for i in wanted if i not in found]
                if missing:
                    raise ApiError(404, f"找不到{label}編號：{'、'.join(map(str, missing))}（這批都沒有刪除）")
        for table, wanted in (("investment_records", ids[1]), ("bank_records", ids[0])):
            if wanted:
                conn.execute(f"DELETE FROM {table} WHERE id IN ({','.join('?' * len(wanted))})", wanted)
    return {"ok": True, "deleted_bank_records": len(ids[0]), "deleted_investment_records": len(ids[1]),
            "message": "已刪除（對應的金流關聯一起拿掉）；使用者可以在網頁「設定 → 異動紀錄」復原。"}


# ================================================================ 匯入、匯出

def import_backup_file(args) -> dict:
    """預設只檢查；confirm: true 才會備份後取代全部資料。"""
    import import_backup
    path = Path(str(args.get("path") or "")).expanduser()
    if not path.is_file():
        raise ApiError(400, f"找不到檔案「{path}」")
    try:
        workbook = import_backup.read_workbook(path.read_bytes())
    except import_backup.ImportError_ as err:
        raise ApiError(400, str(err)) from None
    with closing(connect()) as conn:
        result = import_backup.check(workbook, server.import_rules(), conn)
    summary = {"labels": result["labels"], "current": result["current"], "after_import": result["counts"],
               "errors": result["errors"], "warnings": result["warnings"]}
    if result["errors"] or not args.get("confirm"):
        return {**summary, "written": False,
                "message": "檔案有問題，不能匯入。" if result["errors"] else
                "檢查通過，還沒有匯入。給使用者看筆數變化並取得同意後，帶 confirm: true 再呼叫一次（會取代全部資料）。"}
    before_write()
    counts = server.apply_import(result["plan"])
    return {**summary, "written": True, "imported": counts,
            "message": "已匯入（匯入前的資料庫已備份到 data/backups）；請使用者在網頁按 F5 重新整理。"}


def export_backup(args) -> dict:
    import export_backup as xb
    folder = Path(str(args.get("folder"))).expanduser() if args.get("folder") else server.default_export_dir()
    folder.mkdir(parents=True, exist_ok=True)
    result = xb.export(server.DB_PATH, folder, server.default_settings())
    return {"path": str(result["path"]), "files": result["files"], "bank_records": result["count"],
            "investment_records": result["invest_count"], "first_date": result["first"], "last_date": result["last"]}


def write_import_template(args) -> dict:
    path = Path(str(args.get("path") or "")).expanduser()
    if not str(args.get("path") or "").strip():
        raise ApiError(400, "請給要存的檔案路徑（.xlsx）")
    if path.suffix.lower() != ".xlsx":
        path = path.with_suffix(".xlsx")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(server.template_bytes())
    return {"path": str(path), "message": "已寫入匯入範本（格式同匯出備份的帳務紀錄.xlsx；「填寫說明」頁有每一欄的填法）。"}


# ================================================================ 工具清單

S = lambda **kw: {"type": "object", "properties": kw, "additionalProperties": False}  # noqa: E731
STR, INT, NUM, BOOL = {"type": "string"}, {"type": "integer"}, {"type": "number"}, {"type": "boolean"}
DATE = {"type": "string", "description": "YYYY-MM-DD"}
NAMES = {"type": "array", "items": {"type": "string"}}
IDS = {"type": "array", "items": {"type": "integer"}}
DRY = {"type": "boolean", "description": "true＝只檢查不寫入（建議先用 true 檢查，給使用者確認後再用 false 寫入）"}
PAGE = {"limit": {"type": "integer", "description": "最多幾筆（預設 200，最多 5000）"}, "offset": INT,
        "order": {"type": "string", "enum": ["desc", "asc"], "description": "依日期排序，預設 desc（新到舊）"}}

TOOLS = [
    ("get_overview", "查看整體設定與概況：幣別、銀行帳戶（含餘額、筆數）、收支大項類別與收支類別（含正負號規則）、"
     "標籤（含關鍵字、筆數）、投資增減大項類別與投資增減類別（含對應的收支類別）、投資帳戶、投資標的（含持有數量）。新增資料前先呼叫。",
     S(), get_overview, True),
    ("list_bank_records", "查詢金流紀錄（帳務明細）。amount 正＝錢進帳戶、負＝錢出帳戶。可用來檢查是否已經記過。",
     S(date_from=DATE, date_to=DATE, banks={**NAMES, "description": "銀行帳戶名稱"},
       categories={**NAMES, "description": "收支類別名稱"}, keyword={**STR, "description": "明細內容包含的文字"},
       tags={**NAMES, "description": "標籤名稱（有其中一個就列出）"},
       amount={**NUM, "description": "金額完全相同（含正負號）"},
       only_unlinked_invest_cash={**BOOL, "description": "只列「於股市」「於基金」類別、還沒對應到投資紀錄的金流"}, **PAGE),
     list_bank_records, True),
    ("list_investment_records", "查詢投資紀錄（投資明細）：投資標的的數量增減，cash_ids 是對應的金流紀錄編號。",
     S(date_from=DATE, date_to=DATE, accounts={**NAMES, "description": "投資帳戶名稱"},
       categories={**NAMES, "description": "投資增減類別名稱"}, targets={**NAMES, "description": "投資標的名稱"},
       keyword={**STR, "description": "明細內容、投資標的名稱或代號包含的文字"}, **PAGE),
     list_investment_records, True),
    ("add_settings", "新增設定（同一個交易，依序處理：幣別 → 銀行帳戶 → 收支大項類別 → 收支類別 → 標籤 → 投資標的 → 投資帳戶 → "
     "投資增減大項類別 → 投資增減類別）。名稱不能和現有的重複；預設的大項類別不能改，自訂的大項類別要選計算方式"
     "（照哪一個預設大項計算）。新增前先跟使用者確認。",
     S(currencies={"type": "array", "items": S(code={**STR, "description": "3 個英文字母"}, label=STR, symbol=STR,
                                               decimals={"type": "integer", "enum": [0, 2]})},
       banks={"type": "array", "items": S(name=STR, currency={**STR, "description": "幣別代碼或名稱，例如 TWD、台幣"},
                                          is_broker={**BOOL, "description": "股票交割帳戶"})},
       category_majors={"type": "array", "items": S(
           name=STR, rule={**STR, "description": "計算方式（照哪一個預設大項）：收支、轉帳、於股市、於基金、借貸"}, note=STR)},
       categories={"type": "array", "items": S(
           name=STR, major={**STR, "description": "收支大項類別：預設的收支、轉帳、於股市、於基金、借貸，或自訂大項的名稱"},
           zone={**STR, "description": "計算方式是「收支」的大項：卡片分區（收入、支出、其他）"},
           side={**STR, "description": "計算方式是「借貸」的大項：借貸項目（向別人借入、借出給別人）"},
           sign={"description": "1＝只能是正數、-1＝只能是負數、0＝不限定"}, note=STR)},
       tags={"type": "array", "items": S(
           name=STR, keywords={**NAMES, "description": "關鍵字：明細內容含有其中一個的紀錄自動有這個標籤（選填）；"
                                                       "回傳的 matching_records 是目前符合的筆數"}, note=STR)},
       investment_targets={"type": "array", "items": S(
           name=STR, code={**STR, "description": "代號，例如 2330"}, kind={**STR, "description": "股票、ETF、基金、債券、其他"},
           currency={**STR, "description": "幣別代碼或名稱"}, note=STR)},
       investment_accounts={"type": "array", "items": S(name=STR, bank={**STR, "description": "資金進出的銀行帳戶名稱"}, note=STR)},
       investment_category_majors={"type": "array", "items": S(
           name=STR, rule={**STR, "description": "計算方式（照哪一個預設大項）：增倉、減倉、做空增倉、做空減倉、其他增減"}, note=STR)},
       investment_categories={"type": "array", "items": S(
           name=STR, major={**STR, "description": "投資增減大項類別：預設的增倉、減倉、做空增倉、做空減倉、其他增減，或自訂大項的名稱"},
           sign={"description": "計算方式是「其他增減」時才要給：1、-1 或 0；其他的正負號固定"},
           cash_categories={**NAMES, "description": "對應的收支類別（只能是「於股市」「於基金」大項的）"}, note=STR)},
       dry_run=DRY),
     add_settings, False),
    ("add_bank_records", "新增金流紀錄（同一個交易：有一筆不對就整批不寫）。回傳 possible_duplicates＝同日、同帳戶、同金額的既有紀錄。",
     S(records={"type": "array", "items": S(
         date=DATE, bank={**STR, "description": "銀行帳戶名稱"}, category={**STR, "description": "收支類別名稱"},
         amount={**NUM, "description": "正＝錢進帳戶、負＝錢出帳戶"}, description={**STR, "description": "明細內容（選填）"},
         tags={**NAMES, "description": "標籤名稱（選填）。通常不用給：會依關鍵字自動加上；有給就以給的為準"})},
       dry_run=DRY),
     add_bank_records, False),
    ("add_investment_records", "新增投資紀錄（同一個交易）。quantity 正＝增加、負＝減少；cash_ids 是要對應的金流紀錄編號"
     "（要是這個投資增減類別「對應的收支類別」的紀錄，且還沒對應到其他投資紀錄）。",
     S(records={"type": "array", "items": S(
         date=DATE, account={**STR, "description": "投資帳戶名稱"}, category={**STR, "description": "投資增減類別名稱"},
         target={**STR, "description": "投資標的名稱"}, quantity={**NUM, "description": "股數或單位數，正＝增加、負＝減少"},
         description=STR, cash_ids={**IDS, "description": "對應的金流紀錄編號（選填）"})},
       dry_run=DRY),
     add_investment_records, False),
    ("update_bank_record", "修改一筆金流紀錄；沒給的欄位不變。",
     {**S(id=INT, date=DATE, bank=STR, category=STR, amount=NUM, description=STR,
          tags={**NAMES, "description": "這筆要有的標籤（全部列出；空陣列＝都不要）；不給就維持自動判斷與之前的調整"}), "required": ["id"]},
     update_bank_record, False),
    ("update_investment_record", "修改一筆投資紀錄；沒給的欄位不變；給 cash_ids 會整份換掉對應的金流。",
     {**S(id=INT, date=DATE, account=STR, category=STR, target=STR, quantity=NUM, description=STR, cash_ids=IDS),
      "required": ["id"]},
     update_investment_record, False),
    ("delete_records", "刪除金流紀錄或投資紀錄（依編號）。刪除前一定要先跟使用者確認。",
     S(bank_record_ids=IDS, investment_record_ids=IDS), delete_records, False),
    ("import_backup_file", "用匯出備份的壓縮檔（.zip，不用先解壓縮）或 Excel 檔（格式同裡面的帳務紀錄.xlsx 或匯入範本）重建整個工具。不帶 confirm 只檢查；"
     "confirm: true 會先備份資料庫，再用檔案內容取代全部設定與紀錄。",
     {**S(path={**STR, "description": "這台電腦上的 .zip 或 .xlsx 檔完整路徑"}, confirm=BOOL), "required": ["path"]},
     import_backup_file, False),
    ("export_backup", "匯出備份：一個 .zip，裡面有帳務紀錄.xlsx＋帳務紀錄.csv＋投資紀錄.csv＋資料說明.md；回傳壓縮檔路徑。",
     S(folder={**STR, "description": "匯出位置（選填，預設 data/exports）"}), export_backup, False),
    ("write_import_template", "把匯入範本（.xlsx，已填好預設幣別、收支類別、建議的投資增減類別）存到指定路徑。",
     {**S(path={**STR, "description": "要存的 .xlsx 完整路徑"}), "required": ["path"]}, write_import_template, False),
]
HANDLERS = {name: handler for name, _, _, handler, _ in TOOLS}


def tool_list() -> list:
    return [{"name": name, "description": desc, "inputSchema": schema,
             "annotations": {"readOnlyHint": read_only, "destructiveHint": name in ("delete_records", "import_backup_file")}}
            for name, desc, schema, _, read_only in TOOLS]


# ================================================================ JSON-RPC（stdio）

_initialized = False


def ensure_db() -> None:
    global _initialized
    if not _initialized:
        server.init_db()  # 資料庫不存在就建立；舊版資料庫先升級（同網頁伺服器啟動時）
        _initialized = True


def call_tool(params: dict) -> dict:
    name = params.get("name")
    args = params.get("arguments") or {}
    handler = HANDLERS.get(name)
    if not handler:
        return {"content": [{"type": "text", "text": f"沒有這個工具：{name}"}], "isError": True}
    try:
        if not isinstance(args, dict):
            raise ApiError(400, "arguments 要是物件")
        ensure_db()
        result = handler(args)
        return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=1, default=str)}],
                "isError": isinstance(result, dict) and result.get("ok") is False}
    except ApiError as err:
        return {"content": [{"type": "text", "text": err.message}], "isError": True}
    except Exception as err:  # noqa: BLE001
        traceback.print_exc()
        return {"content": [{"type": "text", "text": f"發生錯誤：{err}"}], "isError": True}


def handle(msg) -> dict | None:
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if "id" not in msg:  # 通知（notifications/initialized 等）：不用回
        return None
    if method == "initialize":
        asked = params.get("protocolVersion")
        result = {"protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                  "capabilities": {"tools": {"listChanged": False}}, "serverInfo": SERVER_INFO, "instructions": INSTRUCTIONS}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": tool_list()}
    elif method == "tools/call":
        result = call_tool(params)
    elif method in ("resources/list", "prompts/list"):
        result = {method.split("/")[0]: []}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def main() -> None:
    parser = argparse.ArgumentParser(description="資產管理工具的 MCP 伺服器（stdio）")
    parser.add_argument("--db", type=Path, default=server.DEFAULT_DB, help="SQLite 資料檔路徑")
    args = parser.parse_args()
    server.DB_PATH = args.db.resolve()
    server.change_source.set("ai")  # 異動紀錄的來源
    out = sys.stdout.buffer
    sys.stdout = sys.stderr  # 協定訊息只走 out；其他 print（例如資料庫升級的訊息）改到 stderr
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    def send(payload) -> None:
        out.write(json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n")
        out.flush()

    for line in sys.stdin.buffer:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            continue
        if isinstance(msg, list):  # 舊版規格的批次
            replies = [r for r in (handle(m) for m in msg) if r is not None]
            if replies:
                send(replies)
            continue
        reply = handle(msg)
        if reply is not None:
            send(reply)


if __name__ == "__main__":
    main()
