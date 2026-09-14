"""
Regression tests for pymaiml.validation's rule set.

Each MUST/SHOULD-level rule pymaiml.validation implements (module docstring
+ each Finding code raised in the source) gets at least one negative-case
test here confirming it actually fires with the *right* rule code -- not
just "some error happened somewhere" -- plus the existing positive-case
smoke test (test_valid_file_has_no_errors) confirming none of them false-
positive on a genuinely valid file.

Two constructions are used, matching whichever is simplest for the rule
under test:

  - Mutating the XML text serialization.dumps(minimal_root) produces (the
    pattern the pre-existing EVT-02 test already used) -- for rules that
    need a realistic id/ref-linked object graph (REF-01, EVT-01/02).
  - A minimal hand-written XML fragment wrapped in _envelope() -- for
    rules pymaiml.validation checks independently of overall schema
    validity (see _run_supplementary_checks(): it runs unconditionally on
    any well-formed <maiml> document, valid or not). This is far less
    boilerplate than building a full maiml_domain object tree for every
    rule, and it exercises validation.py's checks in isolation from
    maiml_domain's/builders' own construction-time checks.

Not covered here: XSD-02 (an lxml-internal-error path that only surfaces
for certain unresolved-DOCTYPE-entity shapes; already indirectly exercised,
without asserting the specific code, by
test_xml_security.test_validate_does_not_crash_or_leak_secret_on_external_entity_payload
-- pinning an exact trigger condition for XSD-02 itself would couple this
suite to libxml2 internals rather than to pymaiml's own logic).
"""
from __future__ import annotations

import re

from pymaiml import serialization, validation
from pymaiml.builders import LIFECYCLE_NS

MAIML_NS = "http://www.maiml.org/schemas"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"


def _envelope(body: str, *, xsi_type: str = "maimlRootType", version: str = "1.0",
              extra_ns: str = "", encoding: str = "UTF-8") -> str:
    """Wrap `body` in a minimal <maiml> root element. Deliberately does NOT
    aim for overall schema validity -- see module docstring."""
    return (
        f'<?xml version="1.0" encoding="{encoding}"?>\n'
        f'<maiml xmlns="{MAIML_NS}" xmlns:xsi="{XSI_NS}" '
        f'xsi:type="{xsi_type}" version="{version}"{extra_ns}>\n'
        f"{body}\n"
        f"</maiml>\n"
    )


def _write_and_validate(tmp_path, xml_text: str, filename: str = "sample.maiml"):
    path = tmp_path / filename
    path.write_bytes(xml_text.encode("utf-8"))
    return validation.validate(path)


def _dump_minimal(minimal_root) -> str:
    return serialization.dumps(minimal_root, extra_namespaces={"lifecycle": LIFECYCLE_NS})


# ---------------------------------------------------------------------------
# Baseline (pre-existing)
# ---------------------------------------------------------------------------

def test_valid_file_has_no_errors(minimal_root, tmp_path):
    out = tmp_path / "sample.maiml"
    serialization.dump(minimal_root, out, extra_namespaces={"lifecycle": LIFECYCLE_NS})
    result = validation.validate(out)
    assert result.ok
    assert result.errors == []


def test_result_to_dict_and_json_roundtrip(minimal_root, tmp_path):
    import json

    out = tmp_path / "sample.maiml"
    serialization.dump(minimal_root, out, extra_namespaces={"lifecycle": LIFECYCLE_NS})
    result = validation.validate(out)
    parsed = json.loads(result.to_json())
    assert parsed["valid"] is True
    assert parsed["errors"] == []


# ---------------------------------------------------------------------------
# File-level checks
# ---------------------------------------------------------------------------

def test_ext01_warns_on_non_standard_extension(minimal_root, tmp_path):
    out = tmp_path / "sample.txt"  # not .maiml / .maiml.zip / .mai
    serialization.dump(minimal_root, out, extra_namespaces={"lifecycle": LIFECYCLE_NS})
    result = validation.validate(out)
    assert any(f.code == "EXT-01" for f in result.warnings)
    # a wrong extension alone must not make an otherwise-valid file invalid
    assert result.ok


def test_enc01_warns_on_non_utf8_encoding_declaration(minimal_root, tmp_path):
    xml_text = _dump_minimal(minimal_root).replace(
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<?xml version="1.0" encoding="Shift_JIS"?>',
        1,
    )
    result = _write_and_validate(tmp_path, xml_text)
    assert any(f.code == "ENC-01" for f in result.warnings)


def test_xml01_reports_not_well_formed(tmp_path):
    result = _write_and_validate(tmp_path, "<maiml><unclosed>")
    assert not result.ok
    assert any(f.code == "XML-01" for f in result.errors)


def test_io01_reports_missing_file(tmp_path):
    result = validation.validate(tmp_path / "does-not-exist.maiml")
    assert not result.ok
    assert any(f.code == "IO-01" for f in result.errors)


# ---------------------------------------------------------------------------
# XSD structural validation
# ---------------------------------------------------------------------------

def test_xsd01_reports_schema_violation_when_required_element_missing(minimal_root, tmp_path):
    xml_text = _dump_minimal(minimal_root)
    mutated = re.sub(r"<date>.*?</date>", "", xml_text, count=1, flags=re.S)
    assert mutated != xml_text, "sanity check: <date> should have been present and removed"
    result = _write_and_validate(tmp_path, mutated)
    assert not result.ok
    assert any(f.code == "XSD-01" for f in result.errors)


# ---------------------------------------------------------------------------
# Root element / attribute checks (ROOT-*)
# ---------------------------------------------------------------------------

def test_root01_reports_version_mismatch(tmp_path):
    result = _write_and_validate(tmp_path, _envelope("", version="2.0"))
    assert any(f.code == "ROOT-01" for f in result.errors)


def test_root02_reports_missing_xsi_type(tmp_path):
    xml_text = (
        f'<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<maiml xmlns="{MAIML_NS}" xmlns:xsi="{XSI_NS}" version="1.0"></maiml>\n'
    )
    result = _write_and_validate(tmp_path, xml_text)
    assert any(f.code == "ROOT-02" for f in result.errors)


def test_root03_warns_on_unknown_xsi_type_value(tmp_path):
    result = _write_and_validate(tmp_path, _envelope("", xsi_type="bogusRootType"))
    assert any(f.code == "ROOT-03" for f in result.warnings)


def test_root04_reports_wrong_root_element(tmp_path):
    xml_text = f'<?xml version="1.0" encoding="UTF-8"?>\n<notMaiml xmlns="{MAIML_NS}"/>\n'
    result = _write_and_validate(tmp_path, xml_text)
    assert not result.ok
    assert any(f.code == "ROOT-04" for f in result.errors)


def test_root05_reports_wrong_default_namespace(tmp_path):
    xml_text = (
        f'<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<maiml xmlns="http://example.org/wrong" xmlns:xsi="{XSI_NS}" '
        f'xsi:type="maimlRootType" version="1.0"/>\n'
    )
    result = _write_and_validate(tmp_path, xml_text)
    assert any(f.code == "ROOT-05" for f in result.errors)


def test_root06_reports_wrong_xsi_namespace(tmp_path):
    xml_text = (
        f'<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<maiml xmlns="{MAIML_NS}" xmlns:xsi="http://example.org/wrong" '
        f'xsi:type="maimlRootType" version="1.0"/>\n'
    )
    result = _write_and_validate(tmp_path, xml_text)
    assert any(f.code == "ROOT-06" for f in result.errors)


def test_root07_warns_on_unknown_features_token(tmp_path):
    xml_text = (
        f'<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<maiml xmlns="{MAIML_NS}" xmlns:xsi="{XSI_NS}" xsi:type="maimlRootType" '
        f'version="1.0" features="bogus-feature"/>\n'
    )
    result = _write_and_validate(tmp_path, xml_text)
    assert any(f.code == "ROOT-07" for f in result.warnings)


# ---------------------------------------------------------------------------
# Supplementary business rules
# ---------------------------------------------------------------------------

def test_ns01_reports_xes_prefix_bound_to_wrong_uri(tmp_path):
    body = (
        '<document id="d1">'
        '<property key="lifecycle:transition" xsi:type="stringType">'
        "<value>complete</value></property>"
        "</document>"
    )
    xml_text = _envelope(body, extra_ns=' xmlns:lifecycle="http://example.org/wrong-lifecycle-ns"')
    result = _write_and_validate(tmp_path, xml_text)
    assert any(f.code == "NS-01" for f in result.errors)


def test_encr01_reports_forbidden_element_replaced_by_encrypted_data(tmp_path):
    body = '<document id="d1"><EncryptedData xmlns="http://www.w3.org/2001/04/xmlenc#"/></document>'
    result = _write_and_validate(tmp_path, _envelope(body))
    assert any(f.code == "ENCR-01" for f in result.errors)


def test_uuid01_recommends_name_based_uuid_for_v4_entity_uuid(tmp_path):
    body = (
        '<document id="d1"><creator id="c1">'
        "<uuid>12345678-1234-4123-8123-123456789abc</uuid>"
        "</creator></document>"
    )
    result = _write_and_validate(tmp_path, _envelope(body))
    assert any(f.code == "UUID-01" for f in result.info)


def test_uuid01_does_not_fire_for_name_based_v5_uuid(tmp_path):
    """Same rule, negative case: a version-5 (name-based) UUID must not be
    flagged -- only version 4 (random) triggers the recommendation."""
    body = (
        '<document id="d1"><creator id="c1">'
        "<uuid>12345678-1234-5123-8123-123456789abc</uuid>"
        "</creator></document>"
    )
    result = _write_and_validate(tmp_path, _envelope(body))
    assert not any(f.code == "UUID-01" for f in result.info)


def test_chn01_reports_chain_missing_uuid_or_hash(tmp_path):
    body = '<document id="d1"><chain><uuid>12345678-1234-4123-8123-123456789abc</uuid></chain></document>'
    result = _write_and_validate(tmp_path, _envelope(body))
    assert any(f.code == "CHN-01" for f in result.errors)


def test_chn02_reports_parent_missing_uuid_or_hash(tmp_path):
    body = '<document id="d1"><parent><uuid>12345678-1234-4123-8123-123456789abc</uuid></parent></document>'
    result = _write_and_validate(tmp_path, _envelope(body))
    assert any(f.code == "CHN-02" for f in result.errors)


def test_evt01_reports_missing_event_log_when_data_has_instances(minimal_root, tmp_path):
    xml_text = _dump_minimal(minimal_root)
    mutated = re.sub(r"<eventLog[ >].*?</eventLog>", "", xml_text, count=1, flags=re.S)
    assert mutated != xml_text, "sanity check: <eventLog>...</eventLog> should have been present and removed"
    result = _write_and_validate(tmp_path, mutated)
    assert not result.ok
    assert any(f.code == "EVT-01" for f in result.errors)


def test_evt02_fires_when_complete_event_is_missing(minimal_root, tmp_path):
    """Break the lifecycle:transition="complete" property key and confirm
    validation actually catches it (not just a trivially-always-passing
    stub)."""
    out = tmp_path / "broken.maiml"
    xml_text = _dump_minimal(minimal_root)
    xml_text = xml_text.replace("lifecycle:transition", "lifecycle:not-transition")
    out.write_text(xml_text, encoding="utf-8")

    result = validation.validate(out)
    assert not result.ok
    assert any(f.code == "EVT-02" for f in result.errors)


# ---------------------------------------------------------------------------
# Ref-target checks (REF-*)
# ---------------------------------------------------------------------------

def test_ref01_reports_dangling_ref(minimal_root, tmp_path):
    xml_text = _dump_minimal(minimal_root)
    mutated = re.sub(r'ref="[^"]+"', 'ref="does-not-exist"', xml_text, count=1)
    assert mutated != xml_text
    result = _write_and_validate(tmp_path, mutated)
    assert not result.ok
    assert any(f.code == "REF-01" for f in result.errors)


def test_ref02_reports_same_kind_parent_ref_mismatch(tmp_path):
    """<templateRef> inside <materialTemplate> must point to another
    materialTemplate -- pointing at a conditionTemplate instead is
    schema-legal-shaped IDREF resolution but wrong at the business-rule
    level (REF_TARGET_RULES alone can't express this; it needs the
    referring element's *parent* -- SAME_KIND_PARENT_RULES)."""
    body = (
        '<protocol id="p1">'
        '<materialTemplate id="mt1"><templateRef ref="ct1"/></materialTemplate>'
        '<conditionTemplate id="ct1"/>'
        "</protocol>"
    )
    result = _write_and_validate(tmp_path, _envelope(body))
    assert any(f.code == "REF-02" for f in result.errors)


def test_ref02_does_not_fire_when_same_kind_parent_ref_matches(tmp_path):
    body = (
        '<protocol id="p1">'
        '<materialTemplate id="mt1"><templateRef ref="mt2"/></materialTemplate>'
        '<materialTemplate id="mt2"/>'
        "</protocol>"
    )
    result = _write_and_validate(tmp_path, _envelope(body))
    assert not any(f.code == "REF-02" for f in result.errors)


def test_ref03_reports_ref_target_wrong_element_type(tmp_path):
    """<vendorRef ref="..."> must resolve to a <vendor>; pointing it at a
    <creator> instead should be rejected even though the id itself
    resolves fine (REF-01 would not catch this -- only REF-03's
    REF_TARGET_RULES element-type check does)."""
    body = (
        '<document id="d1">'
        '<creator id="creator1"/>'
        '<owner id="owner1"><vendorRef ref="creator1"/></owner>'
        "</document>"
    )
    result = _write_and_validate(tmp_path, _envelope(body))
    assert any(f.code == "REF-03" for f in result.errors)


def test_ref03_does_not_fire_when_target_type_matches(tmp_path):
    body = (
        '<document id="d1">'
        '<vendor id="vendor1"/>'
        '<owner id="owner1"><vendorRef ref="vendor1"/></owner>'
        "</document>"
    )
    result = _write_and_validate(tmp_path, _envelope(body))
    assert not any(f.code == "REF-03" for f in result.errors)
