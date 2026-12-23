"""Force a new API request to overlap publication of the preceding response writer."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from prepare import ROOT


def delay(source, marker, millis):
    if source.count(marker) != 1:
        raise ValueError(f"Expected one callback site for {marker!r}")
    return source.replace(
        marker,
        f'''if packet.get().method == text_of("createSnapshot") {{
                std::thread::sleep(std::time::Duration::from_millis({millis}));
            }}
            {marker}''',
    )


def main():
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for tree in ("src", "scripts", "port", "lib", "host", "third_party"):
            shutil.copytree(ROOT / tree, work / tree)
        module = work / "src/api/unit_callback_transport.rt"
        source = module.read_text()
        # Give the worker time to send a response before its parent stores its handle.
        source = delay(source, "put!(transport, writing, Some(next));", 75)
        # Keep the receipt active as the next request arrives.
        source = delay(source, "Jump::Next(if (pending.get().result).is_some()", 35)
        module.write_text(source)
        env = dict(os.environ, TS_RATTLE_BIN=str(work / "target/ts-rattle"))
        env.setdefault("RATTLE", str(ROOT / ".tools/rattle-src/rattle/build/rattle"))
        subprocess.run([work / "scripts/build", "--release"], env=env, check=True)
        subprocess.run(
            [sys.executable, "-B", ROOT / "tests/services.py", ROOT / "ts-rattle", "api"],
            env=env,
            check=True,
        )


if __name__ == "__main__":
    main()
