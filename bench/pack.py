"""Pack the exact BAML source given to the translator for the VM control."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import tomllib

from before import BEFORE, ROOT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--before", action="store_true", help="Use the source staged by bench/before.py"
    )
    parser.add_argument("--repo", type=Path, default=ROOT.parent / "ts-baml")
    parser.add_argument("--cli", type=Path, help="Override the location of the pinned baml-cli")
    args = parser.parse_args()
    folder = ROOT / "target/before" if args.before else ROOT
    if not (folder / "port/sources.json").is_file():
        parser.error("Run port/source.py and bench/before.py first")

    # Both copies have the same generator. sources() checks the corresponding manifest.
    sys.path.insert(0, str(folder / "port"))
    from generate import ENTRIES
    from source import REVISION, sources

    revision = BEFORE if args.before else REVISION
    config = subprocess.check_output(["git", "-C", args.repo, "show", revision + ":baml.toml"])
    version = tomllib.loads(config.decode())["toolchain"]["version"]
    cli = args.cli or args.repo / f".tools/baml-language-{version}/bin/baml-cli"
    if not cli.is_file():
        parser.error(f"Supply --cli for BAML {version} or run scripts/setup-baml.py in ts-baml")
    out = folder / "target/ts-baml"
    out.parent.mkdir(exist_ok=True)
    env = dict(
        os.environ,
        BAML_TELEMETRY="off",
        TS_BAML_RECORDING="off",
        DO_NOT_TRACK="1",
        GOMAXPROCS="2",
        RAYON_NUM_THREADS="2",
    )
    with TemporaryDirectory(dir=out.parent) as tmp:
        stage = Path(tmp)
        (stage / "baml.toml").write_bytes(config)
        for name, text in sources():
            file = stage / "baml_src" / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(text.encode())
        functions = [part for entry in ENTRIES for part in ("-f", "cli." + entry)]
        binary = stage / out.name
        subprocess.run(
            [cli, "pack", "--project-dir", stage, *functions, "-o", binary], env=env, check=True
        )
        binary.replace(out)
    print(out)


if __name__ == "__main__":
    main()
