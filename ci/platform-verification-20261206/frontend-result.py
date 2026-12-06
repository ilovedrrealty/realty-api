"""Finite native process/TAP/build acceptance; never prints raw tool output."""
import json
from pathlib import Path
import re
import sys


def require(value):
    if not value:
        raise ValueError("receipt_refused")


def process(state, native, uid, network):
    require(type(state) is dict)
    actual = state["state"]
    require(type(actual["ExitCode"]) is int and type(actual["Running"]) is bool and type(actual["OOMKilled"]) is bool)
    require(native == 0 and actual["ExitCode"] == 0 and actual["Running"] is False
            and actual["OOMKilled"] is False and actual["Status"] == "exited")
    require(state["memory"] == state["swap"] == 8 * 1024**3 and state["pids"] == 256
            and state["nano_cpus"] == 2_000_000_000 and state["read_only"] is True
            and state["cap_drop"] == ["ALL"] and state["security"] == ["no-new-privileges:true"]
            and state["network"] == network and state["user"] == uid)


def tap(text, count):
    require(not re.search(r"(?mi)^\s*(?:not ok\b|Bail out!)", text))
    require(len(re.findall(r"(?m)^TAP version 13\s*$", text)) == 1)
    require(re.findall(r"(?m)^1\.\.([0-9]+)\s*$", text) == [str(count)])
    results = re.findall(r"(?m)^ok ([0-9]+) - .+$", text)
    require(results == list(map(str, range(1, count + 1))))
    require(not re.search(r"(?mi)^ok .*(?:#\s*(?:SKIP|TODO))\b", text))
    for key, number in (("tests", count), ("suites", 0), ("pass", count), ("fail", 0),
                        ("cancelled", 0), ("skipped", 0), ("todo", 0)):
        require(re.findall(r"(?m)^# " + key + r" ([0-9]+)\s*$", text) == [str(number)])


def accepted(phase, raw, state, native, uid, network, root):
    require(phase in {"install", "tests", "typecheck", "dashboard", "landing-en", "landing-es"})
    require(type(native) is int and 0 <= native <= 255 and len(raw) <= 8 * 1024**2)
    process(state, native, uid, network)
    text = raw.decode("utf-8", errors="strict")
    if phase == "install":
        require(re.search(r"(?m)^added [0-9]+ packages(?:,| in )", text) is not None)
        require(not re.search(r"(?mi)^npm (?:error|ERR!)", text))
    elif phase == "tests":
        tap(text, 633)
    elif phase == "typecheck":
        require("tsc --noEmit" in text and not re.search(r"\berror TS[0-9]{4}\b", text))
    elif phase == "dashboard":
        output = root / "apps/dashboard/dist"
        index = output / "index.html"
        require("vite build" in text and index.is_file() and not index.is_symlink())
        bundles = list((output / "assets").glob("*.js"))
        require(bundles and all(p.is_file() and not p.is_symlink() and p.stat().st_size <= 16 * 1024**2 for p in bundles))
        require(any(b"127.0.0.1:8918" in p.read_bytes() for p in bundles))
    else:
        require("next build" in text)
        output = root / "apps/landing/out"
        expected = ("login", "signup", "verify", "team", "blog", "calculator",
                    "cabarete-real-estate", "es/bienes-raices-cabarete")
        require(all((output / name / "index.html").is_file() and not (output / name / "index.html").is_symlink()
                    for name in expected))
    return {"phase": phase, "native": 0, "actual_exit": 0, "stopped": True, "OOM": False,
            "resource_caps": True, "network_exact": True, "tests": 633 if phase == "tests" else 0}


def main():
    require(len(sys.argv) == 8)
    phase, filename, statefile, code, uid, network, root = sys.argv[1:]
    path, metadata = Path(filename), Path(statefile)
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 8 * 1024**2)
    require(metadata.is_file() and not metadata.is_symlink() and metadata.stat().st_size <= 16384)
    raw = path.read_bytes()
    state = json.loads(metadata.read_bytes())
    try:
        result = accepted(phase, raw, state, int(code), uid, network, Path(root))
    except (ValueError, TypeError, KeyError, UnicodeError, OSError):
        text = raw.decode("utf-8", errors="replace")
        actual = state.get("state", {}) if type(state) is dict else {}
        diagnostic = {"phase": phase,
                      "exit": actual.get("ExitCode") if type(actual.get("ExitCode")) is int and 0 <= actual["ExitCode"] <= 255 else None,
                      "running": actual.get("Running") if type(actual.get("Running")) is bool else None,
                      "OOM": actual.get("OOMKilled") if type(actual.get("OOMKilled")) is bool else None,
                      "failed_test_ordinals": [int(value) for value in re.findall(r"(?m)^not ok ([0-9]{1,4}) - ", text)[:12]],
                      "typescript_codes": sorted(set(re.findall(r"\berror (TS[0-9]{4})\b", text)))[:12]}
        print("PLATFORM_FRONTEND_DIAGNOSTIC " + json.dumps(diagnostic, sort_keys=True, separators=(",", ":")), flush=True)
        print("PLATFORM_FRONTEND_REFUSED phase=" + phase, flush=True)
        return 1
    print("PLATFORM_FRONTEND_PHASE " + json.dumps(result, sort_keys=True, separators=(",", ":")), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
