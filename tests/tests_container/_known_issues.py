"""PyMaiML の既知の不具合・要検討事項（GitHub Issue #1）と、該当するテストケース。

ここに載せたケースは、テスト実行時に ``xfail(strict=True)`` を付ける。
- 期待どおり失敗する間は CI を止めない（xfailed）。
- 不具合が直ってテストが通ると XPASS(strict) で失敗するので、
  そのときはここから該当ケースを削除する（直ったことに気づける）。
- ``--no-known-issues`` を付けると印を付けずに実行し、本来の判定を確認できる。

Excel の実施結果（J列）には、印の有無にかかわらず実際の判定を記入する。
"""
from __future__ import annotations

import sys
from typing import Dict, Optional, Tuple

# (Issue #1 上の項目, 状況の説明)
_BOOLEAN = ("serialization: booleanの読み込み修正（Issue #1 高）",
            "xs:boolean の字句 1/0 が False になる（'true' のみ True と判定）")
_MULTI_VALUE = ("serialization: value要素の複数記述（Issue #1 未記載）",
                "List型・stringEnumType で <value> が複数あると最後の1件しか残らない")
_MULTI_VALUE_REJECT = ("serialization: value要素の複数記述（Issue #1 未記載）",
                       "maxOccurs=1 の型で <value> を2回書いても loads() が拒否せず最後の値を採用する")
_NIL = ("serialization: xsi:nil の読み込み（Issue #1 未記載）",
        '<value xsi:nil="true"/> を intType は例外、booleanType は False として読み込む')
_SCALE_FACTOR = ("serialization: 浮動小数点型のXML字句表現（scaleFactor属性、Issue #1 高の残り）",
                 'scaleFactor="1e-9" が 1e-09 で出力される（値は同じ。字句保持は value のみ対応済み）')
_QNAME_NS = ("serialization: 要素上の名前空間宣言の保持（Issue #1 未記載）",
             "property 要素に書いた xmlns:other が出力されず、QName型の値が元の名前空間に解決できない")
_LOADS_NO_DOC_CHECK = ("仕様確認: loads() の検証範囲（期待結果の見直し候補）",
                       "ID重複・未解決の ref を loads() は拒否しない（README上、文書全体の検証は validate() の責務）")
_IDREF_VALUE = ("validation: IDREF型のvalue要素における参照先存在チェック（Issue #1 高）",
                "idRefType / idRefListType / contentIdRefListType の値の未解決参照を validate() が検出しない")

_DATETIME_Z = ("serialization: dateTimeの「Z」（UTC）読み込み（Issue #1 未記載、Python 3.9/3.10のみ）",
               "datetime.fromisoformat() が 3.11 未満では末尾の Z を受け付けず、"
               "2026-12-18T00:00:00Z を含む値の loads() が ValueError になる")

# SDK ケース（test_sdk_cases.py）
SDK_KNOWN: Dict[str, Tuple[str, str]] = {
    **{cid: _BOOLEAN for cid in ("P-442", "P-443", "C-222")},
    **{cid: _MULTI_VALUE for cid in ("P-444", "P-445", "C-223", "C-224", "C-446", "C-514")},
    "P-730": _MULTI_VALUE_REJECT,
    **{cid: _NIL for cid in ("P-772", "P-775")},
    **{cid: _SCALE_FACTOR for cid in ("P-786", "P-793", "P-799", "P-805", "C-500", "C-506")},
    **{cid: _QNAME_NS for cid in ("P-819", "P-820")},
    **{cid: _LOADS_NO_DOC_CHECK for cid in ("C-482", "C-483")},
}
if sys.version_info < (3, 11):
    SDK_KNOWN.update({cid: _DATETIME_Z for cid in ("P-234", "P-538", "C-020", "C-246", "C-250", "C-251")})

# XSD ケース（--xsd-engine=validate のときだけ該当。frame では全件一致）
XSD_VALIDATE_KNOWN: Dict[str, Tuple[str, str]] = {
    **{cid: _IDREF_VALUE for cid in ("P-726", "P-727", "C-477")},
}


def known_issue(case_id: str, *, kind: str, xsd_engine: str = "frame") -> Optional[str]:
    """該当する既知の不具合があれば xfail の理由文を返す。"""
    table = SDK_KNOWN if kind == "sdk" else (XSD_VALIDATE_KNOWN if xsd_engine == "validate" else {})
    hit = table.get(case_id)
    return f"既知の不具合 [{hit[0]}] {hit[1]}" if hit else None
