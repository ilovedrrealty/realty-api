"""Finite private-log acceptance. Never print assertion values, payloads or raw logs."""
import json
from pathlib import Path
import re
import sys

PREFIX = "DIRECTORY_SHARE_FE_"


def require(value):
    if not value:
        raise ValueError("exact_result_required")


def bounded(path, cap):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= cap)
    return path.read_bytes()


def process(path, phase, native, uid):
    value = json.loads(bounded(path, 32768))
    expected = {"state", "memory", "swap", "pids", "nano_cpus", "read_only", "cap_drop", "security", "network", "user"}
    require(set(value) == expected)
    state = value["state"]
    safe = {"phase": phase, "native": native, "exit": state.get("ExitCode"), "running": state.get("Running"), "oom": state.get("OOMKilled")}
    print(PREFIX + "PROCESS " + json.dumps(safe, sort_keys=True, separators=(",", ":")))
    require(native == 0 and state.get("Status") == "exited" and state.get("Running") is False and state.get("OOMKilled") is False and state.get("ExitCode") == 0)
    require(state.get("Error") == "" and isinstance(state.get("StartedAt"), str) and not state["StartedAt"].startswith("0001-"))
    require(value["memory"] == value["swap"] == 8589934592 and value["pids"] == 256 and value["nano_cpus"] == 2000000000)
    require(value["read_only"] is True and value["cap_drop"] == ["ALL"] and value["security"] == ["no-new-privileges:true"])
    require(value["network"] == ("bridge" if phase == "install" else "none") and value["user"] == uid)


def tests(raw, value):
    expected = value["tests"]["expected"]
    counts = re.findall(rb"(?m)^# (tests|pass|fail|cancelled|skipped|todo) ([0-9]+)\s*$", raw)
    require(len(counts) == 6 and len({key for key, _ in counts}) == 6)
    actual = {key.decode(): int(number) for key, number in counts}
    print(PREFIX + "TEST_COUNTS " + json.dumps(actual, sort_keys=True, separators=(",", ":")))
    require(actual == {"tests": expected, "pass": expected, "fail": 0, "cancelled": 0, "skipped": 0, "todo": 0})
    plans = re.findall(rb"(?m)^1\.\.([0-9]+)\s*$", raw)
    require(plans == [str(expected).encode()] and not re.search(rb"(?m)^not ok |# (?:SKIP|TODO)\b|Bail out!", raw))
    names = [name.decode() for name in re.findall(rb"(?m)^# Subtest: ([^\r\n]+)\r?$", raw)]
    wanted = [name for suite in value["tests"]["files"].values() for name in suite["cases"]]
    require(len(names) == expected and len(set(names)) == expected and sorted(names) == sorted(wanted))
    results = re.findall(rb"(?m)^ok ([0-9]+) - ([^\r\n]+)\r?$", raw)
    require(len(results) == expected and [int(number) for number, _ in results] == list(range(1, expected + 1)))
    require(sorted(name.decode() for _, name in results) == sorted(wanted))
    print(PREFIX + "TESTS " + json.dumps({**actual, "cases": len(names)}, sort_keys=True, separators=(",", ":")))


def main():
    require(len(sys.argv) in (8, 9))
    phase, plan_path, log_path, state_path, native_raw, uid, source = sys.argv[1:8]
    require(phase in {"install", "tests", "typecheck", "build"} and re.fullmatch(r"[0-9]{1,3}", native_raw) and re.fullmatch(r"[0-9]+:[0-9]+", uid))
    value = json.loads(Path(plan_path).read_bytes())
    raw = bounded(Path(log_path), 4 * 1024 * 1024 if phase == "tests" else 1024 * 1024)
    if native_raw != "0":
        if phase == "tests":
            for name, line, column in re.findall(rb"location: '/work/(tests/[A-Za-z0-9_.-]+\.cjs):([0-9]{1,5}):([0-9]{1,5})'", raw)[:12]:
                if name.decode() in value["tests"]["files"]:
                    print(PREFIX + "TEST_LOCATION " + name.decode() + ":" + line.decode() + ":" + column.decode())
            counts = re.findall(rb"(?m)^# (tests|pass|fail|cancelled|skipped|todo) ([0-9]+)\s*$", raw)
            if len(counts) == 6 and len({key for key, _ in counts}) == 6:
                print(PREFIX + "TEST_COUNTS " + json.dumps({key.decode(): int(number) for key, number in counts}, sort_keys=True, separators=(",", ":")))
        elif phase in {"typecheck", "build"}:
            for name, line, column, code in re.findall(rb"(?m)^((?:src|\.\./\.\./packages)/[A-Za-z0-9_./-]+\.(?:ts|tsx))\(([0-9]{1,5}),([0-9]{1,5})\): error (TS[0-9]{4}):", raw)[:12]:
                print(PREFIX + "TYPE_LOCATION " + name.decode() + ":" + line.decode() + ":" + column.decode() + " " + code.decode())
        else:
            allowed = {b'ENOSPC', b'ENOMEM', b'EINTEGRITY', b'EAI_AGAIN', b'ENOTFOUND', b'ETIMEDOUT', b'ECONNRESET', b'E429', b'E502', b'E503', b'E504', b'EACCES', b'EUSAGE'}
            codes = sorted(set(re.findall(rb"(?m)^npm (?:error|ERR!) code ([A-Z0-9_]{2,45})\s*$", raw)) & allowed)
            print(PREFIX + "INSTALL_CODES " + (b",".join(codes).decode() or "unavailable"))
    process(Path(state_path), phase, int(native_raw), uid)
    if phase == "install":
        require(not re.search(rb"(?m)^npm (?:error|ERR!)", raw))
        print(PREFIX + "INSTALL native=0")
    elif phase == "tests":
        tests(raw, value)
    elif phase == "typecheck":
        require(b"tsc --noEmit" in raw and not re.search(rb"error TS[0-9]{4}:", raw))
        print(PREFIX + "TYPECHECK native=0 standalone=true")
    else:
        require(len(sys.argv) == 9 and sys.argv[8] == "dashboard")
        index = Path(source) / "apps/dashboard/dist/index.html"
        require(b"vite build" in raw and re.search(rb"built in [0-9.]+", raw))
        html = bounded(index, 1024 * 1024)
        require(b"<html" in html and b"/assets/" in html)
        assets = sorted(index.parent.joinpath("assets").glob("*.js"))
        require(1 <= len(assets) <= 512)
        total = sum(path.stat().st_size for path in assets)
        require(total <= 64 * 1024 * 1024)
        found = set()
        for asset in assets:
            data = bounded(asset, 16 * 1024 * 1024)
            for marker in (b"127.0.0.1:8918", b"contact-export-scope"):
                if marker in data:
                    found.add(marker)
        require(found == {b"127.0.0.1:8918", b"contact-export-scope"})
        print(PREFIX + "BUILD native=0 dashboard=true index=true export_bundle=true")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print(PREFIX + "RESULT_REFUSED", file=sys.stderr)
        raise SystemExit(1)
