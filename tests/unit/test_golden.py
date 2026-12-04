"""第十步 Golden Set：5 个确定性用例能跑回归，失败能被识别。"""

from pathlib import Path

import pytest

from core.errors import GoldenSetError
from core.golden import (
    DEFAULT_GOLDEN_SET,
    GoldenSet,
    load_golden_set,
    run_golden_set,
)
from shared.enums import ReviewVerdict


def test_default_golden_set_has_five_cases() -> None:
    golden_set = load_golden_set()

    assert golden_set.version == "gs_2026_12"
    assert len(golden_set.cases) == 5
    assert {case.case_id for case in golden_set.cases} == {
        "gs-01",
        "gs-02",
        "gs-03",
        "gs-04",
        "gs-05",
    }


def test_default_golden_set_all_pass() -> None:
    run = run_golden_set()

    assert run.total == 5
    assert run.passed == 5
    assert run.failed == 0
    assert run.all_passed is True
    assert all(result.actual is not None for result in run.results)
    assert [result.actual.gate.value for result in run.results] == [
        "pass",
        "warn",
        "block",
        "warn",
        "block",
    ]


def test_broken_expectation_is_reported_as_failure() -> None:
    golden_set = load_golden_set()
    first = golden_set.cases[0]
    broken = first.model_copy(
        update={
            "expect": first.expect.model_copy(update={"verdict": ReviewVerdict.REJECT})
        }
    )
    modified = GoldenSet(
        version=golden_set.version,
        description=golden_set.description,
        cases=[broken, *golden_set.cases[1:]],
    )

    run = run_golden_set(modified, set_path=DEFAULT_GOLDEN_SET)

    assert run.all_passed is False
    assert run.failed == 1
    first_result = run.results[0]
    assert first_result.case_id == "gs-01"
    assert any("verdict 期望 reject" in item for item in first_result.failures)


def test_missing_golden_set_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(GoldenSetError):
        load_golden_set(tmp_path / "missing.json")


def test_malformed_golden_set_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "golden.json"
    path.write_text("{\"version\": \"gs_x\", \"cases\": []}", encoding="utf-8")

    with pytest.raises(GoldenSetError):
        load_golden_set(path)
