"""Refresh the read-only client contract without opening a store or probing models."""
import json
from pathlib import Path

from crumbs.api import contract, create_app


def main():
    target = Path(__file__).resolve().parents[1] / "docs" / "muse" / "openapi.json"
    schema = contract.public_schema(create_app(None))
    target.write_text(json.dumps(schema, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(f"Exported {len(schema['paths'])} read-only paths")


if __name__ == "__main__":
    main()
