"""Check the native steps against the contract independently of their results."""

import hashlib
import json
import sys
from pathlib import Path

import yaml
from cases import CASES, VERSIONS, parameter_suite, public_cases
from record import require

# sha256(json.dumps(usage, sort_keys=True).encode()) at the peeled v1.0.0 tag
# 7e463b2dbb15d79220135b4c97eb354c8bd457a2. No tag fetch in shallow checkouts.
EXAMPLES = {
    "minimal": "fdf71b4e49ffa16358838a9872aa7628dc39e3ae115020b863041ba3992a5ad3",
    "check": "16ad2b8442eab4d3c1bfcd29b6508678425904dc068cba0f88b5fe31cc3339fb",
    "format": "1da5f094792fad930b9d522896fbac7551cd98eb94044ec6f2638c5ccdc8a5fd",
    "overrides": "e9674f1bd80979704f512e6a75949a785c95a76218ea019691b5492611bf8183",
    "report": "07e6e091fdb78bed5ed8bb0432138f08525afe135cfd4bc59fcf5e5902a978ab",
    "migration": "dd0f99360ae3d323d6a1056d671a3ba5dafcd454fab5ddf6245817d62d478e4a",
}


def usage(name, job):
    original = {
        "version": 2.1,
        "orbs": {"ruff": "orbss/ruff@1.0.0"},
        "jobs": {"execute-ruff": job},
        "workflows": {"use-my-orb": {"jobs": ["execute-ruff"]}},
    }
    fingerprint = hashlib.sha256(
        json.dumps(original, sort_keys=True).encode()
    ).hexdigest()
    require(fingerprint == EXAMPLES[name], f"v1.0.0 example changed: {name}")
    return original


def public(pack, command, steps):
    suite = parameter_suite(command)["Command"](pack)
    rows = list(public_cases(command))
    names = [name for name, _, _ in rows]
    require(len(set(names)) == len(names), f"{command}: duplicate input row")
    expected = [{f"ruff/{command}": params} for _, params, _ in rows]
    actual = [s for s in steps if isinstance(s, dict) and f"ruff/{command}" in s]
    require(actual == expected, f"missing, reordered or changed native {command} calls")
    for name, params, _ in rows:
        problems = suite.validate(name, params)
        require(not problems, problems)
    for key, spec in suite.parameters.items():
        values = {params[key] for _, params, _ in rows if key in params}
        require(values - {spec.get("default")}, f"{key}: no non-default test")
        if "enum" in spec:
            require(values == set(spec["enum"]), f"{key}: incomplete enum coverage")
            for value in values:
                require(
                    f"{key}={value}" in names, f"{key}={value} has no dedicated step"
                )
    counts = (
        len(suite.parameters),
        sum(len(s.get("enum", [])) for s in suite.parameters.values()),
    )
    require(
        counts == {"check": (35, 46), "format": (20, 42)}[command],
        f"{command} public surface changed: {counts}",
    )
    print(
        f"{command}: {len(rows)} steps, {counts[0]} parameters, {counts[1]} enum values"
    )


def verify(config, pack):
    jobs = config["jobs"]
    workflows = config["workflows"]
    normal = workflows["test-deploy"]["jobs"]
    (publish,) = [
        job["orb-tools/publish"] for job in normal if "orb-tools/publish" in job
    ]
    for name in EXAMPLES:
        key = f"example-{name}"
        usage(name, jobs[key])
        (invocation,) = [item[key] for item in normal if key in item]
        require(
            key in publish["requires"] and invocation["filters"] == config["filters"],
            f"missing regression: {key}",
        )
    for command in ("check", "format"):
        key = f"compatibility-{command}"
        public(pack, command, jobs[key]["steps"])
        invocations = [item[key] for item in normal if key in item]
        require(
            [i["version"] for i in invocations] == list(VERSIONS), f"versions of {key}"
        )
        for invocation in invocations:
            require(
                invocation["name"] in publish["requires"]
                and invocation["filters"] == config["filters"],
                f"missing regression: {invocation}",
            )
    observation = workflows["command-observation"]["jobs"]
    for entry in observation:
        (params,) = entry.values()
        require(
            params["filters"] == config["observation_filters"]
            and "context" not in params,
            "observation scope",
        )
    (job,) = [
        item["observe-command"] for item in observation if "observe-command" in item
    ]
    matrix = job["matrix"]["parameters"]
    require(
        matrix == {"version": list(VERSIONS), "case_name": list(CASES)},
        "incomplete H2 matrix",
    )
    steps = jobs["observe-command"]["steps"]
    branches = [s["when"] for s in steps if "when" in s]
    expected = []
    for name, case in CASES.items():
        expected.append(
            {
                "condition": {"equal": [name, "<< parameters.case_name >>"]},
                "steps": [{f"ruff/{case.command}": case.parameters}],
            }
        )
    require(branches == expected, "native probes differ from the H2 cases")
    require(
        steps[-2]["run"]["when"] == "always" and "store_artifacts" in steps[-1],
        "failure records must survive",
    )
    print(
        f"{len(EXAMPLES)} frozen examples and {len(CASES) * len(VERSIONS)} native observations"
    )


if __name__ == "__main__":
    verify(
        yaml.safe_load(Path(".circleci/test-deploy.yml").read_text()), Path(sys.argv[1])
    )
