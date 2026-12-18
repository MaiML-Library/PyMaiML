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


def test_valid_fragment_loads_and_redumps_valid(valid_xsd_case: Case):
    """XSD で OK の断片は、load() で読み込めて、dumps() の出力も妥当であること。

    「判定は validate、load は妥当な入力を失わずに変換する」設計の確認。
    Excel のケースそのものではないため、実施結果（J列）には記録しない。
    """
    from pymaiml import serialization

    case = valid_xsd_case
    loaded = serialization.loads(h.embed_fragment(case.fragment, features=case.nested_features))
    out = serialization.dumps(loaded.root, extra_namespaces=loaded.namespaces)
    again = serialization.loads(out)   # 出力が妥当でなければ MaimlValidationError
    assert again.validation.ok
