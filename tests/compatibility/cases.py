"""The existing-command contract in design §§8–11 and 13.3."""

import runpy
from dataclasses import dataclass
from pathlib import Path

VERSIONS = ("0.16.2", "0.17.6")
CLEAN = "tests/clean/compliant.py"
F401 = "tests/violations/unused_import.py"
SPACING = "tests/unformatted/spacing.py"
NARROW = "tests/line-length/formatted_at_40.py"
BAD_CONFIG = "/tmp/ruff-compat/invalid.toml"
CONFIGS = {
    BAD_CONFIG: 'line-length = "broken"\n',
    "/tmp/ruff-compat/fix.toml": "fix = true\n",
    "/tmp/ruff-compat/fix-only.toml": "fix-only = true\n",
}
ARGUMENTS = Path(__file__).resolve().parents[1] / "arguments"


@dataclass(frozen=True)
class Case:
    command: str
    parameters: dict
    code: int

    @property
    def step(self):
        return f"Execute ruff {self.command}"

    @property
    def target(self):
        return self.parameters["targets"]

    @property
    def refused(self):
        return self.parameters.get("extra_args") == "@name"

    def argv(self):
        if self.refused:
            return []
        flags = []
        if self.command == "format":
            flags.append("--" + self.parameters["mode"])
        if "config_file" in self.parameters:
            flags.extend(["--config", self.parameters["config_file"]])
        if self.command == "check":
            flags.extend(["--no-fix", "--no-fix-only"])
        if self.parameters.get("exit_zero"):
            flags.append("--exit-zero")
        return [self.command, *flags, "--", self.target]


def observation_cases():
    def check(target, code, **options):
        return Case("check", {"targets": target, "fix": "never", **options}, code)

    cases = {
        "lint-reject": check(F401, 1, extra_args="@name"),
        "lint-clean": check(CLEAN, 0),
        "lint-f401": check(F401, 1),
        "lint-invalid": check(F401, 2, config_file=BAD_CONFIG),
        "lint-clean-zero": check(CLEAN, 0, exit_zero=True),
        "lint-f401-zero": check(F401, 0, exit_zero=True),
        "lint-invalid-zero": check(F401, 2, exit_zero=True, config_file=BAD_CONFIG),
        "lint-ignored": check(F401, 0, config_file="tests/jobs/ignore-f401.toml"),
        "lint-fix": check(F401, 1, config_file="/tmp/ruff-compat/fix.toml"),
        "lint-fix-only": check(F401, 1, config_file="/tmp/ruff-compat/fix-only.toml"),
    }
    for mode in ("check", "diff"):
        for name, target, code, options in [
            ("reject", SPACING, 1, {"extra_args": "@name"}),
            ("clean", CLEAN, 0, {}),
            ("spacing", SPACING, 1, {}),
            ("invalid", SPACING, 2, {"config_file": BAD_CONFIG}),
            ("wide", NARROW, 1, {}),
            ("narrow", NARROW, 0, {"config_file": "tests/jobs/format-40.toml"}),
        ]:
            params = {"mode": mode, "targets": target, **options}
            cases[f"format-{mode}-{name}"] = Case("format", params, code)
    return cases


CASES = observation_cases()


def parameter_suite(command):
    """Use the same named inputs, option pairs and packed renderer as v1.0.0."""
    return runpy.run_path(str(ARGUMENTS / f"{command}-parameters.py"))


def public_cases(command):
    """One successful native step per named public value, with real Ruff."""
    suite = parameter_suite(command)
    for row in suite["ARGUMENT_CASES"]:
        name = row["name"]
        # Keep deliberately invalid strings, artificial paths and order probes
        # in the original argument tests. Use real files here.
        if name in {
            "values-not-evaluated",
            "config-order-and-extra-args",
            "config_overrides=blank",
            "targets",
            "defaults",
        }:
            continue
        params = {**row["parameters"], "targets": CLEAN}
        options = row["options"]
        if name == "config_file":
            params["config_file"] = "tests/jobs/ignore-f401.toml"
            options = suite["expect"]("--config", params["config_file"])
        if name == "extra_args":
            params["extra_args"] = "--no-cache"
            options = suite["expect"]("--no-cache")
        if name == "extend_selected_rules":
            params["extend_selected_rules"] = "F401,I"
            options = suite["expect"]("--extend-select", "F401,I")
        if name == "config_overrides" and command == "format":
            # Preserve the fixture's double quotes in check mode.
            params["config_overrides"] = (
                'format.quote-style = "double"\nline-length = 100'
            )
            options = suite["expect"](
                "--config",
                'format.quote-style = "double"',
                "--config",
                "line-length = 100",
            )
        yield name, params, [command, *options, "--", CLEAN]
    yield (
        "targets",
        {"targets": f"{CLEAN} tests/clean"},
        [command, *suite["expect"](), "--", CLEAN, "tests/clean"],
    )
