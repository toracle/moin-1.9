"""Report inventory drift, runtime differences and unmet acceptance assertions."""
import json
from pathlib import Path
import sys


def compare(directory):
    problems = []
    for profile in ("normal", "raw-revisions", "disabled-rpc", "local-mail", "headless-edit-reopen"):
        legacy, installed = (
            json.loads((directory / f"{side}-{profile}.json").read_text())
            for side in ("legacy", "installed")
        )
        for entry in legacy["inventory"]:
            original = set(legacy["inventory"][entry])
            ported = set(installed["inventory"][entry])
            if original != ported:
                problems.append(f"{profile}.inventory.{entry}: removed={sorted(original - ported)}"
                                f" added={sorted(ported - original)}")
        passed = 0
        for name in sorted(legacy["cases"].keys() | installed["cases"].keys()):
            left = legacy["cases"].get(name)
            right = installed["cases"].get(name)
            if left != right or left is None or "error" in left:
                if name == "storage.write_manifest" and left and right and "value" in left and "value" in right:
                    old, new = (result["value"] for result in (left, right))
                    changed = [path for path in sorted(old.keys() | new.keys()) if old.get(path) != new.get(path)]
                    problems.append(f"{name}: {len(changed)} differences in {', '.join(changed[:12])}")
                    continue
                left_text = repr(left)
                right_text = repr(right)
                problems.append(f"{name}: legacy={left_text[:450]} installed={right_text[:450]}")
            else:
                passed += 1
        print(f"{profile}: {passed}/{len(legacy['cases'])} passing differential cases")
    migration = json.loads((directory / "legacy-reopen.json").read_text())["cases"]
    failed_migration = {name: result["error"] for name, result in migration.items() if "error" in result}
    problems.extend(f"{name}: {error}" for name, error in sorted(failed_migration.items()))
    print(f"legacy reopen: {len(migration) - len(failed_migration)}/{len(migration)} passing migration cases")
    for problem in problems:
        print(problem)
    return bool(problems)


if __name__ == "__main__":
    sys.exit(compare(Path(sys.argv[1])))
