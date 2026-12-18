"""load()/loads() は先に validation で判定し、妥当な入力だけを Domain へ変換する。

設計:
- MaiML として妥当かの判定は pymaiml.validation だけが行う。
- load()/loads() は validate=True（既定）で検証し、エラーがあれば
  MaimlValidationError（ValueError のサブクラス、.result に ValidationResult）を送出。
  警告・参考情報では止めない。validate=False は検証を省く（自己責任）。
- 妥当な入力は、値の種類によらず読み込めて、内容を失わずに再出力できる。
"""
from __future__ import annotations

import datetime as dt
import math
import zipfile

import pytest

from pymaiml import query, serialization
from pymaiml.builders import LIFECYCLE_NS
from pymaiml.serialization import MaimlValidationError
from pymaiml.validation import ValidationResult, validate, validate_bytes

NAMESPACES = {"ex": "urn:maiml-test", "lifecycle": LIFECYCLE_NS}


@pytest.fixture
def base_xml(minimal_root):
    return serialization.dumps(minimal_root, extra_namespaces=NAMESPACES, pretty=False)


@pytest.fixture
def embed(base_xml):
    assert base_xml.count("</material>") == 1

    def _embed(fragment: str) -> str:
        return base_xml.replace("</material>", fragment + "</material>")
    return _embed


def _container(loaded):
    c = loaded.root.data.results_list[0].materials[0].content
    return (list(c.properties) + list(c.contents))[0]


def _out(loaded) -> str:
    return serialization.dumps(loaded.root, extra_namespaces=loaded.namespaces, pretty=False)


# ---------------------------------------------------------------------------
# 判定は validation、load は止めるだけ
# ---------------------------------------------------------------------------

def test_valid_document_loads_and_carries_validation_result(base_xml):
    loaded = serialization.loads(base_xml)
    assert isinstance(loaded.validation, ValidationResult)
    assert loaded.validation.ok


@pytest.mark.parametrize("fragment, code", [
    ('<property xsi:type="intType" key="ex:test"><value>abc</value></property>', "XSD-01"),
    ('<property xsi:type="stringType" key="ex:test"><value>A</value><value>B</value></property>', "XSD-01"),
    ('<property xsi:type="stringType" key="missing:test"><value>A</value></property>', "XSD-01"),
    ('<content xsi:type="contentStringListType" key="ex:a" ref="nowhere"><value>A</value></content>', "REF-01"),
    ('<property xsi:type="idRefType" key="ex:a"><value>nowhere</value></property>', "REF-04"),
    ('<property xsi:type="stringType" key="ex:test"><value>A</property>', "XML-01"),
])
def test_invalid_input_is_rejected_with_validation_result(embed, fragment, code):
    with pytest.raises(MaimlValidationError) as excinfo:
        serialization.loads(embed(fragment))
    err = excinfo.value
    assert isinstance(err, ValueError)
    assert code in {f.code for f in err.result.errors}


def test_load_and_validate_report_the_same_findings(embed, tmp_path):
    p = tmp_path / "bad.maiml"
    p.write_text(embed('<property xsi:type="intType" key="ex:test"><value>abc</value></property>'),
                 encoding="utf-8")
    with pytest.raises(MaimlValidationError) as excinfo:
        serialization.load(p)
    assert [f.to_dict() for f in excinfo.value.result.findings] == \
           [f.to_dict() for f in validate(p).findings]


def test_warnings_do_not_stop_loading(base_xml, tmp_path):
    p = tmp_path / "sample.xml"           # 拡張子違い → EXT-01 は警告
    p.write_text(base_xml, encoding="utf-8")
    loaded = serialization.load(p)
    assert "EXT-01" in {f.code for f in loaded.validation.warnings}


def test_validate_false_skips_validation(embed):
    xml = embed('<property xsi:type="stringType" key="ex:test" foo="x"><value>A</value></property>')
    with pytest.raises(MaimlValidationError):          # 未定義の属性 foo → XSD 上は不正
        serialization.loads(xml)
    loaded = serialization.loads(xml, validate=False)
    assert loaded.validation is None


def test_validate_bytes_matches_validate_for_files(embed, tmp_path):
    xml = embed('<property xsi:type="idRefType" key="ex:a"><value>nowhere</value></property>')
    p = tmp_path / "x.maiml"
    p.write_text(xml, encoding="utf-8")
    assert [f.to_dict() for f in validate_bytes(xml).findings] == \
           [f.to_dict() for f in validate(p).findings]


def test_load_reads_maiml_zip(base_xml, tmp_path):
    p = tmp_path / "sample.maiml.zip"
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("sample.maiml", base_xml)
    loaded = serialization.load(p)
    assert loaded.validation.ok


def test_query_functions_also_reject_invalid_input(embed):
    with pytest.raises(MaimlValidationError):
        query.get_keys(embed('<property xsi:type="intType" key="ex:test"><value>abc</value></property>'))


# ---------------------------------------------------------------------------
# validation：ID / IDREF 型の value（libxml2 が判定しない XSD 制約）
# ---------------------------------------------------------------------------

def test_idref_value_to_existing_id_is_valid(embed):
    frag = ('<content xsi:type="contentStringListType" key="ex:a" id="c1"><value>A</value></content>')
    frag = ('<property xsi:type="idRefListType" key="ex:r"><value>c1</value></property>') + frag
    assert validate_bytes(embed(frag)).ok


def test_duplicate_id_given_by_idtype_value_is_an_error(embed):
    frag = ('<property xsi:type="idType" key="ex:i"><value>c1</value></property>'
            '<content xsi:type="contentStringListType" key="ex:a" id="c1"><value>A</value></content>')
    assert "ID-01" in {f.code for f in validate_bytes(embed(frag)).errors}


# ---------------------------------------------------------------------------
# 妥当な入力は読み込めて、内容を失わない
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("lexical, expected", [("true", True), ("1", True), ("false", False), ("0", False)])
def test_boolean_lexical_forms(embed, lexical, expected):
    loaded = serialization.loads(embed(
        f'<property xsi:type="booleanType" key="ex:test"><value>{lexical}</value></property>'))
    assert _container(loaded).value is expected


@pytest.mark.parametrize("lexical, expected", [
    ("2026-12-18T00:00:00Z", dt.datetime(2026, 12, 18, tzinfo=dt.timezone.utc)),
    ("2026-12-18T03:15:00.5Z", dt.datetime(2026, 12, 18, 3, 15, 0, 500000, tzinfo=dt.timezone.utc)),
    ("2026-12-18T08:15:30.1234567+09:00",
     dt.datetime(2026, 12, 18, 8, 15, 30, 123456, tzinfo=dt.timezone(dt.timedelta(hours=9)))),
    ("2026-12-18T24:00:00", dt.datetime(2026, 12, 19)),
    ("2026-12-18T08:15:30", dt.datetime(2026, 12, 18, 8, 15, 30)),
])
def test_datetime_lexical_forms_load_and_round_trip(embed, lexical, expected):
    """Python 3.9/3.10 の fromisoformat() に依存せずに読み、元の字句で書き戻す。"""
    loaded = serialization.loads(embed(
        f'<property xsi:type="dateTimeType" key="ex:test"><value>{lexical}</value></property>'))
    assert _container(loaded).value == expected
    assert f"<value>{lexical}</value>" in _out(loaded)


@pytest.mark.parametrize("xsi_type", ["intType", "decimalType", "floatType", "booleanType",
                                      "dateTimeType", "uuidType", "idType", "languageType",
                                      "qualifiedNameType"])  # stringType は nillable でない
def test_nil_value_loads_as_none_and_round_trips(embed, xsi_type):
    loaded = serialization.loads(embed(
        f'<property xsi:type="{xsi_type}" key="ex:test"><value xsi:nil="true"/></property>'))
    assert _container(loaded).value is None
    out = _out(loaded)
    assert '<value xsi:nil="true" />' in out or '<value xsi:nil="true"/>' in out
    assert serialization.loads(out).validation.ok


def test_nil_and_absent_value_are_kept_distinct(embed):
    loaded = serialization.loads(embed(
        '<property xsi:type="intType" key="ex:a"/>'
        '<property xsi:type="intType" key="ex:b"><value xsi:nil="true"/></property>'))
    out = _out(loaded)
    assert '<property key="ex:a" xsi:type="intType" />' in out
    assert 'key="ex:b" xsi:type="intType"><value xsi:nil="true" /></property>' in out


def test_setting_a_value_on_a_nil_property_writes_the_value(embed):
    loaded = serialization.loads(embed(
        '<property xsi:type="intType" key="ex:test"><value xsi:nil="true"/></property>'))
    _container(loaded).value = 5
    out = _out(loaded)
    assert "<value>5</value>" in out and "nil" not in out.split('key="ex:test"')[1][:60]


def test_float_special_values_stay_schema_valid(embed):
    loaded = serialization.loads(embed(
        '<property xsi:type="floatType" key="ex:test"><value>NaN</value></property>'))
    assert math.isnan(_container(loaded).value)
    assert serialization.loads(_out(loaded)).validation.ok


@pytest.mark.parametrize("lexical", ["1e-9", "INF", "-INF", "NaN", "1.00", "2"])
def test_scale_factor_keeps_lexical_form_and_stays_schema_valid(embed, lexical):
    loaded = serialization.loads(embed(
        f'<property xsi:type="doubleType" key="ex:test" scaleFactor="{lexical}"><value>1.5</value></property>'))
    out = _out(loaded)
    assert f'scaleFactor="{lexical}"' in out
    assert serialization.loads(out).validation.ok


@pytest.mark.parametrize("new, expected", [(float("inf"), "INF"), (float("-inf"), "-INF"),
                                           (float("nan"), "NaN"), (1e-6, "1e-06")])
def test_edited_scale_factor_is_written_as_xs_double(embed, new, expected):
    loaded = serialization.loads(embed(
        '<property xsi:type="doubleType" key="ex:test" scaleFactor="1e-9"><value>1.5</value></property>'))
    _container(loaded).scale_factor = new
    out = _out(loaded)
    assert f'scaleFactor="{expected}"' in out
    assert serialization.loads(out).validation.ok


# ---------------------------------------------------------------------------
# validation：arc の source/target と event の時刻（Issue #1 高）
# ---------------------------------------------------------------------------

def _replace_first(xml, pattern, repl):
    import re
    new, n = re.subn(pattern, repl, xml, count=1)
    assert n == 1
    return new


def test_arc_with_missing_source_is_an_error(base_xml):
    xml = _replace_first(base_xml, r'(<arc id="[^"]+" source=")[^"]+"', r'\1nowhere"')
    assert "REF-05" in {f.code for f in validate_bytes(xml).errors}


def test_arc_between_two_places_is_an_error(base_xml):
    import re
    place = re.search(r'<place id="([^"]+)"', base_xml).group(1)
    xml = _replace_first(base_xml, r'(<arc id="[^"]+" source="[^"]+" target=")[^"]+"', rf'\g<1>{place}"')
    assert "REF-06" in {f.code for f in validate_bytes(xml).errors}


def test_event_without_timestamp_is_an_error(base_xml):
    xml = _replace_first(base_xml, r'<property key="time:timestamp"[^>]*>.*?</property>', "")
    errors = validate_bytes(xml).errors
    assert "EVT-03" in {f.code for f in errors}
    with pytest.raises(MaimlValidationError):
        serialization.loads(xml)


def test_new_complete_event_has_timestamp():
    from pymaiml.builders import new_complete_event

    when = dt.datetime(2026, 12, 18, 9, 0, tzinfo=dt.timezone.utc)
    ev = new_complete_event("ev1", "instr1", timestamp=when)
    keys = [p.key for p in ev.content.properties]
    assert keys == ["lifecycle:transition", "time:timestamp"]
    assert ev.content.properties[1].value == when


def test_dumps_declares_standard_xes_prefixes_automatically(minimal_root):
    xml = serialization.dumps(minimal_root)                 # extra_namespaces なし
    assert 'xmlns:lifecycle="http://www.xes-standard.org/lifecycle.xesext#"' in xml
    assert 'xmlns:time="http://www.xes-standard.org/time.xesext#"' in xml
    assert serialization.loads(xml).validation.ok


# ---------------------------------------------------------------------------
# <value> の複数記述・stringEnumType・名前空間宣言・範囲外の日時
# ---------------------------------------------------------------------------

def test_multiple_list_values_are_concatenated_and_regrouped(embed):
    loaded = serialization.loads(embed(
        '<content xsi:type="contentIntListType" key="ex:test" size="4"><value>1 2</value><value>3 4</value></content>'))
    assert _container(loaded).values == [1, 2, 3, 4]
    assert "<value>1 2</value><value>3 4</value>" in _out(loaded)


def test_string_enum_values_are_not_split_on_spaces(embed):
    loaded = serialization.loads(embed(
        '<property xsi:type="stringEnumType" key="ex:test"><value>A B</value><value>C</value></property>'))
    obj = _container(loaded)
    assert obj.values == ["A B", "C"]
    obj.values = ["X Y", "Z"]                                  # 編集後も1値1要素
    assert "<value>X Y</value><value>Z</value>" in _out(loaded)


def test_element_level_namespace_declaration_is_kept(embed):
    loaded = serialization.loads(embed(
        '<property xsi:type="qualifiedNameType" key="ex:test" xmlns:other="urn:other">'
        '<value>other:sample</value></property>'))
    out = _out(loaded)
    assert 'xmlns:other="urn:other"' in out
    assert serialization.loads(out).validation.ok


@pytest.mark.parametrize("lexical", ["-0001-01-01T00:00:00", "12026-01-01T00:00:00Z",
                                     "9999-12-31T24:00:00"])
def test_datetime_out_of_python_range_uses_xsd_datetime(embed, lexical):
    import maiml_domain as m

    loaded = serialization.loads(embed(
        f'<property xsi:type="dateTimeType" key="ex:test"><value>{lexical}</value></property>'))
    v = _container(loaded).value
    assert isinstance(v, m.XsdDateTime) and v.lexical == lexical
    _container(loaded).value = m.XsdDateTime("-0002-01-01T00:00:00")   # 編集しても字句で出力
    assert "<value>-0002-01-01T00:00:00</value>" in _out(loaded)
