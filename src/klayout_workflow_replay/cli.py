"""Replay a physical verification workflow and record the results."""

import argparse
import csv
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING
import hashlib
from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path
import platform
import sys
import time

import klayout.db as db

from .runsets import run_deck


def positive_number(value):
    number = Decimal(str(value))
    if not number.is_finite() or number <= 0:
        raise ValueError("Expected a finite positive number")
    return number


def layer_pair(value):
    if not isinstance(value, list) or len(value) != 2 or any(
        type(item) is not int or item < 0 for item in value
    ):
        raise ValueError("Layer must be [layer, datatype] with nonnegative integers")
    return tuple(value)


def layer_list(value):
    if not isinstance(value, list) or not value:
        raise ValueError("Expected a nonempty list of layers")
    pairs = [layer_pair(layer) for layer in value]
    if len(set(pairs)) != len(pairs):
        raise ValueError("Layer list contains duplicates")
    return value


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() if hasattr(
            hashlib, "file_digest"
        ) else _digest_stream(stream)


def _digest_stream(stream):
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(block)
    return digest.hexdigest()


class Inputs:
    def __init__(self, base):
        self.base = base
        self.hashes = {}

    def resolve(self, value):
        path = (self.base / value).resolve()
        digest = file_digest(path)
        if self.hashes.setdefault(str(path), digest) != digest:
            raise ValueError(f"Input changed during replay: {path}")
        return path


class Layout:
    def __init__(self, path, top):
        if path.suffix.lower() not in {".gds", ".gdsii", ".oas", ".oasis"}:
            raise ValueError(f"Unsupported layout format: {path.suffix}")
        self.path = path
        self.layout = db.Layout()
        self.layout.read(str(path))
        self.top = self.layout.cell(top)
        if self.top is None:
            raise ValueError(f"Cell {top!r} does not exist in {path}")
        self.dbu = Decimal(str(self.layout.dbu))
        if not self.dbu.is_finite() or self.dbu <= 0:
            raise ValueError("Invalid layout database unit")

    def index(self, layer):
        pair = layer_pair(layer)
        index = self.layout.find_layer(*pair)
        if index is None:
            raise ValueError(f"Required layer {pair} is missing")
        return index

    def region(self, layer):
        return db.Region(self.top.begin_shapes_rec(self.index(layer))).merged()

    def distance(self, value):
        return int((positive_number(value) / self.dbu).to_integral_value(
            rounding=ROUND_CEILING
        ))


def validate_layers(layout, step):
    required = layer_list(step["required"])
    missing = []
    empty = []
    for layer in required:
        pair = layer_pair(layer)
        if layout.layout.find_layer(*pair) is None:
            missing.append(layer)
        elif layout.region(layer).is_empty():
            empty.append(layer)
    return not missing and not empty, {"missing": missing, "empty": empty}


def run_drc(layout, step):
    region = layout.region(step["layer"])
    rule = step["rule"]
    distance = layout.distance(step["minimum_um"])
    if rule == "width":
        violations = region.width_check(distance)
    elif rule == "space":
        violations = region.space_check(distance)
    else:
        raise ValueError(f"Unsupported DRC rule {rule!r}")
    markers = sorted(str(pair) for pair in violations.each())
    return not markers, {
        "rule": rule, "layer": step["layer"], "threshold_dbu": distance,
        "marker_count": len(markers), "markers_dbu": markers,
    }


def compare_layout(layout, step, inputs):
    reference = Layout(inputs.resolve(step["reference"]), step["reference_top"])
    if reference.dbu != layout.dbu:
        raise ValueError("Reference and candidate must have the same database unit")
    rows = []
    for layer in layer_list(step["layers"]):
        pair = layer_pair(layer)
        ref_index = reference.layout.find_layer(*pair)
        candidate_index = layout.layout.find_layer(*pair)
        if ref_index is None and candidate_index is None:
            raise ValueError(f"Layer {pair} is absent from both layouts")
        ref = db.Region() if ref_index is None else reference.region(layer)
        candidate = db.Region() if candidate_index is None else layout.region(layer)
        difference = (ref ^ candidate).merged()
        rows.append({
            "layer": layer,
            "different_polygons": difference.count(),
            "xor_area_um2": float(Decimal(difference.area()) * layout.dbu ** 2),
        })
    return all(row["different_polygons"] == 0 for row in rows), {"layers": rows}


def run_lvs(layout, step, inputs):
    """Extract rectangular two-terminal resistors and compare to SPICE."""
    lvs = db.LayoutVsSchematic(db.RecursiveShapeIterator(
        layout.layout, layout.top, []
    ))
    resistor = lvs.make_layer(layout.index(step["resistor_layer"]), "resistor")
    contacts = lvs.make_layer(layout.index(step["contact_layer"]), "contact")
    rho = float(positive_number(step["sheet_resistance_ohm"]))
    extractor = db.DeviceExtractorResistor(step.get("device_class", "RES"), rho)
    lvs.extract_devices(extractor, {"R": resistor, "C": contacts})
    lvs.connect(contacts)
    if "label_layer" in step:
        labels = lvs.make_text_layer(layout.index(step["label_layer"]), "labels")
        lvs.connect(contacts, labels)
    lvs.extract_netlist()
    errors = [entry.message for entry in lvs.each_error()]
    if errors:
        return False, {"matches": False, "extraction_errors": errors}
    extracted = lvs.netlist()
    extracted.make_top_level_pins()
    reference = db.Netlist()
    schematic = inputs.resolve(step["schematic"])
    for line in schematic.read_text().splitlines():
        directive = line.strip().lower().split(maxsplit=1)
        if directive and directive[0] in {".include", ".inc", ".lib"}:
            raise ValueError("Use a self-contained SPICE schematic without includes")
    reference.read(str(schematic), db.NetlistSpiceReader())
    lvs.reference = reference
    matches = lvs.compare(db.NetlistComparer())
    return bool(matches), {
        "matches": bool(matches), "extracted_netlist": str(extracted),
        "reference_netlist": str(reference),
    }


def replay(workflow_path, klayout_bin=None):
    started = time.monotonic()
    inputs = Inputs(workflow_path.parent)
    workflow = json.loads(inputs.resolve(workflow_path.name).read_text())
    if not isinstance(workflow, dict) or type(workflow.get("schema_version")) is not int or workflow["schema_version"] != 1:
        raise ValueError("Expected schema_version 1")
    if not isinstance(workflow.get("steps"), list) or not workflow["steps"]:
        raise ValueError("Expected at least one workflow step")
    layout = Layout(inputs.resolve(workflow["layout"]), workflow["top_cell"])
    results = []
    names = set()
    for step in workflow["steps"]:
        if not isinstance(step, dict):
            raise ValueError("Each workflow step must be an object")
        name = step["name"]
        if not isinstance(name, str) or not name or name in names:
            raise ValueError("Step names must be unique nonempty strings")
        names.add(name)
        kind = step["type"]
        before = time.monotonic()
        try:
            if kind == "layers":
                passed, details = validate_layers(layout, step)
            elif kind == "drc":
                passed, details = run_drc(layout, step)
            elif kind == "compare":
                passed, details = compare_layout(layout, step, inputs)
            elif kind == "lvs":
                passed, details = run_lvs(layout, step, inputs)
            elif kind == "runset":
                passed, details = run_deck(layout, step, inputs, klayout_bin)
            else:
                raise ValueError(f"Unknown step type {kind!r}")
            status = "pass" if passed else "fail"
        except (ValueError, KeyError, TypeError, RuntimeError, ArithmeticError, OSError) as exc:
            status = "error"
            details = {"message": str(exc)}
        results.append({
            "name": name, "type": kind, "status": status, "details": details,
            "elapsed_seconds": round(time.monotonic() - before, 6),
        })
    for name, digest in inputs.hashes.items():
        if file_digest(Path(name)) != digest:
            raise ValueError(f"Input changed during replay: {name}")
    try:
        replay_version = version("klayout-workflow-replay")
    except PackageNotFoundError:
        replay_version = "source checkout"
    return {
        "schema_version": 1,
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "replay_version": replay_version,
        "klayout_version": db.__version__, "python_version": platform.python_version(),
        "platform": platform.platform(), "top_cell": workflow["top_cell"],
        "dbu_um": str(layout.dbu), "input_sha256": inputs.hashes,
        "elapsed_seconds": round(time.monotonic() - started, 6),
        "results": results,
        "passed": all(result["status"] == "pass" for result in results),
    }


def write_reports(report, directory):
    json_path = directory / "report.json"
    csv_path = directory / "report.csv"
    for path in (json_path, csv_path):
        if str(path.resolve()) in report["input_sha256"]:
            raise ValueError(f"Report would overwrite an input: {path}")
    directory.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(report, indent=2) + "\n")
    with csv_path.open("w", newline="") as stream:
        fields = ["name", "type", "status", "elapsed_seconds", "details"]
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for result in report["results"]:
            writer.writerow({**result, "details": json.dumps(result["details"])})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workflow", type=Path)
    parser.add_argument("--output", type=Path, default=Path("replay-report"))
    parser.add_argument("--klayout-bin", type=Path, help="KLayout CLI for native runset steps")
    args = parser.parse_args(argv)
    try:
        report = replay(args.workflow.resolve(), args.klayout_bin)
        write_reports(report, args.output)
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, ArithmeticError) as exc:
        print(f"Replay error: {exc}", file=sys.stderr)
        return 2
    for result in report["results"]:
        print(f"{result['status'].upper():5} {result['name']}")
    return 0 if report["passed"] else 2 if any(
        result["status"] == "error" for result in report["results"]
    ) else 1


if __name__ == "__main__":
    sys.exit(main())
