import json

import polars as pl
import pytest

from tablade.cli import main
from tablade.export.parquet import write_parquet
from tablade.fixtures import report_lines, write_all, write_simple_csv
from tablade.selftest import run_selftest


def test_write_parquet_roundtrip_and_no_temp_left(tmp_path):
    frame = pl.DataFrame({"品名": ["折疊傘", None], "金額": ["1,000", "(500)"]})
    target = write_parquet(frame, tmp_path / "out" / "x.parquet")

    assert pl.read_parquet(target).equals(frame)
    assert [p.name for p in target.parent.iterdir()] == ["x.parquet"]


def test_write_parquet_failure_leaves_nothing(tmp_path, monkeypatch):
    def boom(self, path, *args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(pl.DataFrame, "write_parquet", boom)
    with pytest.raises(OSError):
        write_parquet(pl.DataFrame({"a": ["1"]}), tmp_path / "x.parquet")
    assert list(tmp_path.iterdir()) == []


def test_cli_convert(tmp_path, capsys):
    src = write_simple_csv(tmp_path / "明細.csv", n=12)
    out = tmp_path / "明細.parquet"

    assert main(["convert", str(src), str(out)]) == 0
    assert pl.read_parquet(out).height == 12
    assert "cp950" in capsys.readouterr().out


def test_cli_selftest_writes_json(tmp_path, capsys):
    out = tmp_path / "result.json"
    assert main(["selftest", "--out", str(out)]) == 0
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["ok"] is True
    assert "自我檢測：通過" in capsys.readouterr().out


def test_selftest_reports_each_check():
    result = run_selftest()
    assert result["ok"], result
    assert len(result["checks"]) == 10
    assert all(c["purpose"] and c["ran"] for c in result["checks"])
    assert (
        result["checks"][-1]["detail"] == "2 個 cp950 檔 → 合併成 70 列，與預期一致；處理紀錄正確"
    )
    assert result["versions"]["polars"].startswith("2.")


def multicore(result: dict) -> str:
    return next(c["detail"] for c in result["checks"] if c["name"] == "多核心轉碼")


def test_selftest_opens_workers_even_on_two_cores(monkeypatch):
    """CI 的 Windows 只有 2 個核心：平常改用單核心，但自我檢測還是要實際開工作程序測一次。"""
    import os

    monkeypatch.setattr(os, "cpu_count", lambda: 2)
    detail = multicore(run_selftest())
    assert (
        detail
        == "開 2 個工作程序同時轉碼，結果與單核心相同；這台電腦只有 2 個核心，大檔平常用單核心轉碼"
    )


def test_selftest_reports_when_workers_cannot_start(monkeypatch):
    from tablade.ingest import sources

    def refuse(*args, **kwargs):  # 開不了工作程序（讀寫檔的錯誤不算，見 tests/test_review_misc.py）
        raise sources.PoolUnavailable("不能開新程序")

    monkeypatch.setattr(sources, "_transcode_parallel", refuse)
    monkeypatch.setattr(sources, "_pool_failed", False)
    result = run_selftest()
    assert result["ok"]
    assert multicore(result) == "這台電腦不能開工作程序，大檔改用單核心轉碼（結果正確）"
    assert sources._pool_failed  # 之後的大檔都用單核心，不再重試


def test_selftest_marks_checks_after_a_failure_as_not_run(monkeypatch):
    import tablade.selftest as selftest

    def broken(*args, **kwargs):
        raise OSError("暫存資料夾不能寫入")

    monkeypatch.setattr(selftest, "write_simple_csv", broken)
    result = run_selftest()
    assert not result["ok"] and len(result["checks"]) == 10
    assert result["checks"][0]["ran"] and not result["checks"][0]["ok"]
    assert not any(c["ran"] for c in result["checks"][1:])


def test_cli_version(capsys):
    assert main(["version"]) == 0
    assert "polars=2." in capsys.readouterr().out


def test_fixtures_are_deterministic(tmp_path):
    a = [p.read_bytes() for p in write_all(tmp_path / "a", seed=7)]
    b = [p.read_bytes() for p in write_all(tmp_path / "b", seed=7)]
    assert a == b


def test_report_has_sections():
    lines = report_lines(sections=2, entries=3)
    assert sum(line.startswith("門市：") for line in lines) == 2
    assert sum("小計" in line for line in lines) == 2
    assert "" in lines  # 空行要保留，行號才會對得上


def deflate64_check(result: dict) -> dict:
    return next(c for c in result["checks"] if c["name"] == "解 Deflate64（Rust 模組）")


def test_selftest_extracts_deflate64_with_the_rust_module():
    pytest.importorskip("tablade_native", reason="沒有 Rust 模組（uv sync --group native）")
    result = run_selftest()
    check = deflate64_check(result)
    assert check["ok"] and "tablade_native" in check["detail"] and "deflate64" in check["detail"]
    assert result["versions"]["tablade_native"].startswith("0.")


def test_selftest_without_the_rust_module(monkeypatch):
    """原始碼執行沒有模組時是「略過」（通過）；打包好的 App 沒有模組時失敗。"""
    import sys

    from tablade.ingest import zip_lines

    monkeypatch.setattr(zip_lines, "native_module", lambda: None)
    result = run_selftest()
    assert deflate64_check(result)["ok"] and "略過" in deflate64_check(result)["detail"]
    assert result["versions"]["tablade_native"] == "沒有"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    result = run_selftest()
    assert not result["ok"] and "沒有 Deflate64 的模組" in deflate64_check(result)["detail"]
