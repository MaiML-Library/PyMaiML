"""pytest 設定：Excel からのケース展開と、実施結果の記録。

オプション
    --cases-xlsx PATH      テストケースのExcel（省略時は環境変数 MAIML_CASES_XLSX、
                           またはこのフォルダ直下の既定ファイル名）
    --xsd-engine frame|validate
                           XSDケースの判定方法（既定 frame）
                             frame    : 実施要領の外枠<test>＋同梱XSD（＋ID/IDREF補完）
                             validate : MaiML文書に埋め込み pymaiml.validation.validate()
    --write-results=PATH   実施結果（J列）を記入したExcelを PATH に保存する。
                           同じ場所に *_results.csv（ケースごとの判定と理由）も出力。
    --no-known-issues      既知の不具合（_known_issues.py）に xfail を付けずに実行する。
                           ※オプションは必ず「--name=値」の形で指定する。

既知の不具合
    _known_issues.py に載っているケースには xfail(strict=True) を付ける。
    不具合が残っている間は xfailed（CIは成功）、直ると XPASS(strict) で失敗するので、
    そのとき該当ケースを _known_issues.py から削除する。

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
from _known_issues import known_issue  # noqa: E402


def pytest_addoption(parser):
    g = parser.getgroup("maiml-container")
    g.addoption("--cases-xlsx", default=None, help="テストケースExcelのパス")
    g.addoption("--xsd-engine", default="frame", choices=("frame", "validate"),
                help="XSDケースの判定方法")
    g.addoption("--write-results", default=None, help="実施結果を記入したExcelの出力先")
    g.addoption("--no-known-issues", action="store_true", default=False,
                help="既知の不具合に xfail を付けずに実行する")


def _all_cases(config) -> List[Case]:
    path = resolve_xlsx_path(config.getoption("--cases-xlsx"))
    return load_cases(str(path))


def _params(config, cases: List[Case], kind: str):
    use_known = not config.getoption("--no-known-issues")
    engine = config.getoption("--xsd-engine")
    params = []
    for c in cases:
        reason = known_issue(c.case_id, kind=kind, xsd_engine=engine) if use_known else None
        marks = [pytest.mark.xfail(reason=reason, strict=True)] if reason else []
        params.append(pytest.param(c, id=c.case_id, marks=marks))
    return params


def pytest_generate_tests(metafunc):
    if "xsd_case" in metafunc.fixturenames:
        cases = [c for c in _all_cases(metafunc.config) if c.is_xsd]
        metafunc.parametrize("xsd_case", _params(metafunc.config, cases, "xsd"))
    if "valid_xsd_case" in metafunc.fixturenames:
        cases = [c for c in _all_cases(metafunc.config) if c.is_xsd and c.expected == "OK"]
        params = []
        for c in cases:
            reason = None if metafunc.config.getoption("--no-known-issues") else known_issue(c.case_id, kind="valid")
            marks = [pytest.mark.xfail(reason=reason, strict=True)] if reason else []
            params.append(pytest.param(c, id=c.case_id, marks=marks))
        metafunc.parametrize("valid_xsd_case", params)
    if "sdk_case" in metafunc.fixturenames:
        cases = [c for c in _all_cases(metafunc.config) if c.is_sdk]
        metafunc.parametrize("sdk_case", _params(metafunc.config, cases, "sdk"))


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
    if not (rep.when == "call" or (rep.when == "setup" and rep.failed)):
        return
    # テスト本体が通ったか（xfail の印とは無関係に、実際の判定を記録する）
    xfail_reason = getattr(rep, "wasxfail", None)
    if rep.skipped and xfail_reason is None:
        return                                   # 通常のスキップは記録しない
    if rep.skipped:                              # xfailed: 本体は失敗した
        passed, reason = False, str(xfail_reason)
    elif rep.failed and "XPASS(strict)" in str(rep.longrepr):
        passed, reason = True, ""                # 本体は通った（既知の不具合が直った）
    elif rep.failed:
        msg = getattr(rep.longrepr, "reprcrash", None)
        passed, reason = False, (msg.message if msg else str(rep.longrepr)).splitlines()[0][:500]
    else:
        passed, reason = True, ""
    key = (case.sheet, case.case_id)
    entry = _RESULTS.setdefault(key, {"case": case, "passed": True, "reason": ""})
    if not passed:
        entry["passed"] = False
        entry["reason"] = reason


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
