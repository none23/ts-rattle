"""Run a session that the compiler hands over: watch, the editor or the API."""

import os
from pathlib import Path
import resource
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main(args):
    if args == ["--facts"]:
        # A batch command asks only for what it can't do itself.
        from host.facts import Facts

        facts = Facts()
        try:
            facts.serve(sys.stdin.buffer.raw, sys.stdout.buffer.raw)
        finally:
            facts.close()
        return 0
    binary = Path(os.environ.get("TS_RATTLE_BIN", ROOT / "target/ts-rattle")).resolve()
    if not binary.is_file():
        raise RuntimeError(f"missing {binary}, run scripts/build first")
    library = os.environ.get("TS_RATTLE_LIB_DIR", str(ROOT / "lib"))
    soft, hard = resource.getrlimit(resource.RLIMIT_STACK)
    desired = 128 * 1024 * 1024
    if soft != resource.RLIM_INFINITY and soft < desired:
        resource.setrlimit(resource.RLIMIT_STACK, (min(desired, hard) if hard >= 0 else desired, hard))
    if args[:1] == ["--api"]:
        from host.api import serve

        return serve(binary, library, args[1:])
    from host.command import serve

    lsp = args[:1] == ["--lsp"]
    return serve(binary, library, args[1:] if lsp else args, lsp)


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except (OSError, RuntimeError, ValueError) as error:
        print(f"ts-rattle: {error}", file=sys.stderr)
        raise SystemExit(2)
