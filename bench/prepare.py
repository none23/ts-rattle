"""Create a T3 Code contracts project with one physical set of TypeScript declarations."""

import hashlib
import json
from pathlib import Path
import re
import shutil
import tarfile
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
T3 = "18d1c4db96696dea89f83a209ff5675a773ad5ea"
EFFECT = "4.1.3"
DEST = ROOT / "target/bench"
WORK = DEST / "packages/contracts"


def archive(filename, url, digest):
    cache = ROOT / ".tools" / filename
    cache.parent.mkdir(exist_ok=True)
    if not cache.exists():
        with urllib.request.urlopen(url, timeout=180) as response, tempfile.NamedTemporaryFile(
            dir=cache.parent, delete=False
        ) as temp:
            shutil.copyfileobj(response, temp)
        Path(temp.name).replace(cache)
    with cache.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != digest:
            raise ValueError(f"Archive hash mismatch for {cache}")
    return tarfile.open(cache, "r:gz")


def unpack(tar, directory, wanted):
    # Both archives have one top-level prefix. No links or executable hooks.
    for member in tar:
        if not member.isfile():
            continue
        name = member.name.split("/", 1)[1]
        if wanted(name):
            dest = directory / name
            if not dest.resolve().is_relative_to(directory.resolve()):
                raise ValueError(name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(member) as source, dest.open("wb") as output:
                shutil.copyfileobj(source, output)


def main():
    if DEST.exists():
        raise SystemExit(
            f"{DEST} already exists. Reuse it or remove it before preparing a fresh fixture."
        )
    with archive(
        "contracts.tar.gz",
        f"https://codeload.github.com/pingdotgg/t3code/tar.gz/{T3}",
        "81d41bbad544ad1790d19570460e8ca6451044fd044fa8dc396005a93abe45ac",
    ) as tar:
        unpack(
            tar,
            DEST,
            lambda name: name in ("package.json", "tsconfig.base.json")
            or name.startswith("packages/contracts/"),
        )
    with archive(
        "effect.tgz",
        f"https://registry.npmjs.org/effect/-/effect-{EFFECT}.tgz",
        "918962c7ec5ddcc493747b894593736819226ec71e92446b1c030fce1588a09c",
    ) as tar:
        unpack(tar, WORK / "node_modules/effect", lambda name: True)
    config = json.loads(re.sub(r"(?m)^\s*//.*", "", (DEST / "tsconfig.base.json").read_text()))
    config.pop("extends")  # Exclude the separate Effect editor plugin.
    config.update(include=["src"], exclude=["src/**/*.test.ts"])
    (WORK / "tsconfig.production.json").write_text(json.dumps(config, indent=2) + "\n")
    libraries = Path(__file__).with_name("libraries.txt").read_text().splitlines()
    # The ports start at different TypeScript versions. Load the exact files Go
    # selected for this project, without either binary's built-in declarations.
    config["compilerOptions"]["noLib"] = True
    config["files"] = ["types/" + name for name in libraries]
    (WORK / "types").mkdir()
    for name in libraries:
        shutil.copyfile(ROOT / "lib" / name, WORK / "types" / name)
    (WORK / "tsconfig.matched.json").write_text(json.dumps(config, indent=2) + "\n")
    print(WORK)


if __name__ == "__main__":
    main()
