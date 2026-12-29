"""Convert a fictional bakery's report to Inline XBRL, to look at the result.

    IXBRL_CONVERTER=../converter python scripts/convert_sample.py sample-report
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]


def main() -> int:
    from record_demo import COMPANY, INPUTS, YEAR

    from app import vsme
    from app.services import efrag_template, ixbrl, reports

    converter = ixbrl.Converter.from_env()
    if converter is None:
        print("Set IXBRL_CONVERTER to a checkout of EFRAG's converter; see app/services/ixbrl.py.", file=sys.stderr)
        return 2
    values = {}
    for code, typed in INPUTS.items():
        fields = {f.key: f for f in vsme.get(code).fields}
        for key, raw in typed.items():
            if isinstance(raw, list):
                table, error, _ = reports.read_rows(fields[key], raw, [])
                value = json.dumps(table)
            else:
                value, error = reports.parse_value(fields[key], raw)
            if error:
                raise SystemExit(f"{code}.{key}: {error}")
            values[f"{code}.{key}"] = value
    values |= {"B1.identifier_scheme": "LEI", "B1.identifier": "9999EXAMPLEBAKERY020", "B1.compliance_statement": "This report follows the Basic Module of the Voluntary Standard.",
               "B1.employee_counting": "At the end of the reporting period"}
    plan = efrag_template.build_plan(values, COMPANY["name"], YEAR)
    result = ixbrl.convert(converter, efrag_template.fill(efrag_template.TEMPLATE, plan.cells))
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "sample-report")
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.html").write_bytes(result.html)
    (out / "report.zip").write_bytes(result.package)
    print("valid" if result.valid else "NOT valid", *result.problems, *(f"incomplete: {name}" for name in result.unfinished), sep="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
