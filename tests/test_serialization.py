from __future__ import annotations

import datetime as dt

import pytest

from pymaiml import serialization
from pymaiml.builders import LIFECYCLE_NS, TIME_NS


def test_dumps_roundtrips_through_lxml(minimal_root):
    """dumps() output must be well-formed and carry the right root xsi:type."""
    lxml_etree = pytest.importorskip("lxml.etree")
    xml_text = serialization.dumps(minimal_root, extra_namespaces={"lifecycle": LIFECYCLE_NS})
    root = lxml_etree.fromstring(xml_text.encode("utf-8"))
    assert root.tag == "{http://www.maiml.org/schemas}maiml"
    assert root.get("{http://www.w3.org/2001/XMLSchema-instance}type") == "maimlRootType"
    assert root.get("version") == "1.0"


def test_dumps_passes_schema_and_business_rule_validation(minimal_root, tmp_path):
    from pymaiml.validation import validate

    out = tmp_path / "sample.maiml"
    serialization.dump(minimal_root, out, extra_namespaces={"lifecycle": LIFECYCLE_NS})
    result = validate(out)
    assert result.ok, result


def test_dumps_rejects_non_root_object():
    with pytest.raises(TypeError):
        serialization.dumps(object())


def test_loads_roundtrips_dumps_output_byte_for_byte(minimal_root):
    """dumps() -> loads() -> dumps() must reproduce the exact same XML --
    the strongest available check that the reader is the true inverse of
    the writer, without needing a separate object-equality definition."""
    xml_text = serialization.dumps(minimal_root, extra_namespaces={"lifecycle": LIFECYCLE_NS})
    loaded = serialization.loads(xml_text)
    assert isinstance(loaded.root, type(minimal_root))
    xml_text_2 = serialization.dumps(loaded.root, extra_namespaces=loaded.namespaces)
    assert xml_text_2 == xml_text


def test_loads_collects_every_id_and_declared_namespace(minimal_root):
    xml_text = serialization.dumps(minimal_root, extra_namespaces={"lifecycle": LIFECYCLE_NS})
    loaded = serialization.loads(xml_text)
    # time: は dumps() が自動で宣言する（event の time:timestamp）
    assert loaded.namespaces == {"lifecycle": LIFECYCLE_NS, "time": TIME_NS}
    assert loaded.ids  # non-empty
    assert len(loaded.ids) == len(set(loaded.ids))  # ids are unique, as MaiML requires


def test_load_reads_protocol_file_root_type_from_a_path(protocol_only_root, tmp_path):
    out = tmp_path / "protocol.maiml"
    serialization.dump(protocol_only_root, out, extra_namespaces={"lifecycle": LIFECYCLE_NS})

    loaded = serialization.load(out)
    assert isinstance(loaded.root, type(protocol_only_root))
    assert loaded.root.protocol is not None
    # ProtocolFileRootType has no data/eventLog slot at all -- unlike
    # MaimlRootType, where an absent <data>/<eventLog> would instead show up
    # as None on the loaded object.
    assert not hasattr(loaded.root, "data")
    assert not hasattr(loaded.root, "event_log")


def test_load_then_extend_with_new_data_and_event_log(protocol_only_root, tmp_path):
    """The exact use case this module was written for: load an
    already-authored protocol file, keep its document/protocol as-is, and
    build a brand new data/eventLog on top -- with no id collisions and the
    original namespace declarations (lifecycle: in particular) preserved --
    and the result must still pass full schema + business-rule validation."""
    import maiml_domain as m

    from pymaiml import validation
    from pymaiml.builders import IdFactory, new_complete_event

    protocol_path = tmp_path / "protocol.maiml"
    serialization.dump(protocol_only_root, protocol_path, extra_namespaces={"lifecycle": LIFECYCLE_NS})

    loaded = serialization.load(protocol_path)
    ids = IdFactory.from_existing_ids(loaded.ids)

    loaded_protocol = loaded.root.protocol
    loaded_mt = loaded_protocol.material_templates[0]
    loaded_method = loaded_protocol.methods[0]
    loaded_program = loaded_method.programs[0]
    loaded_instr = loaded_program.instructions[0]

    material = m.MaterialType(id=ids.new_id("material"), ref=loaded_mt.id, content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    results = m.ResultsType(id=ids.new_id("results"), materials=[material], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    data = m.DataType(id=ids.new_id("data"), results_list=[results], content=m.GlobalObjectContent(uuid=ids.new_uuid()))

    event = new_complete_event(ids.new_id("event"), loaded_instr.id, id_factory=ids)
    trace = m.TraceType(id=ids.new_id("trace"), ref=loaded_program.id, events=[event], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    log = m.LogType(id=ids.new_id("log"), ref=loaded_method.id, traces=[trace], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    event_log = m.EventLogType(id=ids.new_id("eventlog"), logs=[log], content=m.GlobalObjectContent(uuid=ids.new_uuid()))

    full_root = m.MaimlRootType(
        document=loaded.root.document, protocol=loaded_protocol, data=data, event_log=event_log,
    )

    out = tmp_path / "extended.maiml"
    serialization.dump(full_root, out, extra_namespaces=loaded.namespaces)

    result = validation.validate(out)
    assert result.ok, result.errors


def test_protocol_placeholder_and_measured_data_share_xsi_type_and_validate(tmp_path):
    """A protocol's material template usually declares a property with no
    value yet (xsi_type= given explicitly instead) -- and the matching
    <data> recording of the same key, built later from an actual measured
    Python value, must serialize with that same xsi:type. Here the measured
    value is an int (20) for a key the protocol declared as floatType, so
    this also exercises XsiTypeRegistry actually overriding what plain type
    inference would have picked (IntType)."""
    import maiml_domain as m

    from pymaiml import validation
    from pymaiml.builders import IdFactory, XsiTypeRegistry, infer_property, new_complete_event

    ids = IdFactory()
    registry = XsiTypeRegistry()

    place = m.PlaceType(id=ids.new_id("place"))
    trans = m.TransitionType(id=ids.new_id("trans"))
    arc = m.ArcType(id=ids.new_id("arc"), source=place.id, target=trans.id)
    pnml = m.PnmlType(id=ids.new_id("pnml"), places=[place], transitions=[trans], arcs=[arc],
                       content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    instr = m.InstructionType(
        id=ids.new_id("instr"),
        transition_refs=[m.TransitionRefType(id=ids.new_id("ref"), ref=trans.id)],
        content=m.GlobalObjectContent(uuid=ids.new_uuid()),
    )
    program = m.ProgramType(id=ids.new_id("program"), instructions=[instr], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    method = m.MethodType(id=ids.new_id("method"), pnmls=[pnml], programs=[program], content=m.GlobalObjectContent(uuid=ids.new_uuid()))

    placeholder = infer_property("ex:temperature", xsi_type=m.FloatType, registry=registry, units="degC")
    mt = m.MaterialTemplateType(
        id=ids.new_id("mt"), place_refs=[m.PlaceRefType(id=ids.new_id("ref"), ref=place.id)],
        content=m.GlobalObjectContent(uuid=ids.new_uuid(), properties=[placeholder]),
    )
    protocol = m.ProtocolType(id=ids.new_id("protocol"), methods=[method], material_templates=[mt],
                               content=m.GlobalObjectContent(uuid=ids.new_uuid()))

    vendor = m.VendorType(id=ids.new_id("vendor"), content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    owner = m.OwnerType(id=ids.new_id("owner"), content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    creator = m.CreatorType(id=ids.new_id("creator"),
                             vendor_refs=[m.VendorRefType(id=ids.new_id("ref"), ref=vendor.id)],
                             content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    document = m.DocumentType(id=ids.new_id("doc"), date=dt.datetime.now(dt.timezone.utc),
                               creators=[creator], vendors=[vendor], owners=[owner],
                               content=m.GlobalObjectContent(uuid=ids.new_uuid()))

    measured = infer_property("ex:temperature", value=20, registry=registry, units="degC")
    assert type(measured) is m.FloatType  # not IntType, despite the Python int

    material = m.MaterialType(id=ids.new_id("material"), ref=mt.id,
                               content=m.GlobalObjectContent(uuid=ids.new_uuid(), properties=[measured]))
    results = m.ResultsType(id=ids.new_id("results"), materials=[material], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    data = m.DataType(id=ids.new_id("data"), results_list=[results], content=m.GlobalObjectContent(uuid=ids.new_uuid()))

    event = new_complete_event(ids.new_id("event"), instr.id, id_factory=ids)
    trace = m.TraceType(id=ids.new_id("trace"), ref=program.id, events=[event], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    log = m.LogType(id=ids.new_id("log"), ref=method.id, traces=[trace], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    event_log = m.EventLogType(id=ids.new_id("eventlog"), logs=[log], content=m.GlobalObjectContent(uuid=ids.new_uuid()))

    root = m.MaimlRootType(document=document, protocol=protocol, data=data, event_log=event_log)

    out = tmp_path / "sample.maiml"
    serialization.dump(root, out, extra_namespaces={"lifecycle": LIFECYCLE_NS, "ex": "http://example.org/ex"})
    xml_text = out.read_text(encoding="utf-8")

    # both the protocol's placeholder and data's measured property for
    # ex:temperature must serialize with the same xsi:type
    assert xml_text.count('xsi:type="floatType"') >= 2

    result = validation.validate(out)
    assert result.ok, result.errors


# ---------------------------------------------------------------------------
# <uncertainty> and scalar xsi:type parsing -- regression coverage for two
# bugs found while reconstructing real-world MaiML files with pymaiml:
#   1. <uncertainty> was silently dropped on both write and read.
#   2. _parse_scalar_text/_format_value matched xsi:type names with a
#      case-sensitive substring check (e.g. "Float" in xsi_type) that can
#      never match a bare type like "floatType", because
#      pymaiml._xsi_registry lowercases only the class name's *first*
#      letter -- so every bare scalar/list type (float, double, decimal,
#      int, long, short, byte, boolean, dateTime, uuid, hexBinary,
#      base64Binary) round-tripped as a raw string instead of its real
#      Python type. Content-prefixed types (ContentFloatListType ->
#      "contentFloatListType") and "unsigned*" types happened to still work
#      by accident, which is why this had gone unnoticed.
# ---------------------------------------------------------------------------

def test_uncertainty_round_trips_through_dumps_and_loads():
    import maiml_domain as m

    prop = m.FloatType(
        key="ex:scaleX", value=0.8840,
        uncertainties=[m.FloatType(key="ex:StandardError", value=0.0021, format_string="0.0000")],
    )
    root = _minimal_root_with_result_property(prop)

    xml_text = serialization.dumps(root, extra_namespaces={"lifecycle": LIFECYCLE_NS, "ex": "http://example.org/ex"})
    assert "<uncertainty " in xml_text

    loaded = serialization.loads(xml_text)
    loaded_prop = _find_property(loaded.root, "ex:scaleX")
    assert loaded_prop.value == 0.8840
    assert len(loaded_prop.uncertainties) == 1
    u = loaded_prop.uncertainties[0]
    assert isinstance(u, m.FloatType)
    assert u.key == "ex:StandardError"
    assert u.value == 0.0021
    assert u.format_string == "0.0000"


@pytest.mark.parametrize(
    "cls, value",
    [
        (__import__("maiml_domain").FloatType, 1.5),
        (__import__("maiml_domain").DoubleType, 2.5),
        (__import__("maiml_domain").DecimalType, __import__("decimal").Decimal("3.25")),
        (__import__("maiml_domain").IntType, 7),
        (__import__("maiml_domain").LongType, 123456789),
        (__import__("maiml_domain").BooleanType, True),
        (__import__("maiml_domain").UuidType, __import__("maiml_domain").Uuid("12345678-1234-3234-8234-123456789012")),
    ],
)
def test_bare_scalar_types_round_trip_with_correct_python_type(cls, value):
    """These are exactly the "keyword at position 0 of the class name"
    types that the case-sensitive substring bug used to silently mis-parse
    back as a plain string."""
    import maiml_domain as m

    prop = cls(key="ex:value", value=value)
    root = _minimal_root_with_result_property(prop)

    xml_text = serialization.dumps(root, extra_namespaces={"ex": "http://example.org/ex", "lifecycle": LIFECYCLE_NS})
    loaded = serialization.loads(xml_text)
    loaded_prop = _find_property(loaded.root, "ex:value")

    assert type(loaded_prop.value) is type(value) or (
        isinstance(value, m.Uuid) and isinstance(loaded_prop.value, m.Uuid)
    )
    assert loaded_prop.value == value


def _minimal_root_with_result_property(prop):
    """Build the smallest MaimlRootType whose single result carries `prop`
    -- shared scaffolding for the two regression tests above."""
    import maiml_domain as m

    from pymaiml.builders import IdFactory, new_complete_event

    ids = IdFactory()
    place = m.PlaceType(id=ids.new_id("place"))
    trans = m.TransitionType(id=ids.new_id("trans"))
    arc = m.ArcType(id=ids.new_id("arc"), source=place.id, target=trans.id)
    pnml = m.PnmlType(id=ids.new_id("pnml"), places=[place], transitions=[trans], arcs=[arc],
                       content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    instr = m.InstructionType(id=ids.new_id("instr"),
                               transition_refs=[m.TransitionRefType(id=ids.new_id("ref"), ref=trans.id)],
                               content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    program = m.ProgramType(id=ids.new_id("program"), instructions=[instr], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    method = m.MethodType(id=ids.new_id("method"), pnmls=[pnml], programs=[program], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    rt = m.ResultTemplateType(id=ids.new_id("rt"), place_refs=[m.PlaceRefType(id=ids.new_id("ref"), ref=place.id)],
                               content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    protocol = m.ProtocolType(id=ids.new_id("protocol"), methods=[method], result_templates=[rt],
                               content=m.GlobalObjectContent(uuid=ids.new_uuid()))

    vendor = m.VendorType(id=ids.new_id("vendor"), content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    owner = m.OwnerType(id=ids.new_id("owner"), content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    creator = m.CreatorType(id=ids.new_id("creator"),
                             vendor_refs=[m.VendorRefType(id=ids.new_id("ref"), ref=vendor.id)],
                             content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    document = m.DocumentType(id=ids.new_id("doc"), date=dt.datetime.now(dt.timezone.utc),
                               creators=[creator], vendors=[vendor], owners=[owner],
                               content=m.GlobalObjectContent(uuid=ids.new_uuid()))

    result = m.ResultType(id=ids.new_id("result"), ref=rt.id,
                           content=m.GlobalObjectContent(uuid=ids.new_uuid(), properties=[prop]))
    results = m.ResultsType(id=ids.new_id("results"), results=[result], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    data = m.DataType(id=ids.new_id("data"), results_list=[results], content=m.GlobalObjectContent(uuid=ids.new_uuid()))

    event = new_complete_event(ids.new_id("event"), instr.id, id_factory=ids)
    trace = m.TraceType(id=ids.new_id("trace"), ref=program.id, events=[event], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    log = m.LogType(id=ids.new_id("log"), ref=method.id, traces=[trace], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    event_log = m.EventLogType(id=ids.new_id("eventlog"), logs=[log], content=m.GlobalObjectContent(uuid=ids.new_uuid()))

    return m.MaimlRootType(document=document, protocol=protocol, data=data, event_log=event_log)


def _find_property(root_obj, key):
    result = root_obj.data.results_list[0].results[0]
    for prop in result.content.properties:
        if prop.key == key:
            return prop
    raise AssertionError(f"property {key!r} not found")



# ---------------------------------------------------------------------------
# Regression tests for the external review (PyMaiML review findings 01-03,
# 2026-09-07): signature round-trip crash, empty-string/absent confusion
# for <description>/<format>, and a conflicting-declaration safety net.
# ---------------------------------------------------------------------------

def _minimal_root_with_signature(signature_xml):
    """Build the smallest MaimlRootType whose document carries `signature`
    -- mirrors conftest.py's minimal_root fixture, but with a <Signature>
    attached, which that fixture deliberately omits."""
    import maiml_domain as m

    from pymaiml.builders import IdFactory, new_complete_event

    ids = IdFactory()
    vendor = m.VendorType(id=ids.new_id("vendor"), content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    owner = m.OwnerType(id=ids.new_id("owner"), content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    creator = m.CreatorType(id=ids.new_id("creator"),
                             vendor_refs=[m.VendorRefType(id=ids.new_id("ref"), ref=vendor.id)],
                             content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    document = m.DocumentType(id=ids.new_id("doc"), date=dt.datetime.now(dt.timezone.utc),
                               creators=[creator], vendors=[vendor], owners=[owner],
                               content=m.GlobalObjectContent(uuid=ids.new_uuid()),
                               signature=signature_xml)

    place = m.PlaceType(id=ids.new_id("place"))
    trans = m.TransitionType(id=ids.new_id("trans"))
    arc = m.ArcType(id=ids.new_id("arc"), source=place.id, target=trans.id)
    pnml = m.PnmlType(id=ids.new_id("pnml"), places=[place], transitions=[trans], arcs=[arc],
                       content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    instr = m.InstructionType(id=ids.new_id("instr"),
                               transition_refs=[m.TransitionRefType(id=ids.new_id("ref"), ref=trans.id)],
                               content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    program = m.ProgramType(id=ids.new_id("program"), instructions=[instr], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    method = m.MethodType(id=ids.new_id("method"), pnmls=[pnml], programs=[program], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    mt = m.MaterialTemplateType(id=ids.new_id("mt"), place_refs=[m.PlaceRefType(id=ids.new_id("ref"), ref=place.id)],
                                 content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    protocol = m.ProtocolType(id=ids.new_id("protocol"), methods=[method], material_templates=[mt],
                               content=m.GlobalObjectContent(uuid=ids.new_uuid()))

    material = m.MaterialType(id=ids.new_id("material"), ref=mt.id, content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    results = m.ResultsType(id=ids.new_id("results"), materials=[material], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    data = m.DataType(id=ids.new_id("data"), results_list=[results], content=m.GlobalObjectContent(uuid=ids.new_uuid()))

    event = new_complete_event(ids.new_id("event"), instr.id, id_factory=ids)
    trace = m.TraceType(id=ids.new_id("trace"), ref=program.id, events=[event], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    log = m.LogType(id=ids.new_id("log"), ref=method.id, traces=[trace], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    event_log = m.EventLogType(id=ids.new_id("eventlog"), logs=[log], content=m.GlobalObjectContent(uuid=ids.new_uuid()))

    return m.MaimlRootType(document=document, protocol=protocol, data=data, event_log=event_log)


def _minimal_root_with_encrypted_document_content():
    """Build the smallest MaimlRootType whose document's content uses the
    encryptionGroup (xs:choice) branch of GlobalObjectContent -- an
    embedded, namespace-qualified XML fragment appended verbatim by
    _write_encryption(), the same shape of hazard a document <Signature>
    used to exercise here before dumps() stopped re-emitting signatures
    entirely (see test_dumps_never_writes_a_signature below)."""
    import maiml_domain as m

    from pymaiml.builders import IdFactory, new_complete_event

    ids = IdFactory()
    vendor = m.VendorType(id=ids.new_id("vendor"), content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    owner = m.OwnerType(id=ids.new_id("owner"), content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    creator = m.CreatorType(id=ids.new_id("creator"),
                             vendor_refs=[m.VendorRefType(id=ids.new_id("ref"), ref=vendor.id)],
                             content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    encrypted_content = m.GlobalObjectContent(
        encryption=m.EncryptionType(
            encrypted_data=(
                '<xenc:EncryptedData xmlns:xenc="http://www.w3.org/2001/04/xmlenc#">'
                "<xenc:CipherData><xenc:CipherValue>AAAA</xenc:CipherValue></xenc:CipherData>"
                "</xenc:EncryptedData>"
            )
        )
    )
    document = m.DocumentType(id=ids.new_id("doc"), date=dt.datetime.now(dt.timezone.utc),
                               creators=[creator], vendors=[vendor], owners=[owner],
                               content=encrypted_content)

    place = m.PlaceType(id=ids.new_id("place"))
    trans = m.TransitionType(id=ids.new_id("trans"))
    arc = m.ArcType(id=ids.new_id("arc"), source=place.id, target=trans.id)
    pnml = m.PnmlType(id=ids.new_id("pnml"), places=[place], transitions=[trans], arcs=[arc],
                       content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    instr = m.InstructionType(id=ids.new_id("instr"),
                               transition_refs=[m.TransitionRefType(id=ids.new_id("ref"), ref=trans.id)],
                               content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    program = m.ProgramType(id=ids.new_id("program"), instructions=[instr], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    method = m.MethodType(id=ids.new_id("method"), pnmls=[pnml], programs=[program], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    mt = m.MaterialTemplateType(id=ids.new_id("mt"), place_refs=[m.PlaceRefType(id=ids.new_id("ref"), ref=place.id)],
                                 content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    protocol = m.ProtocolType(id=ids.new_id("protocol"), methods=[method], material_templates=[mt],
                               content=m.GlobalObjectContent(uuid=ids.new_uuid()))

    material = m.MaterialType(id=ids.new_id("material"), ref=mt.id, content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    results = m.ResultsType(id=ids.new_id("results"), materials=[material], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    data = m.DataType(id=ids.new_id("data"), results_list=[results], content=m.GlobalObjectContent(uuid=ids.new_uuid()))

    event = new_complete_event(ids.new_id("event"), instr.id, id_factory=ids)
    trace = m.TraceType(id=ids.new_id("trace"), ref=program.id, events=[event], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    log = m.LogType(id=ids.new_id("log"), ref=method.id, traces=[trace], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    event_log = m.EventLogType(id=ids.new_id("eventlog"), logs=[log], content=m.GlobalObjectContent(uuid=ids.new_uuid()))

    return m.MaimlRootType(document=document, protocol=protocol, data=data, event_log=event_log)


def test_encrypted_data_round_trips_without_duplicate_namespace_error():
    """<EncryptedData> read back via loads() is re-serialized by lxml with
    every namespace declaration in scope baked into the fragment text
    (including ones inherited from the root, unrelated to the fragment
    itself). Re-appending that text on the next dumps() call makes
    xml.etree.ElementTree auto-declare its own ns0/ns1/... prefix for the
    namespace(s) actually used inside it -- and before the fix (originally
    caught via a document <Signature>, which exercised the exact same
    _dedupe_root_namespace_decls() path), that could collide with the very
    same prefix loads() had reported back via LoadedMaiml.namespaces (the
    documented load-modify-dump workflow), producing two
    xmlns:ns0="..." attributes on the root <maiml> element and:
    xml.parsers.expat.ExpatError: duplicate attribute."""
    root = _minimal_root_with_encrypted_document_content()

    xml1 = serialization.dumps(root)
    loaded = serialization.loads(xml1, validate=False)  # 検証対象外：EncryptedData の配置のみを確認する断片
    assert loaded.namespaces  # the xmlenc namespace was captured, as documented

    # This is exactly the documented load-modify-dump workflow
    # (LoadedMaiml.namespaces docstring: "Pass this straight back as
    # dumps(..., extra_namespaces=namespaces)") -- it must not raise.
    xml2 = serialization.dumps(loaded.root, extra_namespaces=loaded.namespaces)

    # ...and the result must itself be stable under a second round trip.
    loaded2 = serialization.loads(xml2, validate=False)
    xml3 = serialization.dumps(loaded2.root, extra_namespaces=loaded2.namespaces)
    assert xml2 == xml3


def test_dumps_rejects_genuinely_conflicting_root_namespace_declaration():
    """The fix above must not silently pick a winner when two *different*
    namespace URIs end up declared under the same prefix on the root
    element -- that would silently point some tags/keys at the wrong
    namespace instead of failing loudly."""
    from pymaiml.serialization import _dedupe_root_namespace_decls

    xml_text = (
        '<maiml xmlns:ns0="http://example.org/a" xmlns:ns0="http://example.org/b">'
        "<x/></maiml>"
    )
    with pytest.raises(ValueError, match="conflicting declarations"):
        _dedupe_root_namespace_decls(xml_text)


def test_empty_property_value_and_description_round_trip_as_empty_string():
    """<description/> is a valid, present-but-empty xs:string element
    (minOccurs="0") distinct from the element being absent. Before the
    fix, both _read_global_content's use of _text_of() and
    _read_property_or_content's own inline description-reading loop used
    `child.text` directly -- None for an empty element in both lxml and
    ElementTree -- so an empty <description/> was indistinguishable from a
    missing one, and dumps() silently dropped it on the next round trip."""
    import maiml_domain as m

    prop = m.StringType(key="ex:note", value="", description="")
    root = _minimal_root_with_result_property(prop)

    xml_text = serialization.dumps(root, extra_namespaces={"ex": "http://example.org/ex", "lifecycle": LIFECYCLE_NS})
    assert "<description/>" in xml_text or "<description />" in xml_text

    loaded = serialization.loads(xml_text)
    loaded_prop = _find_property(loaded.root, "ex:note")
    assert loaded_prop.value == ""
    assert loaded_prop.description == ""


def test_absent_property_description_still_round_trips_as_none():
    """Companion to the test above: the fix must not turn "absent" into
    "" -- only "present but empty" should become ''."""
    import maiml_domain as m

    prop = m.StringType(key="ex:note", value="x")
    root = _minimal_root_with_result_property(prop)

    xml_text = serialization.dumps(root, extra_namespaces={"ex": "http://example.org/ex", "lifecycle": LIFECYCLE_NS})
    loaded = serialization.loads(xml_text)
    loaded_prop = _find_property(loaded.root, "ex:note")
    assert loaded_prop.description is None


def _minimal_root_with_result_insertion(insertion):
    """Build the smallest MaimlRootType whose single result carries
    `insertion` -- mirrors _minimal_root_with_result_property, but for the
    insertion* branch of globalObjectContentGroup instead of property*."""
    import maiml_domain as m

    from pymaiml.builders import IdFactory, new_complete_event

    ids = IdFactory()
    place = m.PlaceType(id=ids.new_id("place"))
    trans = m.TransitionType(id=ids.new_id("trans"))
    arc = m.ArcType(id=ids.new_id("arc"), source=place.id, target=trans.id)
    pnml = m.PnmlType(id=ids.new_id("pnml"), places=[place], transitions=[trans], arcs=[arc],
                       content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    instr = m.InstructionType(id=ids.new_id("instr"),
                               transition_refs=[m.TransitionRefType(id=ids.new_id("ref"), ref=trans.id)],
                               content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    program = m.ProgramType(id=ids.new_id("program"), instructions=[instr], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    method = m.MethodType(id=ids.new_id("method"), pnmls=[pnml], programs=[program], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    rt = m.ResultTemplateType(id=ids.new_id("rt"), place_refs=[m.PlaceRefType(id=ids.new_id("ref"), ref=place.id)],
                               content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    protocol = m.ProtocolType(id=ids.new_id("protocol"), methods=[method], result_templates=[rt],
                               content=m.GlobalObjectContent(uuid=ids.new_uuid()))

    vendor = m.VendorType(id=ids.new_id("vendor"), content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    owner = m.OwnerType(id=ids.new_id("owner"), content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    creator = m.CreatorType(id=ids.new_id("creator"),
                             vendor_refs=[m.VendorRefType(id=ids.new_id("ref"), ref=vendor.id)],
                             content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    document = m.DocumentType(id=ids.new_id("doc"), date=dt.datetime.now(dt.timezone.utc),
                               creators=[creator], vendors=[vendor], owners=[owner],
                               content=m.GlobalObjectContent(uuid=ids.new_uuid()))

    result = m.ResultType(id=ids.new_id("result"), ref=rt.id,
                           content=m.GlobalObjectContent(uuid=ids.new_uuid(), insertions=[insertion]))
    results = m.ResultsType(id=ids.new_id("results"), results=[result], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    data = m.DataType(id=ids.new_id("data"), results_list=[results], content=m.GlobalObjectContent(uuid=ids.new_uuid()))

    event = new_complete_event(ids.new_id("event"), instr.id, id_factory=ids)
    trace = m.TraceType(id=ids.new_id("trace"), ref=program.id, events=[event], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    log = m.LogType(id=ids.new_id("log"), ref=method.id, traces=[trace], content=m.GlobalObjectContent(uuid=ids.new_uuid()))
    event_log = m.EventLogType(id=ids.new_id("eventlog"), logs=[log], content=m.GlobalObjectContent(uuid=ids.new_uuid()))

    return m.MaimlRootType(document=document, protocol=protocol, data=data, event_log=event_log)


def _find_insertion(root_obj):
    result = root_obj.data.results_list[0].results[0]
    return result.content.insertions[0]


def test_empty_insertion_format_round_trips_as_empty_string():
    """Same absent-vs-empty bug as the property description test above,
    but for InsertionType.format (_read_insertion() had its own,
    independent instance of the same `child.text if ... else None`
    pattern)."""
    import maiml_domain as m

    insertion = m.InsertionType(uri="a.png", hash=m.HashType(value=b"\x00" * 32), format="")
    root = _minimal_root_with_result_insertion(insertion)

    xml_text = serialization.dumps(root, extra_namespaces={"lifecycle": LIFECYCLE_NS})
    assert "<format/>" in xml_text or "<format />" in xml_text

    loaded = serialization.loads(xml_text)
    assert _find_insertion(loaded.root).format == ""


def test_absent_insertion_format_still_round_trips_as_none():
    """Companion to the test above: an insertion with no format at all
    must still come back as None, not ""."""
    import maiml_domain as m

    insertion = m.InsertionType(uri="a.png", hash=m.HashType(value=b"\x00" * 32))
    root = _minimal_root_with_result_insertion(insertion)

    loaded = serialization.loads(serialization.dumps(root, extra_namespaces={"lifecycle": LIFECYCLE_NS}))
    assert _find_insertion(loaded.root).format is None



# ---------------------------------------------------------------------------
# Regression test for the external review's "worth considering" finding 05
# (2026-09-07): units/formatString/scaleFactor are only valid on numeric
# property/content classes, but loads() used to pass them through
# unconditionally and let a raw TypeError from the domain class's __init__
# reach the caller.
# ---------------------------------------------------------------------------

def test_units_on_a_class_that_does_not_accept_it_raises_a_clear_error():
    """stringType has no `units` parameter (only numeric xsi:types do), so
    a file that puts units="..." on one is not MaiML-Schema-1_0 valid.
    Before the fix, this reached the caller as a raw
    `TypeError: _ScalarPropertyBase.__init__() got an unexpected keyword
    argument 'units'`; it must now be a clear, MaiML-specific ValueError
    instead."""
    import xml.etree.ElementTree as ET

    el = ET.fromstring(
        '<property xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        'key="ex:k" xsi:type="stringType" units="Pa"><value>x</value></property>'
    )
    with pytest.raises(ValueError, match="does not accept a 'units' value"):
        serialization._read_property_or_content(el)


def test_units_formatstring_scalefactor_on_a_class_that_accepts_them_still_work():
    """Companion to the test above: the guard must not reject the normal,
    valid case (a numeric xsi:type that does accept these attributes)."""
    import xml.etree.ElementTree as ET

    el = ET.fromstring(
        '<property xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        'key="ex:k" xsi:type="floatType" units="Pa" formatString="0.00" '
        'scaleFactor="2"><value>1.5</value></property>'
    )
    prop = serialization._read_property_or_content(el)
    assert prop.units == "Pa"
    assert prop.format_string == "0.00"
    assert prop.scale_factor == 2
    assert prop.value == 1.5



# ---------------------------------------------------------------------------
# Regression tests for dumps() unconditionally dropping document.signature.
# Earlier versions had a drop_stale_signature= parameter that kept a
# signature through dumps() when nothing besides the signature itself had
# changed since load. That was removed: dumps() cannot guarantee any
# serialization it produces is still a valid carrier for a pre-existing
# enveloped signature (indentation/namespace-placement/attribute-ordering
# differences alone can break a JIS X 5093 / ETSI TS 101 903 digest even
# with zero content changes), so "detectably unchanged" is no longer
# treated as grounds to keep the old signature. See dumps()'s docstring.
# ---------------------------------------------------------------------------

def _inject_signature_as_first_document_child(xml_text: str, document_id: str, signature_xml: str) -> str:
    """Splice `signature_xml` in as the first child of <document id=...>
    in `xml_text` -- simulates "this file was signed by some other,
    JIS/XAdES-compliant tool", since dumps() itself never writes a
    <document> Signature (see dumps()'s docstring) and so cannot be used
    to produce such an input directly."""
    marker = f'<document id="{document_id}">'
    assert marker in xml_text, f"expected {marker!r} in dumps() output"
    return xml_text.replace(marker, marker + signature_xml, 1)


def test_dumps_never_writes_a_document_signature():
    """The most basic guarantee: whatever document.signature holds,
    dumps() output never contains a <Signature>, and the caller's own
    object is left untouched -- dumps() decides what to WRITE, it does not
    mutate document.signature behind the caller's back."""
    root = _minimal_root_with_signature(
        '<ds:Signature xmlns:ds="http://www.w3.org/2000/09/xmldsig#">'
        "<ds:SignedInfo><ds:DigestValue>AAAA</ds:DigestValue></ds:SignedInfo>"
        "<ds:SignatureValue>BBBB</ds:SignatureValue></ds:Signature>"
    )

    xml_text = serialization.dumps(root)

    assert "Signature" not in xml_text
    assert root.document.signature is not None


def test_loads_still_reads_a_signature_dumps_never_wrote():
    """loads() must still parse and expose an existing <Signature> (e.g.
    to hand to an external verifier) even though dumps() itself never
    emits one -- pymaiml can read a signed file, it just makes no claim
    about being able to reproduce a still-valid one on the way back out."""
    root = _minimal_root_with_signature(None)
    xml_without_signature = serialization.dumps(root)
    assert "Signature" not in xml_without_signature

    signature_xml = (
        '<ds:Signature xmlns:ds="http://www.w3.org/2000/09/xmldsig#">'
        "<ds:SignedInfo><ds:DigestValue>AAAA</ds:DigestValue></ds:SignedInfo>"
        "<ds:SignatureValue>BBBB</ds:SignatureValue></ds:Signature>"
    )
    xml_signed_elsewhere = _inject_signature_as_first_document_child(
        xml_without_signature, root.document.id, signature_xml
    )

    loaded = serialization.loads(xml_signed_elsewhere, validate=False)  # 形だけの Signature（XMLDSig として不完全）
    assert loaded.root.document.signature is not None
    assert "SignatureValue" in loaded.root.document.signature


def test_dumps_drops_a_loaded_signature_even_with_no_further_edits():
    """The specific case the old drop_stale_signature= mechanism used to
    treat as safe to keep (load a signed file, change nothing, dump again)
    must now drop the signature too -- "nothing else changed" was never a
    guarantee that dumps()'s own formatting reproduces the exact byte form
    the signature's digest was computed over."""
    root = _minimal_root_with_signature(None)
    xml_without_signature = serialization.dumps(root)
    signature_xml = (
        '<ds:Signature xmlns:ds="http://www.w3.org/2000/09/xmldsig#">'
        "<ds:SignedInfo><ds:DigestValue>CCCC</ds:DigestValue></ds:SignedInfo>"
        "<ds:SignatureValue>DDDD</ds:SignatureValue></ds:Signature>"
    )
    xml_signed_elsewhere = _inject_signature_as_first_document_child(
        xml_without_signature, root.document.id, signature_xml
    )
    loaded = serialization.loads(xml_signed_elsewhere, validate=False)  # 形だけの Signature（XMLDSig として不完全）
    assert loaded.root.document.signature is not None  # loads() did read it

    # No edits at all since load -- yet dumps() must still drop it.
    xml2 = serialization.dumps(loaded.root, extra_namespaces=loaded.namespaces)
    assert "Signature" not in xml2
    assert loaded.root.document.signature is not None  # caller's object untouched


def test_dumps_no_longer_accepts_drop_stale_signature():
    """drop_stale_signature= was removed outright, not just defaulted to a
    no-op -- passing it must fail loudly (TypeError: unexpected keyword
    argument) rather than being silently ignored."""
    root = _minimal_root_with_signature(None)
    with pytest.raises(TypeError):
        serialization.dumps(root, drop_stale_signature=object())


@pytest.mark.parametrize("pretty", [False, True])
@pytest.mark.parametrize("value", ["7.50e0", "00123", "true", " ABC  DEF ", "\n \n", "A\n\nB\n", "A\rB\r\nC", "ABC<!-- comment -->DEF"])
def test_string_type_preserves_exact_character_data(value, pretty):
    import maiml_domain as m

    root = _minimal_root_with_result_property(m.StringType(key="ex:value", value=value))
    xml = serialization.dumps(root, extra_namespaces={"ex": "urn:example", "lifecycle": LIFECYCLE_NS}, pretty=pretty)
    loaded = serialization.loads(xml)
    assert _find_property(loaded.root, "ex:value").value == value


@pytest.mark.parametrize("pretty", [False, True])
def test_comments_and_processing_instructions_do_not_truncate_value(pretty):
    import maiml_domain as m

    root = _minimal_root_with_result_property(m.StringType(key="ex:value", value="ABCDEF"))
    xml = serialization.dumps(root, extra_namespaces={"ex": "urn:example", "lifecycle": LIFECYCLE_NS}, pretty=pretty)
    xml = xml.replace("<value>ABCDEF</value>", "<value>ABC<!-- comment -->D<?test x?>EF</value>")
    loaded = serialization.loads(xml)
    assert _find_property(loaded.root, "ex:value").value == "ABCDEF"
    reloaded = serialization.loads(serialization.dumps(loaded.root, extra_namespaces=loaded.namespaces, pretty=pretty))
    assert _find_property(reloaded.root, "ex:value").value == "ABCDEF"


@pytest.mark.parametrize("type_name", ["FloatType", "DoubleType"])
@pytest.mark.parametrize("lexeme", ["7.50e0", "+7.500E+00", "-0.00", "INF", "-INF", "NaN"])
def test_loaded_float_lexeme_preserved_and_domain_remains_float(type_name, lexeme):
    import maiml_domain as m
    from lxml import etree

    root = _minimal_root_with_result_property(getattr(m, type_name)(key="ex:value", value=7.5))
    xml = serialization.dumps(root, extra_namespaces={"ex": "urn:example", "lifecycle": LIFECYCLE_NS}).replace("<value>7.5</value>", f"<value>{lexeme}</value>")
    loaded = serialization.loads(xml)
    prop = _find_property(loaded.root, "ex:value")
    assert type(prop.value) is float
    for pretty in (False, True):
        output = serialization.dumps(loaded.root, extra_namespaces=loaded.namespaces, pretty=pretty)
        assert f"<value>{lexeme}</value>" in output
        etree.fromstring(output.encode())
    prop.value = 8.0
    assert "<value>8.0</value>" in serialization.dumps(loaded.root, extra_namespaces=loaded.namespaces)


@pytest.mark.parametrize("cls_name", ["FloatType", "DoubleType"])
@pytest.mark.parametrize("value,lexeme", [(float("inf"), "INF"), (float("-inf"), "-INF"), (float("nan"), "NaN")])
def test_new_float_special_value_uses_valid_xml_lexeme(cls_name, value, lexeme, tmp_path):
    import maiml_domain as m
    from pymaiml.validation import validate

    root = _minimal_root_with_result_property(getattr(m, cls_name)(key="ex:value", value=value))
    path = tmp_path / "float.maiml"
    # Full schema test for the value's XML primitive representation.
    xml = serialization.dumps(root, extra_namespaces={"ex": "urn:example", "lifecycle": LIFECYCLE_NS})
    assert f"<value>{lexeme}</value>" in xml
    path.write_text(xml, encoding="utf-8")
    assert not [i for i in validate(path).findings if i.code.startswith("XSD")], validate(path)


def test_float_list_lexeme_preserves_spacing_and_does_not_override_edits():
    from lxml import etree
    xml = '<content xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" key="k" xsi:type="contentFloatListType"><value>7.50e0  -0.0\n INF NaN</value></content>'
    obj = serialization._read_property_or_content(etree.fromstring(xml))
    assert all(type(v) is float for v in obj.values)
    import xml.etree.ElementTree as ET
    parent = ET.Element("parent")
    el = serialization._write_property_or_content(parent, obj)
    assert el.find("value").text == "7.50e0  -0.0\n INF NaN"
    obj.values[0] = 9.0
    el = serialization._write_property_or_content(parent, obj)
    assert el.find("value").text == "9.0 -0.0 INF NaN"
