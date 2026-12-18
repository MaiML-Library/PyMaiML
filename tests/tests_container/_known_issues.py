"""PyMaiML の既知の不具合・要検討事項（GitHub Issue #1）と、該当するテストケース。

ここに載せたケースは、テスト実行時に ``xfail(strict=True)`` を付ける。
- 期待どおり失敗する間は CI を止めない（xfailed）。
- 不具合が直ってテストが通ると XPASS(strict) で失敗するので、
  そのときはここから該当ケースを削除する（直ったことに気づける）。
- ``--no-known-issues`` を付けると印を付けずに実行し、本来の判定を確認できる。

Excel の実施結果（J列）には、印の有無にかかわらず実際の判定を記入する。
"""
from __future__ import annotations

from typing import Dict, Optional, Tuple

# 現在、既知の不具合はない（2.0.0 で全件対応）。
# 新たに見つかった不具合は、Issue の項目名と説明を添えてここに追加する:
#   _EXAMPLE = ("serialization: 項目名（Issue #n）", "状況の説明")
#   SDK_KNOWN = {"P-xxx": _EXAMPLE}
SDK_KNOWN: Dict[str, Tuple[str, str]] = {}
XSD_VALIDATE_KNOWN: Dict[str, Tuple[str, str]] = {}
VALID_LOAD_KNOWN: Dict[str, Tuple[str, str]] = {}

# 対応済み（記録として残す）:
#   boolean の 1/0（P-442, P-443, C-222）、xsi:nil の読み込み（P-772, P-775）、
#   dateTime の Z（Python 3.9/3.10）、loads() が拒否すべき入力（C-482, C-483, P-730：
#   load の前に validate を実行する設計へ変更）、IDREF型の value の参照先（P-726, P-727,
#   C-477：validate() の REF-04）、scaleFactor の字句（P-786 ほか。INF/NaN が inf/nan で
#   出力され不正になる問題を含む：P-672〜P-680, C-452〜C-454 ほか）、
#   <value> の複数記述（P-444, P-445, C-223, C-224, C-446, C-514）、要素上の名前空間宣言
#   （P-813, P-814, P-817, P-819, P-820）


def known_issue(case_id: str, *, kind: str, xsd_engine: str = "frame") -> Optional[str]:
    """該当する既知の不具合があれば xfail の理由文を返す。"""
    if kind == "valid":
        table = VALID_LOAD_KNOWN
    elif kind == "sdk":
        table = SDK_KNOWN
    else:
        table = XSD_VALIDATE_KNOWN if xsd_engine == "validate" else {}
    hit = table.get(case_id)
    return f"既知の不具合 [{hit[0]}] {hit[1]}" if hit else None
