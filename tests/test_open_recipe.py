"""開啟 Recipe 時不讀 Excel、XML 試算表的內容（docs/open-recipe-plan.md）：畫面馬上出來，
那些階段的欄位引用等「載入資料及預覽」時再檢查；「檢查並複製錯誤報告」與 tablade validate 照舊完整檢查。"""

import json
from pathlib import Path

import pytest

from tablade.engine.check import check_recipe, check_recipe_file
from tablade.fixtures import write_ods, write_xls, write_xlsx, write_xml_spreadsheet
from tablade.ingest import excel, sources, xml_sheet
from tablade.session import Session

SHEETS = {"明細": [["門市", "金額"], ["北區門市", 10]], "說明": [["只有一格"]]}


def _recipe(folder: Path, files: list[str], sheet: str = "明細", column: str = "B") -> Path:
    data = {
        "tablade_recipe": "1.3",
        "stages": [
            {
                "name": "預設階段",
                "input": {"files": files, "reader": "excel", "sheet": sheet},
                "steps": [
                    {
                        "id": "s1",
                        "type": "filter",
                        "conditions": [{"column": column, "op": "is_not_empty"}],
                    }
                ],
                "output_format": "parquet",
            }
        ],
        "output": {},
    }
    path = folder / "x.recipe.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def _no_reading(*_args, **_kwargs):
    raise AssertionError("開啟 Recipe 時不應該讀 Excel、XML 試算表的內容")


@pytest.fixture
def fresh():
    """每個測試都從沒有快取開始（XML 試算表的掃描結果、Excel 的暫存）。"""
    xml_sheet._structures.clear()
    xml_sheet._names.clear()
    sources._excel_cache.clear()
    sources._xml_cache.clear()
    yield
    sources._shutdown_excel_pool(wait=True)


@pytest.mark.parametrize("writer", [write_xlsx, write_xls, write_ods])
def test_opening_does_not_read_workbooks(tmp_path, fresh, monkeypatch, writer):
    writer(tmp_path / f"a.{writer.__name__.removeprefix('write_')}", SHEETS)
    recipe = _recipe(tmp_path, ["a.*"], column="K")  # 只有 A、B 欄：K 不存在
    monkeypatch.setattr(sources, "prepare_excel", _no_reading)
    monkeypatch.setattr(excel, "read_sheet", _no_reading)
    s = Session()
    issues = s.load_recipe(recipe)
    assert [i for i in issues if "K" in i["error"]] == []  # 欄位引用等載入時再檢查
    state = s.state()["input"]
    assert state["sheets"] == ["明細", "說明"] and not state["sheets_pending"]
    assert sources._excel_pool is None  # 沒有開工作程序


def test_opening_does_not_scan_xml_spreadsheets(tmp_path, fresh, monkeypatch):
    write_xml_spreadsheet(tmp_path / "a.xls", SHEETS)
    recipe = _recipe(tmp_path, ["a.xls"], sheet="說明")
    with monkeypatch.context() as m:
        m.setattr(xml_sheet, "structure", _no_reading)
        s = Session()
        assert s.load_recipe(recipe) == []
        state = s.state()["input"]
        # 還不知道有哪些工作表：不列出、Recipe 寫的那張不算找不到
        assert state["sheets"] == [] and state["sheets_pending"] and state["sheet"] == "說明"
    s.load_data()
    state = s.state()["input"]
    assert state["sheets"] == ["明細", "說明"] and not state["sheets_pending"]


def test_xml_spreadsheet_with_comments_lists_sheets_after_loading(tmp_path, fresh):
    # 表格外有註解：不能直接看位元組找工作表，讀過（整份解析）之後才知道
    path = write_xml_spreadsheet(tmp_path / "a.xls", SHEETS)
    text = path.read_text(encoding="utf-8").replace("<Styles>", "<!-- 註解 --><Styles>")
    path.write_text(text, encoding="utf-8")
    s = Session()
    s.load_recipe(_recipe(tmp_path, ["a.xls"]))
    assert s.state()["input"]["sheets_pending"]
    s.load_data()
    assert s.state()["input"]["sheets"] == ["明細", "說明"]


def test_cheap_problems_are_still_reported_when_opening(tmp_path, fresh, monkeypatch):
    write_xlsx(tmp_path / "a.xlsx", SHEETS)
    (tmp_path / "假的.xlsx").write_text("不是 Excel", encoding="utf-8")
    monkeypatch.setattr(sources, "prepare_excel", _no_reading)

    def errors(files: list[str], sheet: str = "明細") -> list[str]:
        return [i["error"] for i in Session().load_recipe(_recipe(tmp_path, files, sheet))]

    assert any("找不到檔案「沒有.xlsx」" in e for e in errors(["沒有.xlsx"]))
    assert any(
        "沒有符合「其他」的工作表，略過（有：明細、說明）" in e for e in errors(["a.xlsx"], "其他")
    )
    assert any("其實是文字檔，不是 Excel 檔" in e for e in errors(["假的.xlsx"]))
    assert errors(["a.xlsx"], "*") == [] and errors(["a.xlsx"], "") == []


def test_csv_columns_are_still_checked_when_opening(tmp_path, fresh):
    (tmp_path / "a.csv").write_text("門市,金額\n北區門市,10\n", encoding="utf-8")
    data = json.loads(_recipe(tmp_path, ["a.csv"], column="沒有這欄").read_text(encoding="utf-8"))
    data["stages"][0]["input"] = {"files": ["a.csv"], "reader": "csv"}
    path = tmp_path / "csv.recipe.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert any("沒有這欄" in i["error"] for i in Session().load_recipe(path))


def test_full_checks_still_read_workbooks(tmp_path, fresh):
    write_xlsx(tmp_path / "a.xlsx", SHEETS)
    write_xml_spreadsheet(tmp_path / "b.xls", SHEETS)
    for name in ("a.xlsx", "b.xls"):
        recipe = _recipe(tmp_path, [name], column="K")
        data = json.loads(recipe.read_text(encoding="utf-8"))
        # tablade validate（AI skill 用）：完整檢查，抓得到引用不存在的欄
        assert any("K" in i["error"] for i in check_recipe_file(recipe).issues), name
        quick = check_recipe(data, tmp_path, quick=True).issues
        assert not any("K" in i["error"] for i in quick), name
        # 和試跑一起傳時以試跑為準
        both = check_recipe(data, tmp_path, quick=True, dry_run=True).issues
        assert any("K" in i["error"] for i in both), name
    # XML 試算表沒有這張工作表：完整檢查時照樣報
    recipe = _recipe(tmp_path, ["b.xls"], sheet="其他")
    assert any("沒有符合「其他」的工作表" in i["error"] for i in check_recipe_file(recipe).issues)


def test_error_report_still_checks_columns(tmp_path, fresh):
    write_xlsx(tmp_path / "a.xlsx", SHEETS)
    s = Session()
    s.load_recipe(_recipe(tmp_path, ["a.xlsx"], column="K"))
    assert "K" in s.error_report()
