"""Match native CircleCI actions to the reusable jobs in design §13.4."""

import hashlib
import re

ROOT = "/tmp/orbss-ruff-lint"
NAMES = {
    "pre": "Prepare a consumer job observation",
    "lint-input": "Validate lint targets and configuration",
    "format-input": "Validate format-check inputs",
    "prepare": "Validate lint inputs and prepare the report directory",
    "install": "Install Ruff",
    "slot": "Verify the reserved JSON output before Ruff writes to it",
    "report": "Execute ruff check",
    "seal": "Validate and seal this job's Ruff JSON",
    "register": "Register the verified Ruff artifact for transfer",
    "register-stage": "Register the pre-upload verification",
    "check": "Execute ruff check",
    "format": "Execute ruff format",
    "post": "Verify job inputs and environment",
    "stage": "Verify and stage Ruff JSON for upload",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def plan(case):
    # Two "Execute ruff check" actions have different purposes and exit rules.
    final = "check" if case.kind == "lint" else "format"
    roles = ["lint-input", "prepare"] if final == "check" else ["format-input"]
    roles.append("install")
    if case.save:
        roles += ["slot", "report", "seal", "register", "register-stage"]
    roles.append(final)
    key = case.key
    if key in ("outside", "missing-config"):
        decision = roles[0]
    elif key in ("stale-report", "redirect"):
        decision = "prepare"
    elif key in ("install-failure", "blocked-pip"):
        decision = "install"
    elif key in ("missing-report", "empty-report", "partial-report"):
        decision = "seal"
    elif key == "corrupt-report":
        decision = "stage"
    elif case.save and key in (
        "invalid-config",
        "wrong-binary",
        "missing-handoff",
        "wrong-version",
    ):
        decision = "report"
    else:
        decision = final

    # A registered teardown still runs after the *final* lint check fails.
    end = len(roles) if decision == "stage" else roles.index(decision) + 1
    expected = ["pre", *roles[:end], "post"]
    skipped = roles[end:]
    if case.save:
        if "register-stage" in expected:
            expected.append("stage")
        else:
            skipped.append("stage")
    return expected, skipped, decision


def match_steps(case, steps):
    expected, skipped, decision = plan(case)
    active = []
    for step in steps:
        if step["status"] in ("not_run", "skipped") and step["exit"] is None:
            continue
        if step["name"] in NAMES.values():
            active.append(step)
        else:
            require(
                step["status"] == "success" and step["exit"] in (0, None),
                f"{case.name}: unrelated step did not succeed: {step['number']}",
            )
    require(
        [s["name"] for s in active] == [NAMES[r] for r in expected],
        f"{case.name}: wrong run order or skipped actions",
    )
    numbers = [s["number"] for s in steps]
    require(
        all(type(n) is int for n in numbers) and numbers == sorted(set(numbers)),
        f"{case.name}: missing, reused or unordered step numbers",
    )
    actions = dict(zip(expected, active, strict=True))
    for role, step in actions.items():
        code = case.exit if role == decision else 0
        require(
            type(step["exit"]) is int
            and step["exit"] == code
            and step["status"] == ("failed" if code else "success"),
            f"{case.name}: unexpected {role} result at step {step['number']}",
        )
    return actions, skipped, decision


def command(case, role):
    options = f" --config {case.config}" if case.config else ""
    if role == "format":
        start = f"ruff format --check{options} --no-cache"
    else:
        start = f"ruff check{options} --no-fix --no-fix-only --output-format"
        if role == "report":
            start += f" json --output-file {ROOT}/current.part --no-cache --exit-zero"
        else:
            start += " concise --no-cache"
    return f"Command: {start} -- {case.targets}"


def signals(case, role):
    key = case.key
    if key in ("invalid-config", "invalid-plain"):
        return ["TOML parse error", 'line-length = "broken"']
    if role == "report":
        return []
    if role == "format":
        if case.exit == 0:
            return ["1 file already formatted"]
        target = (
            "line-length/formatted_at_40"
            if key == "no-config"
            else "unformatted/spacing"
        )
        return [f"tests/{target}.py:", "would be reformatted"]
    if key == "many-json":
        return ["Found 64 errors", "F401"]
    if key in ("wide-target", "defaults"):
        markers = ["undefined_name.py:6:12: F821"]
        if key == "defaults":
            markers.append("unused_import.py:3:8: F401")
        return markers
    if case.exit == 1:
        return ["unused_import.py:3:8: F401", "Found 1 error"]
    return ["All checks passed!"]


def verify_steps(case, steps, output, report, job_id):
    """Retain only known diagnostic fragments and identifiers, never raw logs."""
    actions, skipped, decision = match_steps(case, steps)
    key, version = case.key, case.version
    diagnostics = {}

    def expect(role, text, *markers):
        require(
            all(m in text for m in markers), f"{case.name}: missing {role} diagnostic"
        )
        diagnostics[role] = list(markers)

    def log(role):
        return output(actions[role])

    early = {
        "outside": ["target resolves outside the checkout", case.targets],
        "missing-config": ["unreadable configuration file", case.config],
        "redirect": ["ruff/lint prepare: RUFF_OUTPUT_FILE would redirect"],
        "stale-report": ["ruff/lint prepare:", "File exists", ROOT],
        "blocked-pip": [f"ruff/install {version}: unsupported setting PIP_TARGET"],
        "install-failure": [f"ruff/install {version}: wheel install: child exited"],
        "missing-report": [
            "ruff/lint seal:",
            "No such file or directory",
            "current.part",
        ],
        "empty-report": ["ruff/lint seal:", "line 1 column 1 (char 0)"],
        "partial-report": ["ruff/lint seal:", "line 1 column 2 (char 1)"],
    }
    if key in early:
        expect(decision, log(decision), *early[key])

    binary = None
    if "install" in actions and decision != "install":
        text = log("install")
        job_hash = hashlib.sha256(job_id.encode()).hexdigest()
        paths = re.findall(
            rf"Installed isolated Ruff {re.escape(version)}: (/tmp/orbss-ruff-[0-9]+-{job_hash}/venv/bin/ruff)",
            text,
        )
        require(len(paths) == 1, f"{case.name}: missing or ambiguous install path")
        path = paths[0]
        expect("install", text, f"Installed isolated Ruff {version}: {path}")

    for role in ("report", "check", "format"):
        if role not in actions:
            continue
        text = log(role)
        if decision == role and key in (
            "wrong-binary",
            "final-mismatch",
            "missing-handoff",
            "wrong-version",
        ):
            reason = {
                "missing-handoff": "missing handoff",
                "wrong-version": "version does not match record",
            }.get(key, "Bash selected a different Ruff")
            expected_version = version
            if key == "wrong-version":
                expected_version = "0.17.6" if version == "0.16.2" else "0.16.2"
            selected = path.removesuffix("/venv/bin/ruff") + "/bin/ruff"
            if key in ("wrong-binary", "final-mismatch"):
                selected = "/tmp/ruff-job/other/ruff"
            quote = str if key == "missing-handoff" else repr
            expect(
                role,
                text,
                reason,
                f"expected path={quote(path)} version={expected_version}",
                f"observed path={quote(selected)} version=not run",
            )
            require("Command: ruff" not in text, f"{case.name}: ran after refusal")
            continue
        kind = "format" if role == "format" else "check"
        identities = re.findall(
            rf"ruff/{kind}: verified {re.escape(path)} dev=(\d+) inode=(\d+) version={re.escape(version)}\b",
            text,
        )
        require(len(identities) == 1, f"{case.name}: wrong Ruff identity in {role}")
        device, inode = identities[0]
        observed = {
            "path": path,
            "device": int(device),
            "inode": int(inode),
            "version": version,
        }
        require(binary in (None, observed), f"{case.name}: Ruff changed between checks")
        binary = observed
        expected = command(case, role)
        require(
            re.findall(r"^Command: .*", text, re.MULTILINE) == [expected],
            f"{case.name}: wrong or repeated {role} invocation",
        )
        if role == "check" and key == "many-json":
            files = re.findall(r"many/case_(\d+)\.py:3:8: F401", text)
            require(
                sorted(files) == [f"{i:02d}" for i in range(64)],
                f"{case.name}: missing or duplicate F401 diagnostics",
            )
        if role == "check" and key == "wide-target":
            require("F401" not in text, f"{case.name}: configuration was ignored")
        expect(role, text, f"ruff {version}", expected, *signals(case, role))

    corrupted = key == "corrupt-report"
    require(
        (report is not None) == ("stage" in actions and not corrupted),
        f"{case.name}: unexpected report presence",
    )
    if "stage" in actions:
        if corrupted:
            report = {
                "bytes": 2,
                "diagnostics": 0,
                "sha256": hashlib.sha256(b"[]").hexdigest(),
            }
        proof = f"{report['bytes']} bytes, sha256={report['sha256']}"
        expect(
            "seal",
            log("seal"),
            f"Verified {report['diagnostics']} diagnostics in {ROOT}/ruff.json for job {job_id}: {proof}",
        )
        if corrupted:
            expect(
                "stage",
                log("stage"),
                "sealed report changed:",
                report["sha256"],
                hashlib.sha256(b"{]").hexdigest(),
            )
        else:
            expect(
                "stage",
                log("stage"),
                f"Ready for transfer: ruff/ruff.json for job {job_id}, {proof}",
            )

    return {
        "decision": actions[decision],
        "diagnostics": diagnostics,
        "steps": actions,
        "skipped": skipped,
        "binary": binary,
    }
