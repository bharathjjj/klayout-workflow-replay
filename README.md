# klayout-workflow-replay

Reproducible, JSON-driven physical verification and layout regression using
KLayout's Python API and optional native DRC/LVS runsets. The included
standalone examples use synthetic data.

## Install and run

Requires Python 3.10+ and KLayout's Python package (the project pins 0.30.14).
A GUI installation is optional.

```sh
python -m venv .venv
source .venv/bin/activate
pip install -e '.[test]'
python examples/generate.py
klayout-workflow-replay examples/workflow.json --output replay-report
pytest
```

The example writes the same layout as GDSII and OASIS, checks two layers,
runs minimum width and spacing, compares the layout geometry by XOR, and
extracts a 50-ohm resistor for comparison to a SPICE schematic.

Exit code 0 means every check passed, 1 means at least one check failed,
and 2 means the workflow or a check could not be executed.

## Workflow format

Paths are relative to the workflow file. Select an explicit top cell using
`top_cell`. Use layer/datatype pairs, such as `[1, 0]`. Distances are in
micrometers and are rounded upward to an integer database unit.

| Step type | Required fields | Result |
| --- | --- | --- |
| `layers` | `required` | Missing or empty polygon layers |
| `drc` | `layer`, `rule` (`width` or `space`), `minimum_um` | Edge-pair markers in DBU |
| `compare` | `reference`, `reference_top`, `layers` | Per-layer polygon XOR area and count |
| `lvs` | `resistor_layer`, `contact_layer`, `sheet_resistance_ohm`, `schematic` | KLayout netlist comparison |
| `runset` | `mode` (`drc` or `lvs`), `deck`, and `schematic` for LVS | Native report marker or circuit-match summary |

Every step also requires a unique `name` and `type`. For LVS, optionally set
`label_layer` for terminal labels and `device_class` (default `RES`).
The schematic must be a self-contained SPICE netlist. The extracted resistor
model uses KLayout's two-terminal resistor extractor
and is intended for simple rectangular resistor shapes with contacts at
each end. See [the example workflow](examples/workflow.json).

## Native DRC and LVS decks

With a KLayout command-line installation, run the supplied native decks:

```sh
klayout-workflow-replay examples/native-workflow.json --klayout-bin /path/to/klayout
```

The engine invokes the deck in batch mode, passing `input`, `top_cell`,
`report`, and (for LVS) `schematic` through KLayout's `-rd` variables. A DRC
deck must write a report database to `$report`. An LVS deck must write a
compared LVS database using `report_lvs($report)`. LVS passes only when every
circuit matches without extraction errors or warnings.

Optional step fields are `variables` (additional scalar runtime variables),
`dependencies` (additional deck, model, or include files to hash), and
`timeout_seconds` (default 300). Run only trusted decks. Include all external
files the deck reads in `dependencies` for reproducibility. The report captures
the native CLI version, exit status through the check result, and process output.

## Reports and reproducibility

Each run writes `report.json` and `report.csv`. JSON includes SHA-256
hashes for the workflow and every input read, replay, KLayout and Python versions,
platform, UTC timestamp, elapsed times, individual results and overall
status. CSV contains one row per check, including the structured details.

The geometry comparison uses merged recursive polygon regions on selected
layers. Reference and candidate must have equal database units. Polygon
XOR compares planar coverage and ignores hierarchy, text, properties and
polygon fragmentation. DRC checks merged geometry for widths and spacing.
Layer validation considers polygon area. The built-in LVS step provides an
explicit resistor extraction model. Production PDK device models and rule
decks can be supplied through native runset steps and must be validated for the
intended process and verification methodology.

## Development

```sh
pip install -e '.[test]'
pytest
python -m pip install build
python -m build
```

GitHub Actions runs tests on Linux and macOS, including native deck integration
tests on Linux. Set `KLAYOUT_CLI` to test against a particular executable locally.
Version tags trigger a release
workflow that builds source and wheel distributions and attaches them to
a GitHub Release.

## License and AI assistance

GPL-3.0-or-later. Uses KLayout, distributed by its authors under GPL terms.
The initial project was developed with Codex assistance. Test results are
produced by the actual KLayout API and can be replayed locally.
