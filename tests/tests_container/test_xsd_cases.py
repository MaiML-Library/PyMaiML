"""XSDケース：断片がスキーマ上妥当か（OK）／拒否されるか（NG）。

対象: G列が「XSD：」で始まる全ケース（3シート）。
判定方法は --xsd-engine で切り替える（conftest.py 参照）。
"""
from __future__ import annotations

import _harness as h
from _cases import Case


def test_xsd_case(xsd_case: Case, xsd_engine: str):
    case = xsd_case
    if xsd_engine == "frame":
        verdict, reasons = h.xsd_verdict_frame(case.fragment)
    else:
        verdict, reasons = h.xsd_verdict_validate(case.fragment, features=case.nested_features)

    assert verdict == case.expected, (
        f"{case.case_id}: 期待 {case.expected} / 実施 {verdict} "
        f"[{case.description}] 理由: {'; '.join(reasons[:3]) or 'なし'}"
    )
