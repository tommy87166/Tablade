"""讀 Excel 改在工作程序裡讀、寫成暫存的 Parquet（docs/excel-staging-plan.md）：結果和在主程序讀一樣。"""

import os
import shutil
from pathlib import Path

import polars as pl
import pytest

from tablade.engine.run import execute
from tablade.fixtures import excel_export, write_excel_export, write_ods, write_xls, write_xlsx
from tablade.i18n import using
from tablade.ingest import excel, sources
from tablade.ingest.sources import InputError, peek_columns, scan_parts
from tablade.recipe.schema import parse_recipe

SHEETS = {
    "明細": [
        None,
        ["門市銷售（假資料）"],
        ["北區門市", 98765432.1, 3, "0012"],
        None,
        ["南區門市", 1 / 3, None, "第一行\n第二行"],
    ],
    "說明": [["只有一格"]],
}


@pytest.fixture
def workers(monkeypatch):
    """每個 Excel 檔都在工作程序裡讀（不管多小）；測試結束時關掉工作程序、清掉快取。"""
    monkeypatch.setattr(sources, "_workers", lambda: 2)
    monkeypatch.setattr(sources, "_pool_failed", False)
    monkeypatch.setattr(sources, "EXCEL_WORKER_MIN", 0)
    sources._excel_cache.clear()
    yield
    sources._shutdown_excel_pool(wait=True)
    sources._shutdown_pool(wait=True)
    sources._excel_cache.clear()


def _main_frames(path: Path, sheet: str, name: str) -> list[pl.DataFrame]:
    """現在在主程序讀的結果（``excel.read_sheet``）。"""
    if sheet == excel.ALL_SHEETS:
        frames = [
            excel.read_sheet(path, one, name, with_sheet=True) for one in excel.sheet_names(path)
        ]
    else:
        frames = [excel.read_sheet(path, sheet, name)]
    # scan_parts 會把各來源的欄位對齊成同一組（缺的欄是空值）
    return [lf.collect() for _, lf in sources.align([(name, f.lazy()) for f in frames])]


@pytest.mark.parametrize("writer", [write_xlsx, write_xls, write_ods])
@pytest.mark.parametrize("sheet", ["", "說明", "*"])
def test_workers_read_like_the_main_process(tmp_path, workers, writer, sheet):
    path = writer(tmp_path / f"a.{writer.__name__.removeprefix('write_')}", SHEETS)
    parts, files = scan_parts([path.name], "excel", "auto", tmp_path, sheet=sheet)
    expected = _main_frames(path, sheet, path.name)
    got = [lf.collect() for _, lf in parts]
    assert len(got) == len(expected) and all(
        a.equals(b) for a, b in zip(got, expected, strict=True)
    )
    assert [f.rows for f in files] == [f.height for f in expected]
    data = path.read_bytes()
    assert {(f.bytes, f.sha256, f.encoding) for f in files} == {
        (len(data), excel.sha256(path), "excel")
    }
    assert [f.sheet for f in files] == (["明細", "說明"] if sheet == "*" else [None])
    assert [name for name, _ in parts] == [
        f.path if f.sheet is None else f"{f.path}［{f.sheet}］" for f in files
    ]


def test_many_files_keep_the_file_order(tmp_path, workers, monkeypatch):
    sizes = [60, 5, 30, 1, 45]
    for i, n in enumerate(sizes):
        write_excel_export(tmp_path / f"明細_{i}.xlsx", n=n, seed=i)
    for budget in (0, 1 << 40):  # 一次一個／全部同時
        sources._excel_cache.clear()
        monkeypatch.setattr(sources, "_excel_budget", lambda b=budget: b)
        parts, files = scan_parts(["明細_*.xlsx"], "excel", "auto", tmp_path, sheet="明細")
        assert [f.path for f in files] == [f"明細_{i}.xlsx" for i in range(len(sizes))]
        assert [f.rows for f in files] == [n + 4 for n in sizes]
        for i, (_, lf) in enumerate(parts):
            expected = excel.read_sheet(tmp_path / f"明細_{i}.xlsx", "明細", f"明細_{i}.xlsx")
            assert lf.collect().equals(expected)


def _no_reading(*_args, **_kwargs):
    raise AssertionError("不應該再讀一次 Excel")


def test_cache_is_used_until_the_file_changes(tmp_path, workers, monkeypatch):
    path = write_excel_export(tmp_path / "明細.xlsx", n=10, seed=1)
    first = scan_parts(["明細.xlsx"], "excel", "auto", tmp_path, sheet="明細")[0][0][1].collect()
    with monkeypatch.context() as m:
        m.setattr(excel, "stage_workbook", _no_reading)
        m.setattr(sources, "_get_excel_pool", _no_reading)
        again = scan_parts(["明細.xlsx"], "excel", "auto", tmp_path, sheet="明細")[0][0][1]
        assert again.collect().equals(first)
        # 只看欄位也用同一個快取
        assert peek_columns(["明細.xlsx"], "excel", "auto", tmp_path, "明細") == list("ABCDEF")
    write_excel_export(path, n=3, seed=2)  # 檔案換了：重讀
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    changed = scan_parts(["明細.xlsx"], "excel", "auto", tmp_path, sheet="明細")[1]
    assert changed[0].rows == 7
    # 暫存檔被刪掉：重讀
    for prepared in list(sources._excel_cache.values()):
        shutil.rmtree(prepared.folder)
    assert scan_parts(["明細.xlsx"], "excel", "auto", tmp_path, sheet="明細")[1][0].rows == 7


def test_peek_reads_into_the_cache_for_loading(tmp_path, workers, monkeypatch):
    write_xlsx(tmp_path / "a.xlsx", SHEETS)
    assert peek_columns(["a.xlsx"], "excel", "auto", tmp_path, "*") == ["A", "B", "C", "D"]
    monkeypatch.setattr(excel, "stage_workbook", _no_reading)
    monkeypatch.setattr(sources, "_get_excel_pool", _no_reading)
    parts, _ = scan_parts(["a.xlsx"], "excel", "auto", tmp_path, sheet="*")
    assert len(parts) == 2


def test_errors_are_the_same_in_workers(tmp_path, workers):
    write_xlsx(tmp_path / "a.xlsx", SHEETS)
    (tmp_path / "壞.xlsx").write_bytes(b"PK\x03\x04" + bytes(5000))
    files = scan_parts(["a.xlsx"], "excel", "auto", tmp_path, sheet="沒有")[1]
    assert sources.file_warnings(files[0]) == [
        "每個檔都沒有符合「沒有」的工作表，什麼都沒讀到（「a.xlsx」有：明細、說明）"
    ]
    with pytest.raises(InputError, match=r"「壞\.xlsx」不是讀得了的 Excel 檔"):
        scan_parts(["壞.xlsx"], "excel", "auto", tmp_path)
    # 工作程序也用同一個語言
    with using("en"), pytest.raises(InputError, match=r'"壞\.xlsx" is not a readable Excel file'):
        scan_parts(["壞.xlsx"], "excel", "auto", tmp_path)
    # 失敗的暫存檔不留下
    leftovers = [p for p in sources.staging_dir().glob("excel-*") if any(p.iterdir())]
    assert all(any(p.glob("*.parquet")) for p in leftovers)


def _dies_while_reading(job):
    Path(job[3] + ".started").touch()
    os._exit(1)


def _dies_before_starting(job):
    os._exit(1)


def test_worker_that_dies_while_reading_is_an_error(tmp_path, workers, monkeypatch):
    write_xlsx(tmp_path / "a.xlsx", SHEETS)
    monkeypatch.setattr(excel, "stage_workbook", _dies_while_reading)
    with pytest.raises(InputError, match=r"讀「a\.xlsx」時工作程序意外結束（可能是記憶體不夠）"):
        scan_parts(["a.xlsx"], "excel", "auto", tmp_path)
    assert sources._excel_pool is None
    assert not sources._pool_failed  # 下次照樣用工作程序


def test_workers_that_cannot_start_fall_back_to_the_main_process(tmp_path, workers, monkeypatch):
    path = write_xlsx(tmp_path / "a.xlsx", SHEETS)
    real = excel.stage_workbook
    monkeypatch.setattr(excel, "stage_workbook", _dies_before_starting)
    original_run_here = sources._ExcelJob.run_here

    def run_here(self):  # 在主程序讀時用真的
        monkeypatch.setattr(excel, "stage_workbook", real)
        return original_run_here(self)

    monkeypatch.setattr(sources._ExcelJob, "run_here", run_here)
    parts, _ = scan_parts(["a.xlsx"], "excel", "auto", tmp_path)
    assert parts[0][1].collect().equals(excel.read_sheet(path, "", "a.xlsx"))
    assert sources._pool_failed


def test_pool_that_cannot_open_falls_back_to_the_main_process(tmp_path, workers, monkeypatch):
    path = write_xlsx(tmp_path / "a.xlsx", SHEETS)

    def refuse():
        raise OSError("不讓開新程序")

    monkeypatch.setattr(sources, "_get_excel_pool", refuse)
    parts, _ = scan_parts(["a.xlsx", "a.xlsx"], "excel", "auto", tmp_path)
    assert parts[0][1].collect().equals(excel.read_sheet(path, "", "a.xlsx"))
    assert sources._pool_failed


def test_small_files_are_read_in_the_main_process(tmp_path, workers, monkeypatch):
    monkeypatch.setattr(sources, "EXCEL_WORKER_MIN", 1 << 30)
    monkeypatch.setattr(sources, "_get_excel_pool", _no_reading)
    write_xlsx(tmp_path / "a.xlsx", SHEETS)
    assert scan_parts(["a.xlsx"], "excel", "auto", tmp_path)[1][0].rows == 5


@pytest.mark.parametrize("mode", ["eager", "stream"])
def test_recipe_with_workers(tmp_path, workers, mode):
    write_excel_export(tmp_path / "明細_01.xlsx", n=20, seed=1)
    write_excel_export(tmp_path / "明細_02.xlsx", n=5, seed=2)
    recipe = {
        "tablade_recipe": "1.0",
        "stages": [
            {
                "name": "預設階段",
                "input": {"files": ["*.xlsx"], "reader": "excel", "sheet": "明細"},
                "steps": [
                    {"id": "s1", "type": "remove_top_rows", "n": 3},
                    {
                        "id": "s2",
                        "type": "promote_headers",
                        "names": ["日期", "門市", "品號", "品名", "數量", "金額"],
                    },
                    {"id": "s3", "type": "merge_files"},
                ],
                "output_format": "parquet",
            }
        ],
        "output": {"keep_system_columns": True},
    }
    out = tmp_path / "out.parquet"
    _, report = execute(parse_recipe(recipe), tmp_path, output=out, mode=mode)
    expected = excel_export(20, 1)[1] + excel_export(5, 2)[1]
    result = pl.read_parquet(out)
    assert result.select(~pl.selectors.starts_with("__")).to_dicts() == expected
    assert [f.rows for f in report.inputs] == [24, 9]


def test_xml_spreadsheets_mixed_with_workbooks(tmp_path, workers, monkeypatch):
    from tablade.fixtures import write_xml_spreadsheet

    submitted = []
    original = sources._ExcelJob.submit

    def spy(self):
        submitted.append(self.name)
        original(self)

    monkeypatch.setattr(sources._ExcelJob, "submit", spy)
    write_xlsx(tmp_path / "a.xlsx", SHEETS)
    write_xml_spreadsheet(tmp_path / "b.xls", SHEETS)
    parts, files = scan_parts(["a.xlsx", "b.xls"], "excel", "auto", tmp_path, sheet="明細")
    assert submitted == ["a.xlsx"]  # XML 試算表照原本的串流解析
    assert [f.encoding for f in files] == ["excel", "excel-xml"]
    # 數字的寫法不同（XML 試算表照原文、xlsx 取 15 位有效數字），列數與文字一樣
    a, b = (lf.collect() for _, lf in parts)
    assert a.height == b.height == 5 and a["A"].to_list() == b["A"].to_list()
