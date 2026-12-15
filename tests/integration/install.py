"""Measure the six install jobs. Only non-secret observations leave the job."""

import hashlib
import importlib.metadata
import json
import os
import platform
import runpy
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
WORK = Path("/tmp/ruff-install-test")
CALLER = WORK / "caller"
ENVIRONMENT = TESTS / "environment/record.py"
VERSIONS = ("0.16.2", "0.17.6")
CLEAN = Path("tests/clean/compliant.py")

sys.path.insert(0, str(TESTS / "compatibility"))
from record import digest, packed


def require(value, message):
    if not value:
        raise ValueError(message)


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def save(name, value):
    (WORK / name).write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def read(name):
    return json.loads((WORK / name).read_bytes())


def opposite(version):
    return VERSIONS[1 - VERSIONS.index(version)]


def prepare(route, version):
    import yaml

    WORK.mkdir(mode=0o700)
    pack = Path("/tmp/packed-orb.yml").read_bytes()
    require(pack == packed(), "selected pack differs from the workspace")
    if route != "direct":
        # Keep the candidate's exact install script for the conflicting request.
        install = yaml.safe_load(pack)["commands"]["install"]["steps"][0]["run"]
        save("installer.json", install)
        subprocess.run([sys.executable, "-m", "venv", CALLER], check=True)
        subprocess.run(
            [
                CALLER / "bin/python",
                "-m",
                "pip",
                "install",
                "--only-binary=:all:",
                "--no-deps",
                "--quiet",
                "ruff==" + opposite(version),
            ],
            check=True,
        )
    with open(os.environ["BASH_ENV"], "a") as startup:
        startup.write("\nexport INSTALL_SENTINEL=preserved\n")
        if route != "direct":
            # Nested Bash processes must not reactivate ahead of the public bin.
            startup.write(
                f"if [[ ${{VIRTUAL_ENV-}} != {CALLER} ]]; then source {CALLER}/bin/activate; fi\n"
            )


def binary(executable):
    path = Path(executable).resolve(strict=True)
    info = path.stat()
    return dict(
        path=str(path),
        device=info.st_dev,
        inode=info.st_ino,
        version=output(path, "--version"),
        **digest(path.read_bytes()),
    )


def caller(shell_path, isolated):
    require(os.environ.get("INSTALL_SENTINEL") == "preserved", "lost BASH_ENV")
    data = runpy.run_path(str(TESTS / "install/environment.py"))["snapshot"](shell_path)
    data["path"] = digest(os.pathsep.join(data["path"]).encode())
    data["input"] = digest(CLEAN.read_bytes())
    if isolated:
        require(Path(sys.prefix) == CALLER, "caller venv is not active")
        data["caller_ruff"] = binary(CALLER / "bin/ruff")
        data["packages"] = sorted(
            [d.name, d.version] for d in importlib.metadata.distributions()
        )
    return data


def check_route(root, isolated):
    require(bool(root) == isolated, "unexpected install route")


def selected(shell_path, isolated, version):
    root = os.environ.get("ORBSS_RUFF_ROOT")
    check_route(root, isolated)
    selected_path = shutil.which("ruff", path=shell_path)
    require(selected_path, "no Ruff on the shell PATH")
    if isolated:
        target = Path(root) / "venv/bin/ruff"
        require(Path(selected_path).resolve() == target, "wrong private executable")
    else:
        target = Path(sysconfig.get_path("scripts")) / "ruff"
        # The default cimg/python image resolves the pyenv shim first.
        if Path(selected_path).parent.name == "shims":
            selected_path = output("pyenv", "which", "ruff")
        require(target.samefile(selected_path), "Ruff outside caller's Python")
    result = binary(target)
    require(result["version"] == "ruff " + version, "wrong Ruff version")
    return result


def check_controls(route, version, shell_path):
    controls = {}
    if route == "direct":
        # The actual direct install is a control with the isolated route missing.
        try:
            check_route(os.environ.get("ORBSS_RUFF_ROOT"), True)
        except ValueError:
            controls["missing_isolation"] = "rejected"
        else:
            raise ValueError("direct install passed the isolated route check")
    else:
        install = read("installer.json")
        request = opposite(version)
        env = dict(
            os.environ,
            PATH=shell_path,
            PARAM_USE_VENV="true",
            PARAM_VERSION=request,
            ORBSS_RUFF_DRIVER=install["environment"]["ORBSS_RUFF_DRIVER"],
        )
        result = subprocess.run(
            ["bash", "-eo", "pipefail", "-c", install["command"]],
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        require(
            result.returncode == 2
            and f"requested {request}; this job already installed {version}"
            in result.stderr,
            "another version was not rejected",
        )
        controls["conflicting_reinstall"] = result.returncode

        # The handoff verifier must reject even a same-version shadow without
        # launching it. Only the subprocess gets this temporary PATH.
        shadow = WORK / "ruff"
        shadow.write_text(f"#!/bin/bash\ntouch {WORK}/called\necho 'ruff {version}'\n")
        shadow.chmod(0o700)
        for name in ("check", "format"):
            result = subprocess.run(
                ["bash", "-c", f'export PATH="{WORK}:$PATH"; orbss_ruff_verify {name}'],
                env=dict(os.environ, PATH=shell_path),
                text=True,
                capture_output=True,
                check=False,
            )
            require(
                result.returncode == 2
                and "version=not run" in result.stderr
                and not (WORK / "called").exists(),
                "shadow Ruff not rejected",
            )
            controls["shadow_" + name] = result.returncode
    if route != "alt" and version == VERSIONS[0]:
        # This job really omitted version. The 0.17.6 check must fail.
        result = subprocess.run(
            [
                sys.executable,
                ENVIRONMENT,
                "--ruff-version",
                VERSIONS[1],
                WORK / "control",
            ],
            env=dict(os.environ, PATH=shell_path),
            text=True,
            capture_output=True,
            check=False,
        )
        require(
            result.returncode == 1
            and "FAIL: expected 'ruff 0.17.6'" in result.stdout
            and "printed 'ruff 0.16.2'" in result.stdout,
            "omitted version was not detected",
        )
        controls["missing_version"] = result.returncode
    return controls


def verify(record):
    """Validate observations again after downloading them from CircleCI."""
    try:
        verify_install(record)
    except (AttributeError, KeyError, TypeError) as exc:
        raise ValueError("incomplete install evidence") from exc


def verify_install(record):
    version, route = record["version"], record["route"]
    require(
        version in VERSIONS and route in ("direct", "isolated", "alt"), "unknown case"
    )
    minor, resource = ("3.13", "medium") if route == "alt" else ("3.14", "small")
    require(
        record["python"].startswith(minor + ".")
        and record["image"] == "cimg/python:" + minor
        and record["resource_class"] == resource,
        "wrong execution environment",
    )
    require(
        record["architecture"] == "x86_64"
        and record["uid"] > 0
        and record["limits"]["cpu_limit"] > 0,
        "unexpected runner",
    )
    before, after = record["before"], record["after"]
    actual = record["binary"]
    require(
        actual["version"] == "ruff " + version
        and actual["bytes"] > 0
        and len(actual["sha256"]) == 64
        and actual["inode"] > 0
        and actual["device"] >= 0,
        "wrong Ruff",
    )
    require(
        before["input"] == digest(CLEAN.read_bytes()) and before["input"]["bytes"],
        "wrong fixture",
    )
    require(
        set(before["command_paths"])
        == {
            "python",
            "python3",
            "pip",
            "pip3",
            "bash",
            "git",
            "python" + minor,
            "pip" + minor,
        }
        and before["sys_executable"]
        and before["prefix"]
        and before["base_prefix"]
        and before["site_packages"]
        and before["pip"].startswith("pip ")
        and before["path"]["bytes"] > 0,
        "incomplete caller snapshot",
    )
    if route == "direct":
        expected = {"missing_isolation": "rejected"}
        require(
            after == dict(before, original_ruff_package=version)
            and actual["path"] == before["prefix"] + "/bin/ruff",
            "caller changed unexpectedly",
        )
    else:
        expected = {"conflicting_reinstall": 2, "shadow_check": 2, "shadow_format": 2}
        key = hashlib.sha256(record["job"].encode()).hexdigest()
        private = f"/tmp/orbss-ruff-{record['uid']}-{key}/venv"
        require(before == after, "caller or input changed")
        require(
            before["virtual_env"] == str(CALLER)
            and before["original_ruff_package"] == opposite(version)
            and before["caller_ruff"]["version"] == "ruff " + opposite(version)
            and before["caller_ruff"]["sha256"] != actual["sha256"]
            and ["ruff", opposite(version)] in before["packages"]
            and before["prefix"] == str(CALLER)
            and before["caller_ruff"]["path"] == str(CALLER / "bin/ruff"),
            "no conflicting Ruff",
        )
        require(
            actual["path"] == private + "/bin/ruff"
            and f" from {private}/" in record["private_pip"]
            and record["reused"] == actual,
            "missing isolated pip or changed Ruff",
        )
    if route != "alt" and version == VERSIONS[0]:
        expected["missing_version"] = 1
    require(record["controls"] == expected, "missing or unexpected negative control")


def main(stage, shell_path=None):
    route, version = os.environ["INSTALL_ROUTE"], os.environ["INSTALL_VERSION"]
    isolated = route != "direct"
    if stage == "prepare":
        prepare(route, version)
        return
    startup = Path(os.environ["BASH_ENV"]).read_bytes()
    if stage == "before":
        require("ORBSS_RUFF_ROOT" not in os.environ, "isolation already enabled")
        if isolated:
            require(
                shutil.which("ruff", path=shell_path) == str(CALLER / "bin/ruff"),
                "expected caller's Ruff",
            )
        save("prior.json", digest(startup))
        save("before.json", caller(shell_path, isolated))
        return
    before, prior = read("before.json"), read("prior.json")
    require(digest(startup[: prior["bytes"]]) == prior, "BASH_ENV prefix changed")
    require((len(startup) > prior["bytes"]) == isolated, "wrong BASH_ENV handoff")
    executable = selected(shell_path, isolated, version)
    if stage == "installed":
        if isolated:
            require(caller(shell_path, True) == before, "install changed caller")
        save("installed.json", {"binary": executable, "startup": digest(startup)})
        return
    require(stage == "finish", "unknown stage")
    installed = read("installed.json")
    require(installed["startup"] == digest(startup), "duplicate handoff")
    controls = check_controls(route, version, shell_path)
    require(
        Path(os.environ["BASH_ENV"]).read_bytes() == startup, "control changed BASH_ENV"
    )
    require(
        selected(shell_path, isolated, version) == installed["binary"] == executable,
        "selected Ruff changed",
    )
    revision = output("git", "rev-parse", "HEAD")
    require(revision == os.environ["CIRCLE_SHA1"], "wrong checkout")
    env = json.loads(
        (Path("/tmp/environment") / (os.environ["CIRCLE_JOB"] + ".json")).read_bytes()
    )
    record = {
        "revision": revision,
        "workflow": os.environ["CIRCLE_WORKFLOW_ID"],
        "job": os.environ["CIRCLE_WORKFLOW_JOB_ID"],
        "number": int(os.environ["CIRCLE_BUILD_NUM"]),
        "node": int(os.environ["CIRCLE_NODE_INDEX"]),
        "route": route,
        "version": version,
        "pack": digest(packed()),
        "before": before,
        "after": caller(shell_path, isolated),
        "binary": executable,
        "controls": controls,
        "python": platform.python_version(),
        "uid": os.getuid(),
        "architecture": platform.machine(),
        "limits": env["limits"],
        "image": os.environ["INSTALL_IMAGE"],
        "resource_class": os.environ["INSTALL_CLASS"],
    }
    if isolated:
        record["reused"] = installed["binary"]
        record["private_pip"] = output(
            Path(executable["path"]).with_name("python"),
            "-I",
            "-B",
            "-m",
            "pip",
            "--version",
        )
    verify(record)
    save("install.json", record)
    print(f"{route} {version}: {executable['path']}, controls={controls}")


if __name__ == "__main__":
    main(*sys.argv[1:])
