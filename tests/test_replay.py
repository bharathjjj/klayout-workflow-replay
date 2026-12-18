import csv
import hashlib
import json
from pathlib import Path
import runpy

import klayout.db as db
import pytest

from klayout_workflow_replay.cli import main, replay


@pytest.fixture
def example(tmp_path):
    source = Path(__file__).parents[1] / "examples"
    (tmp_path / "generate.py").write_text((source / "generate.py").read_text())
    runpy.run_path(str(tmp_path / "generate.py"))
    path = tmp_path / "workflow.json"
    path.write_text((source / "workflow.json").read_text())
    return path


def update(path, change):
    data = json.loads(path.read_text())
    change(data)
    path.write_text(json.dumps(data))


def by_name(report, name):
    return next(row for row in report["results"] if row["name"] == name)


def test_all_checks_and_reports(example, tmp_path):
    out = tmp_path / "reports"
    assert main([str(example), "--output", str(out)]) == 0
    report = json.loads((out / "report.json").read_text())
    assert report["passed"]
    assert len(report["results"]) == 5
    assert len(report["input_sha256"]) == 4
    for path, digest in report["input_sha256"].items():
        assert hashlib.sha256(Path(path).read_bytes()).hexdigest() == digest
    with (out / "report.csv").open() as stream:
        assert len(list(csv.DictReader(stream))) == 5


def test_width_violation(example):
    update(example, lambda data: data["steps"][1].update(minimum_um=1.001))
    result = by_name(replay(example), "resistor width")
    assert result["status"] == "fail"
    assert result["details"]["marker_count"] > 0


def test_space_violation(example):
    update(example, lambda data: data["steps"][2].update(minimum_um=5.1))
    result = by_name(replay(example), "contact spacing")
    assert result["status"] == "fail"
    assert result["details"]["marker_count"] > 0


def test_geometry_difference(example):
    path = example.parent / "generated/reference.oas"
    layout = db.Layout()
    layout.read(str(path))
    layout.top_cell().shapes(layout.layer(1, 0)).insert(db.Box(8000, 0, 9000, 1000))
    layout.write(str(path))
    result = by_name(replay(example), "geometry regression")
    assert result["status"] == "fail"
    assert result["details"]["layers"][0]["xor_area_um2"] == 1


def test_lvs_mismatch(example):
    (example.parent / "generated/reference.spi").write_text(
        ".SUBCKT TOP A B\nR1 A B 100\n.ENDS TOP\n"
    )
    result = by_name(replay(example), "resistor LVS")
    assert result["status"] == "fail"
    assert result["details"]["matches"] is False


def test_missing_layer_is_failure(example):
    update(example, lambda data: data["steps"][0]["required"].append([99, 0]))
    result = by_name(replay(example), "required layers")
    assert result["status"] == "fail"
    assert result["details"]["missing"] == [[99, 0]]


def test_missing_drc_layer_is_error(example, tmp_path):
    update(example, lambda data: data["steps"][1].update(layer=[99, 0]))
    assert main([str(example), "--output", str(tmp_path / "reports")]) == 2


def test_different_dbu_is_error(example):
    path = example.parent / "generated/reference.oas"
    layout = db.Layout()
    layout.read(str(path))
    layout.dbu = 0.002
    layout.write(str(path))
    result = by_name(replay(example), "geometry regression")
    assert result["status"] == "error"
    assert "same database unit" in result["details"]["message"]


def test_failure_exit_code(example, tmp_path):
    update(example, lambda data: data["steps"][1].update(minimum_um=1.5))
    assert main([str(example), "--output", str(tmp_path / "reports")]) == 1


def test_unknown_step(example):
    update(example, lambda data: data["steps"][0].update(type="other"))
    assert replay(example)["results"][0]["status"] == "error"


def test_invalid_workflow(example, tmp_path):
    update(example, lambda data: data.update(schema_version=2))
    assert main([str(example), "--output", str(tmp_path / "reports")]) == 2


def test_empty_comparison_is_error(example):
    update(example, lambda data: data["steps"][3].update(layers=[]))
    result = by_name(replay(example), "geometry regression")
    assert result["status"] == "error"


def test_schematic_include_requires_explicit_input(example):
    (example.parent / "generated/reference.spi").write_text(
        '.include "other.spi"\n'
    )
    result = by_name(replay(example), "resistor LVS")
    assert result["status"] == "error"
    assert "self-contained SPICE" in result["details"]["message"]


def test_report_cannot_overwrite_workflow(example):
    workflow = example.with_name("report.json")
    workflow.write_bytes(example.read_bytes())
    original = workflow.read_bytes()
    assert main([str(workflow), "--output", str(workflow.parent)]) == 2
    assert workflow.read_bytes() == original


def test_malformed_workflow_has_error_exit(tmp_path):
    workflow = tmp_path / "workflow.json"
    workflow.write_text("[]")
    assert main([str(workflow), "--output", str(tmp_path / "reports")]) == 2
