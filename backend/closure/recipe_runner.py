"""Run one shipped read-only implementation with data and a column selector only.

This worker has no plug-in loader, no model credentials and no commands
supplied by a skill. Python's audit hook is defense in depth, not a sandbox
for arbitrary third-party code.
"""

import json
from pathlib import Path
import resource
import sys


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from closure.crew_tools import difference

    def restrict(event, args):
        if event.startswith(("socket.", "subprocess.", "os.", "ctypes.")) or event in ("open", "import"):
            raise PermissionError(event)

    resource.setrlimit(resource.RLIMIT_CPU, (2, 2))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    sys.addaudithook(restrict)
    data = json.loads(sys.stdin.buffer.read(256 * 1024 + 1))
    result = difference(data["source"], data["columns"])
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(2)
