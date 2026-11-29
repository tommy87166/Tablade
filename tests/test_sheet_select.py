"""工作表用萬用字元與清單（docs/sheet-select-gb18030-plan.md 第一部分）：大小寫不分、依檔案裡的順序、
沒有符合的檔略過並警告。"""

import json
from pathlib import Path

import polars as pl
import pytest

from tablade.engine.check import check_recipe
from tablade.engine.run import execute
from tablade.fixtures import write_ods, write_xls, write_xlsx, write_xml_spreadsheet
from tablade.ingest import excel
from tablade.ingest.sources import file_warnings, peek_columns, scan_parts
from tablade.recipe.schema import RecipeError, parse_recipe
from tablade.session import Session, SessionError

NAMES = ["明細_1月", "明細_2月", "退貨", "說明", "Detail"]


@pytest.mark.parametrize(
    ("sheet", "expected"),
    [
        ("", ["明細_1月"]),
        ("*", NAMES),
        ("退貨", ["退貨"]),
        ("detail", ["Detail"]),  # 名稱不分大小寫
        ("沒有", []),
        ("明細*", ["明細_1月", "明細_2月"]),
        ("明細_?月", ["明細_1月", "明細_2月"]),
        ("明細_[2]月", ["明細_2月"]),
        ("明細_[!2]月", ["明細_1月"]),
        ("DET*", ["Detail"]),  # 萬用字元也不分大小寫
        (["退貨", "明細*"], ["明細_1月", "明細_2月", "退貨"]),  # 依檔案裡的順序
        (["明細*", "明細_1月", "*月"], ["明細_1月", "明細_2月"]),  # 不重複
        (("說明",), ["說明"]),
    ],
)
def test_select_sheets(sheet, expected):
    assert excel.select_sheets(NAMES, sheet) == expected


def test_exact_names_win_over_wildcards():
    # ods、別的系統的 XML 試算表名稱裡可能真的有 [：完全一樣的優先
    names = ["明細[1]", "明細1"]
    assert excel.select_sheets(names, "明細[1]") == ["明細[1]"]
    assert excel.select_sheets(names, "明細[2]") == []
    assert excel.select_sheets([], "") == []


@pytest.mark.parametrize(
    ("sheet", "many"),
    [
        ("", False),
        ("明細", False),
        ("*", True),
        ("明細*", True),
        ("明?", True),
        ("[a]", True),
        (["明細"], True),
    ],
)
def test_multi_sheet(sheet, many):
    assert excel.multi_sheet(sheet) is many


SHEETS = {
    "明細_1月": [["北區門市", "10"]],
    "說明": [["假資料"]],
    "明細_2月": [["南區門市", "20"], ["中區門市", "30"]],
}


def _formats(tmp_path):
    return [
        write_xlsx(tmp_path / "a.xlsx", SHEETS),
        write_xls(tmp_path / "a.xls", SHEETS),
        write_ods(tmp_path / "a.ods", SHEETS),
        write_xml_spreadsheet(tmp_path / "a.xml", SHEETS),
    ]


def test_every_format_reads_the_matching_sheets(tmp_path):
    for path in _formats(tmp_path):
        parts, files = scan_parts([path.name], "excel", "auto", tmp_path, sheet=["明細*"])
        assert [f.sheet for f in files] == ["明細_1月", "明細_2月"], path.name
        assert [f.rows for f in files] == [1, 2]
        frame = pl.concat([lf for _, lf in parts]).collect()
        assert frame["__sheet"].to_list() == ["明細_1月", "明細_2月", "明細_2月"]
        assert frame["A"].to_list() == ["北區門市", "南區門市", "中區門市"]
        # 只寫一個名稱（沒有萬用字元）：沒有 __sheet，和以前一樣
        parts, files = scan_parts([path.name], "excel", "auto", tmp_path, sheet="明細_2月")
        assert files[0].sheet is None and "__sheet" not in parts[0][1].collect_schema()


def test_files_without_a_matching_sheet_are_skipped(tmp_path):
    write_xlsx(tmp_path / "2026-01.xlsx", {"明細": [["1"]], "說明": [["x"]]})
    write_xlsx(tmp_path / "2026-02.xlsx", {"彙總": [["2"]]})
    write_xml_spreadsheet(tmp_path / "2026-03.xls", {"明細": [["3"]]})
    parts, files = scan_parts(["2026-*"], "excel", "auto", tmp_path, sheet="明細")
    assert [name for name, _ in parts] == ["2026-01.xlsx", "2026-03.xls"]
    assert [(f.path, f.rows) for f in files] == [
        ("2026-01.xlsx", 1),
        ("2026-02.xlsx", 0),
        ("2026-03.xls", 1),
    ]
    assert [file_warnings(f) for f in files] == [
        [],
        ["「2026-02.xlsx」沒有符合「明細」的工作表，略過（有：彙總）"],
        [],
    ]
    assert files[1].sha256 and files[1].bytes  # 處理紀錄照樣記下這個檔


def test_nothing_read_when_no_file_matches(tmp_path):
    write_xlsx(tmp_path / "a.xlsx", {"彙總": [["1"]]})
    write_xlsx(tmp_path / "b.xlsx", {"說明": [["2"]]})
    parts, files = scan_parts(["*.xlsx"], "excel", "auto", tmp_path, sheet=["明細*", "退貨"])
    assert len(parts) == 1 and parts[0][1].collect().columns == [
        "__source_file",
        "__sheet",
        "__line_no",
    ]
    assert [file_warnings(f) for f in files] == [
        ["每個檔都沒有符合「明細*、退貨」的工作表，什麼都沒讀到（「a.xlsx」有：彙總）"],
        ["「b.xlsx」沒有符合「明細*、退貨」的工作表，略過（有：說明）"],
    ]


def _recipe(sheet, steps=None) -> dict:
    return {
        "tablade_recipe": "1.4",
        "stages": [
            {
                "name": "預設階段",
                "input": {"files": ["*.xlsx"], "reader": "excel", "sheet": sheet},
                "steps": steps or [{"id": "s1", "type": "merge_files"}],
                "output_format": "parquet",
            }
        ],
        "output": {"keep_system_columns": True},
    }


@pytest.mark.parametrize("mode", ["eager", "stream"])
def test_recipe_with_a_sheet_list(tmp_path, mode):
    write_xlsx(tmp_path / "a.xlsx", SHEETS)
    write_xlsx(tmp_path / "b.xlsx", {"退貨": [["西區門市", "-5"]], "其他": [["x"]]})
    out = tmp_path / "out.parquet"
    _, report = execute(parse_recipe(_recipe(["明細*", "退貨"])), tmp_path, output=out, mode=mode)
    result = pl.read_parquet(out)
    assert result["A"].to_list() == ["北區門市", "南區門市", "中區門市", "西區門市"]
    assert result["__orig_sheet"].to_list() == ["明細_1月", "明細_2月", "明細_2月", "退貨"]
    assert [(f.path, f.sheet, f.rows) for f in report.inputs] == [
        ("a.xlsx", "明細_1月", 1),
        ("a.xlsx", "明細_2月", 2),
        ("b.xlsx", "退貨", 1),
    ]


def test_manifest_records_skipped_files(tmp_path):
    write_xlsx(tmp_path / "a.xlsx", SHEETS)
    write_xlsx(tmp_path / "b.xlsx", {"其他": [["x"]]})
    _, report = execute(parse_recipe(_recipe("明細*")), tmp_path, output=tmp_path / "o.parquet")
    manifest = json.loads(Path(report.manifest).read_text(encoding="utf-8"))
    skipped = [i for i in manifest["inputs"] if "sheets_skipped" in i]
    assert [(i["file"], i["rows"], i["sheets_skipped"]) for i in skipped] == [
        ("b.xlsx", 0, {"wanted": ["明細*"], "available": ["其他"]})
    ]


def test_validator_rules_for_sheet_lists(tmp_path):
    write_xlsx(tmp_path / "a.xlsx", SHEETS)
    on_sheet = [
        {
            "id": "s1",
            "type": "filter",
            "conditions": [{"column": "__sheet", "op": "equals", "value": "退貨"}],
        }
    ]
    errors = lambda data: [i["error"] for i in check_recipe(data, tmp_path).issues]  # noqa: E731
    assert errors(_recipe(["明細*"], on_sheet)) == []
    assert errors(_recipe("明細*", on_sheet)) == []
    assert any("__sheet" in e for e in errors(_recipe("明細_1月", on_sheet)))
    assert any("工作表「明細」重複" in e for e in errors(_recipe(["明細", "明細"])))
    assert any("明細" in e for e in errors(_recipe(["明細", "明細"])))
    assert errors(_recipe([])) and errors(_recipe([""]))  # 清單不能空、不能有空字串
    with pytest.raises(RecipeError, match="重複"):
        parse_recipe(_recipe(["退貨", "退貨"]))


def test_missing_sheets_are_warnings_when_checking(tmp_path):
    write_xlsx(tmp_path / "a.xlsx", SHEETS)
    write_xlsx(tmp_path / "b.xlsx", {"其他": [["x"]]})
    for quick in (True, False):
        issues = check_recipe(_recipe("明細*"), tmp_path, quick=quick).issues
        assert [(i["severity"], i["error"]) for i in issues] == [
            ("warning", "「b.xlsx」沒有符合「明細*」的工作表，略過（有：其他）")
        ], quick
    notes: list[str] = []
    assert peek_columns(["*.xlsx"], "excel", "auto", tmp_path, ["明細*"], notes=notes) == ["A", "B"]
    assert len(notes) == 1


def test_session_takes_sheet_lists(tmp_path):
    write_xlsx(tmp_path / "a.xlsx", SHEETS)
    s = Session()
    s.new(tmp_path / "x.recipe.json")
    s.add_files([tmp_path / "a.xlsx"])
    s.set_input({"reader": "excel"})
    assert s.state()["input"]["sheet_matches"] == ["明細_1月"]
    s.set_input({"sheet": ["明細*", " ", "明細*", "MING"]})  # 空白與重複的項目去掉
    state = s.state()["input"]
    assert state["sheet"] == ["明細*", "MING"]
    assert state["sheet_matches"] == ["明細_1月", "明細_2月"]
    s.set_input({"sheet": []})
    assert s.state()["input"]["sheet"] == ""
    with pytest.raises(SessionError, match="工作表要是文字或文字的清單"):
        s.set_input({"sheet": [1]})
    s.set_input({"sheet": ["明細_2月", "說明"]})
    s.load_data()
    assert s.state()["input"]["rows"] == 3
    saved = json.loads(s.save_recipe().read_text(encoding="utf-8"))
    assert saved["stages"][0]["input"]["sheet"] == ["明細_2月", "說明"]
