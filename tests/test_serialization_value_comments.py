"""<value> 内のコメント・処理命令を loads → dumps で保持する（Issue1）。

浮動小数点の字句保持（_FLOAT_LEXEMES）と組み合わせた動作も確認する。

仕様:
- 読み込んだ <value> が1個で、属性・子要素を持たない場合、その内容
  （文字データ・コメント・処理命令の並び）を覚えておく。
- Domain 上の値が読み込み時から変わっていなければ、dumps() はその内容を
  そのまま書き戻す（pretty=True/False のどちらでも）。
- 値を変更した場合は、従来どおり Python の値から出力する（コメントは消える）。
- Domain の値（value/values）は、コメントを除いた文字データから作る。
"""
from __future__ import annotations

import copy
import math

import pytest
from pymaiml import serialization
from pymaiml.builders import LIFECYCLE_NS

@pytest.fixture
def embed(minimal_root):
    """minimal_root を出力し、data の material に <property>/<content> 断片を挿入する。"""
    base = serialization.dumps(
        minimal_root, extra_namespaces={"ex": "urn:maiml-test", "lifecycle": LIFECYCLE_NS}, pretty=False)
    assert base.count("</material>") == 1

    def _embed(fragment: str) -> str:
        return base.replace("</material>", fragment + "</material>")
    return _embed


def _container(loaded):
    c = loaded.root.data.results_list[0].materials[0].content
    return (list(c.properties) + list(c.contents))[0]


def _roundtrip(embed, fragment, pretty=True):
    loaded = serialization.loads(embed(fragment))
    out = serialization.dumps(loaded.root, extra_namespaces=loaded.namespaces, pretty=pretty)
    return loaded, out


@pytest.mark.parametrize("pretty", [True, False])
@pytest.mark.parametrize("xsi_type, expected_value", [
    ("stringType", ""),
    ("stringListType", []),
    ("intListType", []),
    ("base64BinaryType", b""),
])
def test_comment_only_value_is_kept(embed, pretty, xsi_type, expected_value):
    frag = f'<property xsi:type="{xsi_type}" key="ex:test"><value><!-- test code --></value></property>'
    loaded, out = _roundtrip(embed, frag, pretty)
    obj = _container(loaded)
    got = obj.values if hasattr(obj, "values") else obj.value
    assert got == expected_value
    assert "<value><!-- test code --></value>" in out
    # 再読込しても同じ値・同じ内容
    again = serialization.loads(out)
    assert "<value><!-- test code --></value>" in serialization.dumps(
        again.root, extra_namespaces=again.namespaces, pretty=pretty)


@pytest.mark.parametrize("pretty", [True, False])
def test_text_around_comment_is_kept(embed, pretty):
    frag = '<property xsi:type="stringType" key="ex:test"><value>ABC<!-- comment -->DEF</value></property>'
    loaded, out = _roundtrip(embed, frag, pretty)
    assert _container(loaded).value == "ABCDEF"     # 以前は "ABC" だった
    assert "<value>ABC<!-- comment -->DEF</value>" in out


def test_processing_instruction_is_kept(embed):
    frag = '<property xsi:type="stringType" key="ex:test"><value>A<?app hint?>B</value></property>'
    loaded, out = _roundtrip(embed, frag)
    assert _container(loaded).value == "AB"
    assert "<value>A<?app hint?>B</value>" in out


def test_edited_value_is_written_from_python_value(embed):
    frag = '<property xsi:type="stringType" key="ex:test"><value>ABC<!-- comment --></value></property>'
    loaded = serialization.loads(embed(frag))
    _container(loaded).value = "XYZ"
    out = serialization.dumps(loaded.root, extra_namespaces=loaded.namespaces)
    assert "<value>XYZ</value>" in out
    assert "comment" not in out


def test_setting_the_same_value_keeps_original_content(embed):
    frag = '<property xsi:type="stringType" key="ex:test"><value>ABC<!-- c --></value></property>'
    loaded = serialization.loads(embed(frag))
    _container(loaded).value = "ABC"
    out = serialization.dumps(loaded.root, extra_namespaces=loaded.namespaces)
    assert "<value>ABC<!-- c --></value>" in out


@pytest.mark.parametrize("lexical", ["7.50e0", "INF", "-INF", "NaN", "-0.00", "+1.25E+03"])
def test_unedited_float_keeps_lexical_form(embed, lexical):
    frag = f'<property xsi:type="floatType" key="ex:test"><value>{lexical}</value></property>'
    loaded, out = _roundtrip(embed, frag)
    v = _container(loaded).value
    assert isinstance(v, float)
    if lexical == "NaN":
        assert math.isnan(v)
    assert f"<value>{lexical}</value>" in out


def test_edited_float_is_reformatted(embed):
    frag = '<property xsi:type="floatType" key="ex:test"><value>7.50e0<!-- c --></value></property>'
    loaded = serialization.loads(embed(frag))
    _container(loaded).value = 8.0
    out = serialization.dumps(loaded.root, extra_namespaces=loaded.namespaces)
    assert "<value>8.0</value>" in out


@pytest.mark.parametrize("pretty", [True, False])
def test_whitespace_cr_and_special_characters_are_kept(embed, pretty):
    frag = ('<property xsi:type="stringType" key="ex:test">'
            '<value>A&#13;B\n\n &lt;&amp;]]&gt; <!-- c --></value></property>')
    loaded, out = _roundtrip(embed, frag, pretty)
    assert _container(loaded).value == "A\rB\n\n <&]]> "
    again = serialization.loads(out)
    assert _container(again).value == _container(loaded).value
    assert "]]>" not in out.replace("]]&gt;", "")


def test_objects_without_loaded_content_use_normal_output(embed):
    """deepcopy したオブジェクトや新規作成したオブジェクトは従来どおり出力する。"""
    frag = '<property xsi:type="stringType" key="ex:test"><value>ABC<!-- c --></value></property>'
    loaded = serialization.loads(embed(frag))
    mat = loaded.root.data.results_list[0].materials[0].content
    mat.properties[0] = copy.deepcopy(mat.properties[0])
    out = serialization.dumps(loaded.root, extra_namespaces=loaded.namespaces)
    assert "<value>ABC</value>" in out


def test_value_with_attributes_is_not_kept_verbatim(embed):
    frag = '<property xsi:type="intType" key="ex:test"><value xsi:nil="false">0<!-- c --></value></property>'
    loaded, out = _roundtrip(embed, frag)
    assert _container(loaded).value == 0
    assert "<value>0</value>" in out


def test_comment_only_value_of_numeric_scalar_is_still_rejected(embed):
    """<value><!-- … --></value> の intType は空文字なので XSD 上も不正（従来どおり読み込み不可）。"""
    frag = '<property xsi:type="intType" key="ex:test"><value><!-- test code --></value></property>'
    with pytest.raises(ValueError):
        serialization.loads(embed(frag))


def test_output_with_kept_comment_is_schema_valid(embed, tmp_path):
    from pymaiml.validation import validate

    frag = '<property xsi:type="stringType" key="ex:test"><value><!-- test code --></value></property>'
    _, out = _roundtrip(embed, frag)
    p = tmp_path / "out.maiml"
    p.write_text(out, encoding="utf-8")
    result = validate(p)
    assert result.ok, result
