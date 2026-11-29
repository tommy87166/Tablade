"""假資料產生器。

repo 內不得有任何真實資料，測試、自我檢測、範例一律用這裡產生的假資料（DESIGN.md §11）。
情境是虛構的門市銷售資料；輸出是決定性的：同樣的 seed 會產生一模一樣的檔案。
"""

from __future__ import annotations

import csv
import io
import random
import struct
import unicodedata
import zipfile
import zlib
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from xml.sax.saxutils import escape

STORES = ("北區門市", "中區門市", "南區門市")
ITEMS = (
    ("A001", "原子筆", 25),
    ("A002", "筆記本", 60),
    ("B010", "保溫瓶", 450),
    ("B020", "折疊傘", 320),
    ("C100", "無線耳機", 1_290),
    ("C200", "滑鼠", 390),
    ("D300", "後背包", 1_680),
)
CHANNELS = ("門市", "網路", "電話")
PAYMENTS = ("現金", "信用卡", "行動支付")
SIMPLE_HEADER = ("日期", "門市", "品號", "品名", "備註", "金額")


def _roc_date(rng: random.Random, year: int = 115, month: int = 1) -> str:
    return f"{year:03d}/{month:02d}/{rng.randint(1, 28):02d}"


def _amount(value: int) -> str:
    """千分位金額，負數（退貨）用括號表示。"""
    return f"({-value:,})" if value < 0 else f"{value:,}"


def simple_rows(n: int = 50, seed: int = 0) -> list[dict[str, str]]:
    rng = random.Random(seed)
    rows = []
    for i in range(1, n + 1):
        code, name, price = rng.choice(ITEMS)
        qty = rng.randint(1, 12)
        if rng.random() < 0.1:
            qty = -qty  # 退貨
        rows.append(
            {
                "日期": _roc_date(rng),
                "門市": rng.choice(STORES),
                "品號": code,
                "品名": name,
                "備註": f"{rng.choice(CHANNELS)}|{rng.choice(PAYMENTS)}|單號 {i:04d}",
                "金額": _amount(price * qty),
            }
        )
    return rows


def write_simple_csv(path: str | Path, n: int = 50, seed: int = 0, encoding: str = "cp950") -> Path:
    """寫一份乾淨的 CSV（含標題列），預設 cp950、CRLF，模擬 Windows 匯出的檔案。"""
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=SIMPLE_HEADER, lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(simple_rows(n, seed))
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(buf.getvalue().encode(encoding))
    return target


SIMPLIFIED_HEADER = ("日期", "门店", "品号", "品名", "备注", "金额")
SIMPLIFIED_STORES = ("北区门店", "中区门店", "南区门店")
SIMPLIFIED_ITEMS = (("A001", "圆珠笔", 25), ("A002", "笔记本", 60), ("B010", "保温瓶", 450))
SIMPLIFIED_RARE = "𠮷"
"""GB18030 要用 4 位元組才編得出來的字（擴充區）：測切段、寬鬆解碼。"""


def simplified_rows(n: int = 30, seed: int = 0) -> list[dict[str, str]]:
    """簡體中文的門市銷售假資料；每 7 筆的備註有一個 4 位元組的字。"""
    rng = random.Random(seed)
    rows = []
    for i in range(1, n + 1):
        code, name, price = rng.choice(SIMPLIFIED_ITEMS)
        qty = rng.randint(1, 9)
        rows.append(
            {
                "日期": f"2026-01-{rng.randint(1, 28):02d}",
                "门店": rng.choice(SIMPLIFIED_STORES),
                "品号": code,
                "品名": name,
                "备注": f"单号 {i:04d}" + (f" {SIMPLIFIED_RARE}家" if i % 7 == 0 else ""),
                "金额": str(price * qty),
            }
        )
    return rows


def write_simplified_csv(path: str | Path, n: int = 30, seed: int = 0) -> Path:
    """簡體中文、GB18030 編碼的乾淨 CSV（含標題列、CRLF）。"""
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=SIMPLIFIED_HEADER, lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(simplified_rows(n, seed))
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(buf.getvalue().encode("gb18030"))
    return target


EXPORT_COLUMNS = ("日期", "門市", "品號", "品名", "通路", "付款方式", "單號", "金額")


def _csv_line(values: list[str]) -> str:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="").writerow(values)
    return buf.getvalue()


def messy_export(n: int = 30, seed: int = 0) -> tuple[list[str], list[dict[str, str]]]:
    """凌亂的匯出檔，回傳（檔案的各行, 用範例 recipe 清洗後預期的資料列）。

    兩行標題雜訊 → 標題列 → 依門市分組（只有每組第一列寫門市）→ 組間空行 → 結尾「共 N 筆」。
    預期結果：補齊門市、備註拆成通路／付款方式／單號、排除退貨（金額有括號）。
    """
    rng = random.Random(seed)
    rows = simple_rows(n, seed)
    lines = [
        "門市銷售明細（假資料）",
        f"匯出時間：115/02/01 09:{rng.randint(10, 59)}",
        _csv_line(list(SIMPLE_HEADER)),
    ]
    expected: list[dict[str, str]] = []
    for store in STORES:
        group = [r for r in rows if r["門市"] == store]
        if not group:
            continue
        for j, row in enumerate(group):
            values = [row[c] for c in SIMPLE_HEADER]
            if j > 0:
                values[SIMPLE_HEADER.index("門市")] = ""
            lines.append(_csv_line(values))
            if not row["金額"].startswith("("):
                channel, payment, order = (part.strip() for part in row["備註"].split("|"))
                expected.append(
                    {
                        "日期": row["日期"],
                        "門市": store,
                        "品號": row["品號"],
                        "品名": row["品名"],
                        "通路": channel,
                        "付款方式": payment,
                        "單號": order,
                        "金額": row["金額"],
                    }
                )
        lines.append("")
    lines.append(f"共 {n} 筆")
    return lines, expected


def write_messy_export(
    path: str | Path, n: int = 30, seed: int = 0, encoding: str = "cp950"
) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    lines, _ = messy_export(n, seed)
    target.write_bytes(("\r\n".join(lines) + "\r\n").encode(encoding))
    return target


# ── 分段報表（列印格式）──────────────────────────────────────────

REPORT_TITLE = "範例零售股份有限公司（假資料）"
REPORT_COLUMNS = ("日期", "品號", "品名", "數量", "單價", "金額")
REPORT_LAYOUT = ((10, False), (5, False), (12, False), (6, True), (8, True), (11, True))
"""每一欄的寬度（格數，中文字 2 格）與是否靠右；欄與欄之間空一格。"""
REPORT_STARTS = (1, 12, 18, 31, 38, 47)
"""每一欄的開始位置（第幾格，從 1 起），範例 Recipe 的 split_fixed_width 用這組。"""


def _width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def _pad(text: str, width: int, right: bool = False) -> str:
    """依顯示寬度補空白（舊系統印出的 Big5 報表一個中文字佔兩格）。"""
    space = " " * max(width - _width(text), 0)
    return space + text if right else text + space


def _report_row(values: list[str]) -> str:
    cells = (_pad(v, w, right) for v, (w, right) in zip(values, REPORT_LAYOUT, strict=True))
    return " ".join(cells).rstrip()


def sectioned_report(
    seed: int = 0, sections: int = 3, entries: int = 6, page_lines: int = 40
) -> tuple[list[str], list[dict[str, str]]]:
    """分段報表，回傳（檔案的各行, 攤平後預期的明細）。

    頁首（每頁重複）→ 每個門市一段：段落標題「門市：…」、欄位標題與分隔線、明細、小計 → 段落間空行
    → 總計 → 報表結束。一頁超過 ``page_lines`` 行就換頁：重複頁首與欄位標題，但不重複段落標題
    （跨頁的明細要靠向下填滿補上門市）。欄位用空白對齊，中文字算兩格寬。
    """
    rng = random.Random(seed)
    lines: list[str] = []
    expected: list[dict[str, str]] = []
    page, page_start = 0, 0

    def new_page() -> None:
        nonlocal page, page_start
        page += 1
        if lines:
            lines.append("")
        page_start = len(lines)
        lines.append(REPORT_TITLE)
        lines.append(_pad("門市銷售報表", 52) + f"頁次：{page}")
        lines.append("期間：115/01/01 ~ 115/01/31")
        lines.append("")

    def column_header() -> None:
        lines.append(_report_row(list(REPORT_COLUMNS)))
        lines.append(" ".join("-" * w for w, _ in REPORT_LAYOUT))

    new_page()
    grand_qty = grand_amount = 0
    for store in STORES[:sections]:
        lines.append(f"門市：{store}")
        column_header()
        qty_total = amount_total = 0
        for _ in range(entries):
            if len(lines) - page_start >= page_lines:
                new_page()
                column_header()
            code, name, price = rng.choice(ITEMS)
            qty = rng.randint(1, 12)
            if rng.random() < 0.15:
                qty = -qty  # 退貨
            day = _roc_date(rng)
            amount = _amount(price * qty)
            lines.append(_report_row([day, code, name, str(qty), f"{price:,}", amount]))
            expected.append(
                {
                    "門市": store,
                    "日期": day,
                    "品號": code,
                    "品名": name,
                    "數量": str(qty),
                    "單價": f"{price:,}",
                    "金額": amount,
                }
            )
            qty_total += qty
            amount_total += price * qty
        lines.append(_report_row(["", "", "小計", str(qty_total), "", _amount(amount_total)]))
        lines.append("")
        grand_qty += qty_total
        grand_amount += amount_total
    lines.append(_report_row(["", "", "總計", str(grand_qty), "", _amount(grand_amount)]))
    lines.append("*** 報表結束 ***")
    return lines, expected


def report_lines(seed: int = 0, sections: int = 3, entries: int = 6) -> list[str]:
    """分段報表的各行（見 ``sectioned_report``）。"""
    return sectioned_report(seed, sections, entries)[0]


def write_report(
    path: str | Path,
    seed: int = 0,
    encoding: str = "cp950",
    sections: int = 3,
    entries: int = 6,
    page_lines: int = 40,
) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    lines, _ = sectioned_report(seed, sections, entries, page_lines)
    target.write_bytes(("\r\n".join(lines) + "\r\n").encode(encoding))
    return target


# ── Excel（只用標準函式庫寫最小的 .xlsx，不需要額外的套件）────────────────

Cell = str | int | float | date | None


def _column_name(index: int) -> str:
    letters, n = "", index + 1
    while n:
        n, rest = divmod(n - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


def _xlsx_cell(ref: str, value: Cell) -> str:
    if value is None:
        return ""
    if isinstance(value, date):  # Excel 的日期是 1899-12-30 起算的天數，加上日期格式
        serial = (value - date(1899, 12, 30)).days
        return f'<c r="{ref}" s="1"><v>{serial}</v></c>'
    if isinstance(value, int | float) and not isinstance(value, bool):
        return f'<c r="{ref}"><v>{value}</v></c>'
    text = escape(str(value))
    return f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'


XLSX_TIME = (2026, 1, 1, 0, 0, 0)
"""假資料 .xlsx 裡每個檔的時間（zip 的格式，最小單位 2 秒）。"""


def write_xlsx(path: str | Path, sheets: dict[str, list[list[Cell] | None]]) -> Path:
    """寫一個最小的 .xlsx：每個工作表是一串列（None 代表整列空白），格子可以是文字、數字、日期。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    names = list(sheets)
    ns = "http://schemas.openxmlformats.org"
    main = f"{ns}/spreadsheetml/2006/main"
    rel = f"{ns}/officeDocument/2006/relationships"
    pkg = f"{ns}/package/2006"
    head = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    sheet_type = "application/vnd.openxmlformats-officedocument.spreadsheetml"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        # 每個檔的時間固定（預設是現在的時間）：同一個 seed 產生的檔每次都一樣
        def put(name: str, data: str) -> None:
            z.writestr(zipfile.ZipInfo(name, date_time=XLSX_TIME), data, zipfile.ZIP_DEFLATED)

        overrides = "".join(
            f'<Override PartName="/xl/worksheets/sheet{i + 1}.xml" '
            f'ContentType="{sheet_type}.worksheet+xml"/>'
            for i in range(len(names))
        )
        put(
            "[Content_Types].xml",
            f'{head}<Types xmlns="{pkg}/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/xl/workbook.xml" ContentType="{sheet_type}.sheet.main+xml"/>'
            f'<Override PartName="/xl/styles.xml" ContentType="{sheet_type}.styles+xml"/>'
            f"{overrides}</Types>",
        )
        put(
            "_rels/.rels",
            f'{head}<Relationships xmlns="{pkg}/relationships">'
            f'<Relationship Id="rId1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        sheet_list = "".join(
            f'<sheet name="{escape(n)}" sheetId="{i + 1}" r:id="rId{i + 1}"/>'
            for i, n in enumerate(names)
        )
        put(
            "xl/workbook.xml",
            f'{head}<workbook xmlns="{main}" xmlns:r="{rel}"><sheets>{sheet_list}</sheets></workbook>',
        )
        links = "".join(
            f'<Relationship Id="rId{i + 1}" Type="{rel}/worksheet" Target="worksheets/sheet{i + 1}.xml"/>'
            for i in range(len(names))
        )
        put(
            "xl/_rels/workbook.xml.rels",
            f'{head}<Relationships xmlns="{pkg}/relationships">{links}'
            f'<Relationship Id="rId{len(names) + 1}" Type="{rel}/styles" Target="styles.xml"/>'
            "</Relationships>",
        )
        put(
            "xl/styles.xml",
            f'{head}<styleSheet xmlns="{main}"><fonts count="1"><font/></fonts>'
            '<fills count="1"><fill/></fills><borders count="1"><border/></borders>'
            '<cellStyleXfs count="1"><xf/></cellStyleXfs>'
            '<cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="14" applyNumberFormat="1"/></cellXfs>'
            "</styleSheet>",
        )
        for i, name in enumerate(names):
            rows = "".join(
                f'<row r="{r + 1}">'
                + "".join(_xlsx_cell(f"{_column_name(c)}{r + 1}", v) for c, v in enumerate(row))
                + "</row>"
                for r, row in enumerate(sheets[name])
                if row
            )
            put(
                f"xl/worksheets/sheet{i + 1}.xml",
                f'{head}<worksheet xmlns="{main}"><sheetData>{rows}</sheetData></worksheet>',
            )
    return target


def excel_export(
    n: int = 20, seed: int = 0
) -> tuple[list[list[Cell] | None], list[dict[str, str]]]:
    """Excel 版的明細：上面有標題與空白列，日期是 Excel 的日期格子、金額與數量是數字格子。

    回傳（工作表的各列, 讀成文字後預期的明細）。
    """
    rng = random.Random(seed)
    rows: list[list[Cell] | None] = [
        ["門市銷售明細（假資料）"],
        [f"匯出時間：2026/02/01 09:{rng.randint(10, 59)}"],
        None,
        ["日期", "門市", "品號", "品名", "數量", "金額"],
    ]
    expected = []
    for _ in range(n):
        code, name, price = rng.choice(ITEMS)
        day = date(2026, 1, rng.randint(1, 28))
        qty = rng.randint(1, 12)
        store = rng.choice(STORES)
        rows.append([day, store, code, name, qty, price * qty])
        expected.append(
            {
                "日期": day.isoformat(),
                "門市": store,
                "品號": code,
                "品名": name,
                "數量": str(qty),
                "金額": str(price * qty),
            }
        )
    return rows, expected


def write_excel_export(path: str | Path, n: int = 20, seed: int = 0) -> Path:
    """明細在第一個工作表「明細」，另外有一個「說明」工作表。"""
    rows, _ = excel_export(n, seed)
    return write_xlsx(path, {"明細": rows, "說明": [["這是假資料，只用來測試讀 Excel"]]})


# ── 舊式的 .xls（BIFF8，放在 OLE 複合文件裡）與 .ods：只用標準函式庫寫最小的檔 ────────────────


def _biff(kind: int, data: bytes = b"") -> bytes:
    return struct.pack("<HH", kind, len(data)) + data


def _biff_string(text: str, wide_length: bool = True) -> bytes:
    """XLUnicodeString（長度 2 位元組）或 ShortXLUnicodeString（1 位元組），一律存成 UTF-16。"""
    head = struct.pack("<HB" if wide_length else "<BB", len(text), 1)
    return head + text.encode("utf-16-le")


_XF_CELL, _XF_DATE = 15, 16
"""格子用的 XF：一般、日期（內建的數字格式 14 是日期，fastexcel 讀成日期）。"""


def _biff_sheet(rows: list[list[Cell | bool] | None]) -> bytes:
    bof = _biff(0x0809, struct.pack("<HHHHII", 0x0600, 0x0010, 0x0DBB, 0x07CC, 0, 0x06))
    width = max((len(row or []) for row in rows), default=0)
    out = [bof, _biff(0x0200, struct.pack("<IIHHH", 0, len(rows), 0, width, 0))]
    for r, row in enumerate(rows):
        for c, value in enumerate(row or []):
            if value is None:
                continue
            if isinstance(value, bool):  # BOOLERR
                out.append(_biff(0x0205, struct.pack("<HHHBB", r, c, _XF_CELL, int(value), 0)))
            elif isinstance(value, date):
                serial = (value - date(1899, 12, 30)).days
                out.append(_biff(0x0203, struct.pack("<HHHd", r, c, _XF_DATE, float(serial))))
            elif isinstance(value, int | float):
                out.append(_biff(0x0203, struct.pack("<HHHd", r, c, _XF_CELL, float(value))))
            else:
                label = struct.pack("<HHH", r, c, _XF_CELL) + _biff_string(str(value))
                out.append(_biff(0x0204, label))
    out.append(_biff(0x000A))
    return b"".join(out)


def _biff_workbook(sheets: dict[str, list[list[Cell | bool] | None]]) -> bytes:
    def xf(font_format: int, flags: int) -> bytes:
        return _biff(
            0x00E0, struct.pack("<HHHBBBBIIH", 0, font_format, flags, 0x20, 0, 0, 0, 0, 0, 0x20C0)
        )

    font = _biff(
        0x0031,
        struct.pack("<HHHHHBBBB", 200, 0, 0x7FFF, 400, 0, 0, 0, 0, 0)
        + _biff_string("Arial", False),
    )
    head = [
        _biff(0x0809, struct.pack("<HHHHII", 0x0600, 0x0005, 0x0DBB, 0x07CC, 0, 0x06)),
        _biff(0x0042, struct.pack("<H", 1200)),  # CODEPAGE：UTF-16
        _biff(0x0022, struct.pack("<H", 0)),  # DATEMODE：1900 年起算
        *[font] * 5,
        *[xf(0, 0xFFF5)] * 15,  # 樣式用的 XF
        xf(0, 0x0001),  # _XF_CELL
        xf(14, 0x0001),  # _XF_DATE：數字格式 14（日期）
    ]
    names = list(sheets)
    streams = [_biff_sheet(sheets[name]) for name in names]
    eof = _biff(0x000A)
    position = sum(map(len, head)) + sum(4 + 6 + 2 + 2 * len(n) for n in names) + len(eof)
    bounds = []
    for name, stream in zip(names, streams, strict=True):
        bounds.append(
            _biff(0x0085, struct.pack("<IBB", position, 0, 0) + _biff_string(name, False))
        )
        position += len(stream)
    return b"".join([*head, *bounds, eof, *streams])


def _ole(stream: bytes, name: str = "Workbook") -> bytes:
    """最小的 OLE 複合文件（版本 3、512 bytes 的 sector）：只有一個 stream，不用 mini stream。"""
    sector = 512
    end, fat_mark, free = 0xFFFFFFFE, 0xFFFFFFFD, 0xFFFFFFFF
    stream += b"\0" * max(4096 - len(stream), 0)  # 4096 bytes 以下要放在 mini stream：補到 4096
    data = stream + b"\0" * (-len(stream) % sector)
    count = len(data) // sector
    fat_sectors = 1
    while count + fat_sectors + 1 > fat_sectors * (sector // 4):
        fat_sectors += 1
    if fat_sectors > 109:
        raise ValueError("太大的 .xls（假資料只寫小檔）")
    fat = [*range(1, count), end] + [fat_mark] * fat_sectors + [end]
    fat += [free] * (fat_sectors * (sector // 4) - len(fat))
    difat = [*range(count, count + fat_sectors)] + [free] * (109 - fat_sectors)
    header = (
        b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
        + bytes(16)
        + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6)
        + bytes(6)
        + struct.pack("<9I", 0, fat_sectors, count + fat_sectors, 0, 4096, end, 0, end, 0)
        + struct.pack("<109I", *difat)
    )

    def entry(entry_name: str, kind: int, child: int, start: int, size: int) -> bytes:
        raw = entry_name.encode("utf-16-le") + b"\0\0" if entry_name else b""
        return (
            raw.ljust(64, b"\0")
            + struct.pack("<HBB", len(raw), kind, 1)
            + struct.pack("<III", free, free, child)
            + bytes(16 + 4 + 16)
            + struct.pack("<III", start, size, 0)
        )

    directory = (
        entry("Root Entry", 5, 1, end, 0)
        + entry(name, 2, free, 0, len(stream))
        + entry("", 0, free, 0, 0) * 2
    )
    return header + data + struct.pack(f"<{len(fat)}I", *fat) + directory


def write_xls(path: str | Path, sheets: dict[str, list[list[Cell | bool] | None]]) -> Path:
    """寫一個最小的舊式 .xls（Excel 97–2003，BIFF8）：格子可以是文字、數字、日期、布林值（格式同 ``write_xlsx``）。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(_ole(_biff_workbook(sheets)))
    return target


def write_ods(path: str | Path, sheets: dict[str, list[list[Cell | bool] | None]]) -> Path:
    """寫一個最小的 .ods（OpenDocument 試算表）：格子可以是文字、數字、日期、布林值（格式同 ``write_xlsx``）。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    office = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
    tables = []
    for name, rows in sheets.items():
        lines = []
        for row in rows:
            cells = []
            for value in row or []:
                if value is None:
                    cells.append("<table:table-cell/>")
                    continue
                if isinstance(value, bool):
                    attrs = (
                        f'office:value-type="boolean" office:boolean-value="{str(value).lower()}"'
                    )
                elif isinstance(value, date):
                    attrs = f'office:value-type="date" office:date-value="{value.isoformat()}"'
                elif isinstance(value, int | float):
                    attrs = f'office:value-type="float" office:value="{value}"'
                else:
                    attrs = 'office:value-type="string"'
                text = "".join(
                    f"<text:p>{escape(part)}</text:p>" for part in str(value).split("\n")
                )
                cells.append(f"<table:table-cell {attrs}>{text}</table:table-cell>")
            lines.append(
                "<table:table-row>"
                + ("".join(cells) or "<table:table-cell/>")
                + "</table:table-row>"
            )
        tables.append(
            f'<table:table table:name="{escape(name)}">' + "".join(lines) + "</table:table>"
        )
    content = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<office:document-content xmlns:office="{office}" '
        'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" office:version="1.2">'
        "<office:body><office:spreadsheet>"
        + "".join(tables)
        + "</office:spreadsheet></office:body>"
        "</office:document-content>"
    )
    mimetype = "application/vnd.oasis.opendocument.spreadsheet"
    manifest = (
        '<?xml version="1.0" encoding="UTF-8"?><manifest:manifest '
        'xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.2">'
        f'<manifest:file-entry manifest:full-path="/" manifest:media-type="{mimetype}"/>'
        '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
        "</manifest:manifest>"
    )
    with zipfile.ZipFile(target, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype", date_time=XLSX_TIME), mimetype, zipfile.ZIP_STORED)
        for member, text in (("META-INF/manifest.xml", manifest), ("content.xml", content)):
            z.writestr(zipfile.ZipInfo(member, date_time=XLSX_TIME), text, zipfile.ZIP_DEFLATED)
    return target


# ── XML 試算表（SpreadsheetML 2003：有些系統「匯出 Excel」產生的 .xls 其實是這種 XML）──────────

XML_SHEET_NS = "urn:schemas-microsoft-com:office:spreadsheet"


class RawCell:
    """XML 試算表裡照原樣寫的一格：``ss:Type`` 與文字（例如錯誤值 ``RawCell("Error", "#N/A")``）。"""

    def __init__(self, kind: str, text: str) -> None:
        self.kind = kind
        self.text = text


XmlValue = str | int | float | date | bool | RawCell | None


def _xml_number(value: float, excel_numbers: bool) -> str:
    if isinstance(value, int):
        return str(value)
    if not excel_numbers:
        return repr(value)
    text = f"{value:.15g}"  # Excel 自己存檔時：15 位有效數字還原不回來的才寫 17 位
    return text if float(text) == value else f"{value:.17g}"


def _xml_data(value: XmlValue, excel_numbers: bool) -> tuple[str, str]:
    if isinstance(value, RawCell):
        return value.kind, escape(value.text)
    if isinstance(value, bool):
        return "Boolean", "1" if value else "0"
    if isinstance(value, int | float):
        return "Number", _xml_number(value, excel_numbers)
    if isinstance(value, datetime):
        return "DateTime", value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}"
    if isinstance(value, date):
        return "DateTime", value.isoformat() + "T00:00:00.000"
    text = escape(str(value)).replace("\r", "&#13;").replace("\n", "&#10;")
    return "String", text


def xml_sheet_text(
    sheets: dict[str, list[list[XmlValue] | None]],
    *,
    indexes: bool = False,
    merges: dict[tuple[str, int, int], tuple[int, int]] | None = None,
    prefix: bool = False,
    excel_numbers: bool = False,
    comment: bool = False,
) -> str:
    """XML 試算表的內容（格式同 ``write_xlsx``：每個工作表一串列，``None`` 是整列空白）。

    - ``indexes``：空白的格、列不寫，用 ``ss:Index`` 跳過（Excel 存檔時的寫法）；否則寫成空的 ``<Cell/>``、``<Row/>``。
    - ``merges``：（工作表, 第幾列, 第幾欄）（從 0 起）→（往右合併幾格, 往下合併幾列）；被合併的格不寫。
    - ``prefix``：元素寫成 ``<ss:Row>`` 這種有前綴的寫法（沒有預設的命名空間）。
    - ``excel_numbers``：數字照 Excel 自己存檔的寫法（還原不回來的寫 17 位有效數字）。
    - ``comment``：表格中間放一個註解，裡面有會騙過位元組掃描的 ``<Row ss:Index="99">``。
    """
    q = "ss:" if prefix else ""
    xmlns = (
        f'xmlns:ss="{XML_SHEET_NS}"'
        if prefix
        else f'xmlns="{XML_SHEET_NS}" xmlns:ss="{XML_SHEET_NS}"'
    )
    merges = merges or {}
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>\n<?mso-application progid="Excel.Sheet"?>\n',
        f'<{q}Workbook {xmlns} xmlns:o="urn:schemas-microsoft-com:office:office" '
        'xmlns:x="urn:schemas-microsoft-com:office:excel" '
        'xmlns:html="http://www.w3.org/TR/REC-html40">\n',
        f' <{q}Styles><{q}Style ss:ID="Default" ss:Name="Normal"/></{q}Styles>\n',
    ]
    for sheet, rows in sheets.items():
        covered: set[tuple[int, int]] = set()
        for (name, r, c), (across, down) in merges.items():
            if name == sheet:
                covered.update(
                    (r + dr, c + dc)
                    for dr in range(down + 1)
                    for dc in range(across + 1)
                    if dr or dc
                )
        out.append(
            f' <{q}Worksheet ss:Name="{escape(sheet, {chr(34): "&quot;"})}">\n  <{q}Table>\n'
        )
        previous_row = 0
        for r, row in enumerate(rows):
            if comment and r == len(rows) // 2:
                out.append('   <!-- 註解：<Row ss:Index="99"> 不是真的列 </Row> -->\n')
            cells = row or []
            if indexes and not any(v is not None for v in cells):
                continue
            row_attr = f' ss:Index="{r + 1}"' if r + 1 != previous_row + 1 else ""
            previous_row = r + 1
            parts = []
            next_col = 0
            for c, value in enumerate(cells):
                if (r, c) in covered or (indexes and value is None):
                    continue
                attrs = f' ss:Index="{c + 1}"' if c != next_col else ""
                across, down = merges.get((sheet, r, c), (0, 0))
                if across:
                    attrs += f' ss:MergeAcross="{across}"'
                if down:
                    attrs += f' ss:MergeDown="{down}"'
                next_col = c + 1 + across
                if value is None:
                    parts.append(f"<{q}Cell{attrs}/>")
                    continue
                kind, text = _xml_data(value, excel_numbers)
                parts.append(
                    f'<{q}Cell{attrs}><{q}Data ss:Type="{kind}">{text}</{q}Data></{q}Cell>'
                )
            if parts:
                out.append(f"   <{q}Row{row_attr}>" + "".join(parts) + f"</{q}Row>\n")
            else:
                out.append(f"   <{q}Row{row_attr}/>\n")
        out.append(f"  </{q}Table>\n </{q}Worksheet>\n")
    out.append(f"</{q}Workbook>\n")
    return "".join(out)


def write_xml_spreadsheet(
    path: str | Path, sheets: dict[str, list[list[XmlValue] | None]], **options: bool
) -> Path:
    """寫一個 XML 試算表（UTF-8）；選項見 ``xml_sheet_text``。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(xml_sheet_text(sheets, **options), encoding="utf-8")  # type: ignore[arg-type]
    return target


def write_xml_export(path: str | Path, n: int = 20, seed: int = 0, **options: bool) -> Path:
    """和 ``write_excel_export`` 同樣內容的 XML 試算表（系統「匯出 Excel」常見的寫法，副檔名常是 .xls）。"""
    rows, _ = excel_export(n, seed)
    sheets = {"明細": rows, "說明": [["這是假資料，只用來測試讀 Excel"]]}
    return write_xml_spreadsheet(path, sheets, **options)  # type: ignore[arg-type]


def write_large_xml_spreadsheet(path: str | Path, rows: int, seed: int = 0) -> Path:
    """大的 XML 試算表（測串流、平行解析與實測速度）：一個「明細」工作表，偶爾有空白列（用 ``ss:Index`` 跳過）、
    格子裡有換行的備註。一列一列寫，不會把整份放進記憶體。"""
    rng = random.Random(seed)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    head = xml_sheet_text(
        {"明細": [["日期", "門市", "品號", "品名", "數量", "單價", "金額", "備註"]]}
    )
    head = head[: head.index("  </Table>")]
    with target.open("w", encoding="utf-8") as f:
        f.write(head)
        line = 1
        for i in range(rows):
            code, name, price = rng.choice(ITEMS)
            qty = rng.randint(1, 12)
            day = date(2026, rng.randint(1, 12), rng.randint(1, 28))
            note = "" if rng.random() < 0.8 else f"備註 {i}&#10;第二行"
            skip = rng.random() < 0.01  # 偶爾跳過一列：空白列不寫，下一列用 ss:Index
            line += 2 if skip else 1
            index = f' ss:Index="{line}"' if skip else ""
            f.write(
                f"   <Row{index}>"
                f'<Cell><Data ss:Type="DateTime">{day.isoformat()}T00:00:00.000</Data></Cell>'
                f'<Cell><Data ss:Type="String">{rng.choice(STORES)}</Data></Cell>'
                f'<Cell><Data ss:Type="String">{code}</Data></Cell>'
                f'<Cell><Data ss:Type="String">{name}</Data></Cell>'
                f'<Cell><Data ss:Type="Number">{qty}</Data></Cell>'
                f'<Cell><Data ss:Type="Number">{price}</Data></Cell>'
                f'<Cell><Data ss:Type="Number">{price * qty}</Data></Cell>'
                + (f'<Cell><Data ss:Type="String">{note}</Data></Cell>' if note else "")
                + "</Row>\n"
            )
        f.write("  </Table>\n </Worksheet>\n</Workbook>\n")
    return target


CATEGORIES = {"A": "文具", "B": "生活用品", "C": "3C"}
"""品項對照表的類別（依品號第一個字母）；D 開頭的品號故意不放進對照表，示範「沒對到」的警告。"""


def item_table() -> list[dict[str, str]]:
    """品項對照表：品號、類別、建議售價（結合的右表）。"""
    return [
        {"品號": code, "類別": CATEGORIES[code[0]], "建議售價": str(price)}
        for code, _, price in ITEMS
        if code[0] in CATEGORIES
    ]


def write_item_table(path: str | Path, encoding: str = "utf-8-sig") -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    rows = item_table()
    lines = [",".join(rows[0])] + [",".join(r.values()) for r in rows]
    target.write_bytes(("\r\n".join(lines) + "\r\n").encode(encoding))
    return target


def write_many(
    directory: str | Path, count: int, rows: int = 20, seed: int = 0, encoding: str = "utf-8"
) -> list[Path]:
    """很多個同格式的凌亂匯出檔（明細_0001.csv …），測試多檔案用。"""
    out = Path(directory)
    width = max(4, len(str(count)))
    return [
        write_messy_export(
            out / f"明細_{i + 1:0{width}d}.csv", n=rows, seed=seed + i, encoding=encoding
        )
        for i in range(count)
    ]


def write_big_messy_export(
    path: str | Path, size: int, seed: int = 0, encoding: str = "utf-8"
) -> Path:
    """約 ``size`` bytes 的凌亂匯出檔（同一段明細重複寫入，分塊寫出，不佔記憶體），實測大檔用。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    lines, _ = messy_export(5_000, seed)
    head, body, tail = lines[:3], lines[3:-1], lines[-1:]
    block = ("\r\n".join(body) + "\r\n").encode(encoding)
    with target.open("wb") as f:
        f.write(("\r\n".join(head) + "\r\n").encode(encoding))
        written = 0
        while written < size:
            f.write(block)
            written += len(block)
        f.write(("\r\n".join(tail) + "\r\n").encode(encoding))
    return target


class _Cp950Name(zipfile.ZipInfo):
    """檔名用 cp950、不標 UTF-8（台灣的 Windows 壓縮程式常這樣）：測試 zip 裡中文檔名的判斷。"""

    def _encodeFilenameFlags(self):
        return self.filename.encode("cp950"), self.flag_bits & ~0x800


def _zip_entry(name: str, cp950_name: bool = False) -> zipfile.ZipInfo:
    info = (_Cp950Name if cp950_name else zipfile.ZipInfo)(name, date_time=XLSX_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    return info


ZIP_MONTHS = ("01", "02", "03")
"""``write_zip_months`` 產生的月份；03 月的 zip 裡沒有 HEADER 的檔（測試「沒有符合的檔，略過」）。"""


def write_zip_months(directory: str | Path, seed: int = 0) -> list[Path]:
    """每個月一個 zip（``2026-01.zip``…），裡面有資料夾與兩種文字檔（examples/sales_zip.recipe.json 讀）：

    - ``202601/HEADER_001.TXT``：cp950 的分段報表（和 ``銷售報表.txt`` 同一種格式）
    - ``202601/header_002.txt``：同一種報表，UTF-8（檔名大小寫不同，測試不分大小寫）
    - ``202601/ITEM_001.TXT``：cp950 的凌亂匯出檔
    - ``202601/說明.TXT``：檔名是 cp950、沒標 UTF-8
    - ``readme.pdf``：不是文字檔（不會被 ``2026*/HEADER*.TXT`` 選到）

    03 月的 zip 只有 ITEM 的檔。每個檔的時間固定，同一個 seed 產生的 zip 每次都一樣。
    """
    out = Path(directory)
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for k, month in enumerate(ZIP_MONTHS):
        folder = f"2026{month}"
        report, _ = sectioned_report(seed + k, sections=2, entries=15)
        items, _ = messy_export(20, seed + k)
        target = out / f"2026-{month}.zip"
        with zipfile.ZipFile(target, "w") as z:
            if month != ZIP_MONTHS[-1]:
                z.writestr(_zip_entry(f"{folder}/HEADER_001.TXT"), _crlf(report, "cp950"))
                z.writestr(_zip_entry(f"{folder}/header_002.txt"), _crlf(report[:40], "utf-8"))
            z.writestr(_zip_entry(f"{folder}/ITEM_001.TXT"), _crlf(items, "cp950"))
            z.writestr(
                _zip_entry(f"{folder}/說明.TXT", cp950_name=True), _crlf(["假資料"], "cp950")
            )
            z.writestr(_zip_entry("readme.pdf"), b"%PDF-1.4 fake")
        written.append(target)
    return written


DEFLATE64_MEMBER = "202601/HEADER_001.TXT"
"""``write_deflate64_zip`` 寫的那個檔在 zip 裡的路徑。"""


def deflate64_lines(seed: int = 0, entries: int = 400) -> list[str]:
    """``write_deflate64_zip`` 裡那個檔的各行（分段報表，和 ``銷售報表.txt`` 同一種格式）。"""
    return sectioned_report(seed, sections=3, entries=entries)[0]


def write_deflate64_zip(path: str | Path, seed: int = 0, entries: int = 400) -> Path:
    """一個 Deflate64 壓縮的 zip（Windows 檔案總管壓縮大檔時可能用這種），裡面是 cp950 的分段報表。

    標準函式庫寫不出 Deflate64：用 zlib 的「只用 Huffman、不做重複比對」（``Z_HUFFMAN_ONLY``）壓縮，
    這樣的資料同時也是合法的 Deflate64（Deflate64 只改了長度 258 的寫法與更遠的距離，不比對就用不到）。
    先寫成不壓縮的項目，再把本機標頭與中央目錄的壓縮方式改成 9、CRC 與解開後大小改成原文的。
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = _crlf(deflate64_lines(seed, entries), "cp950")
    packer = zlib.compressobj(6, zlib.DEFLATED, -15, 9, zlib.Z_HUFFMAN_ONLY)
    packed = packer.compress(raw) + packer.flush()
    info = zipfile.ZipInfo(DEFLATE64_MEMBER, date_time=XLSX_TIME)
    info.compress_type = zipfile.ZIP_STORED
    with zipfile.ZipFile(target, "w") as z:
        z.writestr(info, packed)
    data = bytearray(target.read_bytes())
    for signature, method_at, crc_at, size_at in (
        (b"PK\x03\x04", 8, 14, 22),
        (b"PK\x01\x02", 10, 16, 24),
    ):
        i = data.find(signature)
        data[i + method_at : i + method_at + 2] = (9).to_bytes(2, "little")
        data[i + crc_at : i + crc_at + 4] = zlib.crc32(raw).to_bytes(4, "little")
        data[i + size_at : i + size_at + 4] = len(raw).to_bytes(4, "little")
    target.write_bytes(bytes(data))
    return target


def _crlf(lines: list[str], encoding: str) -> bytes:
    return ("\r\n".join(lines) + "\r\n").encode(encoding)


MANY_ZIPS_COLUMNS = (
    "日期",
    "門市代號",
    "門市",
    "品號",
    "品名",
    "通路",
    "付款方式",
    "單號",
    "數量",
    "單價",
    "金額",
    "店員",
    "備註",
)
"""``write_many_zips`` 每一行用「|」分開的 13 欄（檔裡沒有標題列）。"""


def write_many_zips(
    directory: str | Path, files: int = 3, rows: int = 1_000, seed: int = 0
) -> list[Path]:
    """很多個 zip（``sales-0000.zip``…），每個裡面一個 cp950 的「|」分隔文字檔（``SALES_0000.TXT``）。

    給「檔很多」的測試與預覽記憶體的量測用（docs/memory-improve.md）：每檔 ``rows`` 行、沒有標題列，
    欄位是 ``MANY_ZIPS_COLUMNS``，每行大約 100 bytes；約 1% 的列備註是「退貨」。
    """
    out = Path(directory)
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for k in range(files):
        rng = random.Random(seed * 100_003 + k)
        items = rng.choices(ITEMS, k=rows)
        stores = rng.choices(range(len(STORES)), k=rows)
        days = rng.choices(range(1, 29), k=rows)
        quantities = rng.choices(range(1, 13), k=rows)
        channels = rng.choices(CHANNELS, k=rows)
        payments = rng.choices(PAYMENTS, k=rows)
        clerks = rng.choices(range(1, 5), k=rows)
        returned = rng.choices((False, True), weights=(99, 1), k=rows)
        month = k % 12 + 1
        lines = [
            f"115/{month:02d}/{days[i]:02d}|S{stores[i] + 1:03d}|{STORES[stores[i]]}"
            f"|{items[i][0]}|{items[i][1]}|{channels[i]}|{payments[i]}|ORD-{k:04d}-{i + 1:07d}"
            f"|{quantities[i]}|{items[i][2]:,}|{items[i][2] * quantities[i]:,}|E{clerks[i]:03d}"
            f"|{'退貨' if returned[i] else '一般銷售，無折扣'}"
            for i in range(rows)
        ]
        target = out / f"sales-{k:04d}.zip"
        with zipfile.ZipFile(target, "w") as z:
            z.writestr(_zip_entry(f"SALES_{k:04d}.TXT"), _crlf(lines, "cp950"))
        written.append(target)
    return written


# ── 造字與壞掉的位元組（寬鬆解碼，docs/eudc-lenient-plan.md）───────────────

EUDC_CODES = (b"\x8f\x46", b"\x8f\x7c", b"\xfa\x40")
"""假資料用的 Big5 造字區碼（cp950 解不開）。``8F 7C`` 的第 2 個位元組是 ``|``：Python 內建的
``errors="replace"`` 會把它漏出來，用分隔符號拆欄時欄位就錯位了。"""
_EUDC_MARK = "鑫"
"""佔位字：cp950 解得開、佔 2 格、其他假資料沒用到；寫檔時換成造字的 2 個位元組（寬度不變）。"""


def eudc_report(
    seed: int = 0, entries: int = 30, every: int = 4
) -> tuple[bytes, list[str], list[int]]:
    """有造字的分段報表（cp950、固定位置），回傳（檔案內容, 寬鬆解碼後的各行, 有造字的行號）。

    每 ``every`` 筆明細，品名的第一個字換成造字（輪流用 ``EUDC_CODES``）。2 個位元組換 2 個位元組，
    寬鬆解碼成兩個 ``�`` 也佔 2 格，「依固定位置拆欄」的欄位不會偏。
    """
    lines, _ = sectioned_report(seed, sections=2, entries=entries)
    names = [name for _, name, _ in ITEMS]
    marked: list[int] = []
    detail = 0
    for i, line in enumerate(lines):
        name = next((n for n in names if n in line), None)
        if name is None or "115/" not in line:  # 只改明細（有日期的那幾行）
            continue
        if detail % every == 0:
            lines[i] = line.replace(name, _EUDC_MARK + name[1:], 1)
            marked.append(i + 1)
        detail += 1
    parts = _crlf(lines, "cp950").split(_EUDC_MARK.encode("cp950"))
    if len(parts) != len(marked) + 1:  # 佔位字的位元組剛好跨在兩個字之間：換一個 seed
        raise ValueError(f"seed {seed} 產生的報表不能用來放造字")  # i18n-ignore：測試用
    raw = parts[0] + b"".join(EUDC_CODES[k % len(EUDC_CODES)] + p for k, p in enumerate(parts[1:]))
    decoded = [line.replace(_EUDC_MARK, "��") for line in lines]
    return raw, decoded, marked


def write_eudc_report(path: str | Path, seed: int = 0, entries: int = 30) -> Path:
    """``eudc_report`` 的檔案（cp950，CRLF）。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(eudc_report(seed, entries)[0])
    return target


BROKEN_UTF8_LINE = 3
"""``broken_utf8`` 在第幾行放了一個壞掉的位元組。"""


def broken_utf8(n: int = 20, seed: int = 0) -> bytes:
    """凌亂匯出檔（UTF-8），第 ``BROKEN_UTF8_LINE`` 行的開頭多了一個不合 UTF-8 的位元組 ``FF``。"""
    lines, _ = messy_export(n, seed)
    rows = [line.encode("utf-8") for line in lines]
    rows[BROKEN_UTF8_LINE - 1] = b"\xff" + rows[BROKEN_UTF8_LINE - 1]
    return b"\r\n".join(rows) + b"\r\n"


EUDC_ZIP_MEMBERS = ("202601/HEADER_001.TXT", "202601/ITEM_001.TXT")
"""``write_eudc_zip`` 裡的檔：有造字的 cp950 報表、壞了一個位元組的 UTF-8 匯出檔。"""


def write_eudc_zip(path: str | Path, seed: int = 0, entries: int = 30) -> Path:
    """一個 zip，裡面是 ``EUDC_ZIP_MEMBERS``（測試 zip 裡的檔的寬鬆解碼）。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    report, utf8 = eudc_report(seed, entries)[0], broken_utf8(seed=seed)
    with zipfile.ZipFile(target, "w") as z:
        for name, data in zip(EUDC_ZIP_MEMBERS, (report, utf8), strict=True):
            z.writestr(_zip_entry(name), data)
    return target


# ── 欄位裡的換行（只認 CRLF，docs/line-breaks-plan.md）─────────────────

INNER_BREAK_COLUMNS = ("日期", "門市", "品號", "品名", "金額", "備註")


def inner_breaks_report(
    seed: int = 0, rows: int = 200, every: int = 25
) -> tuple[list[str], list[int]]:
    """「|」分隔、每一筆用 CRLF 結尾的明細，回傳（每一筆的內容, 備註欄裡有換行的筆是第幾筆）。

    每 ``every`` 筆的備註用引號包著、內容有一個單獨的 ``\\n``（偶數次）或單獨的 ``\\r``（奇數次）：
    「都算換行」時這一筆會被拆成兩行，「只認 CRLF」時留在同一行。其他筆的備註沒有引號。
    """
    rng = random.Random(seed)
    records, marked = [], []
    for i in range(1, rows + 1):
        code, name, price = rng.choice(ITEMS)
        store = rng.choice(STORES)
        note = rng.choice(("一般銷售", "會員價", "門市自取"))
        if i % every == 0:
            k = len(marked)
            note = f'"{note}{"\n" if k % 2 == 0 else "\r"}補登"'
            marked.append(i)
        records.append(
            f"{_roc_date(rng, month=rng.randint(1, 12))}|{store}|{code}|{name}|{price * rng.randint(1, 9)}|{note}"
        )
    return records, marked


def inner_breaks_bytes(seed: int = 0, rows: int = 200, encoding: str = "cp950") -> bytes:
    """``inner_breaks_report`` 寫成檔案的位元組（每一筆後面接 CRLF）。"""
    records, _ = inner_breaks_report(seed, rows)
    return "".join(f"{r}\r\n" for r in records).encode(encoding)


def write_inner_breaks(
    path: str | Path, seed: int = 0, rows: int = 200, encoding: str = "cp950"
) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(inner_breaks_bytes(seed, rows, encoding))
    return path


INNER_BREAKS_MEMBER = "202601/DETAIL_001.TXT"


def write_inner_breaks_zip(
    path: str | Path, seed: int = 0, rows: int = 200, encoding: str = "cp950"
) -> Path:
    """把 ``inner_breaks_report`` 放進 zip（``INNER_BREAKS_MEMBER``），讀取方式 ``zip_lines`` 用。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(_zip_entry(INNER_BREAKS_MEMBER), inner_breaks_bytes(seed, rows, encoding))
    return path


def only_lf_lines(rows: int = 50, seed: int = 0, encoding: str = "cp950") -> bytes:
    """整個檔只用 LF 換行的明細（「只認 CRLF」要報錯的那種檔）。"""
    records, _ = inner_breaks_report(seed, rows, every=rows + 1)
    return "".join(f"{r}\n" for r in records).encode(encoding)


# ── 文字欄裡有沒加引號的分隔符號（拆欄併回指定的欄，docs/split-merge-plan.md）────

EXTRA_DELIMITER_COLUMNS = ("日期", "門市", "品號", "品名", "備註", "金額")


def extra_delimiter_rows(
    seed: int = 0, rows: int = 200, every: int = 20
) -> tuple[list[str], list[list[str]]]:
    """「|」分隔、6 欄（``EXTRA_DELIMITER_COLUMNS``）的明細，回傳（每一行, 每一行正確拆開的 6 個值）。

    每 ``every`` 筆的備註裡有 1～2 個沒加引號的 ``|``：照順序拆會多出幾段、金額錯位，
    「多的段併回備註」才拆得對。其他欄都沒有分隔符號。
    """
    rng = random.Random(seed)
    lines, values = [], []
    for i in range(1, rows + 1):
        code, name, price = rng.choice(ITEMS)
        note = rng.choice(("一般銷售", "會員價", "門市自取"))
        if i % every == 0:
            note = "|".join([note, "改價", "主管核准"][: 2 + (i // every) % 2])
        row = [
            _roc_date(rng, month=rng.randint(1, 12)),
            rng.choice(STORES),
            code,
            name,
            note,
            str(price * rng.randint(1, 9)),
        ]
        lines.append("|".join(row))
        values.append(row)
    return lines, values


EXPRESSION_TYPES = {
    "門市": "文字",
    "代號": "文字",
    "數量": "整數",
    "單價": "小數 2 位",
    "折扣": "小數 2 位",
    "日期": "日期",
    "評分": "浮點數",
}
"""``expression_rows()`` 每一欄的型別（測試照這個轉成 Polars 的型別）。"""


def expression_rows() -> dict[str, list[object]]:
    """自訂（custom_expression）的測試用資料：四列門市銷售，最後一列全部是空值（docs/custom-expression-plan.md）。

    第二列的門市前後各有一個空白；``__line_no`` 是 2～5。語法表每一項的 ``example`` 都用這些欄名。
    """
    return {
        "門市": ["北區門市", " 南區 ", "東區", None],
        "代號": ["a1", "B22", "c", None],
        "數量": [3, 10, 0, None],
        "單價": [Decimal("12.50"), Decimal("120.00"), Decimal("19.99"), None],
        "折扣": [Decimal("0.00"), Decimal("10.05"), Decimal("0.55"), None],
        "日期": [date(2026, 1, 5), date(2026, 2, 28), date(2026, 12, 31), None],
        "評分": [0.125, 2.5, -2.5, None],
        "__line_no": [2, 3, 4, 5],
    }


def write_all(directory: str | Path, seed: int = 0) -> list[Path]:
    """產生所有範例假資料到指定資料夾。

    examples/sales_detail.recipe.json 讀 明細_*.csv；examples/sales_report.recipe.json 讀 銷售報表.txt；
    examples/sales_excel.recipe.json 讀 明細.xlsx；examples/sales_combined.recipe.json 另外讀 品項對照.csv；
    examples/sales_zip.recipe.json 讀 2026-*.zip 裡的 HEADER 檔。
    明細_匯出.xls 是同樣內容的 XML 試算表（副檔名是 .xls，內容是 XML），用「Excel 工作表」照樣讀得了。
    """
    out = Path(directory)
    return [
        write_messy_export(out / "明細_01.csv", n=50, seed=seed),
        write_messy_export(out / "明細_02.csv", n=30, seed=seed + 1),
        write_simple_csv(out / "乾淨_01.csv", n=20, seed=seed + 3),
        write_simple_csv(out / "乾淨_utf8.csv", n=20, seed=seed + 2, encoding="utf-8-sig"),
        write_report(out / "銷售報表.txt", seed=seed, entries=20),
        write_excel_export(out / "明細.xlsx", n=20, seed=seed + 4),
        write_xml_export(out / "明細_匯出.xls", n=20, seed=seed + 4),
        write_item_table(out / "品項對照.csv"),
        *write_zip_months(out, seed=seed),
    ]
