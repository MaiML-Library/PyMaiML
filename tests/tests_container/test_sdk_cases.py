"""SDKケース：pymaiml.serialization の loads / dumps の振る舞い。

対象: G列が「SDK」で始まる全ケース（3シート）。分類ごとの確認内容:

    SDK往復                  loads → Domain → dumps → loads。
                             共通確認 ①出力が整形式 ②元断片と出力の「xsi:type・key・
                             属性・value（型に応じた意味比較）・子要素」が一致
                             ③1回目と2回目の Domain が一致。
                             さらにG列の確認内容に応じた個別確認（字句保持・特殊値・
                             nil・空文字・属性編集・QName解決など）を追加する。
    SDK往復（pretty=True/False）  上記を pretty=True と False の両方で実施。
    SDK読み込み              往復＋読み込んだ Python 値の型・値を確認。
    SDK読み込み（異常系）    loads が例外で拒否し Domain を生成しないこと。
    SDK出力                  Domain で値を設定して dumps → 整形式・再読込で同一。
    SDK出力（異常系）        XML 1.0 で表せない値を dumps が拒否すること。
"""
from __future__ import annotations

import base64
import math
from decimal import Decimal
from typing import Callable, List, Optional

import pytest
from lxml import etree

import _harness as h
from _cases import Case
from pymaiml import serialization


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def test_sdk_case(sdk_case: Case):
    case = sdk_case
    cat = case.category
    if cat == "SDK読み込み（異常系）":
        _check_load_reject(case)
    elif cat == "SDK出力（異常系）":
        _check_dump_reject(case)
    elif cat == "SDK出力":
        _check_dump_value(case)
    elif cat.startswith("SDK往復") or cat == "SDK読み込み":
        prettys = (True, False) if "pretty=True/False" in cat else (True,)
        for pretty in prettys:
            _check_roundtrip(case, pretty=pretty)
    else:  # Excel に新しい分類が増えたら気づけるようにする
        pytest.fail(f"未対応の分類です: {cat!r}")


# ---------------------------------------------------------------------------
# 共通処理
# ---------------------------------------------------------------------------

def _load(case: Case):
    xml = h.embed_fragment(case.fragment, features=case.nested_features)
    try:
        return serialization.loads(xml)
    except Exception as e:  # 読み込み失敗はそのままテスト失敗として理由を残す
        pytest.fail(f"loads() が例外を送出: {type(e).__name__}: {e}")


def _dump(loaded, *, pretty: bool = True) -> str:
    try:
        return serialization.dumps(loaded.root, extra_namespaces=loaded.namespaces, pretty=pretty)
    except Exception as e:
        pytest.fail(f"dumps() が例外を送出: {type(e).__name__}: {e}")


def _parse_output(xml_out: str) -> List[etree._Element]:
    try:
        return h.output_container_elements(xml_out)
    except etree.XMLSyntaxError as e:
        pytest.fail(f"dumps() の出力が整形式のXMLではない: {e}")


def _desc(case: Case, *phrases: str) -> bool:
    return any(p in case.description for p in phrases)


# ---------------------------------------------------------------------------
# SDK読み込み（異常系）
# ---------------------------------------------------------------------------

def _check_load_reject(case: Case):
    xml = h.embed_fragment(case.fragment, features=case.nested_features)
    try:
        loaded = serialization.loads(xml)
    except Exception:
        accepted = False
    else:
        accepted = True
    if case.expected == "NG":
        assert not accepted, (
            "loads() が入力を拒否せず Domain を生成した: "
            f"{h.fragment_containers(loaded)!r}"
        )
    else:
        assert accepted, "loads() が入力を拒否した"


# ---------------------------------------------------------------------------
# SDK出力
# ---------------------------------------------------------------------------

# G列の文章で指定された設定値（Excelの記載と対応）
_OUTPUT_VALUES = {
    "stringType": '<a & b> ]]> "x"',               # P-876
    "base64BinaryType": bytes([0x41, 0x01, 0x42, 0x00]),  # P-902 → QQFCAA==
}


def _check_dump_value(case: Case):
    loaded = _load(case)
    obj = h.fragment_containers(loaded)[0]
    xsi_type = h.source_container_elements(case.fragment)[0].get(h.XSI_TYPE)
    new = _OUTPUT_VALUES[xsi_type]
    h.set_first_value(obj, new)

    xml_out = _dump(loaded)
    out_el = _parse_output(xml_out)[0]
    raw = h.raw_values(out_el)
    if isinstance(new, bytes):
        assert raw == [base64.b64encode(new).decode("ascii")], f"base64 出力が想定と異なる: {raw}"
    else:
        assert "]]>" not in xml_out, "「]]>」がエスケープされずに出力された"
        assert raw == [new], f"出力の文字データが設定値と異なる: {raw!r}"

    again = h.fragment_containers(serialization.loads(xml_out))[0]
    assert h.scalar_or_values(again) == new, "再読込した値が設定値と異なる"


def _check_dump_reject(case: Case):
    loaded = _load(case)
    obj = h.fragment_containers(loaded)[0]
    h.set_first_value(obj, "A\x01B")          # P-877：XML 1.0 で使用できない U+0001
    try:
        xml_out = serialization.dumps(loaded.root, extra_namespaces=loaded.namespaces)
    except Exception:
        return  # 拒否された（期待どおり）
    try:
        h.output_container_elements(xml_out)
        detail = "整形式のXMLが出力された（U+0001 が欠落・置換された可能性）"
    except etree.XMLSyntaxError as e:
        detail = f"整形式でないXMLを出力した: {e}"
    pytest.fail(f"dumps() が例外を送出せず出力した — {detail}")


# ---------------------------------------------------------------------------
# SDK往復
# ---------------------------------------------------------------------------

def _edit_for(case: Case) -> Optional[Callable]:
    """出力前に Domain を編集するケースの編集内容（G列の記載に対応）。"""
    if _desc(case, "数値編集後の出力"):
        def edit(obj):
            old = h.scalar_or_values(obj)
            first = old[0] if isinstance(old, list) else old
            h.set_first_value(obj, Decimal("8.0") if isinstance(first, Decimal) else
                              (8 if isinstance(first, int) else 8.0))
        return edit
    if _desc(case, "unitsのみをumへ"):
        return lambda obj: setattr(obj, "units", "um")
    if _desc(case, "scaleFactorのみを1e-6へ"):
        return lambda obj: setattr(obj, "scale_factor", 1e-6)
    if _desc(case, "unitsとscaleFactorを同時に変更"):
        def edit(obj):
            obj.units = "um"
            obj.scale_factor = 1e-6
        return edit
    return None


def _check_roundtrip(case: Case, *, pretty: bool):
    tag = f"[pretty={pretty}] "
    src_els = h.source_container_elements(case.fragment)
    loaded = _load(case)
    objs = h.fragment_containers(loaded)
    assert len(objs) == len(src_els), tag + f"読み込んだコンテナ数が {len(objs)} 件（断片は {len(src_els)} 件）"
    first_snapshot = h.domain_snapshot(objs)

    edit = _edit_for(case)
    if edit:
        edit(objs[0])

    xml_out = _dump(loaded, pretty=pretty)
    out_els = _parse_output(xml_out)
    reloaded = h.fragment_containers(serialization.loads(xml_out))

    src, out, obj = src_els[0], out_els[0], objs[0]
    xsi_type = src.get(h.XSI_TYPE)

    # ---- 共通確認（編集なしのケース） ----------------------------------------
    if edit is None:
        exp = [h.xml_snapshot(e) for e in src_els]
        act = [h.xml_snapshot(e) for e in out_els]
        assert act == exp, tag + f"再出力した断片が元と一致しない\n  元  : {exp}\n  出力: {act}"
        assert h.domain_snapshot(reloaded) == first_snapshot, tag + "再読込した Domain が一致しない"

    # 文字列型は Domain 上の値も字句どおり（空白・改行・特殊文字を変換しない）
    if xsi_type == "stringType" and h.raw_values(src) and h.raw_values(src)[0] is not None:
        assert obj.value == h.raw_values(src)[0], tag + f"読み込んだ文字列が異なる: {obj.value!r}"
    # base64 はバイト列で保持し、文字列へ自動変換しない
    if "base64" in (xsi_type or "").lower():
        vals = h.scalar_or_values(obj)
        for v in (vals if isinstance(vals, list) else [vals]):
            assert isinstance(v, (bytes, bytearray)), tag + f"base64 の値がバイト列でない: {type(v).__name__}"

    # ---- G列の確認内容ごとの個別確認 ------------------------------------------
    d = case.description
    if "字句表現保持" in d:
        _assert_same_lexical(src, out, tag)
        for v in _as_list(h.scalar_or_values(obj)):
            assert isinstance(v, (int, float, Decimal)) and not isinstance(v, bool), \
                tag + f"数値型で保持されていない: {type(v).__name__}"

    if "数値編集後の出力" in d:
        src_tokens = " ".join(h.raw_values(src)).split()
        out_tokens = " ".join(h.raw_values(out)).split()
        assert float(out_tokens[0]) == 8.0, tag + f"編集後の値 8.0 が出力されない: {out_tokens}"
        assert out_tokens[0] != src_tokens[0], tag + "古い字句で上書きされた"
        assert [h.norm_token(t, xsi_type) for t in out_tokens[1:]] == \
               [h.norm_token(t, xsi_type) for t in src_tokens[1:]], tag + "編集していない要素が変化した"

    if 'scaleFactor="1e-9"の取り扱い' in d:
        assert isinstance(obj.scale_factor, float) and obj.scale_factor == 1e-9, \
            tag + f"scaleFactor が float 1e-09 で読み込まれない: {obj.scale_factor!r}"
        assert out.get("scaleFactor") == "1e-9", tag + f"scaleFactor の字句が変化: {out.get('scaleFactor')!r}"

    if "特殊値・字句表現" in d:
        _assert_same_lexical(src, out, tag)
        _assert_special_value(_as_list(h.scalar_or_values(obj))[-1], " ".join(h.raw_values(src)).split()[-1], tag)

    if "value省略の保持" in d:
        assert h.scalar_or_values(obj) in (None, []), tag + "value 省略が値なしとして保持されない"
        assert out.find(h.Q + "value") is None, tag + "value 要素が出力された"

    if "nilの扱い" in d:
        assert h.scalar_or_values(obj) in (None, []), tag + "nil が値なしとして読み込まれない"
        assert h.raw_values(out) == [None], tag + 'xsi:nil="true" が出力されない'

    if 'xsi:nil="false"の値' in d:
        assert obj.value == 0 and type(obj.value) is int, tag + f"0(int) として読み込まれない: {obj.value!r}"
        assert h.raw_values(out) == ["0"], tag + f"値 0 が出力されない: {h.raw_values(out)}"

    if "falseの型付き読み込み" in d:
        assert obj.value is False, tag + f"False として読み込まれない: {obj.value!r}"
        assert h.raw_values(out) == ["false"], tag + f"false が出力されない: {h.raw_values(out)}"

    if "1/0の型付き読み込み" in d:
        exp = [h.norm_token(t, xsi_type) for t in " ".join(h.raw_values(src)).split()]
        got = _as_list(h.scalar_or_values(obj))
        assert all(type(v) is bool for v in got) and got == exp, tag + f"bool で読み込まれない: {got!r}"

    if "空文字の保持" in d:
        assert obj.value == "", tag + f"空文字として読み込まれない: {obj.value!r}"
        assert h.raw_values(out) == [""], tag + "空の value 要素が出力されない"

    if "特殊文字" in d:
        assert "]]>" not in xml_out, tag + "「]]>」がそのまま出力された"

    if "units×scaleFactor×value" in d:
        _assert_same_lexical(src, out, tag)
        for attr, py in (("units", "units"), ("scaleFactor", "scale_factor")):
            if not _attr_was_edited(d, attr):
                # 未編集の属性は値として不変であること（字句の正規化は P-786 等で別途確認）
                assert h._norm_attr(attr, out.get(attr) or "") == h._norm_attr(attr, src.get(attr) or ""), \
                    tag + f"未編集の {attr} が変化: {src.get(attr)!r} → {out.get(attr)!r}"
            else:
                assert h._norm_attr(attr, out.get(attr) or "") == h._norm_attr(attr, str(getattr(obj, py))), \
                    tag + f"編集した {attr} が出力されない: {out.get(attr)!r}"

    if "key×QName型のvalue" in d:
        for s_tok, o_tok, s_v, o_v in zip(" ".join(h.raw_values(src)).split(),
                                          " ".join(h.raw_values(out)).split(),
                                          src.findall(h.Q + "value"), out.findall(h.Q + "value")):
            assert _resolve_qname(o_tok, o_v) == _resolve_qname(s_tok, s_v), \
                tag + f"QName {o_tok!r} が元と同じ展開名に解決できない"


# ---------------------------------------------------------------------------
# 個別確認の補助
# ---------------------------------------------------------------------------

def _as_list(v):
    return v if isinstance(v, list) else [v]


def _assert_same_lexical(src, out, tag):
    assert h.raw_values(out) == h.raw_values(src), \
        tag + f"value の字句が保持されない: 元 {h.raw_values(src)!r} → 出力 {h.raw_values(out)!r}"


def _assert_special_value(v, lexical: str, tag):
    if lexical in ("INF", "+INF"):
        ok = isinstance(v, float) and math.isinf(v) and v > 0
    elif lexical == "-INF":
        ok = isinstance(v, float) and math.isinf(v) and v < 0
    elif lexical == "NaN":
        ok = isinstance(v, float) and math.isnan(v)
    elif float(lexical) == 0:
        ok = isinstance(v, float) and v == 0 and math.copysign(1, v) == math.copysign(1, float(lexical))
    else:
        ok = float(v) == float(lexical)
    assert ok, tag + f"{lexical} が想定の値で読み込まれない: {v!r}"


def _attr_was_edited(desc: str, attr: str) -> bool:
    if "同時に変更" in desc:
        return True
    return f"{attr}のみ" in desc


def _resolve_qname(token: str, el: etree._Element):
    prefix, _, local = token.rpartition(":")
    return (el.nsmap.get(prefix or None), local)
