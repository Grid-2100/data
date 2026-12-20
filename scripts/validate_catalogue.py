"""Validate the small, version-controlled dataset register without network I/O."""

import json
from pathlib import Path

from jsonschema import Draft202012Validator


def main():
    root = Path(__file__).resolve().parents[1]
    catalogue = json.loads((root / "catalogue/datasets.json").read_text())
    schema = json.loads((root / "catalogue/dataset.schema.json").read_text())
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    seen = set()
    for record in catalogue["records"]:
        validator.validate(record)
        if record["id"] in seen:
            raise ValueError(f"Duplicate dataset ID: {record['id']}")
        seen.add(record["id"])
        evidence = record["validation"].get("evidence")
        if evidence:
            path = (root / evidence).resolve()
            if root not in path.parents or not path.is_file():
                raise ValueError(f"Missing or external evidence: {record['id']}")
        if record["status"] == "external_candidate":
            if any(a.get("approved_for_operational_use") for a in record["local_assets"]):
                raise ValueError(f"Candidate marked as approved: {record['id']}")
    print(f"Validated {len(seen)} dataset records and their evidence references.")


if __name__ == "__main__":
    main()
