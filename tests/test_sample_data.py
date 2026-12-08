"""The demo ledger is generated, so the generator is tested like any other feature."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from scripts.generate_sample_data import build_rows, messy_rows, write_csv
from src import config
from src.ingest import IngestResult, ingest_ledger, read_csv_bytes

ROOT = Path(__file__).resolve().parents[1]


def _ingest(
    rows: list[dict[str, str]], tmp_path: Path, today: date = config.SAMPLE_REFERENCE_DATE
) -> IngestResult:
    path = tmp_path / "ledger.csv"
    write_csv(rows, path)
    return ingest_ledger(read_csv_bytes(path.read_bytes()), today)


def test_committed_sample_matches_generator(tmp_path: Path) -> None:
    out = tmp_path / "sample.csv"
    write_csv(build_rows(), out)
    # Compare line by line: Git may store the CSV with LF while Python writes CRLF.
    committed = (ROOT / "data" / "sample_ledger.csv").read_text(encoding="utf-8").splitlines()
    assert out.read_text(encoding="utf-8").splitlines() == committed


def test_generator_is_deterministic_per_seed() -> None:
    assert build_rows(seed=7) == build_rows(seed=7)
    assert build_rows(seed=7) != build_rows(seed=8)


def test_only_the_deliberately_messy_rows_are_rejected(tmp_path: Path) -> None:
    rows = build_rows()
    result = _ingest(rows, tmp_path)
    messy = len(messy_rows(config.SAMPLE_REFERENCE_DATE))
    first_messy_row = len(rows) - messy + 2  # CSV row numbers start at 2 (header is row 1)
    expected = set(range(first_messy_row, first_messy_row + messy - 1))  # last one is a valid advance
    assert set(result.rejected["source_row"]) == expected


def test_clean_rows_are_valid_for_any_reference_date(tmp_path: Path) -> None:
    today = date(2027, 3, 15)
    rows = build_rows(today=today)[: -len(messy_rows(today))]
    result = _ingest(rows, tmp_path, today=today)
    assert result.rejected.empty
    assert len(result.invoices) == sum(1 for r in rows if r["txn_type"] == "invoice")
