"""讀 Excel 工作表（DESIGN.md §5）：每一列都是資料、欄名是 A、B、C…、行號是 Excel 的列號。

- 不把第一列當標題：拿到的 Excel 上面常有標題、說明列，跟文字檔一樣用「移除前 N 列」
  「把第一列作為欄位標題」處理。
- 每一格都讀成文字（和 csv 一樣不猜型別）：數字是儲存格裡的值，不套用顯示格式（顯示成 1,234.50 的格子讀成 1234.5、12% 讀成 0.12），
  沒有時間的日期寫成 2026-01-05，有時間的是 2026-01-05 13:45:00。
  不是整數的數字取 15 位有效數字（Excel 的精度，``_precise_numbers``），整數照原值。
- 空白的列也保留（含最上面的），所以 ``__line_no`` 就是 Excel 的列號。
- Excel 檔不能串流讀：整張工作表會讀進記憶體（Excel 本身最多約 104 萬列）。
  例外是 XML 試算表（``xml_sheet.py``）：一邊解析一邊寫成暫存的 Parquet（``sources.prepare_xml_sheet``）。
- **看內容決定怎麼讀，不看副檔名**（``file_kind``）：副檔名和內容對不上（例如其實是 xlsx、副檔名是 .xls）時
  把內容交給 fastexcel 依內容判斷。
- 工作表寫 ``*`` 代表全部工作表（Excel 的工作表名稱不能有 ``*``）：每個工作表各自是一個來源，
  多一個系統欄位 ``__sheet`` 記工作表名稱。
"""

from __future__ import annotations

import codecs
import fnmatch
import hashlib
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import polars as pl

from ..i18n import t

EXCEL_SUFFIXES = (".xlsx", ".xlsm", ".xlsb", ".xls", ".ods", ".xml")
"""檔案對話框的篩選、工作表選單看的副檔名（``.xml`` 是 XML 試算表）。實際怎麼讀看內容（``file_kind``）。"""
SOURCE_FILE, LINE_NO, SHEET = "__source_file", "__line_no", "__sheet"
ALL_SHEETS = "*"
"""工作表寫這個代表全部工作表。"""
CHUNK = 1 << 20


class ExcelError(ValueError):
    """Excel 檔讀不了（不是 Excel、沒有這個工作表…）。"""


def is_excel(path: Path) -> bool:
    return path.suffix.lower() in EXCEL_SUFFIXES


OLE, ZIP, XML_SHEET, XML, HTML, TEXT, EMPTY, UNKNOWN = (
    "ole",
    "zip",
    "xml_sheet",
    "xml",
    "html",
    "text",
    "empty",
    "unknown",
)
WORKBOOK_KINDS = (OLE, ZIP, XML_SHEET)
"""這些內容是 Excel 讀得了的檔；文字讀法遇到時提示改選「Excel 工作表」。"""
FASTEXCEL_KINDS = (OLE, ZIP)
"""用 fastexcel 讀的（XML 試算表另外串流解析）。"""
SNIFF_BYTES = 64 << 10
_MATCHING = {OLE: (".xls",), ZIP: (".xlsx", ".xlsm", ".xlsb", ".ods")}
"""內容和副檔名對得上：fastexcel 看副檔名開檔，對不上時改成把內容交給它。"""


def sniff(head: bytes) -> str:
    """看檔案開頭判斷是什麼（docs/xml-spreadsheet-plan.md 的判斷流程）。"""
    if not head:
        return EMPTY
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return OLE
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return ZIP
    if head.startswith(b"MIME-Version:"):  # Excel 的「單一檔案網頁」
        return HTML
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = head[2 : len(head) - len(head) % 2].decode(
            "utf-16-le" if head[0] == 0xFF else "utf-16-be", errors="replace"
        )
    else:
        text = head.removeprefix(b"\xef\xbb\xbf").decode("utf-8", errors="replace")
    stripped = text.lstrip()
    if stripped.startswith("<"):
        if "urn:schemas-microsoft-com:office:spreadsheet" in text:
            return XML_SHEET
        low = stripped[:4096].lower()
        if "<html" in low or "<table" in low or low.startswith("<!doctype html"):
            return HTML
        return XML
    return TEXT if _is_text(head) else UNKNOWN


def _is_text(head: bytes) -> bool:
    """解得出文字（UTF-8、UTF-16、cp950；最後一個字可能被切到）而且沒有 NUL。"""
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return True
    if b"\x00" in head:
        return False
    for encoding in ("utf-8", "cp950"):
        try:
            codecs.getincrementaldecoder(encoding)().decode(head, final=False)
            return True
        except UnicodeDecodeError:
            continue
    return False


def file_kind(path: Path) -> str:
    with path.open("rb") as f:
        return sniff(f.read(SNIFF_BYTES))


def kind_error(kind: str, name: str) -> ExcelError:
    """讀不了的內容：說明它其實是什麼。"""
    if kind == EMPTY:
        return ExcelError(t(f"「{name}」是空的檔", f'"{name}" is empty'))
    if kind == HTML:
        return ExcelError(
            t(
                f"「{name}」其實是網頁（HTML）表格，不是 Excel 檔：請用 Excel 開啟後另存成 .xlsx",
                f'"{name}" is actually a web page (HTML) table, not an Excel file: '
                "open it in Excel and save it as .xlsx",
            )
        )
    if kind == TEXT:
        return ExcelError(
            t(
                f"「{name}」其實是文字檔，不是 Excel 檔：讀取方式請改選「CSV」或「逐行讀取」",
                f'"{name}" is actually a text file, not an Excel file: '
                'set "Read as" to "CSV" or "Text lines"',
            )
        )
    if kind == XML:
        return ExcelError(
            t(
                f"「{name}」是 XML，但不是 Excel 的 XML 試算表",
                f'"{name}" is XML, but not an Excel XML Spreadsheet',
            )
        )
    return ExcelError(
        t(f"「{name}」不是讀得了的 Excel 檔", f'"{name}" is not a readable Excel file')
    )


def missing_sheet(name: str, sheet: str, names: list[str]) -> ExcelError:
    return ExcelError(
        t(
            f"「{name}」沒有工作表「{sheet}」（有：{'、'.join(names)}）",
            f'"{name}" has no sheet "{sheet}" (sheets: {", ".join(names)})',
        )
    )


def no_sheets(name: str) -> ExcelError:
    return ExcelError(t(f"「{name}」沒有任何工作表", f'"{name}" has no sheets'))


# ── 選工作表：名稱、萬用字元、清單（docs/sheet-select-gb18030-plan.md）──────────────

Sheets = str | list[str] | tuple[str, ...]
"""``input.sheet``：空白是第一個工作表；名稱或萬用字元（``*`` 是全部）；或好幾項的清單。"""
WILDCARDS = "*?["
"""Excel 的工作表名稱不能有 ``* ? [ ]``：有這些字就是萬用字元。"""


def sheet_items(sheet: Sheets) -> list[str]:
    return [sheet] if isinstance(sheet, str) else list(sheet)


def multi_sheet(sheet: Sheets) -> bool:
    """會不會讀到好幾張工作表（多一個系統欄位 ``__sheet``）：清單、或有萬用字元。
    只寫一個名稱時沒有（現有的 Recipe 不變）。``recipe/validator.py`` 有一份一樣的規則。"""
    return not isinstance(sheet, str) or any(c in sheet for c in WILDCARDS)


def select_sheets(names: list[str], sheet: Sheets) -> list[str]:
    """這個檔要讀哪幾張工作表（依檔案裡的順序、不重複；可能是空的）。

    空白是第一個工作表。清單的每一項：名稱大小寫不分、完全一樣才算；有 ``* ? [`` 的是萬用字元
    （``fnmatch``，大小寫不分）。名稱完全一樣的優先：ods 等的名稱裡可能真的有 ``[``。
    """
    if isinstance(sheet, str) and sheet == "":
        return names[:1]
    folded = [n.casefold() for n in names]
    picked: set[int] = set()
    for item in sheet_items(sheet):
        key = item.casefold()
        exact = {i for i, n in enumerate(folded) if n == key}
        if exact:
            picked |= exact
        elif any(c in item for c in WILDCARDS):
            picked |= {i for i, n in enumerate(folded) if fnmatch.fnmatchcase(n, key)}
    return [names[i] for i in sorted(picked)]


def sheets_text(sheet: Sheets) -> str:
    """寫了哪些工作表（警告裡用）：「明細*、退貨」；空白寫成「第一個工作表」。"""
    if isinstance(sheet, str) and sheet == "":
        return t("第一個工作表", "the first sheet")
    return t("、", ", ").join(sheet_items(sheet))


def skipped_sheets(name: str, sheet: Sheets, names: list[str], every: bool = False) -> str:
    """沒有符合的工作表、略過這個檔的警告；``every`` 是每個檔都沒有（什麼都沒讀到）。"""
    have = t("、", ", ").join(names) if names else t("沒有工作表", "no sheets")
    wanted = sheets_text(sheet)
    if every:
        return t(
            f"每個檔都沒有符合「{wanted}」的工作表，什麼都沒讀到（「{name}」有：{have}）",
            f'No file has a sheet matching "{wanted}", so nothing was read ("{name}" has: {have})',
        )
    return t(
        f"「{name}」沒有符合「{wanted}」的工作表，略過（有：{have}）",
        f'"{name}" has no sheet matching "{wanted}"; skipped (sheets: {have})',
    )


def column_letter(index: int) -> str:
    """0 → A、25 → Z、26 → AA（Excel 的欄名）。"""
    letters, n = "", index + 1
    while n:
        n, rest = divmod(n - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


def _reader(path: Path, name: str, kind: str | None = None):
    """fastexcel 開檔（xlsx、xls、ods…）。XML 試算表不經過這裡（``xml_sheet.py``）。"""
    import fastexcel

    kind = kind or file_kind(path)
    if kind not in (OLE, ZIP):
        raise kind_error(kind, name)
    # 副檔名和內容對不上：把內容交給 fastexcel，讓它看內容判斷格式（多佔一份檔案大小的記憶體）
    source = path if path.suffix.lower() in _MATCHING[kind] else path.read_bytes()
    try:
        return fastexcel.read_excel(source)
    except BaseException as err:
        raise _unreadable(err, name, kind) from None


def _unreadable(err: BaseException, name: str, kind: str) -> BaseException:
    """fastexcel 的錯誤 → 畫面上的訊息。壞掉的檔有時會讓 calamine（Rust）panic：PyO3 把它變成
    ``PanicException``（不是 Exception 的子類別），也當成讀不了。其他例外（例如按了停止）照原樣丟出。"""
    import fastexcel

    if not isinstance(err, fastexcel.FastExcelError) and type(err).__name__ != "PanicException":
        return err
    detail = str(err).splitlines()[0] if str(err) else ""
    hint = (
        t(
            "。如果檔案有設密碼，先在 Excel 取消密碼",
            ". If it has a password, remove it in Excel first",
        )
        if kind == OLE
        else ""
    )
    return ExcelError(
        t(
            f"「{name}」不是讀得了的 Excel 檔（{detail}）{hint}",
            f'"{name}" is not a readable Excel file ({detail}){hint}',
        )
    )


_names_cache: dict[tuple[str, int, int], list[str]] = {}


def sheet_names(path: Path) -> list[str]:
    """工作表的名稱。xlsx 等依（路徑、大小、修改時間）快取：開啟 Recipe 的檢查與「工作表」選單共用
    （共用字串很多的大檔，打開活頁簿要將近 1 秒）。"""
    kind = file_kind(path)
    if kind == XML_SHEET:
        return _xml_names(path)
    st = path.stat()
    key = (str(path.resolve()), st.st_size, st.st_mtime_ns)
    if key not in _names_cache:
        if len(_names_cache) >= 64:
            _names_cache.clear()
        _names_cache[key] = list(_reader(path, path.name, kind).sheet_names)
    return list(_names_cache[key])


def _xml_names(path: Path) -> list[str]:
    """XML 試算表的工作表名稱；讀不了、沒有工作表時丟出 ExcelError。"""
    from . import xml_sheet

    try:
        names = xml_sheet.sheet_names(path)
    except xml_sheet.XmlSheetError as err:
        raise ExcelError(str(err)) from None
    if not names:
        raise no_sheets(path.name)
    return names


def _sheet(path: Path, sheet: str, name: str, n_rows: int | None = None):
    reader = _reader(path, name)
    names = list(reader.sheet_names)
    if sheet and sheet not in names:
        raise missing_sheet(name, sheet, names)
    if not names:
        raise no_sheets(name)
    return reader, _load(reader, path, sheet, name, dtypes="string", n_rows=n_rows)


def _load(reader, path: Path, sheet: str, name: str, **options):
    # header_row=None：每一列都是資料；skip_rows=0：連最上面的空白列也保留，列號才對得上
    try:
        return reader.load_sheet(sheet or 0, header_row=None, skip_rows=0, **options)
    except BaseException as err:
        raise _unreadable(err, name, file_kind(path)) from None


FASTEXCEL_NUMBER = r"^-?(0|[1-9][0-9]*)(\.[0-9]{0,8}[1-9])?$"
"""fastexcel 把數字轉成文字的樣子：小數固定四捨五入到 9 位、去掉後面的 0，不用科學記號。"""
_SAFE_INTEGER = float(1 << 53)


def number_text(value: float) -> str:
    """不是整數的數字 → 15 位有效數字（Excel 本身的精度、畫面上看到的位數），不用科學記號。"""
    text = format(value, ".15g")
    return format(Decimal(text), "f") if "e" in text else text


def _precise_numbers(
    reader, path: Path, sheet: str, name: str, frame: pl.DataFrame
) -> pl.DataFrame:
    """fastexcel 的 ``dtypes="string"`` 把數字四捨五入到小數 9 位：1/3 讀成 0.333333333、1e-20 讀成 0，
    百萬以上帶小數的金額常多出二進位的尾巴（98765432.1 讀成 98765432.099999994）。

    長得像那種寫法的格子，再用數字讀一次（只讀有這種格子的欄）：不是整數的改成 15 位有效數字。
    整數照 fastexcel 的寫法（精確的值，16 位以上的編號也不會少位數）；``-0`` 寫成 ``0``。
    文字格不受影響：用數字讀時文字格是空值，或是文字本身就是 15 位以內的數字（改寫後一樣）；
    只有超過 15 位有效數字、帶小數點的文字（例如 ``1234567890123456.5``）分不出來，會被當成數字。
    """
    looks = {c: frame[c].str.contains(FASTEXCEL_NUMBER).fill_null(False) for c in frame.columns}
    needed = [c for c, mask in looks.items() if mask.any()]
    if not needed:
        return frame
    floats = _load(reader, path, sheet, name, dtypes="float", use_columns=needed).to_polars()
    if floats.columns != needed or floats.height != frame.height:  # 不會發生；對不上就照原樣
        return frame
    texts: dict[float, str] = {}
    fixed = []
    for column in needed:
        values, text = floats[column], frame[column]
        mask = looks[column] & values.is_not_null()
        fraction = (mask & (values != values.floor())).arg_true()
        if len(fraction):
            new = []
            for v in values.gather(fraction).to_list():
                if v not in texts:
                    texts[v] = number_text(v)
                new.append(texts[v])
            text = text.scatter(fraction, new)
        text = text.scatter((mask & (text == "-0")).arg_true(), "0")
        fixed.append(text)
    return frame.with_columns(fixed)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def read_sheet(path: Path, sheet: str, name: str, with_sheet: bool = False) -> pl.DataFrame:
    """整張工作表：__source_file、（__sheet）、__line_no（Excel 列號）、A、B、C…（全部是文字）。

    ``with_sheet`` 時多一個 ``__sheet`` 系統欄位（讀全部工作表時用）。
    """
    reader, loaded = _sheet(path, sheet, name)
    frame = _precise_numbers(reader, path, sheet, name, loaded.to_polars())
    columns = [column_letter(i) for i in range(frame.width)]
    frame = frame.rename(dict(zip(frame.columns, columns, strict=True)))
    # 沒有時間的日期不要帶「 00:00:00」
    frame = frame.with_columns(
        pl.col(c).str.replace(r"^(\d{4}-\d{2}-\d{2}) 00:00:00$", "$1") for c in columns
    )
    sheet_column = [pl.lit(sheet, dtype=pl.String).alias(SHEET)] if with_sheet else []
    return frame.select(
        pl.lit(name, dtype=pl.String).alias(SOURCE_FILE),
        *sheet_column,
        pl.int_range(1, frame.height + 1, dtype=pl.Int64).alias(LINE_NO),
        *columns,
    )


STAGED_ROW_GROUP = 8_192
"""暫存 Parquet 每個 row group 最多幾列（和其他暫存一樣：串流讀回來時一次解開一個 row group）。"""


@dataclass(frozen=True)
class StagedSheet:
    name: str
    file: str
    """暫存的 Parquet：``__line_no``、``A``、``B``…（沒有 ``__source_file``、``__sheet``，掃描時才加）。"""
    rows: int
    width: int


@dataclass(frozen=True)
class StagedWorkbook:
    sheets: tuple[StagedSheet, ...]
    """要讀的工作表（``select_sheets``）；沒有符合的時候是空的（這個檔略過）。"""
    bytes: int
    sha256: str
    available: tuple[str, ...] = ()
    """這個檔有哪些工作表（略過時寫在警告裡）。"""


ExcelJob = tuple[str, str, Sheets, str, str]
"""讀一個 Excel 檔：（檔案, 顯示名稱, 工作表（``Sheets``）, 暫存檔的前綴, 語言）。"""


def stage_workbook(job: ExcelJob) -> StagedWorkbook | str:
    """讀一個 Excel 檔、每個工作表寫成一個暫存的 Parquet（工作程序或主程序執行，docs/excel-staging-plan.md）。

    讀出來的值和 ``read_sheet`` 一樣。讀不了時回傳錯誤訊息（用 ``job`` 帶來的語言）；寫檔失敗等其他錯誤照原樣丟出。
    一開始先寫一個 ``<前綴>.started``：工作程序意外結束時，主程序看它分得出「開始讀了才結束」和「根本沒開起來」。
    """
    path_text, name, sheet, prefix, lang = job
    marker = Path(prefix + ".started")
    marker.touch()
    try:
        return _stage(Path(path_text), name, sheet, prefix, lang)
    finally:
        marker.unlink(missing_ok=True)  # 讀完（或讀不了）就不需要了；程序被結束時才會留著


def _stage(path: Path, name: str, sheet: Sheets, prefix: str, lang: str) -> StagedWorkbook | str:
    from ..i18n import set_lang

    set_lang(lang)
    try:
        names = sheet_names(path)
        targets = select_sheets(names, sheet)
        staged = []
        for i, one in enumerate(targets):
            frame = read_sheet(path, one, name)
            target = f"{prefix}-{i:04d}.parquet"
            frame.drop(SOURCE_FILE).write_parquet(
                target, compression="zstd", row_group_size=STAGED_ROW_GROUP
            )
            staged.append(StagedSheet(one, target, frame.height, frame.width - 2))
            del frame
    except ExcelError as err:
        return str(err)
    return StagedWorkbook(tuple(staged), path.stat().st_size, sha256(path), tuple(names))
