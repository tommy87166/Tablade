"""簡體中文（GB18030，含 GBK、GB2312）的文字檔（docs/sheet-select-gb18030-plan.md 第二部分）：
只能手動選；切段平行轉碼、寬鬆解碼的 2 位元組與 4 位元組字。"""

import zipfile

import polars as pl
import pytest

from tablade.engine.check import check_recipe
from tablade.fixtures import (
    SIMPLIFIED_HEADER,
    SIMPLIFIED_RARE,
    simplified_rows,
    write_simplified_csv,
)
from tablade.ingest import sources
from tablade.ingest.sources import scan_parts
from tablade.ingest.transcode import LENIENT, count_replaced


def _lines(path) -> list[str]:
    return path.read_bytes().decode("gb18030").splitlines()


def test_csv_in_gb18030(tmp_path):
    path = write_simplified_csv(tmp_path / "明细.csv", n=30)
    parts, files = scan_parts(["明细.csv"], "csv", "gb18030", tmp_path)
    frame = parts[0][1].collect()
    assert frame.columns[2:] == list(SIMPLIFIED_HEADER)
    assert frame.drop("__source_file", "__line_no").to_dicts() == simplified_rows(30)
    assert files[0].encoding == "gb18030"
    assert any(SIMPLIFIED_RARE in v for v in frame["备注"].to_list())  # 4 位元組的字
    assert path.read_bytes().count(SIMPLIFIED_RARE.encode("gb18030")) == 4


def test_lines_and_zip_in_gb18030(tmp_path):
    path = write_simplified_csv(tmp_path / "明细.txt", n=30)
    parts, files = scan_parts(["明细.txt"], "text_lines", "gb18030", tmp_path)
    assert parts[0][1].collect()["line"].to_list() == _lines(path)
    with zipfile.ZipFile(tmp_path / "2026-01.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.write(path, "资料/明细.txt")
    parts, files = scan_parts(
        ["2026-01.zip"], "zip_lines", "gb18030", tmp_path, members="*/明细.txt"
    )
    assert parts[0][1].collect()["line"].to_list() == _lines(path)
    assert files[0].encoding == "gb18030"


def test_auto_does_not_pick_gb18030(tmp_path):
    # 簡體的檔用 cp950 多半也解得開：自動偵測選 cp950（讀成亂碼），要手動選 gb18030
    (tmp_path / "a.txt").write_bytes("门店销售明细\r\n北区门店\r\n".encode("gb18030"))
    parts, files = scan_parts(["a.txt"], "text_lines", "auto", tmp_path)
    assert files[0].encoding == "cp950"
    assert parts[0][1].collect()["line"][0] != "门店销售明细"


def test_parallel_transcoding_equals_single(tmp_path, monkeypatch):
    path = write_simplified_csv(tmp_path / "大.txt", n=4000, seed=3)
    single = scan_parts(["大.txt"], "text_lines", "gb18030", tmp_path)[0][0][1].collect()
    sources.clear_staging()
    monkeypatch.setattr(sources, "_workers", lambda: 2)
    monkeypatch.setattr(sources, "_pool_failed", False)
    monkeypatch.setattr(sources, "PARALLEL_MIN", 0)
    monkeypatch.setattr(sources, "SEGMENT", 4096)  # 切成很小的段，強迫走平行
    try:
        parallel = scan_parts(["大.txt"], "text_lines", "gb18030", tmp_path)[0][0][1].collect()
    finally:
        sources._shutdown_pool(wait=True)
    assert parallel.equals(single)
    assert parallel["line"].to_list() == _lines(path)


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        (b"A" + "𠮷".encode("gb18030") + b"B", "A𠮷B"),  # 合法的 4 位元組字照樣解
        (b"A\xff\xffB", "A��B"),  # 0xFF 不是 lead：一個一個換
        (b"A\x81\x30\xff\x30B", "A�0�0B"),  # 不像 4 位元組字：只換掉 lead，後面的字照樣留著
        (b"A\x81\x0aB", "A�\nB"),  # 後面是換行：換行留著
    ],
)
def test_lenient_decoding_keeps_following_characters(raw, text):
    assert raw.decode("gb18030", LENIENT) == text


def test_lenient_replaces_broken_characters_with_two_marks(tmp_path):
    # 2 位元組的範圍在 GB18030 裡每一個都有定義（含使用者自訂區）；4 位元組有沒有定義的範圍。
    # 斷掉的字（lead 後面直接換行）只換一個 �，換行照樣留著
    bad4 = b"\x84\x31\xfe\x30"
    with pytest.raises(UnicodeDecodeError):
        bad4.decode("gb18030")
    raw = b"x," + bad4 + b",y\r\nz,\x81\r\n"
    assert raw.decode("gb18030", LENIENT) == "x,��,y\r\nz,�\r\n"
    assert count_replaced(raw, "gb18030") == 2
    (tmp_path / "壞.txt").write_bytes(raw)
    files = scan_parts(["壞.txt"], "text_lines", "gb18030", tmp_path, decode_errors="replace")[1]
    assert (files[0].replaced, files[0].replaced_lines) == (2, (1, 2))


def test_validator_accepts_gb18030(tmp_path):
    write_simplified_csv(tmp_path / "a.csv", n=3)
    data = {
        "tablade_recipe": "1.4",
        "stages": [
            {
                "name": "預設階段",
                "input": {"files": ["a.csv"], "reader": "csv", "encoding": "gb18030"},
                "steps": [
                    {
                        "id": "s1",
                        "type": "filter",
                        "conditions": [{"column": "门店", "op": "is_not_empty"}],
                    }
                ],
                "output_format": "parquet",
            }
        ],
        "output": {},
    }
    assert check_recipe(data, tmp_path).issues == []
    result = check_recipe(data, tmp_path, dry_run=True)
    assert result.ok and result.report.rows == 3


def test_gb18030_output_is_utf8(tmp_path):
    write_simplified_csv(tmp_path / "a.csv", n=5)
    frame = scan_parts(["a.csv"], "csv", "gb18030", tmp_path)[0][0][1].collect()
    out = tmp_path / "o.parquet"
    frame.write_parquet(out)
    assert pl.read_parquet(out)["门店"].to_list() == frame["门店"].to_list()
