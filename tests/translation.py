"""Account for the source bodies and the public functions in each translated module."""

import argparse
import json
from math import ceil
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tree", nargs="?", type=Path, default=ROOT)
    tree = parser.parse_args().tree.resolve()
    sys.path.insert(0, str(tree / "port"))
    from emit import fn_name
    from inventory import Catalog

    catalog = Catalog()
    modules = {}
    sizes = []
    for path in (tree / "src").glob("*/unit_*.rt"):
        text = path.read_text()
        origin = text.partition("\n")[0].removeprefix("// Ported from ")
        # In the formatted output each public function closes at column zero.
        names = []
        for fn in re.finditer(r"^pub fn (\w+)\(.*?^\}$", text, re.M | re.S):
            names.append(fn[1])
            lines = (line.strip() for line in fn[0].splitlines())
            sizes.append(sum(1 for line in lines if line and not line.startswith("//")))
        if len(names) != text.count("\npub fn "):
            raise ValueError(f"Unexpected function formatting in {path}")
        if origin in modules or len(names) != len(set(names)):
            raise ValueError(f"Duplicate module or function in {path}")
        modules[origin] = set(names)
    # This file implements reference identity through bound-method equality.
    # The port compares handles at the call sites instead.
    intrinsic = "ns_identity/reference.baml"
    # A module that only declares interfaces leaves nothing to generate.
    bodies = {sig.path for sig in catalog.index}
    if modules.keys() - set(catalog.files) or bodies - {intrinsic} - modules.keys():
        raise ValueError("Unexpected source coverage")
    inlined = set()
    direct = 0
    specializations = {}
    for sig in catalog.index:
        if sig.path == intrinsic:
            inlined.add(sig.key)
            continue
        names = modules[sig.path]
        name = fn_name(sig)
        if sig.fn.generic:
            instances = {s for s in names if re.fullmatch(re.escape(name) + r"_\d+", s)}
            if not instances:
                raise ValueError(f"Missing specializations for {sig.key}")
            specializations[sig.key] = len(instances)
            names.difference_update(instances)
        else:
            if name not in names:
                raise ValueError(f"Missing {sig.key} from {sig.path}")
            names.remove(name)
            direct += 1
    helpers = "marker same key_of index_of contains make_room"
    if inlined != {"identity." + name for name in helpers.split()}:
        raise ValueError(f"Unexpected identity helpers: {inlined}")
    dispatch = 0
    for methods in catalog.faces.values():
        for sig in methods.values():
            if sig.fn.body is None and fn_name(sig) in modules.get(sig.path, ()):
                modules[sig.path].remove(fn_name(sig))
                dispatch += 1
    # The generator splits the rare part of some functions from the part that inlines, and
    # writes the empty payloads of types as records.
    split = 0
    for names in modules.values():
        rest = {name for name in names if name.endswith(("_rest", "_type_record", "type_reference_record"))}
        split += len(rest)
        names -= rest
    for origin, extra in modules.items():
        if extra:
            raise ValueError(f"Unaccounted functions in {origin}: {extra}")
    sizes.sort()
    result = dict(
        source_files=len(catalog.files),
        modules=len(modules),
        bodies=len(catalog.index),
        direct=direct,
        inlined=sorted(inlined),
        specializations=specializations,
        definitions=direct + sum(specializations.values()),
        dispatch=dispatch,
        split=split,
        generated_function_lines=dict(
            total=sum(sizes),
            median=sizes[ceil(0.50 * len(sizes)) - 1],
            p95=sizes[ceil(0.95 * len(sizes)) - 1],
            p99=sizes[ceil(0.99 * len(sizes)) - 1],
            above_200=sum(n > 200 for n in sizes),
        ),
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
