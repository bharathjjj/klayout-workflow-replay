"""Run KLayout batch DRC/LVS decks and summarize native verification reports."""

from pathlib import Path
import re
import shutil
import subprocess
import tempfile

import klayout.db as db
import klayout.rdb as rdb


def _drc_report(path):
    report = rdb.ReportDatabase("replay")
    report.load(str(path))
    return report.num_items() == 0, {"marker_count": report.num_items()}


def _lvs_report(path):
    report = db.LayoutVsSchematic()
    report.read(str(path))
    cross_reference = report.xref()
    if cross_reference is None:
        raise ValueError("LVS report does not contain a netlist comparison")
    pairs = list(cross_reference.each_circuit_pair())
    if not pairs:
        raise ValueError("LVS report contains no circuit comparisons")
    circuits = [
        {
            "layout": pair.first().name if pair.first() is not None else None,
            "schematic": pair.second().name if pair.second() is not None else None,
            "status": str(pair.status()),
        }
        for pair in pairs
    ]
    errors = [entry.message for entry in report.each_error()]
    matched = all(pair.status() == db.NetlistCrossReference.Match for pair in pairs)
    return matched and not errors, {"circuits": circuits, "extraction_errors": errors}


def run_deck(layout, step, inputs, executable=None):
    mode = step["mode"]
    if mode not in {"drc", "lvs"}:
        raise ValueError("Runset mode must be drc or lvs")
    executable = executable or shutil.which("klayout")
    if not executable:
        raise ValueError("A KLayout command-line executable is required for runset steps")
    binary = inputs.resolve(str(Path(executable).resolve()))
    deck = inputs.resolve(step["deck"])
    if deck.suffix.lower() != f".{mode}":
        raise ValueError(f"Expected a .{mode} runset")
    dependencies = step.get("dependencies", [])
    if not isinstance(dependencies, list):
        raise ValueError("Runset dependencies must be a list of input file paths")
    for dependency in dependencies:
        inputs.resolve(dependency)
    variables = step.get("variables", {})
    reserved = {"input", "top_cell", "report", "schematic"}
    if not isinstance(variables, dict):
        raise ValueError("Runset variables must be an object")
    for key, value in variables.items():
        if key in reserved or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ValueError(f"Invalid or reserved runset variable {key!r}")
        if not isinstance(value, (str, int, float, bool)):
            raise ValueError(f"Runset variable {key!r} must be a scalar")
    timeout = step.get("timeout_seconds", 300)
    if type(timeout) is not int or timeout <= 0:
        raise ValueError("Runset timeout_seconds must be a positive integer")
    arguments = {**variables, "input": str(layout.path), "top_cell": layout.top.name}
    if mode == "lvs":
        arguments["schematic"] = str(inputs.resolve(step["schematic"]))
    try:
        version = subprocess.run([str(binary), "-v"], capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("KLayout version query timed out") from exc
    if version.returncode:
        raise RuntimeError(f"Could not query KLayout executable: {version.stderr.strip()}")
    with tempfile.TemporaryDirectory(prefix="klayout-replay-") as temporary:
        report_path = Path(temporary) / ("report.rdb" if mode == "drc" else "report.lvsdb")
        arguments["report"] = str(report_path)
        command = [str(binary), "-b", "-r", str(deck)]
        for key, value in arguments.items():
            command.extend(["-rd", f"{key}={value}"])
        try:
            run = subprocess.run(command, cwd=deck.parent, capture_output=True,
                                 text=True, errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"KLayout runset exceeded {timeout} seconds") from exc
        if run.returncode:
            raise RuntimeError(f"KLayout runset exited {run.returncode}: {run.stderr or run.stdout}")
        if not report_path.is_file():
            raise ValueError("Runset did not write the required native report")
        passed, details = _drc_report(report_path) if mode == "drc" else _lvs_report(report_path)
        return passed, {**details, "mode": mode, "cli_version": version.stdout.strip(),
                        "stdout": run.stdout, "stderr": run.stderr}
