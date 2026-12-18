"""テストケース定義（Excel）の読み込み。

「汎用データコンテナ単体テストケース」ブックの3シート
（property（コンテナ単体）／content（コンテナ単体）／XML全体検証）を読み、
1行1件の ``Case`` に変換する。Excel を唯一の正とし、テストコード側には
ケースの値（XML断片・期待結果）を持たない。

列構成（B列始まり）:
    B ケースID / C 要素名 / D MaiMLにおける型 / E 対応するXMLの型
    F 付随する属性 / G テストケース・確認内容 / H テスト値（XML断片）
    I 期待結果 / J 実施結果 / K(L) JIS K 0200との差異・前提
"""
from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import List, Optional

SHEET_PROPERTY = "property（コンテナ単体）"
SHEET_CONTENT = "content（コンテナ単体）"
SHEET_WHOLE = "XML全体検証"
CASE_SHEETS = (SHEET_PROPERTY, SHEET_CONTENT, SHEET_WHOLE)

HEADER_ROW = 4          # 「ケースID」見出しの行
COL_RESULT = 10         # J列：実施結果の記入先

DEFAULT_XLSX_NAME = "汎用データコンテナ単体テストケース_base64追加版.xlsx"

_CATEGORY_RE = re.compile(r"^(?P<cat>[^：]+)：")


@dataclass(frozen=True)
class Case:
    case_id: str
    sheet: str
    row: int
    element: str           # property / content
    maiml_type: str        # D列（stringType 等）
    description: str       # G列
    fragment: str          # H列（XML断片）
    expected: str          # "OK" / "NG"
    jis_note: Optional[str]

    # ---- 分類（G列先頭の「XSD：」「SDK往復：」等） -------------------------
    @property
    def category(self) -> str:
        m = _CATEGORY_RE.match(self.description)
        return m.group("cat") if m else ""

    @property
    def is_xsd(self) -> bool:
        return self.category == "XSD"

    @property
    def is_sdk(self) -> bool:
        return self.category.startswith("SDK")

    @property
    def is_whole_document(self) -> bool:
        return self.sheet == SHEET_WHOLE

    @property
    def nested_features(self) -> Optional[str]:
        """ルート<maiml>のfeatures属性の前提（XML全体検証の入れ子ケース）。"""
        if 'features="nested-attributes"を記載' in self.description:
            return "nested-attributes"
        return None

    def __str__(self) -> str:
        return self.case_id


def resolve_xlsx_path(cli_value: Optional[str] = None) -> Path:
    """テストケースExcelの場所を決める。

    優先順: --cases-xlsx > 環境変数 MAIML_CASES_XLSX > このフォルダ直下の既定名
    > このフォルダ直下にある唯一の .xlsx。
    macOS 由来のファイル名は Unicode 正規化（NFD）が異なることがあるため、
    ファイル名は NFC に揃えて比較する。
    """
    for c in (cli_value, os.environ.get("MAIML_CASES_XLSX")):
        if c and Path(c).is_file():
            return Path(c)
    here = Path(__file__).resolve().parent
    books = sorted(p for p in here.glob("*.xlsx") if not p.name.startswith("~$"))
    for p in books:
        if unicodedata.normalize("NFC", p.name) == DEFAULT_XLSX_NAME:
            return p
    if len(books) == 1:
        return books[0]
    raise FileNotFoundError(
        "テストケースのExcelが見つかりません（候補: "
        f"{[p.name for p in books] or 'なし'}）。--cases-xlsx か環境変数 "
        "MAIML_CASES_XLSX で指定するか、Excel を1つだけ "
        f"{here} に置いてください。"
    )


@lru_cache(maxsize=None)
def load_cases(xlsx_path: str) -> List[Case]:
    import openpyxl

    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    cases: List[Case] = []
    for sheet in CASE_SHEETS:
        ws = wb[sheet]
        jis_col = 12 if sheet == SHEET_WHOLE else 11   # 1始まり
        for row_idx, row in enumerate(
                ws.iter_rows(min_row=HEADER_ROW + 1, values_only=True), start=HEADER_ROW + 1):
            row = tuple(row) + (None,) * (12 - len(row))
            case_id = row[1]
            if not case_id or not re.match(r"^[PC]-\d+$", str(case_id).strip()):
                continue
            cases.append(Case(
                case_id=str(case_id).strip(),
                sheet=sheet,
                row=row_idx,
                element=str(row[2]),
                maiml_type=str(row[3]),
                description=str(row[6]),
                fragment=str(row[7]),
                expected=str(row[8]).strip(),
                jis_note=row[jis_col - 1],
            ))
    wb.close()
    return cases
