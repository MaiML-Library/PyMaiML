"""
pymaiml.serialization
======================

Converts maiml_domain object trees into real MaiML (JIS K 0200 /
MaiML-Schema-1_0) XML text/files.

maiml_domain deliberately has no XML (de)serialization of its own -- see
its README. This module is the "graduated" version of the throwaway
converter that MaiML-Domain/tests/build_sample_maiml.py used to validate
the domain model during development: the same recursive property/content
handling, but now generalized (via pymaiml._xsi_registry) to cover every
property/content type maiml_domain defines, and extended to cover every
structural element (document/protocol/data/eventLog/pnml), not just the
narrow slice one sample file happened to exercise.

Element ordering in every writer function below follows MaiML-Schema-1_0
directly (maiml.xsd / maiml-document.xsd / maiml-protocol.xsd /
maiml-data.xsd / maiml-eventLog.xsd / maiml-pnml.xsd / maiml-core.xsd /
maiml-property.xsd) -- see the docstring of each _write_* function for the
specific xs:sequence it mirrors.

loads()/load() are the inverse: parse MaiML XML (via lxml, so attribute
namespace maps are easy to inspect) back into a maiml_domain object tree,
returned wrapped in a LoadedMaiml along with the root's own custom
namespace declarations and every id encountered in the file -- both are
needed by the "load an existing protocol, keep it, add new data/eventLog"
workflow: the namespaces so dumps() can be given the same extra_namespaces=
again, and the ids so pymaiml.builders.IdFactory.from_existing_ids() can
avoid generating a new id that collides with one already in the file.

Known limitations (documented rather than silently guessed at):
  - <uncertainty> elements reuse the exact same concrete property/content
    classes as top-level <property>/<content> -- the schema's
    uncertaintyBaseType is the common abstract ancestor of both
    propertyBaseType and contentBaseType (see maiml-property.xsd), so a
    FloatType/ContentFloatListType/etc. instance can be written under
    either tag. _write_property_or_content()/_read_property_or_content()
    take an optional tag= override for exactly this purpose.
  - EncryptionType's ``encrypted_data`` is stored (by maiml_domain) as a
    raw <xenc:EncryptedData> XML string on both the way in and the way
    out; it is not decrypted, inspected, or re-encrypted.
  - Custom key prefixes (e.g. "KYL:Cantilever", "ISO18115-3:Wavenumber")
    must have their namespace declared via ``extra_namespaces`` when
    writing -- MaiML's key attributes are xs:QName, which XSD validation
    rejects if the prefix has no xmlns declaration in scope. loads()
    reports whatever was declared on the root element via
    LoadedMaiml.namespaces so a load-modify-dump round trip can reuse it
    without the caller having to re-track it by hand.
  - document.signature (a <Signature> read back by loads()) is read for
    inspection but never re-emitted by dumps()/dump() -- see dumps()'s
    docstring for why. If you need a signed output, sign the bytes dumps()
    produces with a dedicated external tool, after
    dumping, not before.
  - The original XML float/double value lexeme is retained by the SDK for
    unchanged property/content objects returned by loads(). The Domain still
    stores Python floats; new/copied objects and changed values are formatted
    from their current numeric values. This is not a guarantee of complete
    XML byte/lexical preservation or preservation of numeric precision beyond
    the Domain's existing numeric representation.
  - XML comments and processing instructions written inside a <value> of
    a property/content/uncertainty are kept verbatim by dumps() as long as
    the object's value is unchanged since loads() (only for a single
    <value> without attributes such as xsi:nil). The Domain value is built
    from the character data without the comments. Editing the value drops
    the comment.
  - loads() picks out only the specific XSD elements/attributes it knows
    about; it does not model XML comments or processing instructions at
    all. A load()/dump() round trip therefore silently drops any comments
    or processing instructions the original file had -- this is not a
    lossless-XML-round-trip guarantee, and a comment can carry meaningful
    information (e.g. "this field was intentionally left blank"), not
    just a developer note, so this loss is worth calling out explicitly
    rather than treating it as an obvious side effect of pretty-printing.
"""
from __future__ import annotations

import base64
import binascii
import contextvars
import inspect
import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Union
from weakref import WeakKeyDictionary
from xml.dom import minidom
from xml.etree import ElementTree as ET

from lxml import etree as _lxml_etree

import maiml_domain as m

from ._xml_security import make_untrusted_input_parser
from .validation import MaimlValidationError  # noqa: F401  (再エクスポート)
from ._xsi_registry import class_for_xsi_type, is_content_class, is_list_shaped, xsi_type_for

MAIML_NS = "http://www.maiml.org/schemas"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"

__all__ = ["dumps", "dump", "loads", "load", "LoadedMaiml", "MaimlValidationError"]


# ---------------------------------------------------------------------------
# scalar value formatting
# ---------------------------------------------------------------------------

# The Domain deliberately stores float/double values as Python numbers.
# Keep source lexemes in the SDK, attached to the lifetime of the ORIGINAL
# property/content object without adding fields to the strict Domain model.
# A snapshot guards against re-emitting stale text after an edit. Copies or
# newly constructed objects have no source lexeme and use normal formatting.
_FLOAT_LEXEMES = WeakKeyDictionary()
_FLOAT_TOKEN = re.compile(r"(?:[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?|INF|-INF|NaN)\Z")


def _is_float_type(xsi_type: str) -> bool:
    return "float" in xsi_type.lower() or "double" in xsi_type.lower()


def _float_snapshot(value):
    # float.hex() distinguishes signed zeros, while also making NaN
    # comparable. Include the Python type to detect float -> int edits.
    return (type(value), value.hex() if isinstance(value, float) else value)


def _is_datetime_type(xsi_type: str) -> bool:
    return "datetime" in xsi_type.lower()


def _keeps_lexeme(xsi_type: str) -> bool:
    """元の字句を保持する型（浮動小数点・dateTime）。

    dateTime は "Z" と "+00:00"、小数秒の桁数（Python は6桁まで）、
    "24:00:00"（翌日 00:00:00 と同値）など、Python の datetime では
    元の書き方を区別できないため、浮動小数点と同じ方法で字句を保持する。
    """
    return _is_float_type(xsi_type) or _is_datetime_type(xsi_type)


def _remember_float_lexeme(obj, xsi_type, text):
    if not _keeps_lexeme(xsi_type):
        return
    tokens = text.split()
    if not tokens:
        return
    if _is_float_type(xsi_type) and not all(_FLOAT_TOKEN.fullmatch(t) for t in tokens):
        return
    if hasattr(obj, "values"):
        snapshot = tuple(_float_snapshot(v) for v in obj.values)
    else:
        snapshot = _float_snapshot(obj.value)
    _FLOAT_LEXEMES[obj] = (snapshot, text)


def _original_float_lexeme(obj):
    entry = _FLOAT_LEXEMES.get(obj)
    if entry is None:
        return None
    snapshot, text = entry
    if hasattr(obj, "values"):
        current = tuple(_float_snapshot(v) for v in obj.values)
    else:
        current = _float_snapshot(obj.value)
    return text if current == snapshot else None


# <value> 内のコメント・処理命令の保持
# ---------------------------------------------------------------------------
# loads() は <value> の文字データだけを Python 値にするため、
# <value><!-- test code --></value> のコメントは dumps() で失われる。
# 浮動小数点の字句（_FLOAT_LEXEMES）と同じ方式で、コメント・処理命令を含む
# <value> の内容を元の property/content オブジェクトに紐づけて覚えておき、
# 値が読み込み時から変わっていなければ dumps() でそのまま書き戻す。
# 対象は <value> が1個で、属性（xsi:nil 等）と子要素を持たない場合のみ。
_VALUE_MARKUP = WeakKeyDictionary()
# dumps() 1回分の {目印: 書き戻すXML}。dumps() の外では None。
_VALUE_MARKUP_SLOTS = contextvars.ContextVar("pymaiml_value_markup_slots", default=None)


def _value_snapshot(obj):
    if hasattr(obj, "values"):
        return tuple(_float_snapshot(v) for v in obj.values)
    return _float_snapshot(getattr(obj, "value", None))


def _remember_value_markup(obj, value_el) -> None:
    nodes = list(value_el)
    if value_el.attrib or not nodes:
        return
    parts = [("text", value_el.text)] if value_el.text else []
    for c in nodes:
        if c.tag is _lxml_etree.Comment:
            parts.append(("comment", c.text or ""))
        elif c.tag is _lxml_etree.PI:
            parts.append(("pi", c.target, c.text or ""))
        else:  # 子要素などはスキーマ違反。保持の対象外
            return
        if c.tail:
            parts.append(("text", c.tail))
    _VALUE_MARKUP[obj] = (_value_snapshot(obj), tuple(parts))


def _escape_value_text(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace("\r", "&#13;"))


def _value_markup_xml(parts) -> str:
    out = []
    for p in parts:
        if p[0] == "text":
            out.append(_escape_value_text(p[1]))
        elif p[0] == "comment":
            out.append(f"<!--{p[1]}-->")
        else:
            out.append(f"<?{p[1]} {p[2]}?>" if p[2] else f"<?{p[1]}?>")
    return "".join(out)


# xsi:nil="true" の保持
# ---------------------------------------------------------------------------
# Domain では「value 省略」と「<value xsi:nil="true"/>」をどちらも値なし
# （value=None / values=[]）で表す。nil で読み込んだことを覚えておき、
# 値なしのまま出力するときは <value xsi:nil="true"/> を書き戻す。
_NIL_VALUES = WeakKeyDictionary()


def _is_nil(value_el) -> bool:
    return (value_el.get(f"{{{XSI_NS}}}nil") or "").strip() in ("true", "1")


def _write_nil_value(el, obj) -> bool:
    if obj not in _NIL_VALUES:
        return False
    current = _current_value_for_nil(obj)
    if current not in (None, ()):
        return False
    ET.SubElement(el, "value").set("xsi:nil", "true")
    return True


def _current_value_for_nil(obj):
    return tuple(obj.values) if hasattr(obj, "values") else getattr(obj, "value", None)


# <value> の複数記述
# ---------------------------------------------------------------------------
# List型（xs:list）と stringEnumType は <value> を何個でも書ける。
# - stringEnumType / contentStringEnumType の <value> は xs:string で、1要素が
#   1つの値（空白で分割しない）。Domain の values は <value> 要素の並び。
# - それ以外の List型は、全 <value> の空白区切りの値を順に連結して values にする。
# 読み込み時に <value> が複数あった場合は各要素の字句を覚えておき、値が
# 未編集なら同じ分け方・同じ字句で書き戻す。
_VALUE_GROUPS = WeakKeyDictionary()


def _is_enum_class(cls) -> bool:
    return cls.__name__.endswith("EnumType")


def _write_value_groups(el, obj) -> bool:
    entry = _VALUE_GROUPS.get(obj)
    if entry is None or entry[0] != _value_snapshot(obj):
        return False
    for text in entry[1]:
        ET.SubElement(el, "value").text = text
    return True


# 要素上の名前空間宣言
# ---------------------------------------------------------------------------
# property/content/uncertainty の要素に書かれた xmlns:<prefix> は、key や
# QName 型の value の解決に使われうるため、その要素に書き戻す。
# （それ以外の要素での宣言は、loads() がルートの namespaces に集める。）
_ELEMENT_NAMESPACES = WeakKeyDictionary()
_CONTAINER_TAGS = {"property", "content", "uncertainty"}


def _remember_element_namespaces(obj, el) -> None:
    if hasattr(el, "nsmap"):  # lxml の要素のみ（ElementTree の要素は宣言を持たない）
        declared = _declared_here(el)
        if declared:
            _ELEMENT_NAMESPACES[obj] = declared


def _declared_here(el) -> Dict[str, str]:
    """el 自身で新たに宣言（または再束縛）された接頭辞（既定の名前空間を除く）。"""
    parent = el.getparent()
    inherited = parent.nsmap if parent is not None else {}
    return {p: u for p, u in el.nsmap.items()
            if p is not None and inherited.get(p) != u}


def _write_original_value_markup(el, obj) -> bool:
    """値が未編集ならコメント入りの元の <value> を書く（dumps() の最後に置換）。"""
    slots = _VALUE_MARKUP_SLOTS.get()
    entry = _VALUE_MARKUP.get(obj)
    if slots is None or entry is None or entry[0] != _value_snapshot(obj):
        return False
    marker = f"\ue000{len(slots)}\ue001"
    slots[marker] = _value_markup_xml(entry[1])
    ET.SubElement(el, "value").text = marker
    return True


def _fill_value_markup(xml_text: str, slots) -> str:
    for marker, xml in slots.items():
        xml_text = xml_text.replace(marker, xml, 1)
    return xml_text


# scaleFactor 属性（xs:double）の字句
# ---------------------------------------------------------------------------
# value と同じく、読み込み時から値が変わっていなければ元の字句（"1e-9" や
# "INF"）を書き戻す。変わっていれば xs:double の字句で出力する（Python の
# "inf"/"nan" は xs:double として不正なため "INF"/"-INF"/"NaN" にする）。
_SCALE_FACTOR_LEXEMES = WeakKeyDictionary()


def _format_xs_double(value) -> str:
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "-INF" if value < 0 else "INF"
    return str(value)


def _scale_factor_text(obj) -> str:
    entry = _SCALE_FACTOR_LEXEMES.get(obj)
    if entry is not None and entry[0] == _float_snapshot(obj.scale_factor):
        return entry[1]
    return _format_xs_double(obj.scale_factor)


def _format_value(value, xsi_type: str) -> str:
    """Render a single Python value as MaiML XML text, per its xsi:type."""
    if isinstance(value, (bytes, bytearray)):
        # Case-insensitive, whole-string match -- see _parse_scalar_text's
        # docstring for why a literal "hexBinary" substring check silently
        # misses ContentHexBinaryListType (its "Hex" keeps the capital H
        # that only the very first letter of the *class name* loses).
        if "hexbinary" in xsi_type.lower():
            return binascii.hexlify(bytes(value)).decode("ascii")
        return base64.b64encode(bytes(value)).decode("ascii")
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, m.XsdDateTime):
        return value.lexical
    if isinstance(value, float) and _is_float_type(xsi_type):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "-INF" if value < 0 else "INF"
    return str(value)


# ---------------------------------------------------------------------------
# property / content  (genericDataContainerGroup, encryptionGroup)
# ---------------------------------------------------------------------------

def _write_encryption(parent_el: ET.Element, enc: "m.EncryptionType") -> None:
    """encryptionGroup: childUri* + childHash* + childUuid* + xenc:EncryptedData."""
    for uri in enc.child_uris:
        ET.SubElement(parent_el, "childUri").text = uri
    for h in enc.child_hashes:
        ET.SubElement(parent_el, "childHash").text = base64.b64encode(bytes(h)).decode("ascii")
    for u in enc.child_uuids:
        ET.SubElement(parent_el, "childUuid").text = str(u)
    frag = ET.fromstring(enc.encrypted_data)
    parent_el.append(frag)


def _write_property_or_content(parent_el: ET.Element, obj, tag: Optional[str] = None) -> ET.Element:
    """
    A propertyBaseType/contentBaseType instance:
      description? -> value? -> uncertainty* -> property* -> content*
    OR (xs:choice) an encryptionGroup payload.
    contentBaseType additionally carries axis/size/id/ref attributes.

    `tag` is normally left as None, in which case it is derived from the
    object's own kind ("content" for a content class, "property"
    otherwise). Pass tag="uncertainty" to instead write `obj` as an
    <uncertainty> element -- valid for the same concrete classes, since
    uncertaintyBaseType is the schema's common ancestor of propertyBaseType
    and contentBaseType (see module docstring).
    """
    xsi_type = xsi_type_for(obj)
    is_content = is_content_class(type(obj))
    if tag is None:
        tag = "content" if is_content else "property"

    attrs = {"key": obj.key}
    if is_content:
        if obj.axis is not None:
            attrs["axis"] = obj.axis
        if obj.size is not None:
            attrs["size"] = str(obj.size)
        if obj.id is not None:
            attrs["id"] = obj.id
        if obj.ref is not None:
            attrs["ref"] = obj.ref

    el = ET.SubElement(parent_el, tag, attrs)
    for prefix, uri in _ELEMENT_NAMESPACES.get(obj, {}).items():
        el.set(f"xmlns:{prefix}", uri)
    el.set("xsi:type", xsi_type)

    if obj.encryption is not None:
        _write_encryption(el, obj.encryption)
        return el

    if obj.description is not None:
        ET.SubElement(el, "description").text = obj.description

    original = _original_float_lexeme(obj) if _keeps_lexeme(xsi_type) else None
    if (_write_nil_value(el, obj) or _write_value_groups(el, obj)
            or _write_original_value_markup(el, obj)):
        pass
    elif hasattr(obj, "values") and _is_enum_class(type(obj)):
        for v in obj.values:            # 1つの値を1つの <value> に
            ET.SubElement(el, "value").text = _format_value(v, xsi_type)
    elif hasattr(obj, "values"):
        if obj.values:
            text = original if original is not None else " ".join(
                _format_value(v, xsi_type) for v in obj.values
            )
            ET.SubElement(el, "value").text = text
    elif hasattr(obj, "value"):
        if obj.value is not None:
            ET.SubElement(el, "value").text = (
                original if original is not None else _format_value(obj.value, xsi_type)
            )

    for u in obj.uncertainties:
        _write_property_or_content(el, u, tag="uncertainty")

    for child_prop in obj.properties:
        _write_property_or_content(el, child_prop)
    for child_content in obj.contents:
        _write_property_or_content(el, child_content)

    if hasattr(obj, "format_string") and obj.format_string is not None:
        el.set("formatString", str(obj.format_string))
    if hasattr(obj, "units") and obj.units is not None:
        el.set("units", obj.units)
    if hasattr(obj, "scale_factor") and obj.scale_factor is not None:
        el.set("scaleFactor", _scale_factor_text(obj))

    return el


# ---------------------------------------------------------------------------
# globalObjectContentGroup:  uuid, then (encryptionGroup | insertion*,name?,
# description?,annotation?,property*,content*)
# ---------------------------------------------------------------------------

def _write_insertion(parent_el: ET.Element, ins: "m.InsertionType") -> None:
    el = ET.SubElement(parent_el, "insertion")
    ET.SubElement(el, "uri").text = ins.uri
    _write_hash(el, ins.hash)
    if ins.uuid is not None:
        ET.SubElement(el, "uuid").text = str(ins.uuid)
    if ins.format is not None:
        ET.SubElement(el, "format").text = ins.format


def _write_hash(parent_el: ET.Element, h: "m.HashType") -> None:
    el = ET.SubElement(parent_el, "hash")
    el.text = base64.b64encode(h.value).decode("ascii")
    if h.method is not None:
        el.set("method", h.method)


def _write_global_content(parent_el: ET.Element, content: "m.GlobalObjectContent") -> None:
    if content.uuid is not None:
        ET.SubElement(parent_el, "uuid").text = str(content.uuid)

    if content.encryption is not None:
        _write_encryption(parent_el, content.encryption)
        return

    for ins in content.insertions:
        _write_insertion(parent_el, ins)
    if content.name is not None:
        ET.SubElement(parent_el, "name").text = content.name
    if content.description is not None:
        ET.SubElement(parent_el, "description").text = content.description
    if content.annotation is not None:
        ET.SubElement(parent_el, "annotation").text = content.annotation
    for prop in content.properties:
        _write_property_or_content(parent_el, prop)
    for c in content.contents:
        _write_property_or_content(parent_el, c)


# ---------------------------------------------------------------------------
# small shared shapes: refTypes, simpleObjectType (place/transition), arc
# ---------------------------------------------------------------------------

def _write_ref(parent_el: ET.Element, tag: str, ref_obj) -> ET.Element:
    """referenceObjectType: id/ref attributes + name?/description? child elements."""
    el = ET.SubElement(parent_el, tag, {"id": ref_obj.id, "ref": ref_obj.ref})
    if ref_obj.name is not None:
        ET.SubElement(el, "name").text = ref_obj.name
    if ref_obj.description is not None:
        ET.SubElement(el, "description").text = ref_obj.description
    initial_marking = getattr(ref_obj, "initial_marking", None)
    if initial_marking is not None:
        el.set("initialMarking", "true" if initial_marking else "false")
    return el


def _write_simple_object(parent_el: ET.Element, tag: str, obj) -> ET.Element:
    """simpleObjectType: id attribute + name?/description? child elements."""
    el = ET.SubElement(parent_el, tag, {"id": obj.id})
    if obj.name is not None:
        ET.SubElement(el, "name").text = obj.name
    if obj.description is not None:
        ET.SubElement(el, "description").text = obj.description
    return el


def _write_arc(parent_el: ET.Element, arc: "m.ArcType") -> ET.Element:
    """tripleObjectType: id/source/target attributes + name?/description?."""
    el = ET.SubElement(parent_el, "arc", {"id": arc.id, "source": arc.source, "target": arc.target})
    if arc.name is not None:
        ET.SubElement(el, "name").text = arc.name
    if arc.description is not None:
        ET.SubElement(el, "description").text = arc.description
    return el


# ---------------------------------------------------------------------------
# document  (maiml-document.xsd)
# ---------------------------------------------------------------------------

def _write_document(parent_el: ET.Element, doc: "m.DocumentType") -> ET.Element:
    """documentType: Signature? -> content -> creator+ -> vendor+ -> owner+ ->
    instrument* -> date -> chain* -> parent*.

    An existing doc.signature (as read back by loads()) is intentionally
    never re-emitted here: dumps() always drops it. See dumps()'s
    docstring for the rationale (an enveloped XML signature is a claim
    about the exact serialized byte form pymaiml cannot guarantee to
    reproduce, and pymaiml does not implement signing/verification
    itself)."""
    doc_el = ET.SubElement(parent_el, "document", {"id": doc.id})
    _write_global_content(doc_el, doc.content)
    for c in doc.creators:
        c_el = ET.SubElement(doc_el, "creator", {"id": c.id})
        _write_global_content(c_el, c.content)
        for vr in c.vendor_refs:
            _write_ref(c_el, "vendorRef", vr)
        for ir in c.instrument_refs:
            _write_ref(c_el, "instrumentRef", ir)
    for v in doc.vendors:
        v_el = ET.SubElement(doc_el, "vendor", {"id": v.id})
        _write_global_content(v_el, v.content)
    for o in doc.owners:
        o_el = ET.SubElement(doc_el, "owner", {"id": o.id})
        _write_global_content(o_el, o.content)
    for inst in doc.instruments:
        i_el = ET.SubElement(doc_el, "instrument", {"id": inst.id})
        _write_global_content(i_el, inst.content)
    ET.SubElement(doc_el, "date").text = doc.date.isoformat()
    for chain in doc.chains:
        _write_chain_or_parent(doc_el, "chain", chain)
    for parent in doc.parents:
        _write_chain_or_parent(doc_el, "parent", parent)
    return doc_el


def _write_chain_or_parent(parent_el: ET.Element, tag: str, obj) -> ET.Element:
    """chainType/parentType: uuid -> hash -> nested chain*/parent* (recursive)."""
    el = ET.SubElement(parent_el, tag)
    if obj.key is not None:
        el.set("key", obj.key)
    ET.SubElement(el, "uuid").text = str(obj.uuid)
    _write_hash(el, obj.hash)
    nested = obj.chains if tag == "chain" else obj.parents
    for child in nested:
        _write_chain_or_parent(el, tag, child)
    return el


# ---------------------------------------------------------------------------
# protocol  (maiml-protocol.xsd, maiml-pnml.xsd)
# ---------------------------------------------------------------------------

def _write_template(parent_el: ET.Element, tag: str, tmpl) -> ET.Element:
    """materialTemplateType/conditionTemplateType/resultTemplateType:
    content -> placeRef+ -> templateRef*."""
    el = ET.SubElement(parent_el, tag, {"id": tmpl.id})
    _write_global_content(el, tmpl.content)
    for pr in tmpl.place_refs:
        _write_ref(el, "placeRef", pr)
    for tr in tmpl.template_refs:
        _write_ref(el, "templateRef", tr)
    return el


def _write_templates(parent_el: ET.Element, holder) -> None:
    for mt in holder.material_templates:
        _write_template(parent_el, "materialTemplate", mt)
    for ct in holder.condition_templates:
        _write_template(parent_el, "conditionTemplate", ct)
    for rt in holder.result_templates:
        _write_template(parent_el, "resultTemplate", rt)


def _write_instruction(parent_el: ET.Element, instr: "m.InstructionType") -> ET.Element:
    """instructionType: content -> transitionRef+."""
    el = ET.SubElement(parent_el, "instruction", {"id": instr.id})
    _write_global_content(el, instr.content)
    for tref in instr.transition_refs:
        _write_ref(el, "transitionRef", tref)
    return el


def _write_program(parent_el: ET.Element, prog: "m.ProgramType") -> ET.Element:
    """programType: content -> instruction+ -> materialTemplate*/conditionTemplate*/resultTemplate*."""
    el = ET.SubElement(parent_el, "program", {"id": prog.id})
    _write_global_content(el, prog.content)
    for instr in prog.instructions:
        _write_instruction(el, instr)
    _write_templates(el, prog)
    return el


def _write_pnml(parent_el: ET.Element, pn: "m.PnmlType") -> ET.Element:
    """pnmlType: content -> place+ -> transition+ -> arc+."""
    el = ET.SubElement(parent_el, "pnml", {"id": pn.id})
    _write_global_content(el, pn.content)
    for pl in pn.places:
        _write_simple_object(el, "place", pl)
    for tr in pn.transitions:
        _write_simple_object(el, "transition", tr)
    for arc in pn.arcs:
        _write_arc(el, arc)
    return el


def _write_method(parent_el: ET.Element, meth: "m.MethodType") -> ET.Element:
    """methodType: content -> pnml+ -> program+ -> materialTemplate*/conditionTemplate*/resultTemplate*."""
    el = ET.SubElement(parent_el, "method", {"id": meth.id})
    _write_global_content(el, meth.content)
    for pn in meth.pnmls:
        _write_pnml(el, pn)
    for prog in meth.programs:
        _write_program(el, prog)
    _write_templates(el, meth)
    return el


def _write_protocol(parent_el: ET.Element, proto: "m.ProtocolType") -> ET.Element:
    """protocolType: content -> method+ -> materialTemplate*/conditionTemplate*/resultTemplate*."""
    el = ET.SubElement(parent_el, "protocol", {"id": proto.id})
    _write_global_content(el, proto.content)
    for meth in proto.methods:
        _write_method(el, meth)
    _write_templates(el, proto)
    return el


# ---------------------------------------------------------------------------
# data  (maiml-data.xsd)
# ---------------------------------------------------------------------------

def _write_instance(parent_el: ET.Element, tag: str, obj) -> ET.Element:
    """materialType/conditionType/resultType: content -> instanceRef*; ref attribute."""
    el = ET.SubElement(parent_el, tag, {"id": obj.id, "ref": obj.ref})
    _write_global_content(el, obj.content)
    for ir in obj.instance_refs:
        _write_ref(el, "instanceRef", ir)
    return el


def _write_results(parent_el: ET.Element, res: "m.ResultsType") -> ET.Element:
    """resultsType: content -> material* -> condition* -> result*."""
    el = ET.SubElement(parent_el, "results", {"id": res.id})
    _write_global_content(el, res.content)
    for mat in res.materials:
        _write_instance(el, "material", mat)
    for cond in res.conditions:
        _write_instance(el, "condition", cond)
    for result in res.results:
        _write_instance(el, "result", result)
    return el


def _write_data(parent_el: ET.Element, data: "m.DataType") -> ET.Element:
    """dataType: content -> results+."""
    el = ET.SubElement(parent_el, "data", {"id": data.id})
    _write_global_content(el, data.content)
    for res in data.results_list:
        _write_results(el, res)
    return el


# ---------------------------------------------------------------------------
# eventLog  (maiml-eventLog.xsd)
# ---------------------------------------------------------------------------

def _write_event(parent_el: ET.Element, ev: "m.EventType") -> ET.Element:
    """eventType: content -> resultsRef* -> creatorRef* -> ownerRef*; ref attribute."""
    el = ET.SubElement(parent_el, "event", {"id": ev.id, "ref": ev.ref})
    _write_global_content(el, ev.content)
    for rr in ev.results_refs:
        _write_ref(el, "resultsRef", rr)
    for cr in ev.creator_refs:
        _write_ref(el, "creatorRef", cr)
    for orf in ev.owner_refs:
        _write_ref(el, "ownerRef", orf)
    return el


def _write_trace(parent_el: ET.Element, tc: "m.TraceType") -> ET.Element:
    """traceType: content -> event+ -> creatorRef* -> ownerRef*; ref attribute."""
    el = ET.SubElement(parent_el, "trace", {"id": tc.id, "ref": tc.ref})
    _write_global_content(el, tc.content)
    for ev in tc.events:
        _write_event(el, ev)
    for cr in tc.creator_refs:
        _write_ref(el, "creatorRef", cr)
    for orf in tc.owner_refs:
        _write_ref(el, "ownerRef", orf)
    return el


def _write_log(parent_el: ET.Element, lg: "m.LogType") -> ET.Element:
    """logType: content -> extension* -> global* -> classifier* -> trace+ ->
    creatorRef* -> ownerRef*; ref attribute."""
    el = ET.SubElement(parent_el, "log", {"id": lg.id, "ref": lg.ref})
    _write_global_content(el, lg.content)
    for ext in lg.extensions:
        ET.SubElement(el, "extension", {"name": ext.name, "prefix": ext.prefix, "uri": ext.uri})
    for g in lg.globals:
        g_el = ET.SubElement(el, "global", {"scope": g.scope})
        for prop in g.properties:
            _write_property_or_content(g_el, prop)
    for cl in lg.classifiers:
        ET.SubElement(el, "classifier", {"name": cl.name, "scope": cl.scope, "keys": cl.keys})
    for tc in lg.traces:
        _write_trace(el, tc)
    for cr in lg.creator_refs:
        _write_ref(el, "creatorRef", cr)
    for orf in lg.owner_refs:
        _write_ref(el, "ownerRef", orf)
    return el


def _write_event_log(parent_el: ET.Element, elog: "m.EventLogType") -> ET.Element:
    """eventLogType: content -> log+."""
    el = ET.SubElement(parent_el, "eventLog", {"id": elog.id})
    _write_global_content(el, elog.content)
    for lg in elog.logs:
        _write_log(el, lg)
    return el


# ---------------------------------------------------------------------------
# root  (maiml.xsd)
# ---------------------------------------------------------------------------

_ROOT_OPEN_TAG_RE = re.compile(r"^(<maiml)((?:\s+[^\s=]+=\"[^\"]*\")*)\s*(/?>)")


def _dedupe_root_namespace_decls(xml_text: str) -> str:
    """Collapse duplicate xmlns/xmlns:<prefix> declarations on the root
    <maiml> element.

    dumps() can end up declaring the same prefix twice on <maiml>: once
    because MAIML_NS/XSI_NS/extra_namespaces are set as literal attributes
    up front, and once more because xml.etree.ElementTree's own namespace
    machinery auto-declares a prefix (ns0, ns1, ...) for whatever real
    {uri}-qualified content got appended verbatim from a loaded
    <EncryptedData> block (_write_encryption parses that with
    ET.fromstring() and appends it as-is; unlike the rest of this module
    it carries genuine namespace-qualified tags, which ElementTree's
    serializer discovers by scanning the whole tree and declares at the
    root -- it has no way to know a literal same-named attribute is
    already there). The result is a root element with the same attribute
    name twice, which is a well-formedness error (ExpatError: duplicate
    attribute) once fed through minidom, and invalid XML even with
    pretty=False.

    A load-modify-dump round trip of pymaiml's own output always
    produces the *same* URI for a colliding prefix (ElementTree assigns
    ns0/ns1/... deterministically from tree order), so dropping the
    duplicate and keeping the first occurrence is safe for that case. A
    genuine conflict (same prefix, two different URIs) is a caller error
    -- e.g. passing an extra_namespaces mapping that reuses a prefix
    ElementTree also needs for an embedded signature -- and is raised
    explicitly instead of silently picking one and corrupting the file.
    """
    match = _ROOT_OPEN_TAG_RE.match(xml_text)
    if not match:
        return xml_text
    open_tag, attrs_blob, closer = match.group(1), match.group(2), match.group(3)
    pairs = re.findall(r'([^\s=]+)="([^"]*)"', attrs_blob)
    seen: Dict[str, str] = {}
    ordered_names: List[str] = []
    for name, value in pairs:
        if name in seen:
            if seen[name] != value:
                raise ValueError(
                    f"dumps(): conflicting declarations for {name!r} on the root "
                    f"<maiml> element ({seen[name]!r} vs {value!r}). This can "
                    "happen when extra_namespaces reuses a prefix that "
                    "xml.etree.ElementTree also auto-assigns to a namespace used "
                    "inside an embedded <EncryptedData> block -- pass "
                    "a non-conflicting extra_namespaces mapping (e.g. drop the "
                    "auto-assigned prefix from loaded.namespaces before "
                    "re-dumping)."
                )
            continue
        seen[name] = value
        ordered_names.append(name)
    rebuilt_attrs = "".join(f' {name}="{seen[name]}"' for name in ordered_names)
    return xml_text[: match.start()] + open_tag + rebuilt_attrs + closer + xml_text[match.end():]


def _build_maiml_element(
    root_obj: Union["m.MaimlRootType", "m.ProtocolFileRootType"],
    *,
    extra_namespaces: Optional[Dict[str, str]] = None,
) -> ET.Element:
    """Build the <maiml> ElementTree tree for root_obj (the single
    field-by-field walk of the object tree that dumps() uses)."""
    if not isinstance(root_obj, (m.MaimlRootType, m.ProtocolFileRootType)):
        raise TypeError(
            "dumps() requires a maiml_domain.MaimlRootType or "
            f"ProtocolFileRootType instance, got {type(root_obj)!r}"
        )

    maiml_el = ET.Element("maiml")
    maiml_el.set("xmlns", MAIML_NS)
    maiml_el.set("xmlns:xsi", XSI_NS)
    for prefix, uri in (extra_namespaces or {}).items():
        maiml_el.set(f"xmlns:{prefix}", uri)

    xsi_type = "maimlRootType" if isinstance(root_obj, m.MaimlRootType) else "protocolFileRootType"
    maiml_el.set("xsi:type", xsi_type)
    maiml_el.set("version", root_obj.version)
    if root_obj.features:
        maiml_el.set("features", root_obj.features)

    _write_document(maiml_el, root_obj.document)
    _write_protocol(maiml_el, root_obj.protocol)
    if isinstance(root_obj, m.MaimlRootType):
        _write_data(maiml_el, root_obj.data)
        _write_event_log(maiml_el, root_obj.event_log)

    # XES 拡張の標準接頭辞（concept/lifecycle/time）を key で使っていて、
    # extra_namespaces で宣言されていなければ標準の URI で宣言する。
    declared = set(extra_namespaces or {})
    used = {el.get("key").split(":", 1)[0] for el in maiml_el.iter()
            if ":" in (el.get("key") or "")}
    for prefix in sorted(used & set(_XES_NAMESPACES) - declared):
        maiml_el.set(f"xmlns:{prefix}", _XES_NAMESPACES[prefix])
    return maiml_el


_XES_NAMESPACES = {
    "concept": "http://www.xes-standard.org/concept.xesext#",
    "lifecycle": "http://www.xes-standard.org/lifecycle.xesext#",
    "time": "http://www.xes-standard.org/time.xesext#",
}


def dumps(
    root_obj: Union["m.MaimlRootType", "m.ProtocolFileRootType"],
    *,
    extra_namespaces: Optional[Dict[str, str]] = None,
    pretty: bool = True,
) -> str:
    """
    Serialize a MaimlRootType/ProtocolFileRootType object tree to a MaiML
    XML string.

    extra_namespaces: {prefix: uri} declared as xmlns:<prefix> on the root
    <maiml> element. Required for any custom key= prefix used on a
    property/content (e.g. {"KYL": "http://example.org/kyl-instrument-properties"})
    -- MaiML's key attributes are xs:QName, so XSD validation fails if the
    prefix has no namespace declaration in scope. The XES lifecycle/concept/
    time extensions, if used via property keys like "lifecycle:transition",
    must likewise be declared here with their exact standard URIs
    (http://www.xes-standard.org/<name>.xesext#).

    root_obj.document.signature (a <Signature> loads() read back from an
    existing file) is ALWAYS dropped from the output, unconditionally --
    there is no parameter to keep it. Earlier versions had a
    drop_stale_signature= parameter that kept a signature through when
    dumps() could tell nothing besides the signature had changed since
    load; that has been removed.

    The reason is not merely "an edited file's signature is stale" -- it's
    that dumps() cannot make ANY serialization of this object tree a safe
    carrier of a pre-existing enveloped signature, changed or not. MaiML's
    <Signature> is an enveloped XML signature under JIS X 5093 / ETSI TS
    101 903 (XAdES): the digest is computed over the exact serialized byte
    form of the document at the moment of signing, and JIS's own signing
    procedure treats that byte form as fixed afterwards (nothing may be
    added after the closing </Signature> tag but a trailing newline).
    dumps() reconstructs the tree from maiml_domain objects and re-applies
    its own formatting (indentation, namespace-declaration placement,
    attribute ordering, empty-element representation, ...); it does not
    reproduce another implementation's exact byte form, and pymaiml does
    not implement XAdES signing or verification itself (see
    CONTRIBUTING.md) -- so it has no way to certify that any particular
    dumps() output is still a valid carrier for a signature it did not
    just compute itself. Treating "detectably unchanged content" as
    grounds for keeping the old signature (the previous behavior) implied
    a safety guarantee pymaiml cannot actually make.

    Practically: pymaiml.serialization.loads() still reads
    root_obj.document.signature back for inspection (e.g. to hand to an
    external verifier), but dumps()/dump() never write it back out. If you
    need a signed MaiML file, dump the content first, then sign the
    resulting bytes with a dedicated external tool --
    treat "build/edit the MaiML content" and "sign the finished file" as
    two separate steps, in that order, never the other way around.

    Corollary (see CONTRIBUTING.md's "XML Signature" section): once a
    MaiML file IS signed, never run its bytes through pretty-printing,
    comment stripping, whitespace collapsing, line-ending conversion
    (CRLF/LF -- watch for tools/git settings that silently do this), or
    any other reformatting when merely saving/copying it -- any of those
    changes the canonicalization result the signature was computed over,
    even though pymaiml itself never re-emits a Signature it did not just
    compute.
    """
    slots = {}
    token = _VALUE_MARKUP_SLOTS.set(slots)
    try:
        maiml_el = _build_maiml_element(root_obj, extra_namespaces=extra_namespaces)
    finally:
        _VALUE_MARKUP_SLOTS.reset(token)

    # XML parsers normalize literal CR characters to LF. Emit character
    # references for CRs in text so an actual string value survives parsing.
    rough = ET.tostring(maiml_el, encoding="unicode").replace("\r", "&#13;")
    rough = _dedupe_root_namespace_decls(rough)
    if not pretty:
        return '<?xml version="1.0" encoding="UTF-8"?>\n' + _fill_value_markup(rough, slots)

    dom = minidom.parseString(rough)
    # Remove only pre-existing structural indentation, never blank lines in
    # leaf text. EncryptedData fragments may already have indentation from
    # a previous dump; otherwise each round trip would add more.
    for element in dom.getElementsByTagName("*"):
        if any(c.nodeType == c.ELEMENT_NODE for c in element.childNodes) and all(
            c.nodeType != c.TEXT_NODE or not c.data.strip()
            for c in element.childNodes
        ):
            for child in list(element.childNodes):
                if child.nodeType == child.TEXT_NODE:
                    element.removeChild(child)
    pretty_xml = dom.toprettyxml(indent="  ")
    # Do not filter whitespace-only lines: they may be part of a StringType
    # value (including a value consisting entirely of whitespace).
    pretty_xml = pretty_xml.replace("\r", "&#13;")
    pretty_xml = pretty_xml.split("\n", 1)[1]  # drop minidom's own XML declaration
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + _fill_value_markup(pretty_xml, slots)


def dump(
    root_obj: Union["m.MaimlRootType", "m.ProtocolFileRootType"],
    path: Union[str, Path],
    **kwargs,
) -> None:
    """Serialize root_obj and write it to `path` (parent directories created as needed)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps(root_obj, **kwargs), encoding="utf-8")


def _local(tag) -> Optional[str]:
    if not isinstance(tag, str):
        return None
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _find(el, name):
    """First direct child of `el` with local-name == name, or None."""
    for c in el:
        if _local(c.tag) == name:
            return c
    return None


def _find_all(el, name):
    """All direct children of `el` with local-name == name."""
    return [c for c in el if _local(c.tag) == name]


def _character_text(el) -> str:
    """Read simple-content character data, including tails after comments/PIs.

    Actual comment/PI nodes are not part of the XML string value. Keep the
    parser's entity-security policy intact; never expand entity nodes here.
    """
    return (el.text or "") + "".join(child.tail or "" for child in el)


def _text_of(el, name) -> Optional[str]:
    """Text of the first `name` child, or None if that child is absent.

    Distinguishes "the element is missing" (None) from "the element is
    present but empty" (""), which is a valid, distinct value for any
    XSD xs:string field with minOccurs="0" (e.g. <description/>). Both
    lxml and ElementTree report .text as None for an empty element, so
    callers must not use `child.text` directly for that distinction --
    doing so silently drops the element on the next dumps() call.
    """
    child = _find(el, name)
    if child is None:
        return None
    return _character_text(child)


# ---------------------------------------------------------------------------
# reading: scalar value parsing (inverse of _format_value)
# ---------------------------------------------------------------------------

_XS_DATETIME = re.compile(
    r"(?P<year>-?[0-9]{4,})-(?P<month>[0-9]{2})-(?P<day>[0-9]{2})"
    r"T(?P<hour>[0-9]{2}):(?P<minute>[0-9]{2}):(?P<second>[0-9]{2})(?P<frac>\.[0-9]+)?"
    r"(?P<tz>Z|[+-][0-9]{2}:[0-9]{2})?\Z"
)


def _parse_xs_datetime(text: str) -> datetime:
    """xs:dateTime の字句を datetime にする（Python のバージョンに依存しない）。

    datetime.fromisoformat() は Python 3.11 未満では末尾の "Z" や6桁以外の
    小数秒を受け付けないため、ここで解釈する。
    - "Z" は UTC（+00:00）
    - 小数秒は7桁目以降を切り捨て（元の字句は _remember_float_lexeme で保持）
    - "24:00:00" は翌日の 00:00:00（XSD 1.0 の定義）
    Python の datetime で表せない日時（年が 1〜9999 以外など）は
    maiml_domain.XsdDateTime（字句をそのまま持つ値）で返す。
    """
    from datetime import timedelta, timezone

    m_ = _XS_DATETIME.match(text)
    if not m_:
        raise ValueError(f"xs:dateTime として解釈できません: {text!r}")
    g = m_.groupdict()
    year = int(g["year"])
    if not 1 <= year <= 9999:
        # datetime で表せない年は maiml_domain.XsdDateTime で表す
        return m.XsdDateTime(text)
    tz = None
    if g["tz"] == "Z":
        tz = timezone.utc
    elif g["tz"]:
        sign = -1 if g["tz"][0] == "-" else 1
        hh, mm = int(g["tz"][1:3]), int(g["tz"][4:6])
        tz = timezone(sign * timedelta(hours=hh, minutes=mm))
    micro = int((g["frac"][1:] + "000000")[:6]) if g["frac"] else 0
    hour, extra_day = int(g["hour"]), timedelta(0)
    if hour == 24:  # 24:00:00 は翌日 00:00:00（validate() で分・秒が0であることを確認済み）
        hour, extra_day = 0, timedelta(days=1)
    try:
        return datetime(year, int(g["month"]), int(g["day"]), hour, int(g["minute"]),
                        int(g["second"]), micro, tzinfo=tz) + extra_day
    except OverflowError:  # 9999-12-31T24:00:00 など
        return m.XsdDateTime(text)


def _parse_scalar_text(text: str, xsi_type: str):
    """Convert one whitespace-delimited MaiML value token back to a Python
    value, dispatching on the xsi:type name the same way _format_value's
    caller chose how to render it. See is_list_shaped()/_format_value() for
    the write-side counterpart of this table.

    The dispatch is deliberately case-insensitive on the *whole* xsi_type
    string (lowercased once into `t`), not a naive substring check against
    the token's original capitalization. pymaiml._xsi_registry derives an
    xsi:type name from a maiml_domain class name by lowercasing only the
    class name's FIRST character (e.g. "FloatType" -> "floatType"), so a
    keyword that sits at position 0 of the class name loses its capital
    letter in the resulting xsi:type -- meaning "Float" in "floatType" is
    False! Only class names where the keyword appears later (e.g.
    "UnsignedLongType" -> "unsignedLongType", "ContentHexBinaryListType" ->
    "contentHexBinaryListType") kept their original-case substring by
    accident. Comparing lowercased tokens against a lowercased xsi_type
    avoids this trap uniformly.
    """
    t = xsi_type.lower()
    if "boolean" in t:
        # xs:boolean の字句は true / false / 1 / 0（validate() で検証済み）
        return text.strip() in ("true", "1")
    if "datetime" in t:
        return _parse_xs_datetime(text.strip())
    if "base64binary" in t:
        return base64.b64decode(text.strip())
    if "hexbinary" in t:
        return binascii.unhexlify(text.strip())
    if "uuid" in t:
        return m.Uuid(text.strip())
    if "decimal" in t:
        from decimal import Decimal
        return Decimal(text.strip())
    if "double" in t or "float" in t:
        return float(text.strip())
    if any(token in t for token in ("long", "short", "byte", "int")):
        return int(text.strip())
    return text  # String/Token/Id/IdRef/QualifiedName/Uri/Language/StringEnum


# ---------------------------------------------------------------------------
# reading: property / content  (inverse of _write_property_or_content)
# ---------------------------------------------------------------------------

_ENCRYPTION_CHILD_NAMES = {"childUri", "childHash", "childUuid", "EncryptedData"}


def _read_encryption(el) -> "m.EncryptionType":
    child_uris: list = []
    child_hashes: list = []
    child_uuids: list = []
    encrypted_data_xml: Optional[str] = None
    for child in el:
        name = _local(child.tag)
        if name == "childUri":
            child_uris.append(child.text)
        elif name == "childHash":
            child_hashes.append(base64.b64decode((child.text or "").strip()))
        elif name == "childUuid":
            child_uuids.append(m.Uuid((child.text or "").strip()))
        elif name == "EncryptedData":
            encrypted_data_xml = _lxml_etree.tostring(child, encoding="unicode")
    return m.EncryptionType(
        encrypted_data=encrypted_data_xml,
        child_uris=child_uris, child_hashes=child_hashes, child_uuids=child_uuids,
    )


def _read_property_or_content(el):
    """
    Inverse of _write_property_or_content: reconstruct one property/content
    instance from its <property>/<content> element, recursing into any
    nested property*/content*.
    """
    xsi_type = el.get(f"{{{XSI_NS}}}type")
    cls = class_for_xsi_type(xsi_type)
    key = el.get("key")

    kwargs: Dict = {}
    if is_content_class(cls):
        if el.get("axis") is not None:
            kwargs["axis"] = el.get("axis")
        if el.get("size") is not None:
            kwargs["size"] = int(el.get("size"))
        if el.get("id") is not None:
            kwargs["id"] = el.get("id")
        if el.get("ref") is not None:
            kwargs["ref"] = el.get("ref")
    init_params = inspect.signature(cls.__init__).parameters

    def _require_param(param_name: str, xml_attr: str) -> None:
        if param_name in init_params:
            return
        raise ValueError(
            f"<property>/<content> key={key!r} xsi:type={xsi_type!r} has a "
            f"{xml_attr!r} attribute, but {cls.__name__} does not accept a "
            f"{param_name!r} value -- units/formatString/scaleFactor only "
            "apply to numeric property/content types. This file is not "
            "MaiML-Schema-1_0 valid; run pymaiml.validation.validate() on "
            "it to see every such error at once instead of stopping at the "
            "first one loads() happens to reach."
        )

    if el.get("formatString") is not None:
        _require_param("format_string", "formatString")
        kwargs["format_string"] = el.get("formatString")
    if el.get("units") is not None:
        _require_param("units", "units")
        kwargs["units"] = el.get("units")
    if el.get("scaleFactor") is not None:
        _require_param("scale_factor", "scaleFactor")
        raw = el.get("scaleFactor")
        try:
            kwargs["scale_factor"] = int(raw)
        except ValueError:
            kwargs["scale_factor"] = float(raw)

    children = list(el)
    if any(_local(c.tag) in _ENCRYPTION_CHILD_NAMES for c in children):
        kwargs["encryption"] = _read_encryption(el)
        obj = cls(key=key, **kwargs)
        if el.get("scaleFactor") is not None:
            _SCALE_FACTOR_LEXEMES[obj] = (_float_snapshot(obj.scale_factor), el.get("scaleFactor"))
        _remember_element_namespaces(obj, el)
        return obj

    description = None
    value_text = None
    nested_properties = []
    nested_contents = []
    nested_uncertainties = []
    value_els = []
    for child in children:
        name = _local(child.tag)
        if name == "description":
            description = _character_text(child)
        elif name == "value":
            value_els.append(child)
        elif name == "uncertainty":
            nested_uncertainties.append(_read_property_or_content(child))
        elif name == "property":
            nested_properties.append(_read_property_or_content(child))
        elif name == "content":
            nested_contents.append(_read_property_or_content(child))

    if description is not None:
        kwargs["description"] = description
    if nested_properties:
        kwargs["properties"] = nested_properties
    if nested_contents:
        kwargs["contents"] = nested_contents
    if nested_uncertainties:
        kwargs["uncertainties"] = nested_uncertainties

    value_texts = [_character_text(v) for v in value_els if not _is_nil(v)]
    value_text = " ".join(value_texts) if value_texts else None
    if value_texts:
        if _is_enum_class(cls):
            kwargs["values"] = [_parse_scalar_text(t, xsi_type) for t in value_texts]
        elif is_list_shaped(cls):
            kwargs["values"] = [_parse_scalar_text(tok, xsi_type)
                                for t in value_texts for tok in t.split()]
        else:
            kwargs["value"] = _parse_scalar_text(value_texts[0], xsi_type)

    obj = cls(key=key, **kwargs)
    if el.get("scaleFactor") is not None:
        _SCALE_FACTOR_LEXEMES[obj] = (_float_snapshot(obj.scale_factor), el.get("scaleFactor"))
    _remember_element_namespaces(obj, el)
    if value_text is not None:
        _remember_float_lexeme(obj, xsi_type, value_text)
    if len(value_els) == 1:
        if _is_nil(value_els[0]):
            _NIL_VALUES[obj] = True
        else:
            _remember_value_markup(obj, value_els[0])
    elif len(value_els) > 1 and len(value_texts) == len(value_els):
        _VALUE_GROUPS[obj] = (_value_snapshot(obj), tuple(value_texts))
    return obj


# ---------------------------------------------------------------------------
# reading: globalObjectContentGroup, insertion, hash, chain/parent
# ---------------------------------------------------------------------------

def _read_insertion(el) -> "m.InsertionType":
    hash_el = _find(el, "hash")
    uuid_el = _find(el, "uuid")
    format_el = _find(el, "format")
    return m.InsertionType(
        uri=_text_of(el, "uri"),
        hash=m.HashType(value=base64.b64decode((hash_el.text or "").strip()), method=hash_el.get("method")),
        uuid=m.Uuid(uuid_el.text.strip()) if uuid_el is not None else None,
        format=(format_el.text or "") if format_el is not None else None,
    )


def _read_global_content(el) -> "m.GlobalObjectContent":
    """
    Inverse of _write_global_content. Scans el's direct children for the
    globalObjectContentGroup shape (uuid, then either an encryption payload
    or insertion*/name/description/annotation/property*/content*) --
    ignores any other direct children el may have (e.g. <document>'s
    <creator>/<vendor>/.../<date>), which the caller reads separately.
    """
    children = list(el)
    if any(_local(c.tag) in _ENCRYPTION_CHILD_NAMES for c in children):
        uuid_el = _find(el, "uuid")
        uuid_val = m.Uuid(uuid_el.text.strip()) if uuid_el is not None else None
        return m.GlobalObjectContent(uuid=uuid_val, encryption=_read_encryption(el))

    uuid_el = _find(el, "uuid")
    uuid_val = m.Uuid(uuid_el.text.strip()) if uuid_el is not None else None
    insertions = [_read_insertion(c) for c in _find_all(el, "insertion")]
    name_val = _text_of(el, "name")
    description = _text_of(el, "description")
    annotation = _text_of(el, "annotation")
    properties = [_read_property_or_content(c) for c in _find_all(el, "property")]
    contents = [_read_property_or_content(c) for c in _find_all(el, "content")]
    return m.GlobalObjectContent(
        uuid=uuid_val, insertions=insertions, name=name_val,
        description=description, annotation=annotation,
        properties=properties, contents=contents,
    )


def _read_hash(el) -> "m.HashType":
    hash_el = _find(el, "hash")
    return m.HashType(value=base64.b64decode((hash_el.text or "").strip()), method=hash_el.get("method"))


def _read_chain_or_parent(el, tag: str):
    cls = m.ChainType if tag == "chain" else m.ParentType
    nested = [_read_chain_or_parent(c, tag) for c in _find_all(el, tag)]
    kwargs = {"chains": nested} if tag == "chain" else {"parents": nested}
    uuid_el = _find(el, "uuid")
    return cls(uuid=m.Uuid(uuid_el.text.strip()), hash=_read_hash(el), key=el.get("key"), **kwargs)


# ---------------------------------------------------------------------------
# reading: refTypes / simpleObjectType / arc
# ---------------------------------------------------------------------------

_REF_CLASS_BY_TAG = {
    "vendorRef": m.VendorRefType,
    "instrumentRef": m.InstrumentRefType,
    "placeRef": m.PlaceRefType,
    "transitionRef": m.TransitionRefType,
    "templateRef": m.TemplateRefType,
    "instanceRef": m.InstanceRefType,
    "creatorRef": m.CreatorRefType,
    "ownerRef": m.OwnerRefType,
    "resultsRef": m.ResultsRefType,
}


def _read_ref(el, tag: str):
    cls = _REF_CLASS_BY_TAG[tag]
    kwargs: Dict = {"id": el.get("id"), "ref": el.get("ref")}
    name_val = _text_of(el, "name")
    if name_val is not None:
        kwargs["name"] = name_val
    description = _text_of(el, "description")
    if description is not None:
        kwargs["description"] = description
    if tag == "placeRef" and el.get("initialMarking") is not None:
        kwargs["initial_marking"] = el.get("initialMarking") == "true"
    return cls(**kwargs)


def _read_simple_object(el, cls):
    return cls(id=el.get("id"), name=_text_of(el, "name"), description=_text_of(el, "description"))


def _read_arc(el) -> "m.ArcType":
    return m.ArcType(
        id=el.get("id"), source=el.get("source"), target=el.get("target"),
        name=_text_of(el, "name"), description=_text_of(el, "description"),
    )


# ---------------------------------------------------------------------------
# reading: document
# ---------------------------------------------------------------------------

def _read_document(el) -> "m.DocumentType":
    """
    signature (m.DocumentType.signature) is extracted as
    etree.tostring(signature_el, encoding="unicode") -- i.e. lxml
    re-serializes that <Signature> subtree, it does not slice out the
    original input bytes verbatim. lxml's serializer can, among other
    differences, add an xmlns declaration the subtree did not carry in the
    source document (one it only had by inheriting it from an ancestor
    element's scope), so the extracted string is not guaranteed to be
    byte-for-byte identical to the <Signature>...</Signature> span as it
    appeared in the input XML. Callers that need the exact original bytes
    (e.g. to independently recompute a digest against them) must not
    assume this string is that -- re-parse/re-slice the original input
    instead. See CONTRIBUTING.md's "XML Signature" section for the
    broader signed-file handling rules this follows from.
    """
    signature_el = _find(el, "Signature")
    signature = _lxml_etree.tostring(signature_el, encoding="unicode") if signature_el is not None else None

    creators = []
    for c_el in _find_all(el, "creator"):
        creators.append(m.CreatorType(
            id=c_el.get("id"),
            vendor_refs=[_read_ref(vr, "vendorRef") for vr in _find_all(c_el, "vendorRef")],
            instrument_refs=[_read_ref(ir, "instrumentRef") for ir in _find_all(c_el, "instrumentRef")],
            content=_read_global_content(c_el),
        ))
    vendors = [m.VendorType(id=v.get("id"), content=_read_global_content(v)) for v in _find_all(el, "vendor")]
    owners = [m.OwnerType(id=o.get("id"), content=_read_global_content(o)) for o in _find_all(el, "owner")]
    instruments = [m.InstrumentType(id=i.get("id"), content=_read_global_content(i)) for i in _find_all(el, "instrument")]
    date_el = _find(el, "date")
    chains = [_read_chain_or_parent(c, "chain") for c in _find_all(el, "chain")]
    parents = [_read_chain_or_parent(p, "parent") for p in _find_all(el, "parent")]

    return m.DocumentType(
        id=el.get("id"),
        date=datetime.fromisoformat(date_el.text.strip()),
        creators=creators, vendors=vendors, owners=owners,
        content=_read_global_content(el),
        instruments=instruments, chains=chains, parents=parents,
        signature=signature,
    )


# ---------------------------------------------------------------------------
# reading: protocol / pnml
# ---------------------------------------------------------------------------

def _read_pnml(el) -> "m.PnmlType":
    return m.PnmlType(
        id=el.get("id"),
        places=[_read_simple_object(p, m.PlaceType) for p in _find_all(el, "place")],
        transitions=[_read_simple_object(t, m.TransitionType) for t in _find_all(el, "transition")],
        arcs=[_read_arc(a) for a in _find_all(el, "arc")],
        content=_read_global_content(el),
    )


def _read_instruction(el) -> "m.InstructionType":
    return m.InstructionType(
        id=el.get("id"),
        transition_refs=[_read_ref(tr, "transitionRef") for tr in _find_all(el, "transitionRef")],
        content=_read_global_content(el),
    )


def _read_template(el, cls):
    return cls(
        id=el.get("id"),
        place_refs=[_read_ref(pr, "placeRef") for pr in _find_all(el, "placeRef")],
        content=_read_global_content(el),
        template_refs=[_read_ref(tr, "templateRef") for tr in _find_all(el, "templateRef")],
    )


def _read_templates(el) -> Dict:
    return dict(
        material_templates=[_read_template(t, m.MaterialTemplateType) for t in _find_all(el, "materialTemplate")],
        condition_templates=[_read_template(t, m.ConditionTemplateType) for t in _find_all(el, "conditionTemplate")],
        result_templates=[_read_template(t, m.ResultTemplateType) for t in _find_all(el, "resultTemplate")],
    )


def _read_program(el) -> "m.ProgramType":
    return m.ProgramType(
        id=el.get("id"),
        instructions=[_read_instruction(i) for i in _find_all(el, "instruction")],
        content=_read_global_content(el),
        **_read_templates(el),
    )


def _read_method(el) -> "m.MethodType":
    return m.MethodType(
        id=el.get("id"),
        pnmls=[_read_pnml(p) for p in _find_all(el, "pnml")],
        programs=[_read_program(p) for p in _find_all(el, "program")],
        content=_read_global_content(el),
        **_read_templates(el),
    )


def _read_protocol(el) -> "m.ProtocolType":
    return m.ProtocolType(
        id=el.get("id"),
        methods=[_read_method(me) for me in _find_all(el, "method")],
        content=_read_global_content(el),
        **_read_templates(el),
    )


# ---------------------------------------------------------------------------
# reading: data
# ---------------------------------------------------------------------------

def _read_instance(el, cls):
    return cls(
        id=el.get("id"), ref=el.get("ref"),
        content=_read_global_content(el),
        instance_refs=[_read_ref(ir, "instanceRef") for ir in _find_all(el, "instanceRef")],
    )


def _read_results(el) -> "m.ResultsType":
    return m.ResultsType(
        id=el.get("id"),
        content=_read_global_content(el),
        materials=[_read_instance(x, m.MaterialType) for x in _find_all(el, "material")],
        conditions=[_read_instance(x, m.ConditionType) for x in _find_all(el, "condition")],
        results=[_read_instance(x, m.ResultType) for x in _find_all(el, "result")],
    )


def _read_data(el) -> "m.DataType":
    return m.DataType(
        id=el.get("id"),
        results_list=[_read_results(r) for r in _find_all(el, "results")],
        content=_read_global_content(el),
    )


# ---------------------------------------------------------------------------
# reading: eventLog
# ---------------------------------------------------------------------------

def _read_event(el) -> "m.EventType":
    return m.EventType(
        id=el.get("id"), ref=el.get("ref"),
        content=_read_global_content(el),
        results_refs=[_read_ref(x, "resultsRef") for x in _find_all(el, "resultsRef")],
        creator_refs=[_read_ref(x, "creatorRef") for x in _find_all(el, "creatorRef")],
        owner_refs=[_read_ref(x, "ownerRef") for x in _find_all(el, "ownerRef")],
    )


def _read_trace(el) -> "m.TraceType":
    return m.TraceType(
        id=el.get("id"), ref=el.get("ref"),
        events=[_read_event(e) for e in _find_all(el, "event")],
        content=_read_global_content(el),
        creator_refs=[_read_ref(x, "creatorRef") for x in _find_all(el, "creatorRef")],
        owner_refs=[_read_ref(x, "ownerRef") for x in _find_all(el, "ownerRef")],
    )


def _read_log(el) -> "m.LogType":
    globals_ = []
    for g_el in _find_all(el, "global"):
        globals_.append(m.GlobalsType(
            scope=g_el.get("scope"),
            properties=[_read_property_or_content(p) for p in _find_all(g_el, "property")],
        ))
    return m.LogType(
        id=el.get("id"), ref=el.get("ref"),
        traces=[_read_trace(t) for t in _find_all(el, "trace")],
        content=_read_global_content(el),
        extensions=[
            m.ExtensionType(name=x.get("name"), prefix=x.get("prefix"), uri=x.get("uri"))
            for x in _find_all(el, "extension")
        ],
        globals=globals_,
        classifiers=[
            m.ClassifierType(name=x.get("name"), scope=x.get("scope"), keys=x.get("keys"))
            for x in _find_all(el, "classifier")
        ],
        creator_refs=[_read_ref(x, "creatorRef") for x in _find_all(el, "creatorRef")],
        owner_refs=[_read_ref(x, "ownerRef") for x in _find_all(el, "ownerRef")],
    )


def _read_event_log(el) -> "m.EventLogType":
    return m.EventLogType(
        id=el.get("id"),
        logs=[_read_log(lg) for lg in _find_all(el, "log")],
        content=_read_global_content(el),
    )


# ---------------------------------------------------------------------------
# root: loads() / load()
# ---------------------------------------------------------------------------

@dataclass
class LoadedMaiml:
    """
    Result of loads()/load(): the parsed object tree plus the two things a
    "load an existing file, keep its protocol, add new data/eventLog"
    workflow needs and can't get from the maiml_domain objects alone.

    root: a MaimlRootType or ProtocolFileRootType, matching the file's own
        xsi:type. For a ProtocolFileRootType, build a new MaimlRootType
        re-using `root.document` and `root.protocol` as-is, plus your own
        new DataType/EventLogType, then dumps() that.
    namespaces: every xmlns:<prefix> declared on the root <maiml> element,
        other than the fixed default (MAIML_NS) and xsi: bindings -- e.g.
        {"KYL": "...", "lifecycle": "http://www.xes-standard.org/..."}.
        Pass this straight back as dumps(..., extra_namespaces=namespaces)
        so a load-modify-dump round trip doesn't have to re-track which
        custom prefixes the original file declared.
    ids: every id= value found anywhere in the file, in document order.
        Feed this to pymaiml.builders.IdFactory.from_existing_ids(ids) so
        newly generated ids for the data you add cannot collide with ids
        already used by the loaded content.
    """
    root: Union["m.MaimlRootType", "m.ProtocolFileRootType"]
    namespaces: Dict[str, str] = field(default_factory=dict)
    ids: List[str] = field(default_factory=list)
    # load()/loads() が先に実行した検証の結果（警告・参考情報の確認用）。
    # validate=False で読み込んだ場合は None。
    validation: Optional[object] = None


def loads(xml_text: Union[str, bytes], *, validate: bool = True) -> LoadedMaiml:
    """
    MaiML の XML（文字列またはバイト列）を読み込む。

    validate=True（既定）では、最初に pymaiml.validation で検証し、エラーが
    1件でもあれば MaimlValidationError を送出して読み込まない（警告・参考
    情報では止めない）。MaiML として妥当かどうかの判定は validation だけが
    行い、loads() は妥当な入力を Domain へ変換することだけを受け持つ。
    validate=False は検証を省く（自己責任）。妥当でない入力に対する動作は
    保証しない。

    Parse MaiML XML text (or bytes) into a LoadedMaiml.

    xml_text is treated as untrusted input -- it may be a local file's
    contents today, but this is also the entry point a future API/upload
    surface would call directly, without necessarily running it through
    pymaiml.validation.validate() first. Parsing therefore explicitly
    disables external entity resolution and network access (see
    pymaiml._xml_security.make_untrusted_input_parser()) rather than
    relying on lxml's current defaults.

    The returned root's document.signature (when the input carried a
    <Signature>) is a re-serialization of that subtree, not a byte-for-
    byte slice of the input -- see _read_document()'s docstring for why
    this matters if you intend to verify the signature against it.
    """
    data = xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text
    return _loads_bytes(data, validate=validate, name="<loads>")


def _loads_bytes(data: bytes, *, validate: bool, name: str, findings=None) -> LoadedMaiml:
    validation_result = None
    if validate:
        from .validation import MaimlValidationError, _validate_for_load

        validation_result, tree = _validate_for_load(data, name, findings)
        if not validation_result.ok:
            raise MaimlValidationError(validation_result)
        root_el = tree.getroot()
    else:
        root_el = _lxml_etree.fromstring(data, parser=make_untrusted_input_parser())

    xsi_type = root_el.get(f"{{{XSI_NS}}}type")
    namespaces = {
        prefix: uri
        for prefix, uri in root_el.nsmap.items()
        if prefix is not None and prefix != "xsi"
    }
    # ルート以外の要素（property/content/uncertainty を除く）で宣言された接頭辞を
    # ルートの namespaces に集める（同じ接頭辞が別の URI に束縛されていなければ）。
    for el in root_el.iter(_lxml_etree.Element):
        if el is root_el or _local(el.tag) in _CONTAINER_TAGS:
            continue
        for prefix, uri in _declared_here(el).items():
            if prefix != "xsi":
                # 既に別の URI に束縛されている接頭辞は移さない（setdefault が先勝ち）
                namespaces.setdefault(prefix, uri)
    all_ids = [el.get("id") for el in root_el.iter() if el.get("id") is not None]

    document_el = _find(root_el, "document")
    document = _read_document(document_el)
    protocol_el = _find(root_el, "protocol")
    protocol = _read_protocol(protocol_el) if protocol_el is not None else None
    features = root_el.get("features")

    if xsi_type == "maimlRootType":
        data_el = _find(root_el, "data")
        event_log_el = _find(root_el, "eventLog")
        root_obj = m.MaimlRootType(
            document=document, protocol=protocol,
            data=_read_data(data_el), event_log=_read_event_log(event_log_el),
            features=features,
        )
    elif xsi_type == "protocolFileRootType":
        root_obj = m.ProtocolFileRootType(document=document, protocol=protocol, features=features)
    else:
        raise ValueError(
            f"Unknown maiml/@xsi:type: {xsi_type!r} (expected 'maimlRootType' or 'protocolFileRootType')"
        )

    return LoadedMaiml(root=root_obj, namespaces=namespaces, ids=all_ids, validation=validation_result)


def load(path: Union[str, Path], *, validate: bool = True) -> LoadedMaiml:
    """
    .maiml / .maiml.zip / .mai ファイルを読み込む。

    validate=True（既定）では pymaiml.validation.validate() と同じ検証
    （拡張子の確認を含む）を先に行い、エラーがあれば MaimlValidationError を
    送出する。.maiml.zip は validate() と同じ規則で中の .maiml を選ぶ。
    """
    from .validation import _check_file_extension, _extract_xml_bytes

    path = Path(path)
    data, display_name = _extract_xml_bytes(path)
    findings: list = []
    if validate:
        _check_file_extension(path, findings)
    return _loads_bytes(data, validate=validate, name=display_name, findings=findings)
