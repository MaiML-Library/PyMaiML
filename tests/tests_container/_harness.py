"""汎用データコンテナ単体テストの共通部品。

全体像
------
1. XSD判定（``xsd_verdict``）
   実施要領の「XMLの外枠例」<test …> に断片を挿入し、PyMaiML同梱の
   maiml-property.xsd を include したテスト用スキーマで検証する。
   libxml2(lxml) は XSD 1.0 の ID/IDREF 制約（未解決IDREF、要素値の
   xs:ID 重複）を判定しないため、実施要領の指示どおり ID/IDREF の対応表で
   補完する（``_idref_findings``）。
   ``engine="validate"`` を選ぶと、断片を MaiML 文書へ埋め込み
   ``pymaiml.validation.validate()`` の判定を使う。

2. SDK判定（test_sdk_cases.py から利用）
   断片を妥当な MaiML 文書（data/results/material の
   genericDataContainerGroup）へ文字列のまま挿入し、
   ``pymaiml.serialization.loads → Domain → dumps → loads`` を行う。
   断片中の id="target" 参照先は materialTemplate の id として用意する。

3. 比較
   - ``xml_snapshot``  : XML要素を「xsi:type・key・属性・value・子要素」の
     辞書へ。value は xsi:type に応じて意味的に正規化（float の INF/NaN、
     decimal、dateTime、base64/hex のバイト列など）。
   - ``domain_snapshot``: Domain オブジェクトを比較可能な値へ（NaN安全）。
"""
from __future__ import annotations

import base64
import binascii
import datetime as dt
import math
import re
import tempfile
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from lxml import etree

import maiml_domain as m
import pymaiml
from pymaiml import serialization

MAIML_NS = "http://www.maiml.org/schemas"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
EX_NS = "urn:maiml-test"
XENC_NS = "http://www.w3.org/2001/04/xmlenc#"
Q = "{%s}" % MAIML_NS
XSI_TYPE = "{%s}type" % XSI_NS
XSI_NIL = "{%s}nil" % XSI_NS

SCHEMA_DIR = Path(pymaiml.__file__).resolve().parent / "schema" / "MaiML-Schema-1_0"
TARGET_ID = "target"
from pymaiml.builders import LIFECYCLE_NS  # noqa: E402

# 外枠例の ex/xenc に加え、基本文書の event が使う lifecycle を宣言する
NAMESPACES = {"ex": EX_NS, "xenc": XENC_NS, "lifecycle": LIFECYCLE_NS}

# ---------------------------------------------------------------------------
# 1. XSD判定
# ---------------------------------------------------------------------------

FRAME_TEMPLATE = (
    '<test xmlns="{maiml}" xmlns:xsi="{xsi}" xmlns:ex="{ex}" xmlns:xenc="{xenc}" id="target">'
    "{fragment}</test>"
)


def frame_document(fragment: str) -> str:
    return FRAME_TEMPLATE.format(maiml=MAIML_NS, xsi=XSI_NS, ex=EX_NS, xenc=XENC_NS,
                                 fragment=fragment)


@lru_cache(maxsize=None)
def _frame_schema() -> etree.XMLSchema:
    """外枠<test>用のテストスキーマ（同梱 maiml-property.xsd を include）。"""
    wrapper = f"""<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"
        xmlns="{MAIML_NS}" targetNamespace="{MAIML_NS}" elementFormDefault="qualified">
      <xs:include schemaLocation="{(SCHEMA_DIR / 'maiml-property.xsd').as_uri()}"/>
      <xs:element name="test">
        <xs:complexType>
          <xs:sequence><xs:group ref="genericDataContainerGroup"/></xs:sequence>
          <xs:attribute name="id" type="xs:ID"/>
        </xs:complexType>
      </xs:element>
    </xs:schema>"""
    return etree.XMLSchema(etree.fromstring(wrapper.encode("utf-8")))


def _strict_parser() -> etree.XMLParser:
    # 外部実体を解決しない。recover=False で整形式でない入力は例外になる。
    return etree.XMLParser(resolve_entities=False, no_network=True, recover=False,
                           remove_blank_text=False)


_ID_VALUE_TYPES = {"idType"}
_IDREF_VALUE_TYPES = {"idRefType", "idRefListType", "contentIdRefListType"}


def _idref_findings(root: etree._Element) -> List[str]:
    """XSD 1.0 の cvc-id.1/cvc-id.2（未解決IDREF・ID重複）を補完判定する。

    lxml(libxml2) は属性の xs:ID 重複は検出するが、要素値（idType の value）
    の ID 重複と、未解決の IDREF（content/@ref、idRef系の value）は検出しない。
    """
    ids: List[str] = []
    refs: List[Tuple[str, str]] = []
    for el in root.iter(etree.Element):
        local = etree.QName(el).localname
        if el is root and el.get("id"):
            ids.append(el.get("id"))
        if local in ("property", "content", "uncertainty"):
            xsi_type = el.get(XSI_TYPE)
            if local == "content":
                if el.get("id"):
                    ids.append(el.get("id"))
                if el.get("ref"):
                    refs.append((el.get("ref"), f"<content ref={el.get('ref')!r}>"))
            for v in el.findall(Q + "value"):
                if v.get(XSI_NIL) == "true":
                    continue
                text = (v.text or "").strip()
                if xsi_type in _ID_VALUE_TYPES and text:
                    ids.append(text)
                elif xsi_type in _IDREF_VALUE_TYPES:
                    refs.extend((tok, f"{xsi_type} value") for tok in text.split())
    findings = []
    seen = set()
    for i in ids:
        if i in seen:
            findings.append(f"cvc-id.2: ID {i!r} が重複しています")
        seen.add(i)
    for ref, where in refs:
        if ref not in seen:
            findings.append(f"cvc-id.1: {where} の IDREF {ref!r} の参照先がありません")
    return findings


def xsd_verdict_frame(fragment: str) -> Tuple[str, List[str]]:
    """外枠＋テストスキーマで判定。戻り値 ("OK"/"NG", 理由リスト)。"""
    try:
        doc = etree.fromstring(frame_document(fragment).encode("utf-8"), parser=_strict_parser())
    except etree.XMLSyntaxError as e:
        return "NG", [f"整形式でない: {e}"]
    schema = _frame_schema()
    if not schema.validate(doc):
        return "NG", [f"XSD: {e.message}" for e in schema.error_log]
    extra = _idref_findings(doc)
    return ("NG", extra) if extra else ("OK", [])


def xsd_verdict_validate(fragment: str, *, features: Optional[str]) -> Tuple[str, List[str]]:
    """MaiML文書に埋め込み pymaiml.validation.validate() で判定。"""
    from pymaiml.validation import validate

    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "case.maiml"
        p.write_text(embed_fragment(fragment, features=features), encoding="utf-8")
        result = validate(p)
    errors = [str(f) for f in result.errors]
    return ("OK" if not errors else "NG"), errors


# ---------------------------------------------------------------------------
# 2. MaiML文書の組み立て
# ---------------------------------------------------------------------------

_PLACEHOLDER = "<!--@@FRAGMENT@@-->"


@lru_cache(maxsize=None)
def _base_document(features: Optional[str]) -> str:
    """最小の妥当な maimlRootType 文書（material に挿入位置の目印つき）。

    materialTemplate の id を "target" とし、断片から参照できるようにする。
    id は断片側（item1, c1, c2, dup, seriesTarget 等）と衝突しない名前にする。
    """
    from pymaiml.builders import IdFactory, new_complete_event

    ids = IdFactory()
    u = ids.new_uuid
    nid = lambda p: ids.new_id("zz" + p)  # noqa: E731
    G = lambda: m.GlobalObjectContent(uuid=u())  # noqa: E731

    vendor = m.VendorType(id=nid("vendor"), content=G())
    owner = m.OwnerType(id=nid("owner"), content=G())
    creator = m.CreatorType(id=nid("creator"),
                            vendor_refs=[m.VendorRefType(id=nid("ref"), ref=vendor.id)], content=G())
    document = m.DocumentType(id=nid("doc"), date=dt.datetime(2026, 12, 18, tzinfo=dt.timezone.utc),
                              creators=[creator], vendors=[vendor], owners=[owner], content=G())
    place = m.PlaceType(id=nid("place"))
    trans = m.TransitionType(id=nid("trans"))
    arc = m.ArcType(id=nid("arc"), source=place.id, target=trans.id)
    pnml = m.PnmlType(id=nid("pnml"), places=[place], transitions=[trans], arcs=[arc], content=G())
    instr = m.InstructionType(id=nid("instr"),
                              transition_refs=[m.TransitionRefType(id=nid("ref"), ref=trans.id)], content=G())
    program = m.ProgramType(id=nid("program"), instructions=[instr], content=G())
    method = m.MethodType(id=nid("method"), pnmls=[pnml], programs=[program], content=G())
    mt = m.MaterialTemplateType(id=TARGET_ID,
                                place_refs=[m.PlaceRefType(id=nid("ref"), ref=place.id)], content=G())
    protocol = m.ProtocolType(id=nid("protocol"), methods=[method], material_templates=[mt], content=G())
    material = m.MaterialType(id=nid("material"), ref=mt.id, content=G())
    results = m.ResultsType(id=nid("results"), materials=[material], content=G())
    data = m.DataType(id=nid("data"), results_list=[results], content=G())
    event = new_complete_event(nid("event"), instr.id, id_factory=ids)
    trace = m.TraceType(id=nid("trace"), ref=program.id, events=[event], content=G())
    log = m.LogType(id=nid("log"), ref=method.id, traces=[trace], content=G())
    event_log = m.EventLogType(id=nid("eventlog"), logs=[log], content=G())
    root = m.MaimlRootType(document=document, protocol=protocol, data=data, event_log=event_log,
                           features=features)

    xml = serialization.dumps(root, extra_namespaces=dict(NAMESPACES), pretty=False)
    assert xml.count("</material>") == 1
    return xml.replace("</material>", _PLACEHOLDER + "</material>")


def embed_fragment(fragment: str, *, features: Optional[str] = None) -> str:
    """断片を（エスケープ・空白・CDATAを含め）文字列のまま material に挿入する。"""
    return _base_document(features).replace(_PLACEHOLDER, fragment)


def fragment_containers(loaded: "serialization.LoadedMaiml") -> List[Any]:
    """読み込んだ文書から、挿入した断片に当たる Domain オブジェクトを出現順に返す。"""
    content = loaded.root.data.results_list[0].materials[0].content
    return list(content.properties) + list(content.contents)


def output_container_elements(xml_text: str) -> List[etree._Element]:
    """dumps() 出力から material 直下の property/content 要素を返す（厳格パース）。"""
    root = etree.fromstring(xml_text.encode("utf-8"), parser=_strict_parser())
    mat = root.find(f"{Q}data/{Q}results/{Q}material")
    return [c for c in mat if isinstance(c.tag, str) and etree.QName(c).localname in ("property", "content")]


def source_container_elements(fragment: str) -> List[etree._Element]:
    root = etree.fromstring(frame_document(fragment).encode("utf-8"), parser=_strict_parser())
    return [c for c in root if isinstance(c.tag, str)]


# ---------------------------------------------------------------------------
# 3. 比較：XMLスナップショット（意味的正規化）
# ---------------------------------------------------------------------------

_STRING_EXACT = {"stringType", "stringEnumType"}
_LIST_HINT = re.compile(r"List(Type)?$")


class _NaN:
    """NaN 同士を等しいとみなすための目印（== は使わず math.isnan で判定）。"""
    def __eq__(self, other): return isinstance(other, _NaN)
    def __hash__(self): return 0
    def __repr__(self): return "NaN"


def _norm_float(tok: str):
    t = tok.strip()
    v = {"INF": math.inf, "+INF": math.inf, "-INF": -math.inf}.get(t)
    if v is None:
        if t == "NaN":
            return _NaN()
        v = float(t)
    if math.isnan(v):
        return _NaN()
    # 負のゼロを区別する
    return ("-0" if v == 0 and math.copysign(1, v) < 0 else v)


def _norm_datetime(tok: str):
    t = tok.strip().replace("Z", "+00:00")
    try:
        return dt.datetime.fromisoformat(t)
    except ValueError:
        return t


def norm_token(tok: str, xsi_type: str):
    """1字句を xsi:type に従って正規化する（往復比較用）。"""
    t = (xsi_type or "").lower()
    try:
        if "boolean" in t:
            return {"true": True, "1": True, "false": False, "0": False}.get(tok.strip(), tok)
        if "datetime" in t:
            return _norm_datetime(tok)
        if "base64" in t:
            return base64.b64decode("".join(tok.split()), validate=True)
        if "hexbinary" in t:
            return binascii.unhexlify(tok.strip())
        if "decimal" in t:
            return Decimal(tok.strip())
        if "double" in t or "float" in t:
            return _norm_float(tok)
        if any(k in t for k in ("long", "short", "byte", "int")):
            return int(tok.strip())
        if "uuid" in t:
            return tok.strip().lower()
    except (ValueError, InvalidOperation, binascii.Error):
        return ("<invalid>", tok)
    return tok


def norm_value_text(text: str, xsi_type: str):
    """<value> 1個分の文字列を正規化。List型は空白区切りの各要素を正規化。"""
    t = xsi_type or ""
    if t in _STRING_EXACT:
        return text                       # 空白・改行を含め完全一致
    if _LIST_HINT.search(t):
        return tuple(norm_token(tok, t) for tok in text.split())
    if "base64" in t.lower():
        return norm_token(text, t)        # 字句内の空白・改行はデコード時に除去
    if t == "tokenType":
        return " ".join(text.split())
    return norm_token(text.strip(), t)   # whiteSpace=collapse の型


def _norm_attr(name: str, value: str):
    if name == "scaleFactor":
        try:
            return _norm_float(value)
        except ValueError:
            return value
    if name == "size":
        try:
            return int(value)
        except ValueError:
            return value
    return value


def value_text(v: etree._Element) -> str:
    """value 要素の文字データ（コメント・PIは除外し、CDATA は文字として含める）。"""
    return v.xpath("string()")


def xml_snapshot(el: etree._Element) -> Dict[str, Any]:
    local = etree.QName(el).localname
    xsi_type = el.get(XSI_TYPE)
    snap: Dict[str, Any] = {
        "tag": local,
        "xsi:type": xsi_type,
        "key": el.get("key"),
        "attrs": {k: _norm_attr(k, v) for k, v in el.attrib.items()
                  if k not in (XSI_TYPE, "key")},
        "description": None,
        "values": [],
        "children": [],
        "encryption": [],
    }
    for c in el:
        if not isinstance(c.tag, str):
            continue
        name = etree.QName(c).localname
        if name == "description":
            snap["description"] = c.xpath("string()")
        elif name == "value":
            if c.get(XSI_NIL) == "true":
                snap["values"].append("<nil>")
            else:
                snap["values"].append(norm_value_text(value_text(c), xsi_type))
        elif name in ("uncertainty", "property", "content"):
            snap["children"].append(xml_snapshot(c))
        elif name in ("childUri", "childHash", "childUuid"):
            snap["encryption"].append((name, (c.text or "").strip()))
        elif name == "EncryptedData":
            snap["encryption"].append((name, _ns_tree(c)))
    return snap


def _ns_tree(el: etree._Element):
    """接頭辞に依存しない木の比較用表現（展開名・属性・文字データ・子要素）。

    xenc:EncryptedData が ns0:EncryptedData のように接頭辞だけ変わるのは
    XMLとして同一なので差とみなさない。
    """
    return (el.tag, tuple(sorted(el.attrib.items())), (el.text or "").strip(),
            tuple(_ns_tree(c) for c in el if isinstance(c.tag, str)))


def raw_values(el: etree._Element) -> List[Optional[str]]:
    """value 要素の字句（そのまま）。nil は None。"""
    out = []
    for c in el.findall(Q + "value"):
        out.append(None if c.get(XSI_NIL) == "true" else value_text(c))
    return out


# ---------------------------------------------------------------------------
# 4. 比較：Domainスナップショット
# ---------------------------------------------------------------------------

def domain_snapshot(obj: Any) -> Any:
    if isinstance(obj, float):
        return _norm_float(repr(obj)) if not math.isnan(obj) else _NaN()
    if isinstance(obj, (str, int, bool, bytes, Decimal, dt.datetime)) or obj is None:
        return obj
    if isinstance(obj, (list, tuple)):
        return [domain_snapshot(x) for x in obj]
    if isinstance(obj, dict):
        return {k: domain_snapshot(v) for k, v in obj.items()}
    if hasattr(obj, "__dict__"):
        snap = {}
        for k, v in vars(obj).items():
            if k.startswith("__"):
                continue
            if k == "encrypted_data" and isinstance(v, str):
                # EncryptedData は XML 文字列で保持される。接頭辞の違いは無視して比較する
                snap[k] = _ns_tree(etree.fromstring(v.encode("utf-8")))
            else:
                snap[k] = domain_snapshot(v)
        return (type(obj).__name__, snap)
    return str(obj)


def scalar_or_values(obj: Any):
    """Domain の値。List型は values、スカラー型は value。"""
    if hasattr(obj, "values"):
        return list(obj.values or [])
    return getattr(obj, "value", None)


def set_first_value(obj: Any, new) -> None:
    if hasattr(obj, "values"):
        vals = list(obj.values)
        vals[0] = new
        obj.values = vals
    else:
        obj.value = new
