"""Compare the candidate's packed Bash with the installed binary (design §9)."""

import errno
import json
import os
import pty
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from cases import CLEAN, F401, SPACING, VERSIONS, parameter_suite
from record import PACK, RESULTS, digest, identity, require, save

SGR = re.compile(r"\x1b\[[\d;]*m")
COLORS = ("NO_COLOR", "FORCE_COLOR", "CLICOLOR_FORCE", "CLICOLOR")
# For auto: T = terminal only, Y = both, N = neither. Columns follow VERSIONS.
AUTO = [
    ((None, None, None, None), "TT"),
    ((None, None, None, "1"), "TT"),
    ((None, None, None, ""), "TT"),
    (("1", None, None, None), "NN"),
    (("0", None, None, None), "NN"),
    (("", None, None, None), "NT"),
    ((None, "1", None, None), "YY"),
    ((None, "0", None, None), "YY"),
    ((None, "", None, None), "NT"),
    ((None, None, "1", None), "YY"),
    ((None, None, "0", None), "TY"),
    ((None, None, "", None), "YT"),
    ((None, None, None, "0"), "NN"),
    (("1", "1", None, None), "YN"),
    (("1", None, "1", None), "YN"),
    (("0", None, "1", None), "YN"),
    (("0", "0", "0", "0"), "YN"),
    (("", "1", None, None), "YY"),
    ((None, "1", None, "0"), "YY"),
    ((None, None, "1", "0"), "YY"),
]


def execute(argv, cwd, env, terminal):
    if not terminal:
        p = subprocess.run(
            argv, cwd=cwd, env=env, capture_output=True, timeout=30, check=False
        )
        return p.returncode, p.stdout.decode(), p.stderr.decode()
    # Only small human diagnostics use a PTY. Keep stderr separate.
    master, slave = pty.openpty()
    with os.fdopen(master, "rb", buffering=0) as reader:
        with os.fdopen(slave, "wb") as writer:
            require(writer.isatty(), "not a terminal")
            p = subprocess.run(
                argv,
                cwd=cwd,
                env=env,
                stdout=writer,
                stderr=subprocess.PIPE,
                timeout=30,
                check=False,
            )
        output = bytearray()
        while True:
            try:
                chunk = reader.read(4096)
            except OSError as error:
                if error.errno != errno.EIO:
                    raise
                break
            if not chunk:
                break
            output.extend(chunk)
        return p.returncode, output.decode(), p.stderr.decode()


class Comparison:
    def __init__(self, cwd, command, version, pack):
        self.cwd = cwd
        self.command = command
        self.version = version
        self.orb = parameter_suite(command)["Command"](pack)
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(cwd),
            "LANG": "C.UTF-8",
            "TERM": "xterm-256color",
        }
        self.rows = []
        for path in (CLEAN, F401, SPACING):
            (cwd / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, cwd / path)
        require(
            subprocess.check_output(
                ["ruff", "--version"], env=self.env, text=True
            ).strip()
            == f"ruff {version}",
            "wrong Ruff",
        )

    def help_values(self):
        help_text = subprocess.check_output(
            ["ruff", self.command, "--help"], env=self.env, text=True
        )
        result = {}
        for name in ("target_version", "output_format"):
            option = "--" + name.replace("_", "-")
            block = re.split(
                r"\n {2,6}-", help_text.split(f"\n      {option} <", 1)[1]
            )[0]
            values = re.search(r"\[possible values: ([^\]]*)\]", block)
            require(values, f"cannot read {option} from --help")
            upstream = {v.strip() for v in values[1].split(",")}
            public = set(self.orb.parameters[name]["enum"]) - {"default"}
            require(public <= upstream, f"{option} not accepted: {public - upstream}")
            result[option] = {
                "public": sorted(public),
                "upstream_only": sorted(upstream - public),
            }
        return result

    def pair(self, label, target, params, flags, code, *, colors=None, terminal=False):
        params = {**params, "no_cache": True, "targets": target}
        require(not self.orb.validate(label, params), f"bad parameters: {params}")
        env = {**self.env, **(colors or {})}
        base = ["--no-fix", "--no-fix-only"] if self.command == "check" else []
        argv = ["ruff", self.command, *base, *flags, "--no-cache", "--", target]
        step = ["bash", "-eo", "pipefail", "-c", self.orb.script]
        before = (
            {p: p.read_bytes() for p in (self.cwd / target).rglob("*.py")}
            if (self.cwd / target).is_dir()
            else {self.cwd / target: (self.cwd / target).read_bytes()}
        )
        require(before and all(before.values()), f"empty input: {target}")
        report = self.cwd / "report.json"
        row = {
            "test": label,
            "parameters": params,
            "direct_argv": argv,
            "terminal": terminal,
            "environment": colors or {},
        }
        for key, args, variables in (
            ("direct", argv, env),
            ("orb", step, {**env, **self.orb.render(params)}),
        ):
            report.unlink(missing_ok=True)
            rc, stdout, stderr = execute(args, self.cwd, variables, terminal)
            if key == "orb":
                version, command, stdout = stdout.split("\n", 2)
                require(
                    version.strip() == f"ruff {self.version}"
                    and command.startswith("Command:"),
                    f"{label}: missing Orb preamble",
                )
                if params.get("color") == "auto":
                    require("--color" not in command, "auto must omit --color")
            require(
                rc == code,
                f"{label} {key}: expected {code}, got {rc}: {stderr}\n{stdout}",
            )
            require(
                all(p.read_bytes() == data for p, data in before.items()),
                f"{label}: {key} changed an input",
            )
            row[key] = {"exit": rc, "stdout": stdout, "stderr": stderr}
            if "output_file" in params:
                raw = report.read_bytes() if report.exists() else None
                row[key]["file"] = digest(raw) if raw is not None else None
                self.report(label, key, params, raw, code, stdout, stderr, before)
        if "output_file" not in params:
            require(
                row["direct"] == row["orb"], f"{label}: direct and Orb differ: {row}"
            )
        self.rows.append(row)
        return row["orb"]["stdout"]

    def report(self, label, key, params, raw, code, stdout, stderr, inputs):
        if code == 2:
            require(
                "TOML parse error" in stderr and "broken" in stderr,
                f"{label}: wrong error",
            )
            require(
                raw == (None if key == "direct" else b""), f"{label}: unexpected report"
            )
            return
        require(raw and b"\x1b" not in raw, f"{label}: missing or colored report")
        text = raw.decode("utf-8")
        data = json.loads(text)
        require(isinstance(data, list), f"{label}: not a diagnostic array")
        try:
            json.loads(text.rstrip()[:-1])
        except json.JSONDecodeError:
            pass
        else:
            raise ValueError("truncated report parsed")
        expected = (
            []
            if params["targets"] == CLEAN
            else sorted(
                (str(p), "F401", 3 if p.name == "unused_import.py" else 1, 8)
                for p in inputs
            )
        )
        observed = sorted(
            (
                item["filename"],
                item["code"],
                item["location"]["row"],
                item["location"]["column"],
            )
            for item in data
        )
        require(
            observed == expected and (expected or raw == b"[]"),
            f"{label}: incorrect JSON",
        )
        if key == "orb":
            expected_output = (
                "Report written to report.json:\n" + text if params["tee"] else ""
            )
            require(
                stdout == expected_output, f"{label}: tee did not follow its parameter"
            )
        (self.cwd / f"{label}-{key}.json").write_bytes(raw)

    def color(self):
        if self.command == "check":
            target, params = (
                F401,
                {"selected_rules": "F401", "output_format": "concise"},
            )
            flags, signal = ["--select", "F401", "--output-format", "concise"], "F401"
        else:
            target, params = SPACING, {"mode": "diff"}
            flags, signal = ["--diff"], "VALUES = [1, 2, 3]"
        for values, expectations in AUTO:
            env = {k: v for k, v in zip(COLORS, values) if v is not None}
            for terminal in (False, True):
                for mode in ("auto", "always", "never"):
                    policy = expectations[VERSIONS.index(self.version)]
                    wanted = mode == "always" or (
                        mode == "auto"
                        and (policy == "Y" or (policy == "T" and terminal))
                    )
                    extra = [] if mode == "auto" else ["--color", mode]
                    stdout = self.pair(
                        "color",
                        target,
                        {**params, "color": mode},
                        [*flags, *extra],
                        1,
                        colors=env,
                        terminal=terminal,
                    )
                    require(
                        signal in SGR.sub("", stdout)
                        and bool(SGR.search(stdout)) == wanted,
                        f"{mode}, tty={terminal}, {env}: {stdout!r}",
                    )
                    self.rows[-1]["sgr"] = wanted
                    if mode == "auto":
                        args = self.rows[-1]["direct_argv"]
                        explicit = execute(
                            [*args[:2], "--color", "auto", *args[2:]],
                            self.cwd,
                            {**self.env, **env},
                            terminal,
                        )
                        require(
                            explicit == (1, stdout, self.rows[-1]["direct"]["stderr"]),
                            "explicit auto differs from omitted color",
                        )

    def lint(self):
        old = self.version == VERSIONS[0]
        settings = self.pair(
            "settings", CLEAN, {"extra_args": "--show-settings"}, ["--show-settings"], 0
        )
        for setting in (
            "formatter.unresolved_target_version",
            "analyze.target_version",
        ):
            require(f"{setting} = {'3.10' if old else '3.11'}" in settings, setting)
        for name, source, expected in (
            (
                "datetime",
                "import datetime\n\nSTAMP = datetime.datetime.now()\n",
                ["DTZ005"] if old else [],
            ),
            ("star", "def demo():\n    from math import *\n", [] if old else ["F406"]),
        ):
            path = f"{name}_example.py"
            (self.cwd / path).write_text(source)
            text = self.pair(
                name,
                path,
                {"output_format": "json"},
                ["--output-format", "json"],
                int(bool(expected)),
            )
            require([d["code"] for d in json.loads(text)] == expected, name)
        (self.cwd / "unused.py").write_text("def demo():\n    unused = 3\n")
        text = self.pair(
            "unsafe",
            "unused.py",
            {"selected_rules": "F841", "output_format": "full"},
            ["--select", "F841", "--output-format", "full"],
            1,
        )
        require(
            "F841" in text
            and ("+     pass" in text) != old
            and ("This is an unsafe fix" in text) != old,
            "F841 output differs",
        )
        xml = self.pair(
            "junit", F401, {"output_format": "junit"}, ["--output-format", "junit"], 1
        )
        root = ET.fromstring(xml)
        child = root.find("testsuite")
        require(
            root.get("failures") == "1"
            and root.get("tests") == "1"
            and child.find("testcase").get("name") == "org.ruff.F401",
            "wrong JUnit failure",
        )
        require(
            child.get("disabled") == "0"
            if old
            else root.get("skipped") == child.get("skipped") == "0",
            "JUnit schema mismatch",
        )
        (self.cwd / "many").mkdir()
        for i in range(64):
            (self.cwd / f"many/n{i:02}.py").write_text("import os\n")
        (self.cwd / "bad.toml").write_text('line-length = "broken"\n')
        for zero in (False, True):
            for label, target, code in (
                ("clean", CLEAN, 0),
                ("one", F401, int(not zero)),
                ("many", "many", int(not zero)),
                ("invalid", F401, 2),
            ):
                params = {
                    "selected_rules": "F401",
                    "output_file": "report.json",
                    "output_format": "json",
                    "exit_zero": zero,
                    "color": "always",
                    "tee": False,
                }
                flags = [
                    "--select",
                    "F401",
                    "--output-format",
                    "json",
                    "--output-file",
                    "report.json",
                    "--color",
                    "always",
                ]
                if zero:
                    flags.append("--exit-zero")
                if code == 2:
                    params["config_file"] = "bad.toml"
                    flags.extend(["--config", "bad.toml"])
                self.pair(f"{label}-zero-{zero}", target, params, flags, code)
                if label == "one":
                    self.pair(
                        f"tee-zero-{zero}", target, {**params, "tee": True}, flags, code
                    )

    def formatting(self):
        text = self.pair("spacing", SPACING, {"mode": "diff"}, ["--diff"], 1)
        require("+VALUES = [1, 2, 3]" in text, "spacing diff missing")
        (self.cwd / "nested.py").write_text(
            """result = f'{count:{style["width"]}}'\n"""
        )
        text = self.pair(
            "nested",
            "nested.py",
            {"mode": "diff", "isolated": True, "target_version": "py310"},
            ["--diff", "--isolated", "--target-version", "py310"],
            1,
        )
        key = '"width"' if self.version == VERSIONS[0] else "'width'"
        require(
            '+result = f"{count:{style[' + key + ']}}"' in text,
            "nested quote difference missing",
        )


def compare(command, version, pack, destination):
    with tempfile.TemporaryDirectory() as directory:
        test = Comparison(Path(directory), command, version, pack)
        options = test.help_values()
        test.color()
        test.lint() if command == "check" else test.formatting()
        for path in test.cwd.glob("*-*.json"):
            shutil.copyfile(path, destination / path.name)
        print(f"{version} {command}: {len(test.rows)} paired comparisons passed")
        return {"options": options, "comparisons": test.rows}


if __name__ == "__main__":
    meta = identity()
    require(digest(PACK.read_bytes()) == meta["pack"], "wrong comparison pack")
    RESULTS.mkdir(parents=True, exist_ok=True)
    result = compare(meta["command"], meta["version"], PACK, RESULTS)
    save(RESULTS / "differences.json", {**meta, **result})
