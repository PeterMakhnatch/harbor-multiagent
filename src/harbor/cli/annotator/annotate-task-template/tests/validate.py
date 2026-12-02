"""Validate the annotation JSON written by the annotator agent."""

import json
import sys
from pathlib import Path


def main() -> int:
    if len(sys.argv) != 2:
        print(f"usage: {Path(sys.argv[0]).name} RESULT_PATH")
        return 2

    result_path = Path(sys.argv[1])
    try:
        data = json.loads(result_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        print(f"missing result file: {result_path}")
        return 1
    except UnicodeDecodeError as e:
        print(f"invalid UTF-8 in result file: {result_path}: {e}")
        return 1
    except OSError as e:
        print(f"unable to read result file: {result_path}: {e}")
        return 1
    except (ValueError, RecursionError) as e:
        print(f"invalid JSON: {e}")
        return 1

    if not isinstance(data, dict):
        print("result must be a JSON object")
        return 1

    errors = []
    for key in ("readme", "description"):
        value = data.get(key)
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{key} must be a non-empty string")

    extra_keys = set(data) - {"readme", "description"}
    for key in sorted(extra_keys):
        errors.append(f"unexpected key: {key}")

    for error in errors:
        print(error)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
