#!/usr/bin/env python3
"""備份匯出：金流紀錄＋投資管理，給人看的 Excel，加上給 AI 用的 CSV 與資料說明。

匯出「金流紀錄」（銀行帳戶與收支紀錄）與「投資管理」（投資紀錄：投資標的的數量增減，及對應的金流紀錄）；
資產儀表板是應用這些資料，不另外匯出。
只用 Python 標準函式庫（Excel 檔直接寫 Office Open XML）。

    python app/export_backup.py                              # 匯出到 data/exports/帳務備份-日期-時間.zip
    python app/export_backup.py --db 其他.db --out 其他資料夾

匯出成一個壓縮檔（.zip），裡面有
  帳務紀錄.xlsx  「帳務明細」頁（每筆附記完後的帳戶餘額）、「帳戶餘額」頁、
                 「投資明細」頁（每筆附記完後該標的的持有數量）、「投資持有」頁，
                 以及「設定-」頁（幣別、銀行帳戶、收支類別、標籤、投資帳戶、投資增減類別、投資標的…）。
                 「設定 → 備份 → 匯入」用它重建整個工具（import_backup.py；選整個 .zip 或這個檔案都可以）；
                 匯入範本也是同一個格式（write_template）
  帳務紀錄.csv   金流紀錄，UTF-8（無 BOM）、一列一筆，給 AI 或程式讀
  投資紀錄.csv   投資紀錄，格式同上；「對應金流編號」對到帳務紀錄.csv 的「編號」
  資料說明.md    欄位、正負號、類別與計算規則，以及匯出當下的驗算數字
"""
from __future__ import annotations

import argparse
import csv
import shutil
import sqlite3
import sys
import tempfile
import zipfile
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from xml.sax.saxutils import escape

import tags

XLSX_NAME, CSV_NAME, INVEST_CSV_NAME, README_NAME = "帳務紀錄.xlsx", "帳務紀錄.csv", "投資紀錄.csv", "資料說明.md"
EPOCH = date(1899, 12, 30)  # Excel 日期序號的起點
CSV_COLUMNS = ("編號", "交易日期", "銀行帳戶名稱", "幣別", "收支大項類別", "收支類別", "收支金額", "明細內容", "標籤")
INVEST_CSV_COLUMNS = ("編號", "交易日期", "投資帳戶", "投資增減類別", "投資標的", "代號", "類型", "幣別", "增減數量",
                      "明細內容", "對應金流編號")
INVEST_SIGN_TEXT = {1: "增加（固定）", -1: "減少（固定）", 0: "增減都有"}  # 投資增減類別的正負號
DEFAULT_TARGET_KINDS = (("stock", "股票"), ("etf", "ETF"), ("fund", "基金"), ("bond", "債券"), ("other", "其他"))
PLACEHOLDER_MARK = "數量暫填金額"  # 依金流紀錄帶入的基金紀錄：金流紀錄沒有單位數，數量暫填金額
SIGN_TEXT = {1: "正（固定）", -1: "負（固定）", 0: "正負都有"}  # 收支類別的正負號（資料說明.md 用）
ZONE_LABEL = (("income", "收入"), ("expense", "支出"), ("other", "其他"))  # 收支組類別的卡片分區
LOAN_LABEL = (("borrow", "向別人借入"), ("lend", "借出給別人"))  # 借貸組類別的借貸項目
DEFAULT_INVEST_GROUPS = (("add", "增倉", 1), ("reduce", "減倉", -1), ("short_add", "做空增倉", 1),
                         ("short_reduce", "做空減倉", -1), ("other", "其他增減", 0))
SIGN_CELL = {1: "＋ 收", -1: "－ 支", 0: "不限定"}  # 設定-收支類別頁的正負號（同設定頁的寫法）
INVEST_SIGN_CELL = {1: "＋ 增", -1: "－ 減", 0: "不限定"}

# Excel 的頁名與欄位名稱（匯出、匯入範本、匯入共用）
SHEET_DETAIL, SHEET_BALANCE, SHEET_INVEST, SHEET_HOLDING = "帳務明細", "帳戶餘額", "投資明細", "投資持有"
SHEET_CURRENCIES, SHEET_BANKS, SHEET_CATEGORIES = "設定-幣別", "設定-銀行帳戶", "設定-收支類別"
SHEET_ACCOUNTS, SHEET_INVEST_CATEGORIES, SHEET_TARGETS = "設定-投資帳戶", "設定-投資增減類別", "設定-投資標的"
SHEET_FLOW_MAJORS, SHEET_INVEST_MAJORS = "設定-收支大項類別", "設定-投資增減大項類別"
SHEET_TAGS = "設定-標籤"
SHEET_GUIDE = "填寫說明"
MAJOR_HEAD = ["大項類別", "計算方式", "說明"]
TAG_HEAD = ["標籤", "關鍵字", "說明"]
DETAIL_HEAD = ["編號", "交易日期", "收支類別", "明細內容", "銀行帳戶名稱", "幣別", "收支金額", "帳戶餘額", "標籤"]
INVEST_HEAD = ["編號", "交易日期", "投資增減類別", "投資標的", "代號", "類型", "明細內容", "投資帳戶", "增減數量", "持有數量",
               "對應金流", "金流幣別", "對應金流編號"]
CURRENCY_HEAD = ["代碼", "名稱", "符號", "小數位數"]
BANK_HEAD = ["銀行帳戶名稱", "幣別", "股票交割帳戶"]
CATEGORY_HEAD = ["收支大項類別", "收支類別", "卡片分區／借貸項目", "正負號", "卡片顏色", "說明"]
ACCOUNT_HEAD = ["投資帳戶", "銀行帳戶名稱", "說明"]
INVEST_CATEGORY_HEAD = ["投資增減大項類別", "投資增減類別", "正負號", "對應的收支類別", "說明"]
TARGET_HEAD = ["投資標的", "代號", "類型", "幣別", "說明"]
# 匯入會讀的頁：頁名 → 用來找標題列的欄位；以及每頁一定要有的欄位（其他欄可以沒有）
IMPORT_SHEETS = {
    SHEET_FLOW_MAJORS: "大項類別", SHEET_INVEST_MAJORS: "大項類別", SHEET_CURRENCIES: "代碼", SHEET_BANKS: "銀行帳戶名稱", SHEET_CATEGORIES: "收支類別", SHEET_TAGS: "標籤", SHEET_TARGETS: "投資標的",
    SHEET_ACCOUNTS: "投資帳戶", SHEET_INVEST_CATEGORIES: "投資增減類別", SHEET_DETAIL: "交易日期", SHEET_INVEST: "交易日期",
}
# 自訂大項類別的兩頁、標籤頁可以沒有（沒有用到，或功能加上之前匯出的檔案）
OPTIONAL_SHEETS = (SHEET_FLOW_MAJORS, SHEET_INVEST_MAJORS, SHEET_TAGS)
IMPORT_REQUIRED = {
    SHEET_FLOW_MAJORS: ("大項類別", "計算方式"), SHEET_INVEST_MAJORS: ("大項類別", "計算方式"), SHEET_TAGS: ("標籤",),
    SHEET_CURRENCIES: ("代碼", "名稱"), SHEET_BANKS: ("銀行帳戶名稱", "幣別"),
    SHEET_CATEGORIES: ("收支大項類別", "收支類別", "正負號"), SHEET_TARGETS: ("投資標的", "幣別"),
    SHEET_ACCOUNTS: ("投資帳戶", "銀行帳戶名稱"), SHEET_INVEST_CATEGORIES: ("投資增減大項類別", "投資增減類別"),
    SHEET_DETAIL: ("交易日期", "收支類別", "銀行帳戶名稱", "收支金額"),
    SHEET_INVEST: ("交易日期", "投資增減類別", "投資標的", "投資帳戶", "增減數量"),
}


# ================================================================ 讀資料

def load(db_path: Path, settings: dict) -> dict:
    """先把資料庫複製到記憶體再讀，確保幾張表是同一個時間點。
    幣別與收支類別（含說明）讀資料庫的設定；settings 是預設值（server.default_settings()），
    提供固定的收支大項類別、投資增減大項類別，以及還沒有設定表的舊資料庫要用的幣別、收支類別。"""
    with closing(sqlite3.connect(db_path)) as src, closing(sqlite3.connect(":memory:")) as mem:
        src.backup(mem)
        mem.row_factory = sqlite3.Row
        try:  # 依設定頁的順序（舊資料庫沒有 sort 欄時依建立順序）
            banks = [dict(r) for r in mem.execute("SELECT id, name, currency, is_broker FROM banks ORDER BY sort, id")]
        except sqlite3.OperationalError:
            banks = [dict(r) for r in mem.execute("SELECT id, name, currency, is_broker FROM banks ORDER BY id")]
        rows = mem.execute(
            "SELECT r.id, r.date, r.category, r.description, r.amount, r.bank_id, b.name AS bank, b.currency"
            " FROM bank_records r JOIN banks b ON b.id = r.bank_id ORDER BY r.date, r.id").fetchall()
        try:
            currencies = [dict(r) for r in mem.execute("SELECT code, label, symbol, decimals FROM currencies ORDER BY sort, code")]
            categories = [{**dict(r), "group": r["grp"]} for r in mem.execute("SELECT * FROM categories")]
        except sqlite3.OperationalError:  # 還沒有幣別、收支類別表的舊資料庫
            currencies, categories = settings["currencies"], settings["categories"]
        try:  # 自訂的大項類別（還沒有這張表的舊資料庫是空的）
            majors = [dict(r) for r in mem.execute("SELECT * FROM major_categories ORDER BY sort, id")]
        except sqlite3.OperationalError:
            majors = []
        try:  # 標籤（同上）
            tagger = tags.Tagger(mem)
        except sqlite3.OperationalError:
            tagger = None
        invest = load_invest(mem)
    group_label = dict(settings["groups"])
    invest_groups = settings.get("invest_groups") or DEFAULT_INVEST_GROUPS
    invest_group_label = {g[0]: g[1] for g in invest_groups}
    major_name = {m["id"]: m["name"] for m in majors}
    for m in majors:
        m["rule_label"] = (group_label if m["kind"] == "flow" else invest_group_label).get(m["rule"], m["rule"])
    # 依大項類別排序：預設的依固定順序在前，自訂的依設定順序在後；major＝類別所屬大項的名稱
    for c, labels in [(c, group_label) for c in categories] + [(c, invest_group_label) for c in invest["categories"]]:
        c["major"] = major_name.get(c.get("major_id")) or labels.get(c["group"] if "group" in c else c.get("grp"), "")

    def ranker(kind, keys):
        rank = {k: i for i, k in enumerate(keys)}
        custom = {m["id"]: len(keys) + i for i, m in enumerate(x for x in majors if x["kind"] == kind)}
        return lambda c: (custom.get(c.get("major_id"), len(keys) + len(custom)) if c.get("major_id")
                          else rank.get(c.get("group", c.get("grp")), len(keys)), c.get("sort", 0), c["id"])
    categories.sort(key=ranker("flow", [k for k, _ in settings["groups"]]))
    invest["categories"].sort(key=ranker("invest", [g[0] for g in invest_groups]))
    groups = [(label, [c["name"] for c in categories if c["group"] == key]) for key, label in settings["groups"]]
    group_of = {c["name"]: c["major"] for c in categories}
    records, running = [], defaultdict(float)
    for r in rows:
        running[r["bank_id"]] = round(running[r["bank_id"]] + r["amount"], 2)
        names = tagger.names(r["id"], r["description"]) if tagger else []
        # 匯入時空白＝依關鍵字自動判斷，所以「關鍵字有對到、但全部排除」的要寫出來
        cell_text = "、".join(names) or (tags.NO_TAG if tagger and tagger.auto(r["description"]) else "")
        records.append({**dict(r), "group": group_of.get(r["category"], ""), "balance": running[r["bank_id"]],
                        "tags": names, "tag_cell": cell_text})
    for b in banks:
        mine = [r for r in records if r["bank_id"] == b["id"]]
        b.update(count=len(mine), balance=running[b["id"]], last_date=max((r["date"] for r in mine), default=""))
    # 資料裡用到、設定裡沒有的幣別排在最後（正常不會發生）
    known = {c["code"] for c in currencies}
    used = {b["currency"] for b in banks} | {t["currency"] for t in invest["targets"]}
    currencies += [{"code": c, "label": c, "symbol": c, "decimals": 2} for c in sorted(used - known)]
    # 投資紀錄：每筆附記完後該標的的持有數量、對應的金流紀錄
    by_id = {r["id"]: r for r in records}
    holding = defaultdict(float)
    for r in invest["records"]:
        holding[r["target_id"]] = round(holding[r["target_id"]] + r["quantity"], 4)
        r["holding"] = holding[r["target_id"]]
        r["cash"] = [by_id[i] for i in invest["links"].get(r["id"], []) if i in by_id]
    kinds = dict(settings.get("target_kinds") or DEFAULT_TARGET_KINDS)
    for t in invest["targets"]:
        mine = [r for r in invest["records"] if r["target_id"] == t["id"]]
        t.update(kind_label=kinds.get(t["kind"], t["kind"]), count=len(mine), holding=holding.get(t["id"], 0.0),
                 last_date=max((r["date"] for r in mine), default=""), cash=[c for r in mine for c in r["cash"]])
    return {"banks": banks, "records": records, "groups": groups, "group_label": group_label, "categories": categories,
            "currencies": currencies, "label": {c["code"]: c["label"] for c in currencies},
            "cents": {c["code"] for c in currencies if c["decimals"] == 2}, "exported_at": datetime.now(),
            "invest": invest, "kinds": kinds, "invest_groups": invest_groups, "invest_group_label": invest_group_label,
            "majors": majors, "tags": tagger.tags if tagger else []}


def load_invest(mem: sqlite3.Connection) -> dict:
    """投資管理的資料；還沒有投資管理（或還沒有對應金流）的舊資料庫，缺的部分是空的。"""
    out = {"accounts": [], "categories": [], "targets": [], "records": [], "category_cash": {}, "links": {}}
    try:
        out["accounts"] = [dict(r) for r in mem.execute(
            "SELECT a.id, a.name, a.note, b.name AS bank FROM investment_accounts a"
            " LEFT JOIN banks b ON b.id = a.bank_id ORDER BY a.sort, a.id")]
        out["categories"] = [{**dict(r), "grp": dict(r).get("grp", "other")} for r in mem.execute(
            "SELECT * FROM investment_categories ORDER BY sort, id")]
        out["targets"] = [dict(r) for r in mem.execute(
            "SELECT id, name, code, kind, currency, note FROM investment_targets ORDER BY name")]
        out["records"] = [dict(r) for r in mem.execute(
            "SELECT r.id, r.date, r.description, r.quantity, r.target_id, a.name AS account, c.name AS category,"
            " t.name AS target, t.code, t.kind, t.currency FROM investment_records r"
            " JOIN investment_accounts a ON a.id = r.account_id JOIN investment_categories c ON c.id = r.category_id"
            " JOIN investment_targets t ON t.id = r.target_id ORDER BY r.date, r.id")]
    except sqlite3.OperationalError:
        return out
    try:
        for icat, name in mem.execute(
                "SELECT l.invest_category_id, c.name FROM investment_category_links l"
                " JOIN categories c ON c.id = l.category_id ORDER BY c.grp DESC, c.sort, c.id"):
            out["category_cash"].setdefault(icat, []).append(name)
        for rec, cash in mem.execute(
                "SELECT l.record_id, l.bank_record_id FROM investment_record_links l"
                " JOIN bank_records b ON b.id = l.bank_record_id ORDER BY b.date, b.id"):
            out["links"].setdefault(rec, []).append(cash)
    except sqlite3.OperationalError:
        pass
    return out


def unit_of(kind: str) -> str:
    return "股" if kind in ("stock", "etf") else "單位"


def quantity_text(x: float) -> str:
    """數量：千分位，最多 4 位小數。"""
    return f"{x:,.4f}".rstrip("0").rstrip(".") if round(x, 4) != int(x) else f"{x:,.0f}"


def cash_sums(cash: list[dict]) -> dict:
    """對應金流依幣別加總：{幣別: 合計}"""
    sums: dict = {}
    for c in cash:
        sums[c["currency"]] = round(sums.get(c["currency"], 0.0) + c["amount"], 2)
    return sums


def cash_text(data: dict, cash: list[dict]) -> str:
    """說明檔用：「-88,675」，不同幣別分開列「+1,000 TWD、-5.00 USD」。"""
    sums = cash_sums(cash)
    sign = lambda x: "+" if x > 0 else ""  # noqa: E731
    return "、".join(f"{sign(v)}{shown_number(v, cur in data['cents'])}" + (f" {cur}" if len(sums) > 1 else "")
                     for cur, v in sums.items())


def plain_number(x: float) -> str:
    """CSV 用：沒有千分位，整數不帶小數點。"""
    x = round(x, 2)
    return str(int(x)) if x == int(x) else f"{x:.2f}".rstrip("0").rstrip(".")


def shown_number(x: float, cents: bool) -> str:
    """說明檔用：千分位，固定兩位小數的幣別（例如美金）或有小數時保留兩位。"""
    x = round(x, 2)
    return f"{x:,.2f}" if cents or x != int(x) else f"{x:,.0f}"


def period(records) -> tuple[str, str]:
    return (records[0]["date"], records[-1]["date"]) if records else ("", "")


# ================================================================ CSV（給 AI）

def write_csv(path: Path, data: dict) -> None:
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(CSV_COLUMNS)
        for r in data["records"]:
            w.writerow((r["id"], r["date"], r["bank"], r["currency"], r["group"], r["category"],
                        plain_number(r["amount"]), r["description"], "、".join(r["tags"])))


def write_invest_csv(path: Path, data: dict) -> None:
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(INVEST_CSV_COLUMNS)
        for r in data["invest"]["records"]:
            w.writerow((r["id"], r["date"], r["account"], r["category"], r["target"], r["code"],
                        data["kinds"].get(r["kind"], r["kind"]), r["currency"],
                        quantity_text(r["quantity"]).replace(",", ""), r["description"],
                        ";".join(str(c["id"]) for c in r["cash"])))


# ================================================================ 資料說明.md（給 AI）

def write_readme(path: Path, data: dict) -> None:
    records, banks, cats = data["records"], data["banks"], data["categories"]
    inv = data["invest"]
    first, last = period(records)
    inv_first, inv_last = period(inv["records"])
    brokers = "、".join(b["name"] for b in banks if b["is_broker"]) or "（未設定）"
    in_group = lambda key: [c["name"] for c in cats if c["group"] == key]  # noqa: E731
    transfer = in_group("transfer")
    loan = in_group("loan")
    loan_side = lambda side: [c["name"] for c in cats if c["group"] == "loan" and (c["zone"] == "lend") == (side == "lend")]  # noqa: E731
    examples = defaultdict(Counter)
    for r in records:
        if r["description"]:
            examples[r["category"]][r["description"]] += 1

    out = [
        "# 帳務紀錄 資料說明",
        "",
        "「資產管理工具」的完整備份（從匯出的壓縮檔解出來的）：金流紀錄頁（各銀行帳戶的收支紀錄）與投資管理頁（投資標的的數量增減），"
        f"匯出時間 {data['exported_at']:%Y-%m-%d %H:%M}。",
        "",
        f"- 金流紀錄：`{CSV_NAME}`，共 {len(records):,} 筆，期間 {first} ～ {last}，{len(banks)} 個銀行帳戶。",
        f"- 投資紀錄：`{INVEST_CSV_NAME}`，共 {len(inv['records']):,} 筆"
        + (f"，期間 {inv_first} ～ {inv_last}，{sum(1 for t in inv['targets'] if t['count'])} 個投資標的" if inv["records"] else "")
        + "（見下方「投資紀錄」）。",
        f"- 分析請讀這兩個 CSV；`{XLSX_NAME}` 是同一份資料給人看的版本，另有「設定-」頁（幣別、銀行帳戶、收支類別、標籤、"
        "投資帳戶、投資增減類別、投資標的…），可以在工具的「設定 → 備份 → 匯入」重建整個工具（直接選整個 .zip 也可以）。",
        "",
        "# 金流紀錄",
        "",
        "## 檔案格式",
        "",
        f"`{CSV_NAME}`：UTF-8（無 BOM）、逗號分隔、第一列是欄位名稱、一列一筆，依交易日期、編號由舊到新排序。",
        "",
        "| 欄位 | 說明 |",
        "|---|---|",
        "| 編號 | 系統內的流水號，不重複，可用來指稱某一筆；不代表時間先後 |",
        "| 交易日期 | YYYY-MM-DD |",
        "| 銀行帳戶名稱 | 錢進出的帳戶 |",
        "| 幣別 | 該帳戶的幣別：" + "、".join(f"{c['code']} {c['label']}" for c in data["currencies"]) + " |",
        "| 收支大項類別 | 預設的" + "、".join(g for g, _ in data["groups"]) + "（決定怎麼計算）"
        + "".join(f"；自訂的「{m['name']}」照「{m['rule_label']}」計算" for m in data["majors"] if m["kind"] == "flow") + " |",
        "| 收支類別 | 見下方「收支類別」 |",
        "| 收支金額 | 帶正負號的數字：正＝錢進這個帳戶、負＝錢出這個帳戶；單位是該列的幣別；沒有千分位 |",
        "| 明細內容 | 自由文字，可能是空的 |",
        "| 標籤 | 替明細內容分的類，用來統計明細；多個用「、」隔開，可能是空的（見下方「標籤」） |",
        "",
        "## 計算前必讀",
        "",
        "1. **幣別分開算**：不同幣別的金額不能相加，資料裡也沒有匯率。",
        "2. **帳戶餘額＝該帳戶所有紀錄的收支金額加總**。沒有另外的期初欄位，期初餘額是一筆「其他」類別的紀錄。",
        f"3. **轉帳不是收入也不是支出**：「{'／'.join(transfer) or '轉帳'}」是自己帳戶之間的移動，算收支時要排除。"
        "換匯的轉出與轉入幣別不同，金額不能互相抵銷。",
        "4. **投資的現金進出不等於損益**：「於股市」「於基金」記的是現金進出。某段期間合計為負，可能只是還持有部位；"
        "一個部位結束後，它的投入＋回收才是損益。每筆金流屬於哪一筆投資紀錄，見投資紀錄的「對應金流編號」。",
        "",
        "## 收支類別",
        "",
        "金額正負標「固定」的類別，系統存檔時會檢查方向：標「正」的只能是正數、標「負」的只能是負數；"
        "只有標「正負都有」的類別（例如「其他」）兩種都可能。",
        "",
        "| 收支大項類別 | 收支類別 | 金額正負 | 意思 | 常見明細內容 |",
        "|---|---|---|---|---|",
    ]
    group_label = data["group_label"]
    for c in cats:
        common = "、".join(f"`{d}`" for d, _ in examples[c["name"]].most_common(3)) or "（目前沒有紀錄）"
        out.append(f"| {c['major']} | {c['name']} | {SIGN_TEXT.get(c['sign'], '')} | {c['note']} | {common} |")
    zones = [(label, [c["name"] for c in cats if c["group"] == "general" and (c["zone"] or "other") == key])
             for key, label in ZONE_LABEL]
    out += [
        "",
        "## 股市紀錄的寫法",
        "",
        f"- 股票都在股票交割帳戶買賣：{brokers}。",
        "- 明細內容的格式，可用來解析股票名稱、價格、股數：",
        "  - `買{股票}({成交價})*{股數}`、`賣{股票}({成交價})*{股數}`",
        "  - `放空{股票}({放空價})*{股數}之保證金`",
        "  - `退回放空{股票}({買回價})*{股數}之盈虧+放空保證金`（同一天買回多筆會合成一筆）",
        "  - 現金股利：`{股票}現金股利`",
        "- 做多：買進日記投入（負）、賣出日記回收（正）。做空：放空日記投入保證金（負）、買回日記回收保證金＋盈虧（正）。",
        "",
        "## 工具上的統計口徑",
        "",
        "金流紀錄頁的資訊卡片這樣分（都在同一幣別內計算），想和工具上的數字一致時照這個算：",
        "",
        *(f"- {label}＝{'＋'.join(names)}" for label, names in zones if names),
        *(f"- {label}＝{'＋'.join(names)}" for label, names in
          (("於股市金額", in_group("stock")), ("於基金金額", in_group("fund"))) if names),
        *([f"- {'、'.join(transfer)}不列入"] if transfer else []),
        *([f"- 借貸（固定卡片，不受查詢條件影響）：" + "；".join(
            f"{label}＝{'＋'.join(names)}" for label, names in (("向別人借入", loan_side("borrow")), ("借出給別人", loan_side("lend"))) if names)
           ] if loan else []),
        "",
        "## 驗算用的數字（匯出當下）",
        "",
        "讀完資料後，先算出下面的數字核對，確認沒有讀錯或漏列。",
        "",
        "### 各帳戶",
        "",
        "| 銀行帳戶名稱 | 幣別 | 筆數 | 餘額 |",
        "|---|---|---:|---:|",
    ]
    cents = data["cents"]
    for b in banks:
        out.append(f"| {b['name']} | {b['currency']} | {b['count']:,} | {shown_number(b['balance'], b['currency'] in cents)} |")
    out.append(f"| 合計 | | {len(records):,} | （不同幣別不相加） |")
    out += ["", "### 各幣別、各收支類別", "", "| 幣別 | 收支類別 | 筆數 | 合計 |", "|---|---|---:|---:|"]
    order = [c["name"] for c in cats]
    for cur in (c["code"] for c in data["currencies"]):
        tally = defaultdict(lambda: [0, 0.0])
        for r in records:
            if r["currency"] == cur:
                tally[r["category"]][0] += 1
                tally[r["category"]][1] += r["amount"]
        for c in order + sorted(set(tally) - set(order)):
            if tally[c][0]:
                out.append(f"| {cur} | {c} | {tally[c][0]:,} | {shown_number(tally[c][1], cur in cents)} |")
    out += tags_readme(data)
    out += invest_readme(data)
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def tags_readme(data: dict) -> list[str]:
    """資料說明的「標籤」部分（沒有設定標籤時不寫）。"""
    if not data["tags"]:
        return []
    out = ["", "### 標籤", "",
           "明細內容含有關鍵字的紀錄自動有那個標籤，也可以個別加上或排除，所以以 CSV 的「標籤」欄為準。"
           "**一筆紀錄可以有好幾個標籤，各標籤的合計不能相加。**", "",
           "| 標籤 | 關鍵字 | 說明 | 幣別 | 筆數 | 合計 |", "|---|---|---|---|---:|---:|"]
    for t in data["tags"]:
        mine = [r for r in data["records"] if t["name"] in r["tags"]]
        head = f"| {t['name']} | {'、'.join(t['keywords']) or '（只有個別加上）'} | {t['note']} "
        used = [c["code"] for c in data["currencies"] if any(r["currency"] == c["code"] for r in mine)]
        for cur in used:
            rows = [r for r in mine if r["currency"] == cur]
            out.append(f"{head}| {cur} | {len(rows):,} | {shown_number(sum(r['amount'] for r in rows), cur in data['cents'])} |")
        if not used:
            out.append(f"{head}| | 0 | 0 |")
    return out


def invest_readme(data: dict) -> list[str]:
    """資料說明的「投資紀錄」部分。"""
    inv = data["invest"]
    records = inv["records"]
    placeholder = [r for r in records if PLACEHOLDER_MARK in r["description"]]
    linked = sum(1 for r in records if r["cash"])
    out = [
        "",
        "# 投資紀錄",
        "",
        "投資管理頁記的是**投資標的的數量增減**（股數、單位數）；買賣的錢記在金流紀錄（投資帳戶綁的銀行帳戶）。"
        "兩邊用「對應金流編號」連起來。",
        "",
        "## 檔案格式",
        "",
        f"`{INVEST_CSV_NAME}`：格式同 `{CSV_NAME}`（UTF-8 無 BOM、逗號分隔、第一列是欄位名稱），依交易日期、編號由舊到新排序。",
        "",
        "| 欄位 | 說明 |",
        "|---|---|",
        "| 編號 | 投資紀錄的流水號，不重複；和金流紀錄的編號是兩套，不能混用 |",
        "| 交易日期 | YYYY-MM-DD |",
        "| 投資帳戶 | 放這個投資標的的帳戶（證券戶、保單…），見下方「投資帳戶」 |",
        "| 投資增減類別 | 見下方「投資增減類別」 |",
        "| 投資標的 | 股票、基金等的名稱；同一個名稱就是同一個標的 |",
        "| 代號 | 股票代號等，可能是空的 |",
        "| 類型 | " + "、".join(data["kinds"].values()) + "；股票、ETF 的數量單位是「股」，其他是「單位」 |",
        "| 幣別 | 投資標的的幣別 |",
        "| 增減數量 | 帶正負號：正＝增加、負＝減少；沒有千分位，最多 4 位小數 |",
        "| 明細內容 | 自由文字，可能是空的；依金流紀錄帶入的紀錄，會寫著來源金流的明細內容與金額 |",
        f"| 對應金流編號 | 這筆投資紀錄對應的金流紀錄（`{CSV_NAME}` 的「編號」），多筆用分號 `;` 隔開；空的＝沒有對應 |",
        "",
        "## 計算前必讀",
        "",
        "1. **持有數量＝該投資標的所有紀錄的增減數量加總**（不分投資帳戶）。",
        "2. **這裡沒有金額**：一筆投資紀錄花了或收回多少錢，要看它對應的金流紀錄（收支金額，單位是那筆金流的幣別）。",
        "3. **一筆金流紀錄最多對應一筆投資紀錄**；一筆投資紀錄可以對應多筆金流（例如買進那筆＋之後的現金股利）。",
        "4. **對應金流的合計不一定是損益**：部位還沒結束、或有金流還沒對應時，合計只是到目前為止的現金進出。",
        f"5. 目前 {len(records):,} 筆投資紀錄中，{linked:,} 筆有對應金流。",
    ]
    if placeholder:
        out.append(f"6. **明細內容寫著「{PLACEHOLDER_MARK}」的紀錄（{len(placeholder)} 筆），數量不是實際的單位數**"
                   "（金流紀錄沒有單位數，帶入時暫填金額），算持有數量時要注意。")
    out += ["", "## 投資增減類別", "",
            "每個投資增減類別屬於一個**投資增減大項類別**（預設五個；自訂的照其中一個計算），決定持倉與成本怎麼算：",
            "",
            "- 增倉：做多股票、ETF、基金等的增加。累積持有總成本加上對應金流付出的錢。",
            "- 減倉：增倉部位的減少。累積持有總成本扣掉「單位成本 × 減少的數量」，單位成本不變。",
            "- 做空增倉、做空減倉：放空與回補，歸在「股票做空」持倉，成本算法同增倉、減倉。",
            "- 其他增減：不收付錢的數量變動（配股、基金管理費、減資）。累積持有總成本不變。",
            "- 持倉依投資帳戶＋投資標的＋做多／做空分開；持有數量歸零（出清）後重新計算。單位成本＝累積持有總成本 ÷ 持有數量。",
            *(f"- 自訂的「{m['name']}」：照「{m['rule_label']}」計算。" for m in data["majors"] if m["kind"] == "invest"),
            "",
            "「對應的金流紀錄」是在工具裡挑選對應金流時，可以選的收支類別。", "",
            "| 投資增減大項類別 | 投資增減類別 | 數量正負 | 對應的金流紀錄（收支類別） | 意思 |", "|---|---|---|---|---|"]
    for c in inv["categories"]:
        out.append(f"| {c['major']} | {c['name']} | {INVEST_SIGN_TEXT.get(c['sign'], '')} | "
                   f"{'、'.join(inv['category_cash'].get(c['id'], [])) or '（不設定）'} | {c['note']} |")
    out += ["", "## 投資帳戶", "", "| 投資帳戶 | 資金進出的銀行帳戶 | 說明 |", "|---|---|---|"]
    for a in inv["accounts"]:
        out.append(f"| {a['name']} | {a['bank'] or '（未設定）'} | {a['note']} |")
    out += ["", "## 驗算用的數字（匯出當下）", "", "### 各投資標的（有紀錄的）", "",
            "| 投資標的 | 代號 | 類型 | 幣別 | 筆數 | 持有數量 | 對應金流合計 |", "|---|---|---|---|---:|---:|---:|"]
    for t in sorted((t for t in inv["targets"] if t["count"]), key=lambda t: (abs(t["holding"]) < 1e-9, t["name"])):
        out.append(f"| {t['name']} | {t['code']} | {t['kind_label']} | {t['currency']} | {t['count']:,} | "
                   f"{quantity_text(t['holding'])} {unit_of(t['kind'])} | {cash_text(data, t['cash']) or '—'} |")
    out += ["", "### 各投資增減類別", "", "| 投資增減類別 | 筆數 | 數量合計 |", "|---|---:|---:|"]
    for c in inv["categories"]:
        mine = [r for r in records if r["category"] == c["name"]]
        if mine:
            out.append(f"| {c['name']} | {len(mine):,} | {quantity_text(round(sum(r['quantity'] for r in mine), 4))} |")
    return out


# ================================================================ Excel（給人看）

# 儲存格樣式（styles.xml 的 cellXfs 順序）
S_TEXT, S_HEAD, S_DATE, S_INT, S_DEC, S_TITLE, S_BOLD_INT, S_BOLD_DEC, S_BOLD, S_HEAD_NUM, S_QTY = range(11)
S_TEXT_NUM = S_TEXT  # 編號：一般格式的數字（不加千分位）

STYLES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<numFmts count="4"><numFmt numFmtId="164" formatCode="yyyy-mm-dd"/><numFmt numFmtId="165" formatCode="#,##0;[Red]-#,##0"/><numFmt numFmtId="166" formatCode="#,##0.00;[Red]-#,##0.00"/><numFmt numFmtId="167" formatCode="#,##0.0###;[Red]-#,##0.0###"/></numFmts>
<fonts count="3"><font><sz val="11"/><name val="微軟正黑體"/><family val="2"/></font><font><b/><sz val="11"/><name val="微軟正黑體"/><family val="2"/></font><font><b/><sz val="13"/><name val="微軟正黑體"/><family val="2"/></font></fonts>
<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FFE8EEF7"/><bgColor indexed="64"/></patternFill></fill></fills>
<borders count="2"><border><left/><right/><top/><bottom/><diagonal/></border><border><left/><right/><top/><bottom style="thin"><color rgb="FF8EA3C2"/></bottom><diagonal/></border></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="11">
<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
<xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1"/>
<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyAlignment="1"><alignment horizontal="left"/></xf>
<xf numFmtId="165" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>
<xf numFmtId="166" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>
<xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1"/>
<xf numFmtId="165" fontId="1" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyFont="1"/>
<xf numFmtId="166" fontId="1" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyFont="1"/>
<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>
<xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right"/></xf>
<xf numFmtId="167" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>
</cellXfs>
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>"""


def col_letter(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, rem = divmod(i - 1, 26)
        s = chr(65 + rem) + s
    return s


def cell(ref: str, value, style: int = S_TEXT) -> str:
    if value is None or value == "":
        return f'<c r="{ref}" s="{style}"/>' if style else ""
    if isinstance(value, (int, float)):  # 金額最多 2 位、數量最多 4 位小數，存原值（最多 6 位）免得匯入時變了
        x = round(float(value), 6)
        v = str(int(x)) if x == int(x) else f"{x:.6f}".rstrip("0").rstrip(".")
        return f'<c r="{ref}" s="{style}"><v>{v}</v></c>'
    return f'<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{escape(str(value))}</t></is></c>'


def sheet_xml(rows: list[list[tuple]], widths: list[float], *, freeze_rows: int, autofilter: str | None,
              selected: bool) -> str:
    """rows：每列是 [(值, 樣式), ...]，從 A 欄開始。"""
    body = []
    for i, row in enumerate(rows, start=1):
        cells = "".join(cell(f"{col_letter(j)}{i}", v, s) for j, (v, s) in enumerate(row))
        body.append(f'<row r="{i}">{cells}</row>')
    top = f"A{freeze_rows + 1}"
    pane = (f'<pane ySplit="{freeze_rows}" topLeftCell="{top}" activePane="bottomLeft" state="frozen"/>'
            f'<selection pane="bottomLeft" activeCell="{top}" sqref="{top}"/>') if freeze_rows else ""
    cols = "".join(f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>' for i, w in enumerate(widths, start=1))
    tab = ' tabSelected="1"' if selected else ""
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheetViews><sheetView workbookViewId="0"{tab}>{pane}</sheetView></sheetViews>'
            f'<sheetFormatPr defaultRowHeight="16.5"/><cols>{cols}</cols>'
            f'<sheetData>{"".join(body)}</sheetData>'
            + (f'<autoFilter ref="{autofilter}"/>' if autofilter else "")
            + '<pageMargins left="0.5" right="0.5" top="0.6" bottom="0.6" header="0.3" footer="0.3"/></worksheet>')


def amount_style(x: float, cents: bool, bold: bool = False) -> int:
    """cents：該幣別固定顯示兩位小數（例如美金）。"""
    decimal = cents or round(x, 2) != int(round(x, 2))
    if bold:
        return S_BOLD_DEC if decimal else S_BOLD_INT
    return S_DEC if decimal else S_INT


def detail_rows(data: dict, template: bool = False) -> list[list[tuple]]:
    records = data["records"]
    first, last = period(records)
    if template:
        title = ("帳務明細　一列一筆收支（期初餘額記一筆「其他」）。收支金額：錢進帳戶是正數、出帳戶是負數。"
                 "編號可留空，投資明細要對應這筆金流時才填。幣別、帳戶餘額不用填。標籤可留空（依「設定-標籤」的關鍵字自動判斷）")
    else:
        title = (f"帳務明細　匯出時間 {data['exported_at']:%Y-%m-%d %H:%M}　共 {len(records):,} 筆　期間 {first} ～ {last}"
                 "　（帳戶餘額＝記完這筆後該帳戶的餘額；幣別、帳戶餘額是算出來的，匯入時不讀。"
                 "標籤匯入時以填的為準，留空＝依關鍵字自動判斷）")
    rows = [[(title, S_TITLE)], [(h, S_HEAD_NUM if h in ("收支金額", "帳戶餘額") else S_HEAD) for h in DETAIL_HEAD]]
    for r in records:
        cur = r["currency"]
        cents = cur in data["cents"]
        rows.append([
            (r["id"], S_TEXT_NUM),
            ((date.fromisoformat(r["date"]) - EPOCH).days, S_DATE),
            (r["category"], S_TEXT),
            (r["description"], S_TEXT),
            (r["bank"], S_TEXT),
            (data["label"].get(cur, cur), S_TEXT),
            (r["amount"], amount_style(r["amount"], cents)),
            (r["balance"], amount_style(r["balance"], cents)),
            (r["tag_cell"], S_TEXT),
        ])
    return rows


def balance_rows(data: dict) -> list[list[tuple]]:
    banks = data["banks"]
    head = ["幣別", "銀行帳戶名稱", "筆數", "最後交易日", "餘額", "備註"]
    rows = [[(f"各帳戶餘額　匯出時間 {data['exported_at']:%Y-%m-%d %H:%M}", S_TITLE)],
            [(h, S_HEAD_NUM if h in ("筆數", "餘額") else S_HEAD) for h in head]]
    currencies = [c["code"] for c in data["currencies"] if any(b["currency"] == c["code"] for b in banks)]
    for cur in currencies:
        group = [b for b in banks if b["currency"] == cur]
        label = data["label"].get(cur, cur)
        cents = cur in data["cents"]
        for b in group:
            last = (date.fromisoformat(b["last_date"]) - EPOCH).days if b["last_date"] else None
            rows.append([(label, S_TEXT), (b["name"], S_TEXT), (b["count"], S_INT), (last, S_DATE),
                         (b["balance"], amount_style(b["balance"], cents)), ("股票交割帳戶" if b["is_broker"] else "", S_TEXT)])
        total = round(sum(b["balance"] for b in group), 2)
        rows.append([(label, S_BOLD), (f"{label}合計", S_BOLD), (sum(b["count"] for b in group), S_BOLD_INT), (None, S_TEXT),
                     (total, amount_style(total, cents, bold=True)), ("", S_TEXT)])
        rows.append([])
    rows.append([("不同幣別分開計算，不相加，也不做匯率換算。", S_TEXT)])
    return rows


def qty_style(x: float) -> int:
    return S_INT if round(x, 4) == int(round(x, 4)) else S_QTY


def cash_cell(data: dict, cash: list[dict]) -> list[tuple]:
    """對應金流的「合計、幣別」兩格：同一個幣別寫數字；幣別不同寫文字（不同幣別不相加）。"""
    sums = cash_sums(cash)
    if not sums:
        return [(None, S_TEXT), (None, S_TEXT)]
    if len(sums) == 1:
        cur, v = next(iter(sums.items()))
        return [(v, amount_style(v, cur in data["cents"])), (data["label"].get(cur, cur), S_TEXT)]
    return [(cash_text(data, cash), S_TEXT), ("多種", S_TEXT)]


def invest_detail_rows(data: dict, template: bool = False) -> list[list[tuple]]:
    records = data["invest"]["records"]
    first, last = period(records)
    if template:
        title = ("投資明細　一列一筆投資標的的數量增減：增加是正數、減少是負數。對應金流編號填帳務明細的編號，多個用「、」隔開。"
                 "編號可留空；代號、類型、持有數量、對應金流、金流幣別不用填")
    else:
        title = (f"投資明細　匯出時間 {data['exported_at']:%Y-%m-%d %H:%M}　共 {len(records):,} 筆"
                 + (f"　期間 {first} ～ {last}" if records else "")
                 + "　（持有數量＝記完這筆後該投資標的的數量；對應金流＝對應的金流紀錄的收支金額合計；"
                 "代號、類型、持有數量、對應金流、金流幣別是算出來的，匯入時不讀）")
    nums = ("增減數量", "持有數量", "對應金流")
    rows = [[(title, S_TITLE)], [(h, S_HEAD_NUM if h in nums else S_HEAD) for h in INVEST_HEAD]]
    for r in records:
        rows.append([
            (r["id"], S_TEXT_NUM),
            ((date.fromisoformat(r["date"]) - EPOCH).days, S_DATE),
            (r["category"], S_TEXT),
            (r["target"], S_TEXT),
            (r["code"], S_TEXT),
            (data["kinds"].get(r["kind"], r["kind"]), S_TEXT),
            (r["description"], S_TEXT),
            (r["account"], S_TEXT),
            (r["quantity"], qty_style(r["quantity"])),
            (r["holding"], qty_style(r["holding"])),
            *cash_cell(data, r["cash"]),
            ("、".join(str(c["id"]) for c in r["cash"]), S_TEXT),
        ])
    return rows


def invest_holding_rows(data: dict) -> list[list[tuple]]:
    targets = data["invest"]["targets"]
    head = ["類型", "投資標的", "代號", "幣別", "筆數", "持有數量", "單位", "最後交易日", "對應金流合計", "金流幣別", "說明"]
    nums = ("筆數", "持有數量", "對應金流合計")
    rows = [[(f"投資持有　匯出時間 {data['exported_at']:%Y-%m-%d %H:%M}　（持有數量＝該標的所有紀錄的增減數量加總；"
              "對應金流合計不一定是損益，部位結束且金流都對應好時才是）", S_TITLE)],
            [(h, S_HEAD_NUM if h in nums else S_HEAD) for h in head]]
    order = list(data["kinds"])
    for t in sorted(targets, key=lambda t: (abs(t["holding"]) < 1e-9, order.index(t["kind"]) if t["kind"] in order else 99, t["name"])):
        last = (date.fromisoformat(t["last_date"]) - EPOCH).days if t["last_date"] else None
        rows.append([(t["kind_label"], S_TEXT), (t["name"], S_TEXT), (t["code"], S_TEXT),
                     (data["label"].get(t["currency"], t["currency"]), S_TEXT), (t["count"], S_INT),
                     (t["holding"], qty_style(t["holding"])), (unit_of(t["kind"]), S_TEXT), (last, S_DATE),
                     *cash_cell(data, t["cash"]), (t["note"], S_TEXT)])
    rows.append([])
    rows.append([("持有數量不是 0 的排前面，再依類型、名稱排序。不同幣別分開計算，不相加，也不做匯率換算。", S_TEXT)])
    return rows


def settings_sheets(data: dict) -> list[tuple[str, list[list[tuple]], list[float]]]:
    """「設定-」頁：(頁名, 列, 欄寬)。每頁第 1 列是說明、第 2 列是欄位名稱；列的順序＝設定頁的順序。"""
    label = data["label"]
    inv = data["invest"]
    group_label = data["group_label"]
    zone_label, loan_label = dict(ZONE_LABEL), dict(LOAN_LABEL)
    head = lambda cols: [(h, S_HEAD) for h in cols]  # noqa: E731
    currencies = [[("設定-幣別　代碼是 3 個英文字母（TWD 是預設幣別，一定要有）；小數位數 2＝固定顯示兩位小數，0＝有小數才顯示", S_TITLE)],
                  head(CURRENCY_HEAD)]
    currencies += [[(c["code"], S_TEXT), (c["label"], S_TEXT), (c.get("symbol") or c["code"], S_TEXT), (c["decimals"], S_INT)]
                   for c in data["currencies"]]
    banks = [[("設定-銀行帳戶　每個銀行帳戶一列（順序＝設定頁的順序）；幣別填「設定-幣別」的名稱或代碼；股票交割帳戶填「是」或留空", S_TITLE)],
             head(BANK_HEAD)]
    banks += [[(b["name"], S_TEXT), (label.get(b["currency"], b["currency"]), S_TEXT), ("是" if b["is_broker"] else "", S_TEXT)]
              for b in data["banks"]]
    def majors_sheet(kind, sheet, rules):
        rows = [[(f"{sheet}　自訂的大項類別，每個一列（預設的" + "、".join(rules) + "不用列）；"
                  "計算方式填一個預設大項的名稱，底下的類別就照它的規則計算", S_TITLE)], head(MAJOR_HEAD)]
        rows += [[(m["name"], S_TEXT), (m["rule_label"], S_TEXT), (m.get("note") or "", S_TEXT)]
                 for m in data["majors"] if m["kind"] == kind]
        return rows
    flow_majors = majors_sheet("flow", SHEET_FLOW_MAJORS, [g for g, _ in data["groups"]])
    invest_majors = majors_sheet("invest", SHEET_INVEST_MAJORS, [g[1] for g in data["invest_groups"]])
    cats = [[("設定-收支類別　收支大項類別填預設的" + "、".join(g for g, _ in data["groups"])
              + "，或「設定-收支大項類別」頁的自訂大項。計算方式是「收支」的要填卡片分區（收入、支出、其他），"
              "「借貸」的要填借貸項目（向別人借入、借出給別人）；正負號填 ＋ 收、－ 支 或 不限定；卡片顏色填 1～8（可留空）",
              S_TITLE)], head(CATEGORY_HEAD)]
    for c in data["categories"]:
        zone = zone_label.get(c["zone"] or "other", "") if c["group"] == "general" else (
            loan_label.get("lend" if c["zone"] == "lend" else "borrow") if c["group"] == "loan" else "")
        color = c.get("color") or ""
        cats.append([(c["major"], S_TEXT), (c["name"], S_TEXT), (zone, S_TEXT),
                     (SIGN_CELL.get(c["sign"], "不限定"), S_TEXT),
                     (int(color[1:]) if c["group"] == "general" and color[1:].isdigit() else None, S_INT),
                     (c.get("note") or "", S_TEXT)])
    tag_rows = [[("設定-標籤　用來統計明細，每個標籤一列（可以沒有）。明細內容含有其中一個關鍵字的紀錄自動有這個標籤，"
                  "關鍵字多個用「、」隔開，可留空", S_TITLE)], head(TAG_HEAD)]
    tag_rows += [[(t["name"], S_TEXT), ("、".join(t["keywords"]), S_TEXT), (t["note"], S_TEXT)] for t in data["tags"]]
    accounts = [[("設定-投資帳戶　證券戶、複委託、基金平台等，每個一列；銀行帳戶名稱要是「設定-銀行帳戶」裡的帳戶（資金進出用）", S_TITLE)],
                head(ACCOUNT_HEAD)]
    accounts += [[(a["name"], S_TEXT), (a["bank"] or "", S_TEXT), (a["note"] or "", S_TEXT)] for a in inv["accounts"]]
    icats = [[("設定-投資增減類別　投資增減大項類別填預設的" + "、".join(g[1] for g in data["invest_groups"])
               + "，或「設定-投資增減大項類別」頁的自訂大項。照增倉、做空增倉計算的固定 ＋ 增，照減倉、做空減倉的固定 － 減（可留空）；"
               "照其他增減的填 ＋ 增、－ 減 或 不限定。"
               "對應的收支類別填「於股市」「於基金」的收支類別，多個用「、」隔開", S_TITLE)], head(INVEST_CATEGORY_HEAD)]
    icats += [[(c["major"], S_TEXT), (c["name"], S_TEXT),
               (INVEST_SIGN_CELL.get(c["sign"], "不限定"), S_TEXT), ("、".join(inv["category_cash"].get(c["id"], [])), S_TEXT),
               (c.get("note") or "", S_TEXT)] for c in inv["categories"]]
    targets = [[("設定-投資標的　股票、基金等，每個一列；類型填：" + "、".join(data["kinds"].values())
                 + "；幣別填「設定-幣別」的名稱或代碼", S_TITLE)], head(TARGET_HEAD)]
    targets += [[(t["name"], S_TEXT), (t["code"] or "", S_TEXT), (data["kinds"].get(t["kind"], t["kind"]), S_TEXT),
                 (label.get(t["currency"], t["currency"]), S_TEXT), (t["note"] or "", S_TEXT)] for t in inv["targets"]]
    return [
        (SHEET_CURRENCIES, currencies, [8, 10, 8, 10]),
        (SHEET_BANKS, banks, [22, 10, 14]),
        (SHEET_FLOW_MAJORS, flow_majors, [16, 12, 40]),
        (SHEET_CATEGORIES, cats, [14, 16, 18, 10, 10, 50]),
        (SHEET_TAGS, tag_rows, [16, 50, 40]),
        (SHEET_ACCOUNTS, accounts, [18, 22, 30]),
        (SHEET_INVEST_MAJORS, invest_majors, [18, 12, 40]),
        (SHEET_INVEST_CATEGORIES, icats, [18, 16, 10, 30, 30]),
        (SHEET_TARGETS, targets, [26, 10, 8, 8, 30]),
    ]


GUIDE_LINES = (
    "資產管理工具　匯入範本",
    "",
    "這個檔案的格式和「設定 → 備份 → 匯出備份」壓縮檔裡的帳務紀錄.xlsx 相同。填好後到「設定 → 備份 → 匯入」選這個檔案：",
    "會先檢查整份檔案、列出有問題的列，確認後才匯入。匯入會用檔案內容取代工具裡目前全部的設定與紀錄（匯入前會自動備份資料庫）。",
    "",
    "每一頁的第 1 列是說明、第 2 列是欄位名稱（不要改），從第 3 列開始一列一筆；空白列會略過。",
    "日期可以填 2026-01-31、2026/1/31，或用 Excel 的日期格式。",
    "",
    "建議的填寫順序：",
    "1. 設定-幣別：已填好台幣、美金、日圓。要用其他幣別就加一列（代碼 3 個英文字母）；台幣（TWD）不能刪。",
    "2. 設定-銀行帳戶：每個銀行帳戶一列。幣別填「設定-幣別」的名稱或代碼；買賣股票用的交割帳戶在「股票交割帳戶」填「是」。",
    "3. 設定-收支大項類別：要自己加大項類別（例如「保險」）才填，計算方式填一個預設大項（收支、轉帳、於股市、於基金、借貸）；預設的五個不用列。",
    "   設定-收支類別：已填好預設的類別，可以改名、增減。收支大項類別決定怎麼計算（見工具的「設定 → 金流 → 收支大項類別」）。",
    "   設定-標籤：想統計明細才填，例如標籤「寵物」、關鍵字「貓砂、飼料」；明細內容含有關鍵字的紀錄自動有這個標籤。",
    "4. 設定-投資帳戶：證券戶、基金平台等。銀行帳戶名稱要是「設定-銀行帳戶」裡的帳戶。",
    "5. 設定-投資增減大項類別：要自己加大項類別才填，計算方式填一個預設大項（增倉、減倉、做空增倉、做空減倉、其他增減）。",
    "   設定-投資增減類別：已填好建議的 8 個類別。投資增減大項類別決定持倉與成本怎麼算（見「設定 → 投資 → 投資增減大項類別」）。",
    "6. 設定-投資標的：股票、基金等。類型填 股票、ETF、基金、債券 或 其他。",
    "7. 帳務明細：每筆收支一列。期初餘額記成一筆「其他」類別的紀錄（例如明細內容「期初餘額」、收支金額 50000）。",
    "   收支金額：錢進帳戶是正數、出帳戶是負數；類別固定正負號的要照方向填。",
    "   編號可留空；投資明細要對應這筆金流時才需要填（不重複的正整數）。",
    "   標籤可留空（依關鍵字自動判斷）；有填就以填的為準，多個用「、」隔開，都不要就填「不加標籤」。",
    "8. 投資明細：投資標的的數量增減，一列一筆（增加是正數、減少是負數）。",
    "   對應金流編號填帳務明細的編號，多個用「、」隔開；一筆金流只能對應一筆投資紀錄。",
    "",
    "不用填的欄：帳務明細的幣別、帳戶餘額；投資明細的代號、類型、持有數量、對應金流、金流幣別（都是工具算出來的，匯入時不讀）。",
    "想請 AI 幫忙整理對帳單、逐筆新增紀錄，見使用說明的「用 AI 協助導入資料（MCP）」。",
)


def guide_rows() -> list[list[tuple]]:
    return [[(line, S_TITLE if i == 0 else S_TEXT)] for i, line in enumerate(GUIDE_LINES)]


def write_workbook(path: Path, sheets: list[tuple[str, str]], filter_sheet: int | None = None, filter_ref: str = "") -> None:
    """sheets：[(頁名, 工作表 XML)]；filter_sheet／filter_ref：有篩選鈕的頁（從 0 算）與範圍，例如 $A$2:$H$100。"""
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    sheet_entries = "".join(f'<sheet name="{escape(n)}" sheetId="{i}" r:id="rId{i}"/>' for i, (n, _) in enumerate(sheets, start=1))
    defined = ""
    if filter_sheet is not None:
        defined = (f'<definedNames><definedName name="_xlnm._FilterDatabase" localSheetId="{filter_sheet}" hidden="1">'
                   f"'{escape(sheets[filter_sheet][0])}'!{filter_ref}</definedName></definedNames>")
    workbook = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                f'<workbook xmlns="{main}" xmlns:r="{rel}"><bookViews><workbookView activeTab="0"/></bookViews>'
                f'<sheets>{sheet_entries}</sheets>{defined}</workbook>')
    wb_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
               '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
               + "".join(f'<Relationship Id="rId{i}" Type="{rel}/worksheet" Target="worksheets/sheet{i}.xml"/>'
                         for i in range(1, len(sheets) + 1))
               + f'<Relationship Id="rId{len(sheets) + 1}" Type="{rel}/styles" Target="styles.xml"/></Relationships>')
    root_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                 '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 f'<Relationship Id="rId1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
    ct = "application/vnd.openxmlformats-officedocument.spreadsheetml"
    content_types = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                     '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                     '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                     '<Default Extension="xml" ContentType="application/xml"/>'
                     f'<Override PartName="/xl/workbook.xml" ContentType="{ct}.sheet.main+xml"/>'
                     + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="{ct}.worksheet+xml"/>'
                               for i in range(1, len(sheets) + 1))
                     + f'<Override PartName="/xl/styles.xml" ContentType="{ct}.styles+xml"/></Types>')
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", root_rels)
        z.writestr("xl/workbook.xml", workbook)
        z.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        z.writestr("xl/styles.xml", STYLES_XML)
        for i, (_, xml) in enumerate(sheets, start=1):
            z.writestr(f"xl/worksheets/sheet{i}.xml", xml)


DETAIL_WIDTHS = [8, 12, 14, 46, 16, 7, 13, 13, 18]
INVEST_WIDTHS = [8, 12, 14, 22, 8, 7, 46, 12, 11, 11, 12, 8, 14]


def write_xlsx(path: Path, data: dict) -> None:
    """匯出備份的帳務紀錄.xlsx：帳務明細、帳戶餘額、投資明細、投資持有，加上「設定-」頁（匯入用）。"""
    details = detail_rows(data)
    last_row = len(details)
    sheets = [
        (SHEET_DETAIL, sheet_xml(details, DETAIL_WIDTHS, freeze_rows=2, autofilter=f"A2:I{last_row}", selected=True)),
        (SHEET_BALANCE, sheet_xml(balance_rows(data), [8, 18, 8, 12, 14, 14], freeze_rows=2, autofilter=None, selected=False)),
        (SHEET_INVEST, sheet_xml(invest_detail_rows(data), INVEST_WIDTHS, freeze_rows=2, autofilter=None, selected=False)),
        (SHEET_HOLDING, sheet_xml(invest_holding_rows(data), [7, 26, 8, 7, 7, 12, 6, 12, 13, 8, 20], freeze_rows=2,
                                  autofilter=None, selected=False)),
        *((name, sheet_xml(rows, widths, freeze_rows=2, autofilter=None, selected=False))
          for name, rows, widths in settings_sheets(data)),
    ]
    write_workbook(path, sheets, 0, f"$A$2:$I${last_row}")


def write_template(path: Path, data: dict) -> None:
    """匯入範本：格式同匯出備份（不含算出來的帳戶餘額、投資持有頁），前面多一頁「填寫說明」。
    data＝用預設設定建的空資料庫 load() 出來的（server.import_template）。"""
    sheets = [
        (SHEET_GUIDE, sheet_xml(guide_rows(), [120], freeze_rows=0, autofilter=None, selected=True)),
        *((name, sheet_xml(rows, widths, freeze_rows=2, autofilter=None, selected=False))
          for name, rows, widths in settings_sheets(data)),
        (SHEET_DETAIL, sheet_xml(detail_rows(data, template=True), DETAIL_WIDTHS, freeze_rows=2, autofilter=None, selected=False)),
        (SHEET_INVEST, sheet_xml(invest_detail_rows(data, template=True), INVEST_WIDTHS, freeze_rows=2, autofilter=None,
                                 selected=False)),
    ]
    write_workbook(path, sheets)


# ================================================================ 匯出

def export(db_path: Path, out_root: Path, settings: dict) -> dict:
    """在 out_root 底下寫一個「帳務備份-日期-時間.zip」，裡面是四個檔案。settings＝server.default_settings()。
    四個檔案直接放在壓縮檔最上層：Windows 解壓縮時會自己建一個同名的資料夾。"""
    data = load(db_path, settings)
    target = out_root / f"帳務備份-{data['exported_at']:%Y%m%d-%H%M%S}.zip"
    out_root.mkdir(parents=True, exist_ok=True)
    files = {XLSX_NAME: write_xlsx, CSV_NAME: write_csv, INVEST_CSV_NAME: write_invest_csv, README_NAME: write_readme}
    # 先在暫存資料夾打包好，再放到匯出位置：中途失敗（例如磁碟滿了）不會留下看起來正常、其實不完整的 .zip
    partial = target.with_name(target.name + ".partial")
    with tempfile.TemporaryDirectory() as tmp:
        packed = Path(tmp) / "backup.zip"
        with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as z:
            for name, write in files.items():
                write(Path(tmp) / name, data)
                z.write(Path(tmp) / name, name)
        try:
            shutil.copyfile(packed, partial)
            partial.rename(target)
        finally:
            partial.unlink(missing_ok=True)
    first, last = period(data["records"])
    return {"path": target, "folder": out_root, "files": list(files),
            "count": len(data["records"]), "invest_count": len(data["invest"]["records"]), "first": first, "last": last}


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    import server  # 共用資料庫路徑與預設的大項類別、幣別、收支類別
    ap = argparse.ArgumentParser(description="匯出金流紀錄與投資管理的備份（一個 .zip：Excel＋CSV＋資料說明）")
    ap.add_argument("--db", type=Path, default=server.DEFAULT_DB)
    ap.add_argument("--out", type=Path, default=None, help="輸出位置（預設是資料檔旁的 exports 資料夾）")
    args = ap.parse_args()
    db = args.db.resolve()
    result = export(db, (args.out or db.parent / "exports").resolve(), server.default_settings())
    print(f"已匯出金流紀錄 {result['count']:,} 筆（{result['first']} ～ {result['last']}）、"
          f"投資紀錄 {result['invest_count']:,} 筆到 {result['path']}")


if __name__ == "__main__":
    main()
