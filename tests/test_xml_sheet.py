"""讀 XML 試算表（docs/xml-spreadsheet-plan.md）：放在「Excel 工作表」裡，看內容判斷、串流解析成暫存的 Parquet。

讀出來的欄位和讀 xlsx 一樣（__line_no 是 Excel 的列號、A、B、C…、全部是文字）。
"""

import shutil
from datetime import date, datetime
from pathlib import Path

import polars as pl
import pytest

from tablade.engine.run import execute
from tablade.fixtures import (
    RawCell,
    excel_export,
    write_excel_export,
    write_large_xml_spreadsheet,
    write_xlsx,
    write_xml_export,
    write_xml_spreadsheet,
)
from tablade.ingest import excel, sources, xml_sheet
from tablade.ingest.sources import InputError, peek_columns, scan_parts
from tablade.recipe.schema import parse_recipe
from tablade.session import Session

DATA = {
    "明細": [
        None,  # 最上面的空白列也保留
        ["門市銷售（假資料）"],
        [date(2026, 1, 5), "北區門市", 1234.5, 3, "0012"],
        None,
        None,
        ["", "  前後空白 ", 1.0, None, "第一行\n第二行"],
        [None, None, None, "D7"],
        None,  # 最後的空白列不算（和讀 xlsx 一樣）
    ],
    "說明": [["這是假資料"]],
}


def read(path: Path, sheet: str = "") -> pl.DataFrame:
    parts, _ = scan_parts([path.name], "excel", "auto", path.parent, sheet=sheet)
    return pl.concat([lf for _, lf in parts]).collect()


@pytest.fixture(autouse=True)
def fresh_staging():
    yield
    sources.clear_staging()


# ── 值 ─────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1234.5", "1234.5"),
        ("1234.50", "1234.5"),
        ("1", "1"),
        ("-3", "-3"),
        ("+5", "5"),
        ("-0", "0"),
        ("-0.0", "0"),
        ("007", "7"),
        ("1E-7", "0.0000001"),
        ("1.5E3", "1500"),
        ("0.33333333333333298", "0.33333333333333298"),  # 照原文，不改成 15 位
        ("1234567890123456789", "1234567890123456789"),  # 很長的編號不經過浮點數
        ("1E+999999", "1E+999999"),  # 太大的不展開
        ("", ""),
        ("abc", "abc"),
    ],
)
def test_number_text(raw, expected):
    assert xml_sheet.number_text(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-05-01T00:00:00.000", "2026-05-01"),
        ("2026-05-01T00:00:00", "2026-05-01"),
        ("2026-05-01T13:45:00.000", "2026-05-01 13:45:00"),
        ("2026-05-01T00:00:00.500", "2026-05-01 00:00:00.500"),
        ("2026-05-01T00:00:45.1234", "2026-05-01 00:00:45.123"),
        ("1899-12-31T13:45:00.000", "1899-12-31 13:45:00"),
        ("不是日期", "不是日期"),
    ],
)
def test_datetime_text(raw, expected):
    assert xml_sheet.datetime_text(raw) == expected


def test_cell_types(tmp_path):
    path = write_xml_spreadsheet(
        tmp_path / "t.xls",
        {
            "S": [
                [True, False, RawCell("Error", "#DIV/0!"), RawCell("Boolean", "1")],
                [datetime(2026, 5, 1, 13, 45), datetime(2026, 5, 1, 0, 0, 0, 500_000)],
                [RawCell("String", "<b>&amp;</b>"), RawCell("Number", "1E-7")],
            ]
        },
    )
    frame = read(path)
    assert frame.row(0)[2:] == ("true", "false", None, "true")
    assert frame.row(1)[2:4] == ("2026-05-01 13:45:00", "2026-05-01 00:00:00.500")
    assert frame.row(2)[2:4] == ("<b>&amp;</b>", "0.0000001")


def test_rich_text_and_comments_are_read_as_plain_text(tmp_path):
    ns = xml_sheet.NS
    (tmp_path / "r.xml").write_text(
        f'<?xml version="1.0"?><Workbook xmlns="{ns}" xmlns:ss="{ns}">'
        '<Worksheet ss:Name="S"><Table><Row>'
        '<Cell><ss:Data ss:Type="String" xmlns="http://www.w3.org/TR/REC-html40">'
        "<B>粗</B>體</ss:Data><Comment><ss:Data>註解不讀</ss:Data></Comment></Cell>"
        '<Cell ss:Formula="=1+1"><Data ss:Type="Number">2</Data></Cell>'
        '<Cell Index="4"><Data Type="String">沒有前綴的屬性</Data></Cell>'
        "</Row></Table></Worksheet></Workbook>",
        encoding="utf-8",
    )
    assert read(tmp_path / "r.xml").row(0)[2:] == ("粗體", "2", None, "沒有前綴的屬性")


# ── 和讀 xlsx 一樣 ─────────────────────────────────────────────


@pytest.mark.parametrize("sheet", ["", "明細", "說明", "*"])
@pytest.mark.parametrize(
    "options",
    [{}, {"indexes": True}, {"prefix": True}, {"excel_numbers": True}, {"comment": True}],
)
def test_same_as_xlsx(tmp_path, sheet, options):
    xlsx = read(write_xlsx(tmp_path / "a.xlsx", DATA), sheet)
    xml = read(write_xml_spreadsheet(tmp_path / "a.xls", DATA, **options), sheet)
    assert xml.with_columns(pl.lit("a.xlsx").alias("__source_file")).equals(xlsx)
    assert xml.height == (7 if sheet in ("", "明細") else 1 if sheet == "說明" else 8)


def test_merged_cells_keep_the_value_in_the_top_left(tmp_path):
    rows = [["左上", None, None, "D1"], [None, None, None, "D2"], ["A3", "B3"]]
    merges = {("S", 0, 0): (2, 1)}  # A1:C2
    path = write_xml_spreadsheet(tmp_path / "m.xls", {"S": rows}, merges=merges)
    frame = read(path)
    assert frame.rows() == [
        ("m.xls", 1, "左上", None, None, "D1"),
        ("m.xls", 2, None, None, None, "D2"),
        ("m.xls", 3, "A3", "B3", None, None),
    ]


def test_leading_empty_columns_keep_excel_letters(tmp_path):
    # 讀 xlsx 時 A 欄全空會整個往左移（fastexcel 的行為，另外處理）；XML 試算表照 Excel 的欄名
    path = write_xml_spreadsheet(tmp_path / "e.xls", {"S": [[None, None, "C1"]]}, indexes=True)
    assert read(path).rows() == [("e.xls", 1, None, None, "C1")]


def test_excel_recipe_reads_xml_exports_like_xlsx(tmp_path):
    write_excel_export(tmp_path / "明細_01.xlsx", n=20, seed=1)
    write_xml_export(tmp_path / "明細_02.xls", n=5, seed=2, indexes=True)
    recipe = {
        "tablade_recipe": "1.0",
        "stages": [
            {
                "name": "預設階段",
                "input": {"files": ["明細_*"], "reader": "excel", "sheet": "明細"},
                "steps": [
                    {"id": "s1", "type": "remove_top_rows", "n": 3},
                    {
                        "id": "s2",
                        "type": "promote_headers",
                        "names": ["日期", "門市", "品號", "品名", "數量", "金額"],
                    },
                ],
                "output_format": "parquet",
            }
        ],
        "output": {},
    }
    for mode in ("eager", "stream"):
        out = tmp_path / f"{mode}.parquet"
        _, report = execute(parse_recipe(recipe), tmp_path, output=out, mode=mode)
        result = pl.read_parquet(out).drop("__source_file", "__line_no", strict=False)
        assert result.to_dicts() == excel_export(20, 1)[1] + excel_export(5, 2)[1]
        assert [f.encoding for f in report.inputs] == ["excel", "excel-xml"]
        assert report.inputs[1].rows == 9


# ── 看內容判斷 ─────────────────────────────────────────────


def test_file_kind(tmp_path):
    def kind(name: str, data: bytes) -> str:
        (tmp_path / name).write_bytes(data)
        return excel.file_kind(tmp_path / name)

    xml = write_xml_spreadsheet(tmp_path / "x.xml", {"S": [["a"]]}).read_bytes()
    assert kind("a.xls", xml) == excel.XML_SHEET
    assert kind("b.xls", b"\xef\xbb\xbf" + xml) == excel.XML_SHEET
    assert kind("c.xls", xml.decode().encode("utf-16")) == excel.XML_SHEET
    no_decl = xml.split(b"?>", 2)[2].lstrip()  # 沒有 <?xml、<?mso-application 也認得
    assert kind("d.xls", no_decl) == excel.XML_SHEET
    assert kind("e.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(100)) == excel.OLE
    assert kind("f.xls", write_xlsx(tmp_path / "f.xlsx", {"S": [["a"]]}).read_bytes()) == excel.ZIP
    assert kind("g.xls", b"<html><body><table><tr><td>1</td></tr></table>") == excel.HTML
    assert kind("h.xls", b"MIME-Version: 1.0\r\n") == excel.HTML
    assert kind("i.xls", "日期,金額\n2026/01/05,100\n".encode("cp950")) == excel.TEXT
    assert kind("j.xml", b'<?xml version="1.0"?><root/>') == excel.XML
    assert kind("k.xls", b"") == excel.EMPTY
    assert kind("l.xls", bytes(range(256))) == excel.UNKNOWN


def test_extension_does_not_decide_how_to_read(tmp_path):
    xlsx = write_xlsx(tmp_path / "a.xlsx", DATA)
    shutil.copy(xlsx, tmp_path / "其實是xlsx.xls")
    write_xml_spreadsheet(tmp_path / "其實是xml.xlsx", DATA)
    expected = read(xlsx).drop("__source_file")
    assert read(tmp_path / "其實是xlsx.xls").drop("__source_file").equals(expected)
    assert read(tmp_path / "其實是xml.xlsx").drop("__source_file").equals(expected)
    assert excel.sheet_names(tmp_path / "其實是xlsx.xls") == ["明細", "說明"]
    # 混在同一份清單：欄位對齊、各自的列號
    parts, files = scan_parts(["*"], "excel", "auto", tmp_path)
    assert [f.encoding for f in files] == ["excel", "excel", "excel-xml"]
    assert all(lf.collect().height == 7 for _, lf in parts)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"<html><table><tr><td>1</td></tr></table></html>", "其實是網頁（HTML）表格"),
        ("日期,金額\n2026/01/05,100\n".encode("cp950"), "其實是文字檔"),
        (b'<?xml version="1.0"?><root/>', "是 XML，但不是 Excel 的 XML 試算表"),
        (b"", "是空的檔"),
        (bytes(range(256)), "不是讀得了的 Excel 檔"),
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(600), "如果檔案有設密碼"),
    ],
)
def test_unreadable_files_say_what_they_are(tmp_path, data, message):
    (tmp_path / "x.xls").write_bytes(data)
    with pytest.raises(InputError, match=message) as err:
        scan_parts(["x.xls"], "excel", "auto", tmp_path)
    assert "Context" not in str(err.value) and str(tmp_path) not in str(err.value)


def test_text_readers_look_at_the_content(tmp_path):
    (tmp_path / "其實是csv.xls").write_bytes("日期,金額\n2026/01/05,100\n".encode("cp950"))
    parts, _ = scan_parts(["其實是csv.xls"], "csv", "auto", tmp_path)
    assert parts[0][1].collect()["金額"].to_list() == ["100"]
    (tmp_path / "一般.xml").write_text("<root>\n<a/>\n</root>\n", encoding="utf-8")
    parts, _ = scan_parts(["一般.xml"], "text_lines", "auto", tmp_path)
    assert parts[0][1].collect()["line"].to_list() == ["<root>", "<a/>", "</root>"]
    write_xml_spreadsheet(tmp_path / "試算表.xml", DATA)
    write_xlsx(tmp_path / "a.xlsx", DATA)
    for name in ("試算表.xml", "a.xlsx"):
        with pytest.raises(InputError, match="是 Excel 檔：讀取方式請選「Excel 工作表」"):
            scan_parts([name], "text_lines", "auto", tmp_path)


# ── 擋下來的 ─────────────────────────────────────────────


def _no_leftovers() -> bool:
    folder = sources.staging_dir()
    return not any(p.name.startswith("xml-") for p in folder.iterdir())


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (
            '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]>'
            f'<Workbook xmlns="{xml_sheet.NS}"/>',
            "DOCTYPE",
        ),
        (
            f'<?xml version="1.0"?><Workbook xmlns="{xml_sheet.NS}"><Worksheet><Table>'
            "<Row><Cell><Data>沒有關</Cell></Row>",
            r"XML 格式有誤（第 1 行",
        ),
        (
            f'<?xml version="1.0" encoding="Big5"?><Workbook xmlns="{xml_sheet.NS}"/>',
            "編碼不支援",
        ),
        (
            f'<?xml version="1.0"?><Workbook xmlns="{xml_sheet.NS}" xmlns:ss="{xml_sheet.NS}">'
            '<Worksheet><Table><Row ss:Index="3"/><Row ss:Index="2"/></Table></Worksheet>'
            "</Workbook>",
            "要比前一列大",
        ),
    ],
)
def test_refused(tmp_path, text, message):
    (tmp_path / "x.xls").write_text(text, encoding="utf-8")
    with pytest.raises(InputError, match=message):
        scan_parts(["x.xls"], "excel", "auto", tmp_path)
    assert _no_leftovers()


def test_missing_sheet(tmp_path):
    write_xml_spreadsheet(tmp_path / "x.xls", DATA)
    # 沒有這張工作表：略過、加一則警告（docs/sheet-select-gb18030-plan.md）
    files = scan_parts(["x.xls"], "excel", "auto", tmp_path, sheet="沒有")[1]
    assert sources.file_warnings(files[0]) == [
        "每個檔都沒有符合「沒有」的工作表，什麼都沒讀到（「x.xls」有：明細、說明）"
    ]


# ── 工作表清單、peek ─────────────────────────────────────────────


def test_sheet_names_and_peek(tmp_path):
    sheets = {"A & B": [["1", "2"]], "<空>": [], "第三": [["1", "2", "3", "4"]]}
    path = write_xml_spreadsheet(tmp_path / "s.xls", sheets)
    assert excel.sheet_names(path) == ["A & B", "<空>", "第三"]
    assert xml_sheet.structure(path).simple
    assert peek_columns(["s.xls"], "excel", "auto", tmp_path, sheet="*") == ["A", "B", "C", "D"]
    assert peek_columns(["s.xls"], "excel", "auto", tmp_path) == ["A", "B"]
    # 表格外有註解（可能騙過位元組的掃描）：改成整份解析，結果一樣
    text = path.read_text(encoding="utf-8").replace(
        "<Styles>", '<!-- <Worksheet ss:Name="假的"> --><Styles>'
    )
    other = tmp_path / "c.xls"
    other.write_text(text, encoding="utf-8")
    assert not xml_sheet.structure(other).simple
    assert excel.sheet_names(other) == ["A & B", "<空>", "第三"]
    assert peek_columns(["c.xls"], "excel", "auto", tmp_path, sheet="第三") == ["A", "B", "C", "D"]


def test_session_shows_xml_spreadsheet(tmp_path):
    write_xml_export(tmp_path / "明細.xls")
    s = Session()
    s.new(tmp_path / "x.recipe.json")
    s.add_files([tmp_path / "明細.xls"])
    s.set_input({"reader": "excel"})
    # 工作表要整份掃描才知道：還沒載入前不列出（畫面不等），載入後才有（docs/open-recipe-plan.md）
    assert s.state()["input"]["sheets"] == [] and s.state()["input"]["sheets_pending"]
    s.load_data()
    assert s.state()["input"]["sheets"] == ["明細", "說明"]
    assert not s.state()["input"]["sheets_pending"]
    state = s.state()["input"]
    assert state["columns"] == ["A", "B", "C", "D", "E", "F"]
    assert [f["encoding"] for f in state["sources"]] == ["excel-xml"]


# ── 平行解析＝整份解析、快取 ─────────────────────────────────────────────


@pytest.fixture(scope="module")
def pool():
    workers = sources.new_pool(2)
    yield workers
    workers.shutdown()


def _frames(prepared: sources.XmlPrepared, name: str) -> list[pl.DataFrame]:
    return [sources._xml_frame(s, name, True).collect() for s in prepared.sheets]


@pytest.mark.parametrize("segment", [300, 4096, 1 << 20])
def test_parallel_equals_single(tmp_path, pool, segment):
    sheets = {
        "一": [[f"r{r}c{c}" if (r + c) % 3 else None for c in range(6)] for r in range(120)],
        "空": [],
        "二": [None, None, ["x", 1, date(2026, 1, 1)], None, ["y\nz"], None],
    }
    for r in (10, 11, 12, 50, 51, 90):  # 中間有空白列（ss:Index 跳過）
        sheets["一"][r] = None
    path = write_xml_spreadsheet(tmp_path / "p.xls", sheets, indexes=True)
    single = sources.prepare_xml_sheet(path, "p.xls")
    expected = _frames(single, "p.xls")
    sources.clear_staging()
    parallel = sources.prepare_xml_sheet(path, "p.xls", pool=pool, segment=segment)
    assert [s.rows for s in parallel.sheets] == [s.rows for s in single.sheets] == [120, 0, 5]
    if segment == 300:
        assert len(parallel.sheets[0].files) > 10  # 真的切成很多段
    assert all(a.equals(b) for a, b in zip(_frames(parallel, "p.xls"), expected, strict=True))


@pytest.mark.parametrize("options", [{"comment": True}, {"prefix": True}])
def test_parallel_with_comments_or_prefixes(tmp_path, pool, options):
    path = write_xml_spreadsheet(tmp_path / "c.xls", DATA, **options)
    xlsx = write_xlsx(tmp_path / "a.xlsx", DATA)
    prepared = sources.prepare_xml_sheet(path, "c.xls", pool=pool, segment=200)
    for sheet in prepared.sheets:
        got = sources._xml_frame(sheet, "a.xlsx", False).collect()
        assert got.equals(read(xlsx, sheet.name))


def test_cache(tmp_path):
    path = write_xml_export(tmp_path / "a.xls")
    first = sources.prepare_xml_sheet(path, "a.xls")
    assert sources.prepare_xml_sheet(path, "a.xls") is first
    shutil.rmtree(first.folder)  # 暫存被清掉：重新解析
    second = sources.prepare_xml_sheet(path, "a.xls")
    assert second is not first and second.sheets[0].files[0].exists()
    write_xml_export(path, n=3)  # 檔案改了：重新解析
    assert sources.prepare_xml_sheet(path, "a.xls").sheets[0].rows == 7


def test_large_file_stream_equals_eager(tmp_path):
    write_large_xml_spreadsheet(tmp_path / "big.xls", rows=3000, seed=3)
    recipe = {
        "tablade_recipe": "1.0",
        "stages": [
            {
                "name": "預設階段",
                "input": {"files": ["big.xls"], "reader": "excel"},
                "steps": [{"id": "s1", "type": "remove_top_rows", "n": 1}],
                "output_format": "parquet",
            }
        ],
        "output": {},
    }
    outs = []
    for mode in ("eager", "stream"):
        out = tmp_path / f"{mode}.parquet"
        execute(parse_recipe(recipe), tmp_path, output=out, mode=mode)
        outs.append(pl.read_parquet(out))
    assert outs[0].equals(outs[1]) and outs[0].height > 3000  # 含空白列


# ── UTF-16、App 實際用的工作程序池 ─────────────────────────────────────────────


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-be"])
def test_utf16_xml_spreadsheet(tmp_path, encoding):
    utf8 = write_xml_spreadsheet(tmp_path / "a.xls", DATA)
    text = utf8.read_text(encoding="utf-8").replace('encoding="UTF-8"', 'encoding="UTF-16"')
    data = text.encode(encoding)
    if encoding == "utf-16-be":
        data = b"\xfe\xff" + data
    (tmp_path / "u.xls").write_bytes(data)
    assert excel.file_kind(tmp_path / "u.xls") == excel.XML_SHEET
    assert not xml_sheet.structure(tmp_path / "u.xls").simple  # 不切段，整份解析
    assert excel.sheet_names(tmp_path / "u.xls") == ["明細", "說明"]
    for sheet in ("", "*"):
        got = read(tmp_path / "u.xls", sheet).drop("__source_file")
        assert got.equals(read(utf8, sheet).drop("__source_file"))


@pytest.fixture
def two_workers(monkeypatch):
    """App 實際用的共用工作程序池（``_get_pool``）：測試結束時關掉，「開不了」的狀態也還原。"""
    monkeypatch.setattr(sources, "_workers", lambda: 2)
    monkeypatch.setattr(sources, "_pool_failed", False)
    yield
    sources._shutdown_pool(wait=True)


def _big(tmp_path: Path) -> Path:
    return write_large_xml_spreadsheet(tmp_path / "big.xls", rows=2000, seed=4)


def test_shared_pool_is_used_for_large_files(tmp_path, two_workers, monkeypatch):
    path = _big(tmp_path)
    single = _frames(sources.prepare_xml_sheet(path, "big.xls"), "big.xls")  # 小於 64 MB：單核心
    assert sources._pool is None
    sources.clear_staging()
    monkeypatch.setattr(sources, "PARALLEL_MIN", 0)
    prepared = sources.prepare_xml_sheet(path, "big.xls", segment=8192)
    assert sources._pool is not None and len(prepared.sheets[0].files) > 10
    assert _frames(prepared, "big.xls")[0].equals(single[0])
    sources.release_workers()
    assert sources._pool is None


def test_falls_back_to_single_core_when_workers_cannot_start(tmp_path, two_workers, monkeypatch):
    path = _big(tmp_path)
    expected = _frames(sources.prepare_xml_sheet(path, "big.xls"), "big.xls")
    sources.clear_staging()

    def refuse():
        raise OSError("不讓開新程序")

    monkeypatch.setattr(sources, "_get_pool", refuse)
    prepared = sources.prepare_xml_sheet(path, "big.xls", parallel_min=0, segment=8192)
    assert sources._pool_failed and len(prepared.sheets[0].files) == 1
    assert _frames(prepared, "big.xls")[0].equals(expected[0])


def test_falls_back_when_a_worker_dies(tmp_path, two_workers, monkeypatch):
    path = _big(tmp_path)
    expected = _frames(sources.prepare_xml_sheet(path, "big.xls"), "big.xls")
    sources.clear_staging()

    def broken(*_args, **_kwargs):
        raise sources.PoolUnavailable("工作程序意外結束")

    monkeypatch.setattr(sources, "_xml_parallel", broken)
    prepared = sources.prepare_xml_sheet(path, "big.xls", parallel_min=0)
    assert sources._pool_failed  # 這次開著的期間都改用單核心
    assert _frames(prepared, "big.xls")[0].equals(expected[0])
    assert not any(p.name.startswith("p") for p in prepared.folder.iterdir())  # 沒有平行的殘檔


# ── 解析完的 expat 解析器要馬上放掉（工作程序的記憶體不會跟著段數往上）────────────


def _live_parsers() -> int:
    import gc

    return sum(isinstance(o, xml_sheet._Parser) for o in gc.get_objects())


def test_parsers_are_freed_without_garbage_collection(tmp_path):
    import gc

    rows = [[f"r{r}c{c}" for c in range(4)] for r in range(300)]
    path = write_xml_spreadsheet(tmp_path / "s.xls", {"S": rows})
    bad = tmp_path / "bad.xml"
    bad.write_text(path.read_text(encoding="utf-8")[:-40], encoding="utf-8")
    found = xml_sheet.structure(path)
    span = found.sheets[0]
    bounds = xml_sheet.cuts(path, span, 2048)
    assert len(bounds) > 5
    gc.collect()
    gc.disable()  # 有循環參照的話，關掉垃圾回收就放不掉
    try:
        for j in range(len(bounds) - 1):
            job = (str(path), bounds[j], bounds[j + 1], found.head(span), found.tail(span), None)
            assert isinstance(xml_sheet.parse_segment(job), xml_sheet.SheetResult)
        xml_sheet.parse_document(path, path.name, None)
        with pytest.raises(xml_sheet.XmlSheetError):
            xml_sheet.parse_document(bad, bad.name, None)
        assert _live_parsers() == 0
    finally:
        gc.enable()
