"""讀取方式「Parquet」（DESIGN.md §5）：欄位與型別照檔案，__ 開頭的欄改名成「原始…」，行號是第幾列。"""

import hashlib
from datetime import date, datetime
from decimal import Decimal

import polars as pl
import pytest

from tablade.engine.run import execute
from tablade.ingest.sources import InputError, peek_columns, scan_parts
from tablade.recipe.schema import parse_recipe

TYPED = pl.DataFrame(
    {
        "門市": ["北區門市", "南區門市", None],
        "數量": pl.Series([3, -1, None], dtype=pl.Int64),
        "單價": [25.5, 60.0, None],
        "金額": pl.Series([Decimal("76.50"), Decimal("-60.00"), None], dtype=pl.Decimal(12, 2)),
        "日期": [date(2026, 1, 5), date(2026, 1, 6), None],
        "時間": [datetime(2026, 1, 5, 13, 45), None, None],
        "退貨": [False, True, None],
        "空的": pl.Series([None, None, None], dtype=pl.Null),
    }
)


def read(tmp_path, *names):
    parts, files = scan_parts(list(names), "parquet", "auto", tmp_path)
    return parts, files


def test_types_are_kept_and_rows_are_numbered(tmp_path):
    TYPED.write_parquet(tmp_path / "明細.parquet")
    parts, files = read(tmp_path, "明細.parquet")
    frame = parts[0][1].collect()
    assert frame.columns == ["__source_file", "__line_no", *TYPED.columns]
    assert frame.drop("__source_file", "__line_no").equals(TYPED)
    assert frame.schema["__line_no"] == pl.Int64
    assert frame["__line_no"].to_list() == [1, 2, 3]
    assert frame["__source_file"].unique().to_list() == ["明細.parquet"]
    info = files[0]
    assert (info.encoding, info.rows) == ("parquet", 3)
    data = (tmp_path / "明細.parquet").read_bytes()
    assert (info.bytes, info.sha256) == (len(data), hashlib.sha256(data).hexdigest())


def test_system_columns_in_the_file_are_renamed(tmp_path):
    pl.DataFrame(
        {
            "__source_file": ["a.csv"],
            "__line_no": [88],
            "__sheet": ["明細"],
            "__stage": ["整理"],
            "__orig_line_no": [7],
            "__自訂": ["x"],
            "金額": [100],
        }
    ).write_parquet(tmp_path / "上一次的輸出.parquet")
    frame = read(tmp_path, "上一次的輸出.parquet")[0][0][1].collect()
    assert frame.columns == [
        "__source_file",
        "__line_no",
        "原始來源檔",
        "原始行號",
        "原始工作表",
        "原始階段",
        "原始合併前行號",
        "原始自訂",
        "金額",
    ]
    assert frame.row(0)[:4] == ("上一次的輸出.parquet", 1, "a.csv", 88)
    assert peek_columns(["上一次的輸出.parquet"], "parquet", "auto", tmp_path) == frame.columns[2:]


def test_renamed_columns_must_not_clash(tmp_path):
    pl.DataFrame({"__line_no": [1], "原始行號": [2]}).write_parquet(tmp_path / "x.parquet")
    with pytest.raises(InputError, match="改名後欄名重複：原始行號"):
        read(tmp_path, "x.parquet")


def test_files_with_different_columns_are_aligned(tmp_path):
    pl.DataFrame({"門市": ["北"], "數量": [1]}).write_parquet(tmp_path / "a.parquet")
    pl.DataFrame({"數量": [2], "備註": ["x"], "門市": [None]}).write_parquet(tmp_path / "b.parquet")
    parts, files = read(tmp_path, "*.parquet")
    frame = pl.concat([lf for _, lf in parts]).collect()
    assert frame.columns == ["__source_file", "__line_no", "門市", "數量", "備註"]
    assert frame.rows() == [("a.parquet", 1, "北", 1, None), ("b.parquet", 1, None, 2, "x")]
    assert [f.rows for f in files] == [1, 1]


def test_decimal_scales_are_widened_and_other_type_conflicts_raise(tmp_path):
    pl.DataFrame({"金額": pl.Series([Decimal("1.5")], dtype=pl.Decimal(10, 1))}).write_parquet(
        tmp_path / "a.parquet"
    )
    pl.DataFrame({"金額": pl.Series([Decimal("2.25")], dtype=pl.Decimal(10, 2))}).write_parquet(
        tmp_path / "b.parquet"
    )
    parts, _ = read(tmp_path, "a.parquet", "b.parquet")
    frame = pl.concat([lf for _, lf in parts]).collect()
    assert frame.schema["金額"] == pl.Decimal(38, 2)
    assert frame["金額"].to_list() == [Decimal("1.50"), Decimal("2.25")]
    pl.DataFrame({"金額": ["2.25"]}).write_parquet(tmp_path / "c.parquet")
    with pytest.raises(InputError, match="「金額」在各來源的型別不一樣"):
        read(tmp_path, "a.parquet", "c.parquet")


def test_empty_file(tmp_path):
    TYPED.head(0).write_parquet(tmp_path / "空.parquet")
    parts, files = read(tmp_path, "空.parquet")
    assert parts[0][1].collect().height == 0
    assert files[0].rows == 0


def test_not_a_parquet_file(tmp_path):
    (tmp_path / "壞.parquet").write_bytes(b"not parquet")
    with pytest.raises(InputError, match="讀不了（不是 Parquet 檔？）"):
        read(tmp_path, "壞.parquet")
    with pytest.raises(InputError, match="讀不了（不是 Parquet 檔？）"):
        peek_columns(["壞.parquet"], "parquet", "auto", tmp_path)


@pytest.mark.parametrize("mode", ["eager", "stream"])
def test_recipe_reads_parquet_with_types(tmp_path, mode):
    pl.concat([TYPED] * 50).write_parquet(tmp_path / "a.parquet")
    TYPED.write_parquet(tmp_path / "b.parquet")
    recipe = {
        "tablade_recipe": "1.0",
        "stages": [
            {
                "name": "預設階段",
                "input": {"files": ["*.parquet"], "reader": "parquet"},
                "steps": [
                    {
                        "id": "s1",
                        "type": "filter",
                        "conditions": [{"column": "門市", "op": "equals", "value": "北區門市"}],
                    },
                    {"id": "s2", "type": "merge_files"},
                ],
                "output_format": "parquet",
            }
        ],
        "output": {"keep_system_columns": True},
    }
    out = tmp_path / "out" / "x.parquet"
    _, report = execute(parse_recipe(recipe), tmp_path, output=out, mode=mode)
    result = pl.read_parquet(out)
    assert result.height == 51
    assert result.schema["金額"] == pl.Decimal(12, 2) and result.schema["日期"] == pl.Date
    assert result["__orig_line_no"].to_list() == [1 + 3 * i for i in range(50)] + [1]
    assert [f.encoding for f in report.inputs] == ["parquet", "parquet"]
