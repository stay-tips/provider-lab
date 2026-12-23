"""The periodic drift report (scripts/drift_report.py), offline parts only."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("drift_report", ROOT / "scripts" / "drift_report.py")
drift = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drift)


def test_pinned_alloggiati_wsdl_matches_manifest_and_lab():
    section = drift.alloggiati_section(api=None)
    assert section.errors == []
    assert "12 of 12" in section.notes[0]


def test_vendored_copy_that_moved_is_an_error(tmp_path):
    vendored = tmp_path / "integrations" / "compliance" / "alloggiati" / "wsdl"
    vendored.mkdir(parents=True)
    (vendored / "service.wsdl").write_text("<definitions/>")
    section = drift.alloggiati_section(api=tmp_path)
    assert any("differs" in error for error in section.errors)


def test_channex_operation_changes_are_classified():
    before = {"a.json": '{"paths": {"/channels": {"get": {"x": 1}}, "/photos": {"get": {}}}}'}
    after = {"a.json": '{"paths": {"/channels": {"get": {"x": 2}}}}'}
    old, new = drift.openapi_operations(before), drift.openapi_operations(after)
    assert old[("GET", "/channels")] != new[("GET", "/channels")]
    assert ("GET", "/photos") not in new


def test_offline_report_skips_the_network():
    section = drift.channex_section(offline=True)
    assert section.errors == [] and "skipped (--offline)" in section.notes
