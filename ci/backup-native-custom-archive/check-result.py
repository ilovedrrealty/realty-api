"""Finite owned bridge and safe receipts; never execute a supplied command."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import sys

TOOLS = Path(__file__).resolve().parent
PLAN = json.loads((TOOLS / "PLAN.json").read_bytes())
MAX_ARCHIVE = 67108864
RAW = {"dump.pgcustom", "sealed.ildrenc", "recovered.pgcustom"}
META = {"ready.json", "dump-done.json", "restore-ready.json", "restore-done.json", "proof-ready.json", "release.json", "client-ready.json", "start.json"}
NONCE = re.compile(r"[a-f0-9]{32}\Z")
HASH = re.compile(r"[a-f0-9]{64}\Z")
SNAPSHOT = re.compile(r"[0-9A-F]{8}-[0-9A-F]{8}-[1-9][0-9]{0,9}\Z")


class Refused(ValueError):
    pass


def require(value, reason="finite_archive_protocol_required"):
    if not value:
        raise Refused(reason)


def pairs(items):
    result = {}
    for key, value in items:
        require(key not in result)
        result[key] = value
    return result


def decoded(raw, maximum=1024):
    require(type(raw) is bytes and 0 < len(raw) <= maximum and b"\0" not in raw)
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(Refused()))
    require(type(value) is dict)
    return value


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def databases(nonce):
    require(type(nonce) is str and NONCE.fullmatch(nonce))
    return "ildr_v5_stress_" + nonce, "ildr_v5_native_restore_" + nonce


class Bridge:
    """Only the fixed files in one fresh owner/run directory are addressable."""
    def __init__(self, directory, nonce, *, host=False):
        self.root, self.nonce = Path(directory), nonce
        require(NONCE.fullmatch(nonce), "owned_nonce_required")
        if host:
            temp = Path(os.environ.get("RUNNER_TEMP", ""))
            require(temp.is_absolute() and temp.resolve(strict=True) == temp
                    and self.root.name == "handoff" and self.root.parent.parent == temp
                    and self.root.parent.name.startswith("ildr-native-custom.")
                    and not self.root.parent.is_symlink()
                    and self.root.parent.stat().st_uid == os.getuid()
                    and stat.S_IMODE(self.root.parent.stat().st_mode) == 0o700,
                    "owned_host_handoff_required")
        else:
            require(self.root == Path("/handoff"), "fixed_client_handoff_required")
        require(self.root.resolve(strict=True) == self.root and not self.root.is_symlink()
                and self.root.is_dir() and self.root.stat().st_uid == os.getuid()
                and stat.S_IMODE(self.root.stat().st_mode) == 0o700, "owned_handoff_directory_required")
        self.directory_identity = (self.root.stat().st_dev, self.root.stat().st_ino)

    def path(self, name):
        require(name in RAW | META, "fixed_handoff_filename_required")
        current = self.root.stat()
        require((current.st_dev, current.st_ino) == self.directory_identity
                and current.st_uid == os.getuid() and stat.S_IMODE(current.st_mode) == 0o700,
                "unchanged_handoff_directory_required")
        return self.root / name

    @staticmethod
    def file_stat(value):
        require(stat.S_ISREG(value.st_mode) and value.st_nlink == 1
                and value.st_uid == os.getuid() and stat.S_IMODE(value.st_mode) == 0o600,
                "owned_regular_single_link_file_required")

    def read(self, name, phase):
        require(name in META, "fixed_metadata_filename_required")
        descriptor = os.open(self.path(name), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            before = os.fstat(descriptor); self.file_stat(before)
            require(before.st_size <= 1024, "bounded_bridge_metadata_required")
            raw = os.read(descriptor, 1025); after = os.fstat(descriptor)
            require((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                    == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns),
                    "stable_metadata_inode_required")
            require(len(raw) == before.st_size, "complete_metadata_read_required")
        finally:
            os.close(descriptor)
        value = decoded(raw)
        require(value.get("nonce") == self.nonce and value.get("phase") == phase,
                "exact_nonce_transition_required")
        return value

    def write(self, name, phase, **values):
        require(name in META and not ({"nonce", "phase"} & values.keys()), "fixed_transition_required")
        raw = canonical({"nonce": self.nonce, "phase": phase, **values}) + b"\n"
        require(len(raw) <= 1024, "bounded_transition_required")
        # Publish only complete metadata, once. A consumer cannot observe an
        # empty/partial final file or a temporary two-link final inode.
        final = self.path(name)
        pending = final.with_name(name + ".pending")
        descriptor = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            before = os.fstat(descriptor); self.file_stat(before)
            require(os.write(descriptor, raw) == len(raw), "complete_metadata_write_required")
            os.fsync(descriptor)
            after = os.fstat(descriptor); self.file_stat(after)
            require((before.st_dev, before.st_ino) == (after.st_dev, after.st_ino)
                    and after.st_size == len(raw), "same_complete_pending_metadata_inode_required")
        finally:
            os.close(descriptor)
        import ctypes
        require(sys.platform == "linux", "Linux_atomic_no_replace_publication_required")
        rename = ctypes.CDLL(None, use_errno=True).renameat2
        rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        rename.restype = ctypes.c_int
        require(rename(-100, os.fsencode(pending), -100, os.fsencode(final), 1) == 0,
                "atomic_once_only_metadata_publication_required")
        published = final.lstat(); self.file_stat(published)
        require((published.st_dev, published.st_ino, published.st_size) == (after.st_dev, after.st_ino, after.st_size)
                and not pending.exists(), "same_published_metadata_inode_required")
        directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def claim_dump(self):
        descriptor = os.open(self.path("dump.pgcustom"), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            value = os.fstat(descriptor); self.file_stat(value)
            return {"device": value.st_dev, "inode": value.st_ino}
        finally:
            os.close(descriptor)

    def describe(self, name, *, slot=None):
        require(name in RAW, "fixed_raw_filename_required")
        descriptor = os.open(self.path(name), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            before = os.fstat(descriptor); self.file_stat(before)
            require(5 <= before.st_size <= MAX_ARCHIVE + (431 if name == "sealed.ildrenc" else 0),
                    "bounded_raw_archive_required")
            if slot is not None:
                require(type(slot) is dict and set(slot) == {"device", "inode"}
                        and all(type(x) is int and x > 0 for x in slot.values())
                        and (before.st_dev, before.st_ino) == (slot["device"], slot["inode"]),
                        "same_native_dump_inode_required")
            digest = sha256(); first = b""
            while True:
                chunk = os.read(descriptor, 65536)
                if not chunk:
                    break
                if not first:
                    first = chunk[:5]
                digest.update(chunk)
            after = os.fstat(descriptor)
            require((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                    == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns),
                    "stable_raw_inode_required")
            if name != "sealed.ildrenc":
                require(first == b"PGDMP", "native_custom_signature_required")
            return {"name": name, "bytes": before.st_size, "sha256": digest.hexdigest(),
                    "device": before.st_dev, "inode": before.st_ino}
        finally:
            os.close(descriptor)

    def exact_descriptor(self, value, name):
        require(type(value) is dict and set(value) == {"name", "bytes", "sha256", "device", "inode"}
                and value["name"] == name and type(value["bytes"]) is int
                and 5 <= value["bytes"] <= MAX_ARCHIVE + (431 if name == "sealed.ildrenc" else 0)
                and type(value["sha256"]) is str and HASH.fullmatch(value["sha256"])
                and all(type(value[key]) is int and value[key] > 0 for key in ("device", "inode")),
                "typed_raw_descriptor_required")
        require(self.describe(name) == value, "actual_descriptor_bytes_sha_inode_required")
        return value

    def write_raw(self, name, data):
        require(name == "recovered.pgcustom" and type(data) is bytes and 5 <= len(data) <= MAX_ARCHIVE
                and data.startswith(b"PGDMP"), "fixed_recovered_archive_required")
        descriptor = os.open(self.path(name), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            self.file_stat(os.fstat(descriptor))
            view = memoryview(data)
            while view:
                size = os.write(descriptor, view); require(size > 0, "complete_raw_write_required"); view = view[size:]
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        return self.describe(name)

    def remove(self, name):
        path = self.path(name)
        self.file_stat(path.lstat())
        path.unlink()
        require(not path.exists() and not path.is_symlink(), "handoff_file_absence_required")

    def only(self, expected):
        require(set(path.name for path in self.root.iterdir()) == set(expected), "exact_handoff_file_set_required")


def bridge_ready(bridge):
    value = bridge.read("ready.json", "ready")
    source, target = databases(bridge.nonce)
    require(set(value) == {"nonce", "phase", "snapshot", "source", "target"}
            and type(value["snapshot"]) is str and SNAPSHOT.fullmatch(value["snapshot"])
            and value["source"] == source and value["target"] == target, "fixed_ready_transition_required")
    return value


def bridge_restorable(bridge):
    value = bridge.read("restore-ready.json", "restore_ready")
    require(set(value) == {"nonce", "phase", "original", "sealed", "recovered"}, "fixed_restore_transition_required")
    dumped = bridge.read("dump-done.json", "dump_done")
    require(set(dumped) == {"nonce", "phase", "archive"} and value["original"] == dumped["archive"],
            "same_dump_transition_required")
    original = bridge.exact_descriptor(value["original"], "dump.pgcustom")
    sealed = bridge.exact_descriptor(value["sealed"], "sealed.ildrenc")
    recovered = bridge.exact_descriptor(value["recovered"], "recovered.pgcustom")
    require(original["bytes"] == recovered["bytes"] and original["sha256"] == recovered["sha256"]
            and sealed["bytes"] == original["bytes"] + 431, "full_native_cipher_descriptor_required")
    return value


KERNEL_FILES = ("memory.max", "memory.swap.max", "memory.current", "memory.peak", "memory.events")
LIMIT = 1073741824
HEADROOM = 134217728


def kernel_parse(raw):
    require(type(raw) is bytes and 0 < len(raw) <= 2048, "bounded_actual_kernel_metrics_required")
    lines = raw.decode("ascii").splitlines()
    require(len(lines) >= 7 and all(re.fullmatch(r"[0-9]{1,16}", x) for x in lines[:4]),
            "actual_cgroup_v2_numbers_required")
    events = {}
    for line in lines[4:]:
        match = re.fullmatch(r"([a-z_]+) ([0-9]{1,16})", line)
        require(match and match[1] not in events, "unique_actual_memory_events_required")
        events[match[1]] = int(match[2])
    require({"low", "high", "max", "oom", "oom_kill", "oom_group_kill"} <= events.keys(),
            "complete_actual_memory_events_required")
    return {"max": int(lines[0]), "swap_max": int(lines[1]), "current": int(lines[2]),
            "peak": int(lines[3]), "events": events}


def kernel_current():
    return kernel_parse(b"".join((Path("/sys/fs/cgroup") / name).read_bytes() for name in KERNEL_FILES))


def kernel_accept(before, after):
    keys = {"max", "swap_max", "current", "peak", "events"}
    for value in (before, after):
        require(type(value) is dict and set(value) == keys
                and all(type(value[k]) is int for k in keys - {"events"})
                and value["max"] == LIMIT and value["swap_max"] == 0
                and 0 < value["current"] <= value["peak"] <= LIMIT - HEADROOM,
                "one_GiB_zero_swap_128MiB_headroom_required")
        events = value["events"]
        require(type(events) is dict and {"low", "high", "max", "oom", "oom_kill", "oom_group_kill"} <= events.keys()
                and all(type(k) is str and re.fullmatch(r"[a-z_]+", k) and type(v) is int and v >= 0 for k, v in events.items())
                and all(events[k] == 0 for k in ("max", "oom", "oom_kill", "oom_group_kill")),
                "no_kernel_limit_or_OOM_events_required")
    require(after["peak"] >= before["peak"] and before["events"].keys() == after["events"].keys()
            and all(after["events"][k] >= before["events"][k] for k in before["events"]),
            "monotonic_whole_phase_peak_and_events_required")


def worker_receipts(raw):
    require(type(raw) is bytes and 0 < len(raw) <= 131072, "bounded_worker_log_required")
    result = {}
    for line in raw.splitlines():
        match = re.fullmatch(rb"OWNED_NATIVE_ARCHIVE_(PROFILE|PROOF|FILES|CLIENT_KERNEL) (.+)", line)
        require(match and match[1].decode() not in result, "only_four_unique_worker_records_required")
        result[match[1].decode()] = decoded(match[2], 65536)
    require(set(result) == {"PROFILE", "PROOF", "FILES", "CLIENT_KERNEL"}, "all_four_worker_records_required")
    expected = {"status": "PASS", "tables": 102, "calibrated_tables": 101,
        "snapshot_canary": True, "full_cipher_roundtrip": True, "restored_state_equal": True,
        "final_source_equal": True, "owner_acl_rls_functions_equal": True,
        "original_seal_checked_recover": True, "original_format": True,
        "raw_files_removed": 3, "metadata_files_removed": 4,
        "external_calls": 0, "PG_connections": result["PROOF"].get("PG_connections"),
        "production_capture_authority": False, "genuine_c4": False, "media_bytes": False}
    require(result["PROOF"] == expected and type(expected["PG_connections"]) is int
            and 1 <= expected["PG_connections"] <= 2000, "complete_owned_archive_proof_required")
    # Python bool/int equality must not allow numeric success substitutes.
    require(canonical(result["PROOF"]) == canonical(expected), "typed_exact_proof_required")
    require(canonical(result["FILES"]) == canonical({"status": "PASS", "raw_files_remaining": 0,
            "metadata_files_remaining": 0}), "all_worker_private_files_removed_required")
    pressure = json.loads((TOOLS.parent / "backup-current-pressure-native/PLAN.json").read_bytes())
    profile = result["PROFILE"]
    require(set(profile) == {"status", "public", "storage", "public_row_bytes", "public_map_bytes",
            "selected_raw_row_reserve_bytes", "selected_headroom_bytes", "measured_public_summary_sha256",
            "measured_storage_summary_sha256", "numeric_shape_coverage_only", "production_capture_authority"}
            and profile["status"] == "PASS" and profile["numeric_shape_coverage_only"] is True
            and profile["production_capture_authority"] is False, "honest_complete_numeric_profile_required")
    for key, expected_length, specifications in (("public", 99, pressure["pressure_profile"]),
                                                ("storage", 2, pressure["storage_profile"])):
        require(type(profile[key]) is list and len(profile[key]) == expected_length == len(specifications),
                "complete_current_profile_table_set_required")
        for row, specification in zip(profile[key], specifications):
            require(type(row) is list and len(row) == 11
                    and all(type(x) is int and 0 <= x <= 10**12 for x in row)
                    and all(actual >= minimum for actual, minimum in zip(row, specification["minimum"]))
                    and row[0] == sum(row[5:]) and row[2] >= row[1] and row[4] >= row[3]
                    and ((row[0] == 0 and row == [0] * 11)
                         or (row[0] > 0 and 0 < row[3] <= row[1] and 0 < row[4] <= row[2])),
                    "every_current_numeric_minimum_required")
    require(profile["public"][pressure["tables"].index("trade_contacts")][:2] == [5633, 9317650]
            and profile["public"][pressure["tables"].index("trade_contact_sources")][:2] == [5640, 8743189]
            and profile["storage"][0][0] == 34315 and profile["storage"][1][0] == 2,
            "exact_retained_trade_and_storage_counts_required")
    require(type(profile["public_row_bytes"]) is int and 0 < profile["public_row_bytes"] <= 67108864
            and profile["public_row_bytes"] == sum(x[1] for x in profile["public"])
            and type(profile["public_map_bytes"]) is int and 0 < profile["public_map_bytes"] <= 268435456
            and profile["public_map_bytes"] == sum(len(json.dumps(name).encode()) for name in pressure["tables"])
                + sum(row[2] + 2 if row[0] else 4 for row in profile["public"]) + 4 * 99
            and profile["public"][pressure["tables"].index("bookings")][1] == 8388608
            and type(profile["selected_raw_row_reserve_bytes"]) is int and profile["selected_raw_row_reserve_bytes"] == 8388608
            and type(profile["selected_headroom_bytes"]) is int and profile["selected_headroom_bytes"] == HEADROOM
            and profile["measured_public_summary_sha256"] == pressure["measured"]["public_summary"]["sha256"]
            and profile["measured_storage_summary_sha256"] == pressure["measured"]["storage_summary"]["sha256"],
            "exact_reserve_measurement_and_summary_binding_required")
    return result


def source_guard(root, recipe):
    import subprocess
    def git(path, *args):
        return subprocess.check_output(["git", "-C", str(path), *args], timeout=15)
    def tree(ref):
        return {x.split(b"\t", 1)[1]: x.split(b"\t", 1)[0]
                for x in git(root, "ls-tree", "-rz", ref).split(b"\0") if x}
    for path in (root, recipe):
        require(path.is_dir() and path.resolve(strict=True) == path and not path.is_symlink()
                and not git(path, "status", "--porcelain=v1", "--untracked-files=all").strip()
                and not (path / ".env").exists() and not (path / ".env").is_symlink(),
                "exact_clean_checkouts_required")
    require(git(root, "rev-parse", "HEAD").decode().strip() == os.environ["GITHUB_SHA"]
            and git(root, "show", "-s", "--format=%P", "HEAD").decode().strip() == PLAN["operations"]["parent"]
            and git(root, "rev-parse", "HEAD^^{tree}").decode().strip() == PLAN["operations"]["parent_tree"],
            "exact_operations_commit_parent_tree_required")
    require(git(root, "rev-parse", PLAN["operations"]["inherited_base_commit"] + "^{tree}").decode().strip()
            == PLAN["operations"]["inherited_base_tree"], "exact_immutable_base_tree_required")
    changed = git(root, "diff-tree", "--no-commit-id", "--name-status", "-r", "HEAD^", "HEAD").decode().splitlines()
    require(set(changed) == {"M\t" + p for p in PLAN["operations"]["correction_paths"]}
            and len(changed) == 3, "exact_three_path_correction_required")
    old, new = tree(PLAN["operations"]["inherited_base_commit"]), tree("HEAD")
    require(len(old) == 229 and len(new) == 235 and set(new) - set(old) == {p.encode() for p in PLAN["new_paths"]}
            and all(new[p] == value for p, value in old.items())
            and all(new[p].startswith(b"100644 blob ") for p in set(new) - set(old)),
            "exact_six_new_paths_all229_immutable_required")
    require(git(recipe, "rev-parse", "HEAD").decode().strip() == PLAN["runtime"]["recipe_commit"]
            and git(recipe, "rev-parse", "HEAD^{tree}").decode().strip() == PLAN["runtime"]["recipe_tree"],
            "exact_accepted_dependency_recipe_required")
    for relative, digest in PLAN["inherited_pins"].items():
        value = root / relative
        require(value.is_file() and not value.is_symlink() and value.resolve(strict=True).is_relative_to(root)
                and sha256(value.read_bytes()).hexdigest() == digest,
                "canonical_LF_inherited_helper_required")
    for relative in PLAN["new_paths"]:
        path = root / relative
        require(path.resolve(strict=True).is_relative_to(root) and not path.is_symlink()
                and path.read_bytes() == git(root, "show", "HEAD:" + relative),
                "exact_canonical_new_source_required")
    dockerfile = recipe / "ci/migration/services163.Dockerfile"
    require(dockerfile.is_file() and not dockerfile.is_symlink()
            and sha256(dockerfile.read_bytes()).hexdigest() == PLAN["runtime"]["dockerfile_sha256"],
            "unchanged_accepted_dockerfile_required")
    return {p: sha256((root / p).read_bytes()).hexdigest() for p in PLAN["new_paths"]}


def process_projection(value):
    """Allowlisted facts only; never expose a Docker Config or environment."""
    state = value["State"]
    require(type(state["ExitCode"]) is int and 0 <= state["ExitCode"] <= 255
            and type(state["Running"]) is bool and type(state["OOMKilled"]) is bool
            and type(value["RestartCount"]) is int and 0 <= value["RestartCount"] <= 1000000
            and state["Status"] in {"created", "running", "paused", "restarting", "removing", "exited", "dead"}
            and type(state["StartedAt"]) is str and len(state["StartedAt"]) <= 64
            and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z", state["StartedAt"]),
            "strict_safe_process_projection_required")
    return {"state": "observed", "exit_code": state["ExitCode"], "running": state["Running"],
            "OOM_killed": state["OOMKilled"], "restart_count": value["RestartCount"],
            "status": state["Status"], "started_at": state["StartedAt"]}


def worker_failure_projection(raw):
    require(type(raw) is bytes and len(raw) <= 131072, "bounded_safe_worker_diagnostic_required")
    failures, unknown = [], 0
    for line in raw.splitlines():
        match = re.fullmatch(rb"OWNED_NATIVE_ARCHIVE_FAILURE (.+)", line)
        if match:
            value = decoded(match[1], 1024)
            require(set(value) == {"stage", "error_type", "reason", "sqlstate"}
                    and value["stage"] in {"source", "profile", "snapshot", "cipher", "restore", "equality", "files", "release"}
                    and value["error_type"] in {"ArchiveRefused", "Refused", "OperationalError", "ProgrammingError",
                        "IntegrityError", "ValueError", "OSError", "TimeoutError", "MemoryError", "OtherError"}
                    and type(value["reason"]) is str and re.fullmatch(r"[A-Za-z0-9_]{1,96}", value["reason"])
                    and type(value["sqlstate"]) is str and (value["sqlstate"] == "unavailable"
                        or re.fullmatch(r"[0-9A-Z]{5}", value["sqlstate"])),
                    "strict_safe_worker_failure_category_required")
            failures.append(value)
        elif not re.fullmatch(rb"OWNED_NATIVE_ARCHIVE_(PROFILE|PROOF|FILES|CLIENT_KERNEL) .+", line):
            unknown += 1
    require(len(failures) <= 1, "no_duplicate_worker_failure_categories_required")
    return {"state": "observed" if failures else "no_failure_record", "failure": failures[0] if failures else None,
            "unknown_line_count": unknown}


class Host:
    """Fixed host-owned native commands; never exposed in the crypto client."""
    LABEL = "org.ilovedrrealty.native-custom-archive"

    def __init__(self, root, recipe):
        import time
        import uuid
        import tempfile
        self.root, self.recipe = root, recipe
        self.nonce = uuid.uuid4().hex
        self.key = os.environ["GITHUB_RUN_ID"] + "-" + self.nonce
        self.temp = Path(os.environ["RUNNER_TEMP"])
        require(self.temp.is_absolute() and self.temp.resolve(strict=True) == self.temp,
                "owned_runner_temp_required")
        self.scratch = Path(tempfile.mkdtemp(prefix="ildr-native-custom.", dir=self.temp))
        os.chmod(self.scratch, 0o700)
        (self.scratch / "owner.json").write_bytes(canonical({"run": self.key, "nonce": self.nonce}))
        self.handoff = self.scratch / "handoff"
        self.handoff.mkdir(mode=0o700)
        self.bridge = Bridge(self.handoff, self.nonce, host=True)
        self.source, self.target = databases(self.nonce)
        self.markers = {self.source: "ildr-backup-v5:" + self.nonce + ":stress",
                        self.target: "ildr-native-archive-target:" + self.nonce}
        self.image = "ildr-native-archive:" + self.key
        self.pg = self.client = None
        self.volume = None
        self.image_created = False
        self.deadline = None
        self.stage = "preparation"
        self.time = time
        self.command_error = None
        self.native_exits = {"pg_dump": None, "pg_restore": None}
        self.kernel_before = {}
        self.pg_start_time = None

    def command(self, args, *, seconds=15, data=None, allowed=(0,)):
        import subprocess
        if self.deadline is not None:
            seconds = min(seconds, self.deadline - self.time.monotonic())
            require(seconds > 0, "whole_phase480s_deadline_required")
        try:
            result = subprocess.run(args, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    timeout=seconds, check=False)
        except subprocess.TimeoutExpired:
            self.command_error = {"category": "command_timeout", "exit_code": None}
            raise Refused("fixed_native_command_timeout") from None
        except OSError:
            self.command_error = {"category": "command_OS_error", "exit_code": None}
            raise Refused("fixed_native_command_OS_error") from None
        if result.returncode not in allowed or len(result.stdout) > 1048576:
            self.command_error = {"category": "nonzero_exit" if result.returncode not in allowed else "output_bound",
                                  "exit_code": result.returncode if -255 <= result.returncode <= 255 else None}
            raise Refused("fixed_native_command_success_required")
        return result.returncode, result.stdout

    def docker(self, *args, **kwargs):
        return self.command(["docker", *args], **kwargs)[1]

    def inspect(self, container):
        require(type(container) is str and re.fullmatch(r"[a-f0-9]{64}", container), "full_owned_container_id_required")
        value = json.loads(self.docker("inspect", "--type", "container", container))
        require(type(value) is list and len(value) == 1 and value[0]["Id"] == container
                and value[0]["Config"]["Labels"].get(self.LABEL) == self.key,
                "exact_owned_container_label_required")
        return value[0]

    def pg_sql(self, database, query, *, seconds=15):
        require(database in {"postgres", self.source, self.target}, "fixed_host_database_required")
        self.inspect(self.pg)
        return self.docker("exec", "--env", "PGOPTIONS=-cstatement_timeout=60000 -clock_timeout=1000",
            self.pg, "psql", "-XAt", "-h", "127.0.0.1", "-p", "55449", "-U", "postgres", "-w",
            "-d", database, "-v", "ON_ERROR_STOP=1", "-c", query, seconds=seconds).strip()

    def kernel(self, container):
        self.inspect(container)
        command = "; ".join("cat /sys/fs/cgroup/" + name for name in KERNEL_FILES)
        return kernel_parse(self.docker("exec", container, "/bin/sh", "-c", command))

    def alive(self):
        for container in (self.pg, self.client):
            value = self.inspect(container)
            require(value["State"]["Running"] is True and value["State"]["OOMKilled"] is False
                    and value["RestartCount"] == 0, "same_running_nonOOM_processes_required")

    def wait_file(self, name, phase):
        while self.time.monotonic() < self.deadline:
            if self.bridge.path(name).exists():
                return self.bridge.read(name, phase)
            self.alive()
            self.time.sleep(0.1)
        raise Refused("whole_phase480s_handoff_deadline_required")

    def prepare(self):
        import shutil
        build = self.scratch / "build"
        build.mkdir(mode=0o700)
        shutil.copyfile(self.root / "ci/backup-query-compatibility/requirements.txt", build / "requirements.txt")
        for image in ("docker.io/library/python:3.11-slim@" + PLAN["runtime"]["python_digest"],
                      PLAN["runtime"]["postgres_image"]):
            self.docker("pull", "--quiet", "--platform", "linux/amd64", image, seconds=180)
            require(self.docker("image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", image).strip() == b"linux/amd64",
                    "pinned_linux_amd64_images_required")
        # The unchanged recipe alone is online; no application/settings/keys in context.
        self.docker("build", "--platform", "linux/amd64", "--pull=false", "--quiet",
            "--label", self.LABEL + "=" + self.key, "--build-arg", "PYTHON_DIGEST=" + PLAN["runtime"]["python_digest"],
            "--file", str(self.recipe / "ci/migration/services163.Dockerfile"), "--tag", self.image,
            str(build), seconds=600)
        self.image_created = True
        image = json.loads(self.docker("image", "inspect", self.image))[0]
        require(image["Config"]["Labels"].get(self.LABEL) == self.key, "owned_recipe_image_required")

    def resources(self, container, kind):
        value = self.inspect(container)
        host = value["HostConfig"]
        require(host["Memory"] == host["MemorySwap"] == LIMIT
                and host["PidsLimit"] == (96 if kind == "PG" else 128)
                and host["NanoCpus"] == (1000000000 if kind == "PG" else 2000000000)
                and "no-new-privileges:true" in host["SecurityOpt"]
                and not host["Privileged"] and not host.get("PortBindings"),
                "exact_kernel_process_resource_configuration_required")
        if kind == "PG":
            require(host["NetworkMode"] == "none" and value["Config"]["Image"] == PLAN["runtime"]["postgres_image"],
                    "isolated_pinned_PG_required")
        else:
            require(host["NetworkMode"] == "container:" + self.pg and host["ReadonlyRootfs"]
                    and host["CapDrop"] == ["ALL"] and value["Config"]["User"] == str(os.getuid()) + ":" + str(os.getgid())
                    and host["Tmpfs"] == {"/tmp": "rw,exec,size=128m"}, "isolated_readonly_capped_client_required")
        require(all(x["Destination"] != "/var/run/docker.sock" for x in value["Mounts"]),
                "no_Docker_socket_in_containers_required")

    def setup_pg(self):
        self.stage = "owned_PG"
        raw = self.docker("create", "--label", self.LABEL + "=" + self.key, "--network", "none",
            "--security-opt", "no-new-privileges:true", "--memory", "1024m", "--memory-swap", "1024m",
            "--pids-limit", "96", "--cpus", "1", "--env", "POSTGRES_HOST_AUTH_METHOD=trust",
            "--env", "POSTGRES_DB=postgres", "--mount", "type=bind,src=" + str(self.handoff) + ",dst=/handoff",
            PLAN["runtime"]["postgres_image"], "postgres", "-p", "55449", "-h", "127.0.0.1",
            "-c", "max_parallel_workers_per_gather=0", "-c", "jit=off", seconds=25)
        self.pg = raw.decode().strip()
        self.resources(self.pg, "PG")
        volumes = [v for v in self.inspect(self.pg)["Mounts"] if v["Type"] == "volume"]
        require(len(volumes) == 1 and volumes[0]["Destination"] == "/var/lib/postgresql/data"
                and re.fullmatch(r"[a-f0-9]{64}", volumes[0]["Name"]), "one_owned_anonymous_PG_volume_required")
        self.volume = volumes[0]["Name"]
        self.docker("start", self.pg, seconds=25)
        for _ in range(60):
            code, _raw = self.command(["docker", "exec", self.pg, "pg_isready", "-h", "127.0.0.1", "-p", "55449",
                                      "-U", "postgres", "-d", "postgres"], seconds=3, allowed=(0, 1, 2))
            if code == 0:
                break
            self.time.sleep(1)
        else:
            raise Refused("owned_PG_readiness_required")
        require(self.docker("exec", self.pg, "ls", "/sys/class/net").strip() == b"lo"
                and self.pg_sql("postgres", "SHOW server_version_num") == b"170006", "exact_loopback_PG17_required")
        self.pg_sql("postgres", "CREATE ROLE ildr_archive_owner NOLOGIN NOSUPERUSER NOINHERIT NOBYPASSRLS; "
                    "CREATE ROLE ildr_archive_reader NOLOGIN NOSUPERUSER NOINHERIT NOBYPASSRLS")
        for database, marker in self.markers.items():
            self.pg_sql("postgres", 'CREATE DATABASE "' + database + '" TEMPLATE template0')
            self.pg_sql("postgres", 'COMMENT ON DATABASE "' + database + '" IS ' + "'" + marker + "'")
        # pg_dump17 intentionally does not create initdb's default public
        # schema. Retain the fresh empty template0 schema, including its ACL.
        self.stage = "target_public_preflight"
        statement = """SELECT jsonb_build_object('owner',pg_get_userbyid(n.nspowner),
            'acl_null',n.nspacl IS NULL,'grants',(SELECT coalesce(jsonb_agg(jsonb_build_array(
                pg_get_userbyid(a.grantor),CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END,
                a.privilege_type,a.is_grantable) ORDER BY a.grantor,a.grantee,a.privilege_type),'[]'::jsonb)
                FROM aclexplode(n.nspacl) a)) FROM pg_namespace n WHERE n.nspname='public'"""
        initial_source = decoded(self.pg_sql(self.source, statement), 2048)
        initial_target = decoded(self.pg_sql(self.target, statement), 2048)
        require(canonical(initial_source) == canonical(initial_target)
                and set(initial_target) == {"owner", "acl_null", "grants"}
                and initial_target["owner"] == "pg_database_owner"
                and type(initial_target["acl_null"]) is bool and type(initial_target["grants"]) is list
                and all(type(row) is list and len(row) == 4 and all(type(x) is str for x in row[:3])
                        and type(row[3]) is bool for row in initial_target["grants"]),
                "fresh_template0_public_owner_ACL_equal_required")
        self.initial_public_schema_verified = True
        self.dump_slot = self.bridge.claim_dump()
        self.pg_start_time = self.pg_sql("postgres", "SELECT pg_postmaster_start_time()::text")
        return self.pg_start_time

    def phase(self):
        start_time = self.setup_pg()
        self.stage = "client_start"
        self.deadline = self.time.monotonic() + 480
        begun = self.time.monotonic()
        self.client = self.docker("create", "--label", self.LABEL + "=" + self.key,
            "--network", "container:" + self.pg, "--user", str(os.getuid()) + ":" + str(os.getgid()),
            "--read-only", "--init", "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
            "--memory", "1024m", "--memory-swap", "1024m", "--pids-limit", "128", "--cpus", "2",
            "--tmpfs", "/tmp:rw,exec,size=128m", "--mount", "type=bind,src=" + str(self.root) + ",dst=/owned-sources,readonly",
            "--mount", "type=bind,src=" + str(self.handoff) + ",dst=/handoff", self.image,
            "/usr/bin/env", "-i", "PATH=/usr/local/bin:/usr/bin:/bin", "GITHUB_ACTIONS=true",
            "GITHUB_REPOSITORY=ilovedrrealty/realty-api", "ILDR_ARCHIVE_NONCE=" + self.nonce,
            "/usr/local/bin/python", "-I", "-B", "/owned-sources/ci/backup-native-custom-archive/verify.py",
            seconds=25).decode().strip()
        self.resources(self.client, "client")
        self.docker("start", self.client, seconds=25)
        value = self.wait_file("client-ready.json", "client_ready")
        require(set(value) == {"nonce", "phase"}, "fixed_client_readiness_required")
        pg_before, client_before = self.kernel(self.pg), self.kernel(self.client)
        self.kernel_before = {"PG": pg_before, "client": client_before}
        kernel_accept(pg_before, pg_before); kernel_accept(client_before, client_before)
        self.bridge.write("start.json", "start")
        self.stage = "snapshot_dump"
        self.wait_file("ready.json", "ready")
        ready = bridge_ready(self.bridge)
        require(self.pg_sql(self.source, "WITH changed AS (UPDATE owned_archive_probe.snapshot_marker SET value='after' WHERE id=1 AND value='before' RETURNING value) SELECT count(*) FROM changed WHERE value='after'")
                == b"1", "actual_after_export_canary_write_required")
        # Native pg_dump opens this preclaimed inode itself; host never transports stdout bytes.
        native = ["pg_dump", "-h", "127.0.0.1", "-p", "55449", "-U", "postgres", "--no-password",
                  "--format=custom", "--no-owner", "--snapshot=" + ready["snapshot"],
                  "--dbname=" + self.source, "--file=/handoff/dump.pgcustom"]
        try:
            self.docker("exec", "--user", str(os.getuid()) + ":" + str(os.getgid()), self.pg,
                "/bin/sh", "-ec", 'umask 077; ulimit -f 65536; exec "$@"', "owned-native-dump", *native,
                seconds=480)
        except Refused:
            self.native_exits["pg_dump"] = self.command_error["exit_code"] if self.command_error else None
            raise
        self.native_exits["pg_dump"] = 0
        dumped = self.bridge.describe("dump.pgcustom", slot=self.dump_slot)
        self.bridge.write("dump-done.json", "dump_done", archive=dumped)
        self.stage = "crypto_wait"
        self.wait_file("restore-ready.json", "restore_ready")
        bridge_restorable(self.bridge)
        self.stage = "native_restore"
        try:
            self.docker("exec", "--user", str(os.getuid()) + ":" + str(os.getgid()), self.pg,
                "pg_restore", "-h", "127.0.0.1", "-p", "55449", "-U", "postgres", "--no-password",
                "--exit-on-error", "--single-transaction", "--dbname=" + self.target, "/handoff/recovered.pgcustom",
                seconds=480)
        except Refused:
            self.native_exits["pg_restore"] = self.command_error["exit_code"] if self.command_error else None
            raise
        self.native_exits["pg_restore"] = 0
        self.bridge.write("restore-done.json", "restore_done")
        self.stage = "equality"
        proof = self.wait_file("proof-ready.json", "proof_ready")
        require(set(proof) == {"nonce", "phase"}, "fixed_full_proof_readiness_required")
        self.bridge.only({"proof-ready.json"})
        self.bridge.write("release.json", "release")
        # Worker performs final handoff cleanup, reads its actual kernel metrics, and exits.
        code = self.docker("wait", self.client, seconds=480).strip()
        require(code == b"0", "actual_client_exit0_required")
        client = self.inspect(self.client)
        require(client["State"]["ExitCode"] == 0 and client["State"]["Running"] is False
                and client["State"]["OOMKilled"] is False and client["RestartCount"] == 0,
                "stopped_successful_nonOOM_client_required")
        records = worker_receipts(self.docker("logs", self.client))
        self.bridge.only(set())
        pg_after = self.kernel(self.pg)
        kernel_accept(pg_before, pg_after)
        kernel_accept(client_before, records["CLIENT_KERNEL"])
        pg = self.inspect(self.pg)
        require(pg["State"]["Running"] is True and pg["State"]["OOMKilled"] is False and pg["RestartCount"] == 0
                and self.pg_sql("postgres", "SELECT pg_postmaster_start_time()::text") == start_time,
                "same_unrestarted_nonOOM_postmaster_required")
        elapsed = round((self.time.monotonic() - begun) * 1000)
        require(0 < elapsed <= 480000, "whole_phase480s_elapsed_required")
        self.deadline = None
        self.stage = "marked_database_cleanup"
        for database, marker in self.markers.items():
            require(self.pg_sql("postgres", "SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname='" + database + "'") == marker.encode(),
                    "exact_database_marker_before_drop_required")
            self.pg_sql("postgres", 'DROP DATABASE "' + database + '"')
            require(self.pg_sql("postgres", "SELECT count(*) FROM pg_database WHERE datname='" + database + "'") == b"0",
                    "marked_database_absence_required")
        return {"status": "PASS", "elapsed_ms": elapsed, "pg_before": pg_before, "pg_after": pg_after,
                "client_before": client_before, "client_after": records["CLIENT_KERNEL"],
                "native_dump_exit": 0, "native_restore_exit": 0, "client_exit": 0,
                "pg_same_start_nonOOM": True, "client_stopped_nonOOM": True,
                "marked_databases_absent": 2, "private_handoff_files_absent": True,
                "tables": 102, "calibrated_tables": 101, "snapshot_canary": True,
                "fresh_public_schema_owner_ACL_verified": self.initial_public_schema_verified,
                "full_crypto_and_state_equality": True, "production_capture_authority": False}

    def failure_diagnostics(self):
        """Bounded safe observations before deletion; never a success path."""
        failed_command = dict(self.command_error) if self.command_error else None
        expired = self.deadline is not None and self.time.monotonic() >= self.deadline
        force_stop = expired or (failed_command is not None and failed_command["category"] == "command_timeout")
        self.deadline = self.time.monotonic() + 12
        result = {"status": "FAIL", "stage": self.stage, "command_error": failed_command,
                  "native_exit_codes": dict(self.native_exits), "processes": {}, "kernel": {},
                  "postmaster_start": "unavailable", "worker": {"state": "unavailable"},
                  "timeout_stop_requested": force_stop, "production_capture_authority": False}
        try:
            # On a timeout do not allow native work to continue during control
            # reads. Kill only freshly labeled owned processes; retain objects
            # and logs for safe observations before cleanup removes them.
            if force_stop:
                for container in (self.client, self.pg):
                    if container:
                        try:
                            self.inspect(container)
                            self.command(["docker", "kill", "--signal=KILL", container], seconds=1, allowed=(0, 1))
                        except BaseException:
                            pass
            for name, container in (("PG", self.pg), ("client", self.client)):
                result["processes"][name] = {"state": "unavailable"}
                result["kernel"][name] = {"before": self.kernel_before.get(name), "after": {"state": "unavailable"}}
                if not container:
                    continue
                try:
                    projection = process_projection(self.inspect(container))
                    result["processes"][name] = projection
                    if projection["running"]:
                        result["kernel"][name]["after"] = {"state": "observed", "value": self.kernel(container)}
                except BaseException:
                    pass
            if self.pg_start_time is not None and result["processes"].get("PG", {}).get("running") is True:
                try:
                    current = self.pg_sql("postgres", "SELECT pg_postmaster_start_time()::text", seconds=2)
                    result["postmaster_start"] = "unchanged" if current == self.pg_start_time else "changed"
                except BaseException:
                    pass
            if self.client:
                try:
                    result["worker"] = worker_failure_projection(self.docker("logs", self.client, seconds=2))
                except BaseException:
                    pass
        finally:
            self.deadline = None
        if len(canonical(result)) > 16384:
            result = {"status": "FAIL", "stage": self.stage, "state": "diagnostic_bound_exceeded",
                      "production_capture_authority": False}
        print("OWNED_NATIVE_ARCHIVE_FAILURE_DIAGNOSTIC " + canonical(result).decode(), flush=True)

    def cleanup(self):
        import shutil
        self.deadline = None
        clean = True
        volumes = {self.volume} if self.volume else set()
        # Also recover a create command that timed out after the daemon created
        # its fresh nonce-labeled container. No unrelated container is eligible.
        try:
            listed = self.docker("ps", "-aq", "--no-trunc", "--filter", "label=" + self.LABEL + "=" + self.key).decode().splitlines()
            require(len(listed) <= 2 and all(re.fullmatch(r"[a-f0-9]{64}", x) for x in listed),
                    "finite_owned_cleanup_container_set_required")
        except BaseException:
            listed = [x for x in (self.client, self.pg) if x]
            clean = False
        for container in listed:
            if container:
                try:
                    value = self.inspect(container)
                    require(value["Config"]["Image"] in {self.image, PLAN["runtime"]["postgres_image"]},
                            "owned_image_container_cleanup_required")
                    for mount in value["Mounts"]:
                        if mount["Type"] == "volume":
                            require(value["Config"]["Image"] == PLAN["runtime"]["postgres_image"]
                                    and mount["Destination"] == "/var/lib/postgresql/data"
                                    and re.fullmatch(r"[a-f0-9]{64}", mount["Name"]), "only_owned_PG_volume_cleanup_required")
                            volumes.add(mount["Name"])
                    self.docker("rm", "-f", "-v", container, seconds=25)
                except BaseException:
                    clean = False
        try:
            require(not self.docker("ps", "-aq", "--no-trunc", "--filter", "label=" + self.LABEL + "=" + self.key).strip(),
                    "owned_container_absence_required")
            for volume in volumes:
                code, _raw = self.command(["docker", "volume", "inspect", volume], allowed=(0, 1))
                require(code == 1 and not self.docker("volume", "ls", "-q", "--filter", "name=" + volume).strip(),
                        "owned_anonymous_volume_absence_required")
            # A failed image build may still create a tagged image; only the fresh exact label authorizes removal.
            ids = self.docker("image", "ls", "-q", "--no-trunc", "--filter", "label=" + self.LABEL + "=" + self.key).splitlines()
            if ids:
                image = json.loads(self.docker("image", "inspect", self.image))[0]
                require(set(ids) == {image["Id"].encode()} and image["Config"]["Labels"].get(self.LABEL) == self.key,
                        "only_owned_image_removal_required")
                self.docker("image", "rm", self.image, seconds=25)
            require(not self.docker("image", "ls", "-q", "--filter", "label=" + self.LABEL + "=" + self.key).strip(),
                    "owned_image_absence_required")
        except BaseException:
            clean = False
        try:
            require(self.scratch.parent == self.temp and self.scratch.name.startswith("ildr-native-custom.")
                    and self.scratch.resolve(strict=True) == self.scratch and not self.scratch.is_symlink()
                    and self.scratch.stat().st_uid == os.getuid() and stat.S_IMODE(self.scratch.stat().st_mode) == 0o700
                    and decoded((self.scratch / "owner.json").read_bytes()) == {"run": self.key, "nonce": self.nonce}
                    and not any(p.is_symlink() for p in self.scratch.rglob("*")), "exact_owned_scratch_cleanup_required")
            shutil.rmtree(self.scratch)
            require(not self.scratch.exists(), "private_owned_scratch_absence_required")
        except BaseException:
            clean = False
        require(clean, "complete_owned_cleanup_required")
        print("OWNED_NATIVE_ARCHIVE_OWNED_CLEANUP " + canonical({"status": "PASS", "containers_remaining": 0,
              "anonymous_volumes_remaining": 0, "owned_images_remaining": 0, "private_state_absent": True,
              "run": os.environ["GITHUB_RUN_ID"], "attempt": 1, "commit": os.environ["GITHUB_SHA"]}).decode(), flush=True)


def hosted(root, recipe):
    require(sys.platform == "linux" and os.getuid() != 0
            and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("GITHUB_REPOSITORY") == "ilovedrrealty/realty-api"
            and os.environ.get("GITHUB_REF") == "refs/heads/" + PLAN["operations"]["ref"]
            and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"
            and re.fullmatch(r"[a-f0-9]{40}", os.environ.get("GITHUB_SHA", ""))
            and re.fullmatch(r"[1-9][0-9]{0,19}", os.environ.get("GITHUB_RUN_ID", ""))
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("RUNNER_OS") == "Linux" and os.environ.get("RUNNER_ARCH") == "X64"
            and root == Path(os.environ["GITHUB_WORKSPACE"]) / "backup-ops"
            and recipe == Path(os.environ["GITHUB_WORKSPACE"]) / "migration-recipe",
            "exact_first_attempt_hosted_identity_required")
    os.umask(0o077)
    pins = source_guard(root, recipe)
    host = Host(root, recipe)
    try:
        host.prepare()
        result = host.phase()
    except BaseException:
        # Never print native stderr, SQL, row contents, archive or keys.
        print("OWNED_NATIVE_ARCHIVE_HOST_FAILURE " + canonical({"status": "FAIL", "stage": host.stage,
              "production_capture_authority": False}).decode(), flush=True)
        host.failure_diagnostics()
        raise
    finally:
        host.cleanup()
    require(source_guard(root, recipe) == pins, "all_sources_unchanged_after_cleanup_required")
    print("OWNED_NATIVE_ARCHIVE_ACCEPTANCE " + canonical({**result, "commit": os.environ["GITHUB_SHA"],
          "run": os.environ["GITHUB_RUN_ID"], "attempt": 1, "owned_cleanup": True,
          "all229_inherited_immutable": True, "media_bytes": False, "source_checkpoint": False,
          "owned_loopback_only": True, "production_TLS_validated": False}).decode(), flush=True)


if __name__ == "__main__":
    try:
        require(len(sys.argv) == 4 and sys.argv[1] == "--host", "fixed_host_arguments_required")
        hosted(Path(sys.argv[2]), Path(sys.argv[3]))
    except BaseException:
        print("OWNED_NATIVE_ARCHIVE_REFUSED", flush=True)
        raise SystemExit(1)
