"""依「金流紀錄」帶入「投資管理」（investment_records：投資標的的數量增減）。

兩種用法
  * server.init_db 第一次建立投資紀錄表時自動執行一次（run）。
  * 重新匯入（會先備份、再刪掉現有的投資紀錄重建）：
        python app\\invest_import.py              # 只試算，列出會產生的紀錄與持有數量
        python app\\invest_import.py --commit     # 寫入（先另存 backups\\ledger-before-reimport-invest-時間.db）
        python app\\invest_import.py --db 其他.db  # 指定資料檔

來源：金流紀錄裡「於股市」「於基金」組的紀錄；投資帳戶＝銀行帳戶對應的投資帳戶（例如甲銀行 → 甲證券）
  買X(價格)*股數                         → 股票做多增倉 ＋股數（「買X認股」記在 X 名下）
  賣X(價格)*股數                         → 股票做多減倉 －股數
  賣X配股(價格)*股數                     → 股票做多減倉 －股數（記在 X 名下）；
                                           配股入帳沒有金流，另補一筆「股票配股」＋股數，
                                           日期用賣出前最近一次「X現金股利」的日期（沒有就用賣出日期）
  放空X(價格)*股數之保證金               → 股票做空增倉 ＋股數
  退回放空X(價格)*股數之盈虧+放空保證金 → 股票做空減倉 －股數
  X現金股利                              → 股數不變，不產生紀錄
  於基金組（例如 購買「某基金」）        → 投入記「基金增倉」、回收記「基金減倉」；金流紀錄沒有單位數，
                                           數量暫填金額，明細內容註明要改成實際單位數
明細內容＝金流紀錄的明細內容＋（金流紀錄 金額）。找不到的投資標的會新增（類型股票、幣別同銀行帳戶）。
每筆投資紀錄也記下來源的金流紀錄（investment_record_links「對應的金流紀錄」，算損益用）；
來源的收支類別要在該投資增減類別「對應的金流紀錄」設定裡（設定頁），不在的不對應。

link_existing：第一次建立對應表時（server.init_db）執行一次：
  * 投資增減類別還沒設定「對應的金流紀錄」的，依 NEEDED_CATEGORIES 設定預設的對應
  * 既有的投資紀錄依明細內容裡的「（金流紀錄 金額）」找回來源金流紀錄（同日期、同銀行帳戶、同明細內容、同金額）
"""
from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from collections import defaultdict
from contextlib import closing
from pathlib import Path

# 用到的投資增減類別：(名稱, 投資增減大項類別, 正負號, 預設「對應的金流紀錄」的收支類別)；資料庫沒有就新增
NEEDED_CATEGORIES = (
    ("股票做多增倉", "add", 1, ("股票做多投入", "股票配息")),
    ("股票做空增倉", "short_add", 1, ("股票做空投入",)),
    ("股票做多減倉", "reduce", -1, ("股票做多回收",)),
    ("股票做空減倉", "short_reduce", -1, ("股票做空回收",)),
    ("股票配股", "other", 1, ()),
    ("基金增倉", "add", 1, ("基金投入", "基金配息")),
    ("基金減倉", "reduce", -1, ("基金回收",)),
)
TAG = re.compile(r"^(.*?)（金流紀錄 ([+-][\d,]+(?:\.\d+)?)）")
TRADE = re.compile(r"^(買|賣|退回放空|放空)(.+?)\(([\d.,]+)\)\*([\d,.]+)(之.*)?$")
CASH_DIVIDEND = re.compile(r"^(.+?)現金股利")


def qty(x: float) -> str:
    return f"{x:,.0f}" if float(x).is_integer() else f"{x:,.4f}".rstrip("0").rstrip(".")


def money(x: float) -> str:
    return f"{x:+,.0f}" if float(x).is_integer() else f"{x:+,.2f}"


def _set_default_links(conn: sqlite3.Connection, category_id: int, cash_names) -> None:
    """投資增減類別的「對應的金流紀錄」設成預設的收支類別（只用資料庫裡有的「於股市」「於基金」類別）。"""
    for name in cash_names:
        conn.execute("INSERT OR IGNORE INTO investment_category_links (invest_category_id, category_id)"
                     " SELECT ?, id FROM categories WHERE name = ? AND grp IN ('stock', 'fund')", (category_id, name))


def _category_ids(conn: sqlite3.Connection) -> dict:
    ids = {r[1]: r[0] for r in conn.execute("SELECT id, name FROM investment_categories")}
    sort = conn.execute("SELECT COALESCE(MAX(sort), -1) + 1 FROM investment_categories").fetchone()[0]
    for name, grp, sign, cash_names in NEEDED_CATEGORIES:
        if name not in ids:
            ids[name] = conn.execute("INSERT INTO investment_categories (name, grp, sign, sort) VALUES (?, ?, ?, ?)",
                                     (name, grp, sign, sort)).lastrowid
            _set_default_links(conn, ids[name], cash_names)
            sort += 1
    return ids


def _allowed_cash(conn: sqlite3.Connection) -> dict:
    """投資增減類別 id → 「對應的金流紀錄」設定裡的收支類別名稱。"""
    allowed = defaultdict(set)
    for icat, name in conn.execute("SELECT l.invest_category_id, c.name FROM investment_category_links l"
                                   " JOIN categories c ON c.id = l.category_id"):
        allowed[icat].add(name)
    return allowed


def link_existing(conn: sqlite3.Connection) -> dict:
    """還沒設定對應的投資增減類別設成預設的對應；既有投資紀錄依「（金流紀錄 金額）」連回來源金流紀錄。
    回傳 {"linked": 筆數}。呼叫端負責交易。"""
    for name, _grp, _sign, cash_names in NEEDED_CATEGORIES:
        row = conn.execute("SELECT id FROM investment_categories WHERE name = ?", (name,)).fetchone()
        if row and not conn.execute("SELECT 1 FROM investment_category_links WHERE invest_category_id = ?",
                                    (row[0],)).fetchone():
            _set_default_links(conn, row[0], cash_names)
    allowed = _allowed_cash(conn)
    linked = 0
    records = conn.execute(
        "SELECT r.id, r.date, r.category_id, r.description, a.bank_id FROM investment_records r"
        " JOIN investment_accounts a ON a.id = r.account_id"
        " WHERE r.id NOT IN (SELECT record_id FROM investment_record_links) ORDER BY r.date, r.id").fetchall()
    for record_id, day, category_id, desc, bank_id in records:
        m = TAG.match(desc or "")
        names = allowed.get(category_id)
        if not m or not names or bank_id is None:
            continue
        amount = float(m.group(2).replace(",", ""))
        found = conn.execute(
            f"SELECT id FROM bank_records WHERE date = ? AND bank_id = ? AND TRIM(description) = ?"
            f" AND ABS(amount - ?) < 0.005 AND category IN ({','.join('?' * len(names))})"
            " AND id NOT IN (SELECT bank_record_id FROM investment_record_links) ORDER BY id LIMIT 1",
            (day, bank_id, m.group(1), amount, *names)).fetchone()
        if found:
            conn.execute("INSERT INTO investment_record_links (record_id, bank_record_id) VALUES (?, ?)",
                         (record_id, found[0]))
            linked += 1
    return {"linked": linked}


def _target_id(conn: sqlite3.Connection, targets: dict, name: str, currency: str, notes: list) -> int:
    if name not in targets:
        targets[name] = conn.execute("INSERT INTO investment_targets (name, kind, currency) VALUES (?, 'stock', ?)",
                                     (name, currency)).lastrowid
        notes.append(f"新增投資標的「{name}」")
    return targets[name]


def run(conn: sqlite3.Connection) -> dict:
    """寫入投資紀錄，回傳 {"records": 筆數, "notes": [說明…], "holdings": {標的: 數量}}。呼叫端負責交易。"""
    notes: list[str] = []
    flows = conn.execute(
        "SELECT r.id, r.date, r.amount, r.description, r.bank_id, b.currency, c.grp, r.category"
        " FROM bank_records r JOIN categories c ON c.name = r.category JOIN banks b ON b.id = r.bank_id"
        " WHERE c.grp IN ('stock', 'fund') ORDER BY r.date, r.id").fetchall()
    if not flows:
        return {"records": 0, "notes": notes, "holdings": {}}
    cats = _category_ids(conn)
    allowed = _allowed_cash(conn)
    targets = {r[1]: r[0] for r in conn.execute("SELECT id, name FROM investment_targets")}
    accounts = {}
    for bank_id, account_id in conn.execute("SELECT bank_id, id FROM investment_accounts ORDER BY sort DESC, id DESC"):
        accounts[bank_id] = account_id  # 同一個銀行帳戶有幾個投資帳戶時，用排最前面的
    rows: list[tuple] = []  # (date, account_id, category_id, target_id, description, quantity, 來源金流紀錄 id 或 None)
    dividend_dates = defaultdict(list)  # 股票名稱 → 現金股利日期（補配股入帳用）
    skipped_cash, no_account = 0, set()

    for flow_id, day, amount, desc, bank_id, currency, grp, _cash_category in flows:
        desc = (desc or "").strip()
        if grp == "stock" and (m := CASH_DIVIDEND.match(desc)):
            dividend_dates[m.group(1)].append(day)
            skipped_cash += 1
            continue
        account = accounts.get(bank_id)
        if account is None:
            no_account.add(bank_id)
            continue
        tag = f"（金流紀錄 {money(amount)}）"
        if grp == "fund":
            names = [n for n in targets if n and n in desc]
            if not names or not amount:
                notes.append(f"{day} 的基金紀錄「{desc}」找不到對應的投資標的，沒有帶入")
                continue
            name = max(names, key=len)
            units = abs(amount) if amount < 0 else -abs(amount)
            category = cats["基金增倉"] if amount < 0 else cats["基金減倉"]
            rows.append((day, account, category, targets[name],
                         f"{desc}{tag}；單位數不明，數量暫填金額，請改成實際單位數", units, flow_id))
            notes.append(f"{day} 基金「{name}」的數量暫填金額 {abs(amount):,.0f}，請改成實際單位數")
            continue
        m = TRADE.match(desc)
        if not m:
            notes.append(f"{day} 看不懂的股票紀錄「{desc}」，沒有帶入")
            continue
        action, name, _price, shares = m.group(1), m.group(2).strip(), m.group(3), float(m.group(4).replace(",", ""))
        if action == "買":
            name = re.sub(r"認股$", "", name)
            rows.append((day, account, cats["股票做多增倉"], _target_id(conn, targets, name, currency, notes), desc + tag, shares,
                         flow_id))
        elif action == "賣":
            stock_dividend = name.endswith("配股")
            name = re.sub(r"配股$", "", name)
            target = _target_id(conn, targets, name, currency, notes)
            if stock_dividend:  # 配股入帳沒有金流：補一筆股票配股（日期用之前最近一次現金股利）
                before = [d for d in dividend_dates.get(name, []) if d <= day]
                got = before[-1] if before else day
                rows.append((got, account, cats["股票配股"], target,
                             f"{name}配股 {qty(shares)} 股（配股入帳沒有金流，日期用{name}現金股利的日期；依「{desc}」補記）", shares,
                             None))
                notes.append(f"補記配股：{got} {name} ＋{qty(shares)} 股")
            rows.append((day, account, cats["股票做多減倉"], target, desc + tag, -shares, flow_id))
        elif action == "放空":
            rows.append((day, account, cats["股票做空增倉"], _target_id(conn, targets, name, currency, notes), desc + tag, shares,
                         flow_id))
        else:  # 退回放空
            rows.append((day, account, cats["股票做空減倉"], _target_id(conn, targets, name, currency, notes), desc + tag, -shares,
                         flow_id))

    if no_account:
        names = [r[0] for r in conn.execute(
            f"SELECT name FROM banks WHERE id IN ({','.join('?' * len(no_account))})", tuple(no_account))]
        notes.append(f"這些銀行帳戶沒有對應的投資帳戶，紀錄沒有帶入：{'、'.join(names)}")
    notes.append(f"現金股利 {skipped_cash} 筆：股數不變，不產生投資紀錄")
    rows.sort(key=lambda r: r[0])
    cash_category = {r[0]: r[7] for r in flows}
    linked, unlinked = 0, 0
    for row in rows:
        record_id = conn.execute(
            "INSERT INTO investment_records (date, account_id, category_id, target_id, description, quantity)"
            " VALUES (?, ?, ?, ?, ?, ?)", row[:6]).lastrowid
        flow_id = row[6]
        if flow_id is None:
            continue
        if cash_category[flow_id] in allowed.get(row[2], ()):  # 來源的收支類別要在「對應的金流紀錄」設定裡
            conn.execute("INSERT INTO investment_record_links (record_id, bank_record_id) VALUES (?, ?)", (record_id, flow_id))
            linked += 1
        else:
            unlinked += 1
    notes.append(f"對應的金流紀錄：{linked} 筆投資紀錄連到來源金流紀錄"
                 + (f"；{unlinked} 筆的收支類別不在該投資增減類別「對應的金流紀錄」設定裡，沒有對應" if unlinked else ""))
    holdings = defaultdict(float)
    names = {v: k for k, v in targets.items()}
    for r in rows:
        holdings[names[r[3]]] += r[5]
    return {"records": len(rows), "notes": notes,
            "holdings": {k: round(v, 4) for k, v in holdings.items() if abs(v) > 1e-9}}


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import server

    ap = argparse.ArgumentParser(description="依金流紀錄重新匯入投資管理（會刪掉現有的投資紀錄）")
    ap.add_argument("--db", type=Path, default=server.DEFAULT_DB)
    ap.add_argument("--commit", action="store_true", help="寫入（先備份）；不加只試算")
    args = ap.parse_args()
    server.DB_PATH = args.db.resolve()
    backup = None
    if args.commit:
        backup = server.backup_before("reimport-invest")
        server.init_db()  # 還沒升級的資料庫先升級（異動紀錄的資料表）
        server.change_source.set("script")
    with closing(server.connect()) as conn:
        conn.row_factory = None
        old = conn.execute("SELECT COUNT(*) FROM investment_records").fetchone()[0]
        if args.commit:
            conn.execute("UPDATE change_context SET muted = 1")  # 逐筆不記，只在異動紀錄記一列摘要
        conn.execute("DELETE FROM investment_records")
        result = run(conn)
        if args.commit:
            conn.execute("UPDATE change_context SET muted = 0")
            server.changes.log_event(conn, "rebuild", {"invest_records": old},
                                     {"invest_records": result["records"], "labels": {"invest_records": "投資紀錄"}, "backup": backup})
        print(f"現有投資紀錄 {old} 筆 → 依金流紀錄重建 {result['records']} 筆")
        for note in result["notes"]:
            print(f"  {note}")
        print("  目前持有：" + "、".join(f"{k} {qty(v)}" for k, v in sorted(result["holdings"].items())))
        if args.commit:
            conn.commit()
            print("已寫入。")
        else:
            conn.rollback()
            print("只試算，沒有寫入（加 --commit 才寫入）。")


if __name__ == "__main__":
    main()
