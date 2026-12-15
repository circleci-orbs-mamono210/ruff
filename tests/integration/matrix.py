"""Expected consumer calls for the two versions in design §§12, 13.4."""

from dataclasses import dataclass
from pathlib import Path

VERSIONS = ("0.16.2", "0.17.6")
CLEAN = "tests/clean/compliant.py"
F401 = "tests/violations/unused_import.py"
SPACING = "tests/unformatted/spacing.py"
NARROW = "tests/line-length/formatted_at_40.py"
BAD = "/tmp/ruff-job/broken.toml"
ALT = ("explicit-config", "no-config", "wide-target")
EARLY = ("outside", "missing-config", "redirect", "stale-report")
NO_INSTALL = (*EARLY, "blocked-pip", "install-failure")
DAMAGED = ("missing-report", "empty-report", "partial-report")
COLLISION = ("wrong-binary", "missing-handoff", "wrong-version", "final-mismatch")
COMMON = (
    "explicit-config",
    "clean",
    "defaults",
    "invalid-config",
    "outside",
    "missing-config",
    "blocked-pip",
    "install-failure",
    *COLLISION[:3],
    "no-config",
    "wide-target",
)
LINT = (
    "f401",
    "clean-json",
    "f401-json",
    "many-json",
    "invalid-plain",
    "redirect",
    "stale-report",
    "old-checkout",
    *DAMAGED,
    "final-mismatch",
    "corrupt-report",
)
PLAIN = ("clean", "f401", "defaults", "invalid-plain", "no-config", "wide-target")
SUCCESS = ("clean", "clean-json", "old-checkout", "explicit-config")
FINDINGS = (
    "f401",
    "f401-json",
    "many-json",
    "needs-formatting",
    "defaults",
    "no-config",
    "wide-target",
)
REPORTS = (
    "explicit-config",
    "clean-json",
    "old-checkout",
    "f401-json",
    "many-json",
    "final-mismatch",
)


@dataclass(frozen=True)
class Case:
    kind: str
    version: str
    key: str

    @property
    def name(self):
        if self.key == "explicit-config":
            prefix = "format-check" if self.kind == "format" else "lint"
            return f"{prefix}-explicit-config" + (
                "-0162" if self.version == VERSIONS[0] else ""
            )
        return f"{self.kind}-{self.key}" + (
            "-0176" if self.version == VERSIONS[1] else ""
        )

    @property
    def workflow(self):
        return (
            "test-deploy"
            if self.key == "explicit-config"
            else f"{self.kind}-observation"
        )

    @property
    def job(self):
        return "ruff/lint" if self.kind == "lint" else "ruff/format-check"

    @property
    def exit(self):
        return 0 if self.key in SUCCESS else 1 if self.key in FINDINGS else 2

    @property
    def save(self):
        return self.kind == "lint" and self.key not in PLAIN

    @property
    def reports(self):
        return self.kind == "lint" and self.key in REPORTS

    @property
    def targets(self):
        if self.key in ("defaults", "wide-target"):
            return "."
        if self.key in ALT:
            return F401 if self.kind == "lint" else NARROW
        if self.key.startswith("invalid") and self.kind == "lint":
            return F401
        return {
            "outside": "../outside.py",
            "many-json": "many",
            "f401": F401,
            "f401-json": F401,
            "needs-formatting": SPACING,
        }.get(self.key, CLEAN)

    @property
    def config(self):
        if self.key.startswith("invalid"):
            return BAD
        if self.key == "missing-config":
            return "/tmp/ruff-job/missing.toml"
        if self.key in ("explicit-config", "wide-target"):
            return (
                "tests/jobs/ignore-f401.toml"
                if self.kind == "lint"
                else "tests/integration/width.toml"
            )
        return ""

    @property
    def inputs(self):
        result = {}
        if self.key in ALT:
            result.update(image="cimg/python:3.13", resource_class="medium")
        if self.key in ALT or self.version == VERSIONS[1]:
            result["version"] = self.version
        if self.targets != ".":
            result["targets"] = self.targets
        if self.config:
            result["config_file"] = self.config
        if self.save:
            result["save_json"] = True
        return result


CASES = {
    c.name: c
    for kind, extra in (("lint", LINT), ("format", ("needs-formatting",)))
    for version in VERSIONS
    for key in COMMON + extra
    for c in [Case(kind, version, key)]
}

INSTALLS = {
    f"install-{route}-{version.replace('.', '')}": (route, version)
    for route in ("direct", "isolated", "alt")
    for version in VERSIONS
}


def check_config(config):
    """Compare every invocation to the fixed consumer matrix before publishing."""
    flows = config["workflows"]
    branch = r"/^verify\/ruff-110\/[0-9a-f]{40}$/"
    scope = {
        "equal": [
            "ref/verify/ruff-110/<< pipeline.git.revision >>",
            "ref/<< pipeline.git.branch >>",
        ]
    }
    if config["filters"] != {
        "branches": {"ignore": branch},
        "tags": {"only": "/.*/"},
    } or config["observation_filters"] != {
        "branches": {"only": branch},
        "tags": {"ignore": "/.*/"},
    }:
        raise ValueError("wrong observation branch or tag filter")
    if flows["test-deploy"].get("unless") != scope:
        raise ValueError("normal tests must exclude observations")
    for key in ("lint", "format", "command"):
        workflow = flows[key + "-observation"]
        if workflow.get("when") != scope:
            raise ValueError("wrong observation revision gate")
        for entry in workflow["jobs"]:
            ((job, invocation),) = entry.items()
            if (
                "context" in invocation
                or invocation["filters"] != config["observation_filters"]
                or job == "orb-tools/publish"
            ):
                raise ValueError("unexpected observation permissions or filters")
    normal = flows["test-deploy"]["jobs"]
    (publish,) = [
        row["orb-tools/publish"] for row in normal if "orb-tools/publish" in row
    ]
    required = set(publish["requires"])
    seen = set()
    for flow, definition in flows.items():
        for row in definition["jobs"]:
            ((job, args),) = row.items()
            if job not in ("ruff/lint", "ruff/format-check", "install-matrix"):
                continue
            name = args["name"]
            if name in seen:
                raise ValueError(f"duplicate consumer job: {name}")
            seen.add(name)
            if name in INSTALLS:
                route, version = INSTALLS[name]
                expected = {
                    "name": name,
                    "route": route,
                    "version": version,
                    "requires": ["orb-tools/pack"],
                }
                if route == "alt":
                    expected.update(image="cimg/python:3.13", resource_class="medium")
                expected_flow, expected_job = "test-deploy", "install-matrix"
            else:
                case = CASES[name]
                expected = dict(name=name, **case.inputs)
                expected["pre-steps"] = [{"start-job-probe": {"probe": name}}]
                expected["post-steps"] = ["finish-job-probe"]
                expected_flow, expected_job = case.workflow, case.job
            ordinary = expected_flow == "test-deploy"
            expected["filters"] = config[
                "filters" if ordinary else "observation_filters"
            ]
            if (flow, job, args, name in required) != (
                expected_flow,
                expected_job,
                expected,
                ordinary,
            ):
                raise ValueError(f"unexpected consumer invocation: {name}")
    if seen != set(CASES) | set(INSTALLS):
        raise ValueError("consumer matrix incomplete")


if __name__ == "__main__":
    import yaml

    check_config(yaml.safe_load(Path(".circleci/test-deploy.yml").read_text()))
    print(f"Verified {len(INSTALLS)} installs and {len(CASES)} job invocations.")
