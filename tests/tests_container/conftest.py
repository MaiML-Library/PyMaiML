"""pytest 設定：Excel からのケース展開と、実施結果の記録。

オプション
    --cases-xlsx PATH      テストケースのExcel（省略時は環境変数 MAIML_CASES_XLSX、
                           またはこのフォルダ直下の既定ファイル名）
    --xsd-engine frame|validate
                           XSDケースの判定方法（既定 frame）
                             frame    : 実施要領の外枠<test>＋同梱XSD（＋ID/IDREF補完）
                             validate : MaiML文書に埋め込み pymaiml.validation.validate()
    --write-results PATH   実施結果（J列）を記入したExcelを PATH に保存する。
                           同じ場所に *_results.csv（ケースごとの判定と理由）も出力。

実施結果の記入規則（実施要領「期待結果の意味」に従う）
    テストが成功 → 期待結果と同じ値（OK/NG）
    テストが失敗 → 期待結果と逆の値
    XSDケースは「XMLが妥当ならOK、拒否ならNG」、SDK異常系は「拒否ならNG」なので、
    どちらもこの規則で実際の判定と一致する。
"""
from __future__ import annotations

import csv
import shutil
import sys
from pathlib import Path
from typing import Dict, List, Tuple

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _cases import COL_RESULT, Case, load_cases, resolve_xlsx_path  # noqa: E402


def pytest_addoption(parser):
    g = parser.getgroup("maiml-container")
    g.addoption("--cases-xlsx", default=None, help="テストケースExcelのパス")
    g.addoption("--xsd-engine", default="frame", choices=("frame", "validate"),
                help="XSDケースの判定方法")
    g.addoption("--write-results", default=None, help="実施結果を記入したExcelの出力先")


def _all_cases(config) -> List[Case]:
    path = resolve_xlsx_path(config.getoption("--cases-xlsx"))
    return load_cases(str(path))


def pytest_generate_tests(metafunc):
    if "xsd_case" in metafunc.fixturenames:
        cases = [c for c in _all_cases(metafunc.config) if c.is_xsd]
        metafunc.parametrize("xsd_case", cases, ids=[c.case_id for c in cases])
    if "sdk_case" in metafunc.fixturenames:
        cases = [c for c in _all_cases(metafunc.config) if c.is_sdk]
        metafunc.parametrize("sdk_case", cases, ids=[c.case_id for c in cases])


@pytest.fixture(scope="session")
def xsd_engine(request) -> str:
    return request.config.getoption("--xsd-engine")


# ---------------------------------------------------------------------------
# 実施結果の記録
# ---------------------------------------------------------------------------

_RESULTS: Dict[Tuple[str, str], Dict] = {}


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    case = None
    if hasattr(item, "callspec"):
        case = item.callspec.params.get("xsd_case") or item.callspec.params.get("sdk_case")
    if case is None:
        return
    if rep.when == "call" or (rep.when == "setup" and rep.failed):
        if rep.skipped:
            return
        key = (case.sheet, case.case_id)
        entry = _RESULTS.setdefault(key, {"case": case, "passed": True, "reason": ""})
        if rep.failed:
            entry["passed"] = False
            msg = getattr(rep.longrepr, "reprcrash", None)
            entry["reason"] = (msg.message if msg else str(rep.longrepr)).splitlines()[0][:500]


def _flip(v: str) -> str:
    return {"OK": "NG", "NG": "OK"}.get(v, v)


def pytest_sessionfinish(session, exitstatus):
    out = session.config.getoption("--write-results")
    if not out or not _RESULTS:
        return
    import openpyxl

    src = resolve_xlsx_path(session.config.getoption("--cases-xlsx"))
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, out)
    wb = openpyxl.load_workbook(out)
    rows = []
    for (sheet, case_id), e in sorted(_RESULTS.items(), key=lambda kv: (kv[0][0], kv[1]["case"].row)):
        case: Case = e["case"]
        actual = case.expected if e["passed"] else _flip(case.expected)
        wb[sheet].cell(row=case.row, column=COL_RESULT, value=actual)
        rows.append([sheet, case_id, case.category, case.expected, actual,
                     "一致" if e["passed"] else "不一致", e["reason"]])
    wb.save(out)
    with open(out.with_name(out.stem + "_results.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["シート", "ケースID", "分類", "期待結果", "実施結果", "判定", "不一致の理由"])
        w.writerows(rows)
