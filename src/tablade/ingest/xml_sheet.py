"""讀 XML 試算表（SpreadsheetML 2003；docs/xml-spreadsheet-plan.md、DESIGN.md §5.4）。

有些系統「匯出 Excel」產生的 ``.xls`` 其實是 XML 試算表：純文字的 XML，一格一個 ``<Cell><Data>``。
讀取方式照樣是「Excel 工作表」（``excel.file_kind`` 看內容分辨），但不經過 fastexcel：
一邊用 Python 內建的 expat 解析，一邊把列寫成暫存檔（``sources.prepare_xml_sheet`` 再轉成 Parquet），
幾 GB 的檔也只用固定的記憶體。讀出來的欄位和 Excel 一樣：``__line_no`` 是 Excel 的列號、欄名 A、B、C…、全部是文字。

只用標準函式庫、不載入 Polars：平行解析的工作程序也載入這個檔（``parse_segment``）。

- **安全**：有 ``<!DOCTYPE``、實體宣告就不讀；不解析外部實體。
- **切段**：文字裡的 ``<`` 一定寫成 ``&lt;``，所以 ``</Row>`` 只會是標籤，可以直接在位元組裡找、切成好幾段同時解析。
  工作程序不知道前一段結束在第幾列，第一個 ``ss:Index`` 之前的列先用「這段裡的第幾列」（``relative``），
  主程序依序收結果時再加上前一段的結尾。切錯（例如註解裡剛好有 ``</Row>``）時那一段會解析失敗，主程序改成整份重讀。
- **值**：文字照原樣（含換行）；數字照原文，只去掉多餘的 0、正號與科學記號；日期沒有時間時寫 ``2026-05-01``，
  有時間時 ``2026-05-01 13:45:00``；布林值 ``true``／``false``；錯誤值是空值（和讀 xlsx 一樣）。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from xml.parsers import expat

from ..i18n import t

NS = "urn:schemas-microsoft-com:office:spreadsheet"
CHUNK = 1 << 20
ROTATE_ROWS = 200_000
"""一個暫存檔最多寫幾列（整份解析時寫滿一個就交給主程序轉成 Parquet，不會累積成一整份）。"""
MAX_GAP = 1_048_576
"""``ss:Index`` 一次最多跳過幾列（Excel 本身最多 1,048,576 列）：再多就當成檔案有問題。"""
MAX_COLUMNS = 16_384
"""最多幾欄（Excel 本身最多 16,384 欄，XFD）。"""


class XmlSheetError(ValueError):
    """XML 試算表讀不了（格式有誤、有 DOCTYPE…）：訊息直接顯示在畫面上。"""


# ── 每一格的值 ─────────────────────────────────────────────

_PLAIN_NUMBER = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d*[1-9])?")
_DATETIME = re.compile(r"(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})(?:\.(\d+))?")
MAX_EXPONENT = 400
"""數字的科學記號最多展開到幾位（``1E+999999`` 這種不展開，照原文）。"""


def number_text(raw: str) -> str:
    """``ss:Type="Number"`` 的值：照原文，只去掉多餘的 0、正號與科學記號（``1234.50`` → ``1234.5``、
    ``1E-7`` → ``0.0000001``、``-0`` → ``0``）。用 Decimal 解讀，不經過浮點數，很長的編號不會掉位數。
    不是數字（例如空白）時照原樣。"""
    text = raw.strip()
    if _PLAIN_NUMBER.fullmatch(text):
        return "0" if text == "-0" else text
    try:
        value = Decimal(text)
    except InvalidOperation:
        return raw
    exponent = value.as_tuple().exponent
    if not value.is_finite() or not isinstance(exponent, int) or abs(exponent) > MAX_EXPONENT:
        return raw
    out = format(value, "f")
    if "." in out:
        out = out.rstrip("0").rstrip(".")
    return "0" if out in ("-0", "") else out


def datetime_text(raw: str) -> str:
    """``ss:Type="DateTime"`` 的值，寫法和讀 xlsx 一樣：``2026-05-01T00:00:00.000`` → ``2026-05-01``、
    ``2026-05-01T13:45:00.000`` → ``2026-05-01 13:45:00``、毫秒不是 0 時 ``… 13:45:00.500``。"""
    match = _DATETIME.fullmatch(raw.strip())
    if not match:
        return raw
    day, clock, fraction = match.groups()
    millis = ((fraction or "") + "000")[:3]
    if clock == "00:00:00" and millis == "000":
        return day
    return f"{day} {clock}" + ("" if millis == "000" else f".{millis}")


def boolean_text(raw: str) -> str:
    text = raw.strip().lower()
    return {"1": "true", "0": "false", "true": "true", "false": "false"}.get(text, raw)


def cell_value(kind: str | None, raw: str) -> str | None:
    """一格的值（全部是文字；錯誤值是空值）。"""
    if kind == "Number":
        return number_text(raw)
    if kind == "DateTime":
        return datetime_text(raw)
    if kind == "Boolean":
        return boolean_text(raw)
    if kind == "Error":
        return None
    return raw


# ── 解析 ─────────────────────────────────────────────


@dataclass
class Piece:
    """一個暫存檔（NDJSON，一列一行 ``{"n": 列號, "c": [A, B, …]}``）。"""

    path: str
    relative: bool
    """列號是「這段裡的第幾列」（主程序要加上前一段的結尾）。"""
    rows: int
    width: int


@dataclass
class SheetResult:
    """一個工作表（或一段）解析的結果。

    ``relative`` 模式（平行解析的一段）時，第一個有 ``ss:Index`` 的列之前，列號是這段裡的第幾列：
    ``rel_rows`` 是那之前有幾列，``first_abs`` 是那一列的列號（沒有時是 None，整段都是相對的）。
    ``end``、``last_data`` 是最後一列、最後一個有值的列的列號（``first_abs`` 是 None 時是相對的；
    ``last_relative`` 說 ``last_data`` 是不是相對的）。
    """

    name: str
    pieces: list[Piece] = field(default_factory=list)
    rel_rows: int = 0
    first_abs: int | None = None
    end: int = 0
    last_data: int = 0
    last_relative: bool = False
    width: int = 0


class _Writer:
    """一個工作表的暫存檔：寫滿 ``ROTATE_ROWS`` 列、或從相對列號換成絕對列號時換下一個檔。"""

    def __init__(self, prefix: str | None, on_piece: Callable[[Piece], None] | None) -> None:
        self.prefix = prefix
        self.on_piece = on_piece
        self.pieces: list[Piece] = []
        self.handle = None
        self.current: Piece | None = None
        self.relative = False
        self.count = 0

    def start(self, relative: bool) -> None:
        self.close()
        self.relative = relative

    def write(self, line: int, values: list[str | None]) -> None:
        if self.prefix is None:  # 只看欄數、不寫檔（peek）
            return
        if self.current is None:
            path = f"{self.prefix}-{self.count:05d}.ndjson"
            self.count += 1
            self.current = Piece(path, self.relative, 0, 0)  # 檔案在換檔時（close）才關
            self.handle = open(path, "w", encoding="utf-8")  # noqa: SIM115
        self.handle.write(json.dumps({"n": line, "c": values}, ensure_ascii=False) + "\n")  # type: ignore[union-attr]
        self.current.rows += 1
        self.current.width = max(self.current.width, len(values))
        if self.current.rows >= ROTATE_ROWS:
            self.close()

    def abort(self) -> None:
        """出錯時：關掉寫到一半的檔，不交給主程序。"""
        if self.handle is not None:
            self.handle.close()
        self.current = self.handle = None

    def close(self) -> None:
        if self.current is None:
            return
        self.handle.close()  # type: ignore[union-attr]
        piece, self.current, self.handle = self.current, None, None
        self.pieces.append(piece)
        if self.on_piece is not None:
            self.on_piece(piece)


_WORKBOOK, _WORKSHEET, _TABLE, _ROW, _CELL, _DATA, _COMMENT = (
    f"{NS} {local}"
    for local in ("Workbook", "Worksheet", "Table", "Row", "Cell", "Data", "Comment")
)
"""expat 交來的元素名稱（命名空間＋空白＋名稱）：直接比對字串，不用每次拆開（解析速度主要花在這些 callback）。"""
_INDEX, _MERGE_ACROSS, _TYPE, _NAME = (
    f"{NS} {local}" for local in ("Index", "MergeAcross", "Type", "Name")
)


def _attr(attrs: dict[str, str], full: str, local: str) -> str | None:
    """屬性：``ss:Index`` 或沒有前綴的 ``Index``（有些系統這樣寫）。"""
    value = attrs.get(full)
    return attrs.get(local) if value is None else value


class _Parser:
    """expat 的 callback：一列一列交給 ``_Writer``。

    ``relative`` 時（平行解析的一段）第一個 ``ss:Index`` 之前的列號是相對的。
    """

    def __init__(
        self,
        name: str,
        prefix: str | None,
        *,
        relative: bool = False,
        on_piece: Callable[[Piece], None] | None = None,
    ) -> None:
        self.name = name
        self.prefix = prefix
        self.relative = relative
        self.on_piece = on_piece
        self.sheets: list[SheetResult] = []
        self.root_checked = False
        self.saw_markup = False
        """看到註解、CDATA 或處理指令（平行解析時改成整份重讀：位元組的掃描可能被它們騙）。"""
        self.sheet: SheetResult | None = None
        self.writer: _Writer | None = None
        self.in_table = False
        self.absolute = not relative
        self.line = 0
        self.values: list[str | None] | None = None
        self.has_data = False
        self.next_col = 0
        self.cell = -1
        self.comment = 0
        self.data_kind: str | None = None
        self.text: list[str] | None = None
        self.expat: expat.XMLParserType | None = None

    def root(self, name: str, attrs: dict[str, str]) -> None:
        """第一個元素：一定要是 XML 試算表的 Workbook。之後改用 ``start``。"""
        self.root_checked = True
        if name != _WORKBOOK:
            raise XmlSheetError(
                t(
                    f"「{self.name}」是 XML，但不是 Excel 的 XML 試算表",
                    f'"{self.name}" is XML, but not an Excel XML Spreadsheet',
                )
            )
        self.expat.StartElementHandler = self.start

    # 元素開始、結束（依出現的次數排：格、資料最多）
    def start(self, name: str, attrs: dict[str, str]) -> None:
        if name == _CELL:
            if self.values is None or self.comment:
                return
            col = self.next_col
            across = 0
            if attrs:
                raw = _attr(attrs, _INDEX, "Index")
                if raw is not None:
                    col = self._index(raw, "Cell") - 1
                    if col < self.next_col or col >= MAX_COLUMNS:
                        raise XmlSheetError(
                            t(
                                f"「{self.name}」第 {self.line} 列的格位置不正確（ss:Index {raw}）",
                                f'"{self.name}": invalid cell position in row {self.line} '
                                f"(ss:Index {raw})",
                            )
                        )
                merge = _attr(attrs, _MERGE_ACROSS, "MergeAcross")
                if merge:
                    try:
                        across = max(int(merge), 0)
                    except ValueError:
                        across = 0
            self.cell = col
            self.next_col = col + 1 + across
        elif name == _DATA:
            if self.cell >= 0 and not self.comment:
                self.data_kind = _attr(attrs, _TYPE, "Type")
                self.text = []
        elif name == _ROW:
            if self.in_table and not self.comment:
                self._start_row(attrs)
        elif name == _COMMENT:
            self.comment += 1
        elif self.comment:
            return
        elif name == _WORKSHEET:
            self._start_sheet(_attr(attrs, _NAME, "Name") or "")
        elif name == _TABLE and self.sheet is not None:
            self.in_table = True

    def end(self, name: str) -> None:
        if name == _DATA:
            if self.text is not None:
                self._end_data()
        elif name == _CELL:
            self.cell = -1
        elif name == _ROW:
            if self.values is not None:
                self._end_row()
        elif name == _COMMENT:
            self.comment -= 1
        elif self.comment:
            return
        elif name == _TABLE:
            self.in_table = False
        elif name == _WORKSHEET and self.sheet is not None:
            self._end_sheet()

    def chars(self, data: str) -> None:
        if self.text is not None:
            self.text.append(data)

    def markup(self, *_: object) -> None:
        self.saw_markup = True

    # 工作表、列、格
    def _start_sheet(self, sheet_name: str) -> None:
        self.sheet = SheetResult(sheet_name)
        prefix = None if self.prefix is None else f"{self.prefix}-{len(self.sheets):03d}"
        self.writer = _Writer(prefix, self.on_piece)
        self.writer.start(relative=self.relative)
        self.absolute = not self.relative
        self.line = 0

    def _end_sheet(self) -> None:
        sheet, writer = self.sheet, self.writer
        assert sheet is not None and writer is not None
        writer.close()
        sheet.pieces = writer.pieces
        sheet.end = self.line
        if self.relative and not self.absolute:
            sheet.rel_rows = self.line
        self.sheets.append(sheet)
        self.sheet = self.writer = None
        self.in_table = False

    def _index(self, raw: str, what: str) -> int:
        try:
            value = int(raw)
        except ValueError:
            value = 0
        if value < 1:
            raise XmlSheetError(
                t(
                    f"「{self.name}」的 {what} 有不正確的 ss:Index（{raw!r}）",
                    f'"{self.name}": {what} has an invalid ss:Index ({raw!r})',
                )
            )
        return value

    def _start_row(self, attrs: dict[str, str]) -> None:
        raw = _attr(attrs, _INDEX, "Index") if attrs else None
        if raw is None:
            self.line += 1
        else:
            index = self._index(raw, "Row")
            writer, sheet = self.writer, self.sheet
            assert writer is not None and sheet is not None
            if not self.absolute:  # 平行解析的一段：第一個 ss:Index，之後的列號都是絕對的
                sheet.rel_rows = self.line
                sheet.first_abs = index
                writer.start(relative=False)
                self.absolute = True
            else:
                if index <= self.line or index - self.line > MAX_GAP:
                    raise XmlSheetError(
                        t(
                            f"「{self.name}」第 {self.line} 列之後的 ss:Index 是 {index}（要比前一列大）",
                            f'"{self.name}": the ss:Index after row {self.line} is {index} '
                            "(it must be larger than the previous row)",
                        )
                    )
                for blank in range(
                    self.line + 1, index
                ):  # 跳過的列是空白列（列號才會和 Excel 一樣）
                    writer.write(blank, [])
            self.line = index
        self.values = []
        self.has_data = False
        self.next_col = 0

    def _end_data(self) -> None:
        values, cell, text = self.values, self.cell, self.text
        assert values is not None and text is not None
        raw = text[0] if len(text) == 1 else "".join(text)
        kind = self.data_kind
        if kind == "String":
            value: str | None = raw
        elif kind == "Number" and _PLAIN_NUMBER.fullmatch(raw) and raw != "-0":
            value = raw
        else:
            value = cell_value(kind, raw)
        if cell == len(values):
            values.append(value)
        else:
            if cell > len(values):
                values.extend([None] * (cell - len(values)))
                values.append(value)
            else:
                values[cell] = value
        self.has_data = True
        self.text = None

    def _end_row(self) -> None:
        sheet, writer, values = self.sheet, self.writer, self.values
        assert sheet is not None and writer is not None and values is not None
        writer.write(self.line, values)
        if self.has_data:
            sheet.last_data = self.line
            sheet.last_relative = not self.absolute
            sheet.width = max(sheet.width, len(values))
        self.values = None


def _refuse_doctype(name: str) -> Callable[..., None]:
    def handler(*_: object) -> None:
        raise XmlSheetError(
            t(
                f"「{name}」有 DOCTYPE 或實體宣告，為了安全不讀（Excel 的 XML 試算表不會有）",
                f'"{name}" has a DOCTYPE or entity declaration; not read for safety '
                "(Excel XML Spreadsheets don't have them)",
            )
        )

    return handler


def _new_expat(parser: _Parser, name: str) -> expat.XMLParserType:
    p = expat.ParserCreate(namespace_separator=" ")
    p.buffer_text = True
    p.buffer_size = 1 << 16
    p.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    refuse = _refuse_doctype(name)
    p.StartDoctypeDeclHandler = refuse
    p.EntityDeclHandler = refuse
    parser.expat = p
    p.StartElementHandler = parser.root
    p.EndElementHandler = parser.end
    p.CharacterDataHandler = parser.chars
    p.CommentHandler = parser.markup
    p.StartCdataSectionHandler = parser.markup
    p.ProcessingInstructionHandler = parser.markup
    return p


def _release(parser: _Parser) -> None:
    """解析完拆掉 ``_Parser`` ↔ expat 的循環參照（expat 的 handler 是 ``_Parser`` 的方法）。

    不拆的話要等完整的垃圾回收才放掉，每個 expat 解析器留著約 2 MB 的緩衝區：工作程序每解析一段就多一個，
    記憶體跟著段數一直往上（2.5 GB 的檔，8 個工作程序合計多約 170 MB）。"""
    parser.expat = None


def _syntax_error(name: str, err: expat.ExpatError) -> XmlSheetError:
    reason = expat.ErrorString(err.code) if err.code is not None else str(err)
    return XmlSheetError(
        t(
            f"「{name}」的 XML 格式有誤（第 {err.lineno} 行第 {err.offset + 1} 個字）：{reason}",
            f'"{name}": malformed XML (line {err.lineno}, column {err.offset + 1}): {reason}',
        )
    )


def parse_document(
    path: Path,
    name: str,
    prefix: str | None,
    *,
    on_piece: Callable[[Piece], None] | None = None,
    progress: Callable[[int], None] | None = None,
    limit: int | None = None,
) -> list[SheetResult]:
    """從頭到尾解析整份檔（列號都是絕對的）。``prefix`` 是 None 時不寫暫存檔（只看工作表與欄數）。

    ``limit`` 讀到這麼多 bytes 就停（peek：只讀開頭；最後一個沒讀完的工作表也放進結果）。
    """
    parser = _Parser(name, prefix, on_piece=on_piece)
    p = _new_expat(parser, name)
    done = 0
    try:
        with path.open("rb") as f:
            while chunk := f.read(CHUNK):
                p.Parse(chunk, False)
                done += len(chunk)
                if progress is not None:
                    progress(done)
                if limit is not None and done >= limit:
                    if parser.sheet is not None:
                        parser._end_sheet()
                    return parser.sheets
            p.Parse(b"", True)
    except XmlSheetError:
        if parser.writer is not None:
            parser.writer.abort()
        raise
    except (expat.ExpatError, ValueError) as err:
        if parser.writer is not None:
            parser.writer.abort()
        unknown = expat.errors.codes[expat.errors.XML_ERROR_UNKNOWN_ENCODING]
        if not isinstance(err, expat.ExpatError) or err.code == unknown:  # Big5 等：expat 不支援
            raise XmlSheetError(
                t(
                    f"「{name}」宣告的編碼不支援（XML 試算表只支援 UTF-8、UTF-16）",
                    f'"{name}": unsupported encoding (XML Spreadsheets must be UTF-8 or UTF-16)',
                )
            ) from None
        raise _syntax_error(name, err) from None
    except BaseException:
        if parser.writer is not None:
            parser.writer.abort()
        raise
    finally:
        _release(parser)
    if not parser.root_checked:
        raise XmlSheetError(t(f"「{name}」是空的 XML", f'"{name}" is an empty XML file'))
    return parser.sheets


SegmentJob = tuple[str, int, int, bytes, bytes, str | None]
"""一段：（檔案, 開始, 結束, 包在前面的標籤, 包在後面的標籤, 暫存檔的前綴）。"""


def parse_segment(job: SegmentJob) -> SheetResult | str:
    """工作程序執行的部分：解析一段（幾個完整的列），寫成暫存檔。失敗時回傳錯誤訊息（主程序改成整份重讀）。"""
    path, start, end, head, tail, prefix = job
    parser = _Parser(Path(path).name, prefix, relative=True)
    p = _new_expat(parser, Path(path).name)
    try:
        p.Parse(head, False)
        with open(path, "rb") as f:
            f.seek(start)
            left = end - start
            while left > 0 and (chunk := f.read(min(CHUNK, left))):
                p.Parse(chunk, False)
                left -= len(chunk)
        p.Parse(tail, True)
    except (expat.ExpatError, XmlSheetError) as err:
        if parser.writer is not None:
            parser.writer.abort()
        return str(err)
    finally:
        _release(parser)
    if parser.saw_markup:
        return "comment, CDATA or processing instruction in the table"
    if len(parser.sheets) != 1:
        return "segment did not contain exactly one sheet"
    return parser.sheets[0]


# ── 不解析、直接看位元組：工作表在哪裡（切段、工作表清單） ─────────────────


@dataclass
class SheetSpan:
    name: str
    worksheet_tag: bytes
    worksheet_q: bytes
    """``Worksheet`` 的寫法（含前綴，例如 ``ss:Worksheet``）：包段的結尾標籤用。"""
    table_tag: bytes = b""
    table_q: bytes = b""
    body_start: int = -1
    """``<Table>`` 標籤之後的位置；-1 是沒有表格（或 ``<Table/>``）。"""
    body_end: int = -1


@dataclass
class Structure:
    sha256: str
    size: int
    simple: bool
    """可以直接看位元組切段：UTF-8、沒有註解／CDATA／處理指令／DOCTYPE、找得到工作簿的標籤。"""
    workbook_tag: bytes = b""
    workbook_q: bytes = b""
    sheets: list[SheetSpan] = field(default_factory=list)

    def head(self, span: SheetSpan) -> bytes:
        """包一段的開頭：XML 宣告＋工作簿、工作表、表格的開始標籤（命名空間的宣告都在這些標籤上）。"""
        return (
            b'<?xml version="1.0" encoding="utf-8"?>'
            + self.workbook_tag
            + span.worksheet_tag
            + span.table_tag
        )

    def tail(self, span: SheetSpan) -> bytes:
        return b"</" + span.table_q + b"></" + span.worksheet_q + b"></" + self.workbook_q + b">"


_TAG = re.compile(rb"<(/?)((?:[A-Za-z_][\w.\-]*:)?)(Workbook|Worksheet|Table)(?=[\s/>])[^>]*>")
_ATTR = re.compile(rb"([A-Za-z_][\w.\-:]*)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')")
_XML_DECL = re.compile(rb"^\s*<\?xml[^>]*?encoding\s*=\s*[\"']([^\"']+)[\"']")
_ALLOWED_PI = (b"<?xml", b"<?mso-application")
SCAN_CHUNK = 8 << 20
TABLE_WINDOW = 1 << 20
"""``<Table>`` 要在 ``<Worksheet>`` 之後、``</Table>`` 要在 ``</Worksheet>`` 之前這麼近的地方（中間只有
``<Names>``、``<WorksheetOptions>`` 這類小元素）；找不到就整份解析。"""
OUTSIDE_LIMIT = 64 << 20
"""表格以外的部分（樣式、工作表的設定）比這個大時不切段（不正常的檔，整份解析）。"""
_ENTITY = re.compile(r"&(#x[0-9A-Fa-f]+|#\d+|amp|lt|gt|quot|apos);")
_NAMED = {"amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'"}


def unescape(text: str) -> str:
    def one(match: re.Match[str]) -> str:
        ref = match.group(1)
        if ref.startswith("#x"):
            return chr(int(ref[2:], 16))
        if ref.startswith("#"):
            return chr(int(ref[1:]))
        return _NAMED[ref]

    return _ENTITY.sub(one, text)


def _attrs(tag: bytes) -> dict[bytes, str]:
    out = {}
    for match in _ATTR.finditer(tag):
        raw = match.group(2) if match.group(2) is not None else match.group(3)
        out[match.group(1)] = unescape(raw.decode("utf-8", errors="replace"))
    return out


@dataclass
class _Tag:
    position: int
    closing: bool
    prefix: bytes
    local: bytes
    raw: bytes


def _worksheet_tags(path: Path, digest: Any, progress: Callable[[int], None] | None) -> list[_Tag]:
    """從頭到尾讀一次（同時算 SHA-256），找出所有的 ``<Worksheet …>``、``</Worksheet>``（含前綴）。"""
    tags: list[_Tag] = []
    carry, base, done = b"", 0, 0
    with path.open("rb") as f:
        while True:
            chunk = f.read(SCAN_CHUNK)
            digest.update(chunk)
            done += len(chunk)
            if progress is not None and chunk:
                progress(done)
            buffer = carry + chunk
            last = not chunk
            keep = len(buffer) if last else max(len(buffer) - 4096, 0)
            safe = keep
            i = buffer.find(b"Worksheet")
            while i != -1:
                lt = buffer.rfind(b"<", max(i - 64, 0), i)
                if lt != -1:
                    if lt >= keep:
                        safe = min(safe, lt)
                        break
                    match = _TAG.match(buffer, lt)
                    if match is None and buffer.find(b">", lt) == -1:
                        safe = min(safe, lt)
                        break
                    if match is not None and match.group(3) == b"Worksheet":
                        tags.append(
                            _Tag(
                                base + lt,
                                bool(match.group(1)),
                                match.group(2),
                                match.group(3),
                                match.group(0),
                            )
                        )
                i = buffer.find(b"Worksheet", i + 9)
            if last:
                break
            carry, base = buffer[safe:], base + safe
    return tags


def _first_tag(
    f: Any, start: int, end: int, local: bytes, closing: bool, last: bool
) -> _Tag | None:
    """``start``～``end`` 之間第一個（``last`` 時最後一個）``local`` 標籤。"""
    f.seek(start)
    window = f.read(end - start)
    matches = [
        m for m in _TAG.finditer(window) if m.group(3) == local and bool(m.group(1)) == closing
    ]
    if not matches:
        return None
    m = matches[-1] if last else matches[0]
    return _Tag(start + m.start(), closing, m.group(2), m.group(3), m.group(0))


def _has_markup(data: bytes) -> bool:
    """有註解、CDATA、DOCTYPE、實體宣告（``<!``），或 ``<?xml``、``<?mso-application`` 以外的處理指令。"""
    if b"<!" in data:
        return True
    i = data.find(b"<?")
    while i != -1:
        if not data.startswith(_ALLOWED_PI, i):
            return True
        i = data.find(b"<?", i + 2)
    return False


def structure(path: Path, progress: Callable[[int], None] | None = None) -> Structure:
    """從頭到尾看一次位元組（同時算 SHA-256）：每個工作表的名稱、表格的位置。不解析格子，很快。

    文字裡的 ``<`` 一定寫成 ``&lt;``，所以 ``<Worksheet``、``<Table``、``</Table>`` 只會是標籤。
    表格以外的地方（開頭、工作表之間）有註解、CDATA、DOCTYPE、``<?xml`` 之外的處理指令，或不是 UTF-8 時
    ``simple`` 是 False（改成整份解析）；表格裡面的由解析每一段的工作程序檢查（``_Parser.saw_markup``）。
    """
    digest = hashlib.sha256()
    size = path.stat().st_size
    with path.open("rb") as f:
        head = f.read(SCAN_CHUNK)
    simple = not head.startswith((b"\xff\xfe", b"\xfe\xff"))
    start = 3 if head.startswith(b"\xef\xbb\xbf") else 0
    declared = _XML_DECL.match(head, start)
    if declared and declared.group(1).lower() not in (b"utf-8", b"utf8"):
        simple = False
    workbook = next(
        (m for m in _TAG.finditer(head) if m.group(3) == b"Workbook" and not m.group(1)), None
    )
    tags = _worksheet_tags(path, digest, progress)
    found = Structure(digest.hexdigest(), size, simple)
    if workbook is None or not simple:
        found.simple = False
        return found
    found.workbook_tag, found.workbook_q = workbook.group(0), workbook.group(2) + b"Workbook"
    prefixes = set()
    for key, value in _attrs(workbook.group(0)).items():
        if value == NS and key == b"xmlns":
            prefixes.add(b"")
        elif value == NS and key.startswith(b"xmlns:"):
            prefixes.add(key[6:] + b":")
    tags = [tag for tag in tags if tag.prefix in prefixes]
    outside: list[tuple[int, int]] = []  # 表格以外的範圍（要檢查有沒有註解等）
    previous = 0
    with path.open("rb") as f:
        i = 0
        while i < len(tags):
            tag = tags[i]
            if tag.closing:
                found.simple = False
                break
            span = SheetSpan(
                next(
                    (v for k, v in _attrs(tag.raw).items() if k.rsplit(b":", 1)[-1] == b"Name"), ""
                ),
                tag.raw,
                tag.prefix + b"Worksheet",
            )
            found.sheets.append(span)
            if tag.raw.endswith(b"/>"):
                i += 1
                continue
            if i + 1 >= len(tags) or not tags[i + 1].closing:
                found.simple = False
                break
            close = tags[i + 1]
            after = tag.position + len(tag.raw)
            table = _first_tag(
                f, after, min(close.position, after + TABLE_WINDOW), b"Table", False, False
            )
            if table is not None and not table.raw.endswith(b"/>"):
                end = _first_tag(
                    f,
                    max(table.position, close.position - TABLE_WINDOW),
                    close.position,
                    b"Table",
                    True,
                    True,
                )
                if end is None:
                    found.simple = False
                    break
                span.table_tag, span.table_q = table.raw, table.prefix + b"Table"
                span.body_start, span.body_end = table.position + len(table.raw), end.position
                outside.append((previous, span.body_start))
                previous = span.body_end
            i += 2
        outside.append((previous, size))
        if found.simple:
            for begin, finish in outside:
                if finish - begin > OUTSIDE_LIMIT:
                    found.simple = False
                    break
                f.seek(begin)
                if _has_markup(f.read(finish - begin)):
                    found.simple = False
                    break
    return found


def row_closing(span: SheetSpan) -> bytes:
    """這個表格的列的結尾標籤（和 ``Table`` 用一樣的前綴）。"""
    return b"</" + span.table_q[: -len(b"Table")] + b"Row>"


WINDOW = 1 << 20


def cuts(path: Path, span: SheetSpan, step: int, most: int | None = None) -> list[int]:
    """把一個表格切成大約 ``step`` bytes 的段，每段都在 ``</Row>`` 後面結束（找不到就不切）。

    ``most`` 是最多切幾刀（peek 只要第一段）：切到了就不再往下找，最後一個位置是那一刀。
    """
    closing = row_closing(span)
    out = [span.body_start]
    position = span.body_start
    with path.open("rb") as f:
        while span.body_end - position > step:
            if most is not None and len(out) > most:
                return out
            probe = position + step
            found = -1
            while probe < span.body_end:
                f.seek(probe)
                window = f.read(min(WINDOW + len(closing), span.body_end - probe))
                i = window.find(closing)
                if i != -1:
                    found = probe + i + len(closing)
                    break
                probe += WINDOW
            if found == -1 or found >= span.body_end:
                break
            out.append(found)
            position = found
    out.append(span.body_end)
    return out


_structures: dict[tuple[str, int, int], Structure] = {}
_names: dict[tuple[str, int, int], list[str]] = {}


def _key(path: Path) -> tuple[str, int, int]:
    st = path.stat()
    return (str(path.resolve()), st.st_size, st.st_mtime_ns)


def cached_structure(path: Path, progress: Callable[[int], None] | None = None) -> Structure:
    """``structure`` 的結果依（路徑、大小、修改時間）留著：工作表選單、peek、讀檔共用，不用每次重看。"""
    key = _key(path)
    if key not in _structures:
        if len(_structures) >= 8:
            _structures.clear()
        _structures[key] = structure(path, progress)
    return _structures[key]


def sheet_names(path: Path) -> list[str]:
    """工作表的名稱（依檔案裡的順序）。一般的檔直接看位元組；有註解等寫法時整份解析（不寫暫存）。"""
    key = _key(path)
    if key not in _names:
        found = cached_structure(path)
        if found.simple:
            names = [span.name for span in found.sheets]
        else:
            names = [sheet.name for sheet in parse_document(path, path.name, None)]
        _names[key] = names
    return _names[key]


def known_sheet_names(path: Path) -> list[str] | None:
    """掃描過的檔的工作表名稱；還沒掃描過（或檔案換了）時回傳 None，不掃描（開啟 Recipe 時畫面要馬上出來）。"""
    key = _key(path)
    if key in _names:
        return _names[key]
    found = _structures.get(key)
    if found is not None and found.simple:
        return sheet_names(path)
    return None


PEEK_BYTES = 4 << 20
"""peek 只解析每個工作表開頭的這麼多 bytes 來看有幾欄（檢查欄位引用用）。"""


def peek_width(path: Path, sheets: list[str]) -> int:
    """這幾個工作表開頭的列最多有幾欄（不讀整張表）。"""
    found = cached_structure(path)
    widths = [0]
    if found.simple:
        for span in found.sheets:
            if span.name not in sheets or span.body_start < 0:
                continue
            end = cuts(path, span, PEEK_BYTES, most=1)[-1]
            job = (str(path), span.body_start, end, found.head(span), found.tail(span), None)
            result = parse_segment(job)
            if isinstance(result, SheetResult):
                widths.append(result.width)
    else:
        for sheet in parse_document(path, path.name, None, limit=PEEK_BYTES):
            if sheet.name in sheets:
                widths.append(sheet.width)
    return max(widths)
