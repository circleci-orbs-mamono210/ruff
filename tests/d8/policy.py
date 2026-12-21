"""Pin the publication boundary independently of workflow job lists."""

from pathlib import Path

import yaml
from provenance import INLINE, ORB_LINT, PACK, PUBLISH, SETUP, TEST, require

REQUIRED = frozenset(
    [
        "orb-tools/pack",
        "packed-command-tests",
        "check-parameter-tests",
        "command-tests",
        "executor-comparison",
        "executor-image-test",
        "format-check-explicit-config",
        "format-parameter-tests",
        "format-tests",
        "install-tests",
        "lint-explicit-config",
        "parameter-tests",
        "resource-class-test",
        "example-minimal",
        "example-check",
        "example-format",
        "example-overrides",
        "example-report",
        "example-migration",
        "compat-check-0162",
        "compat-check-0176",
        "compat-format-0162",
        "compat-format-0176",
        "install-direct-0162",
        "install-direct-0176",
        "install-isolated-0162",
        "install-isolated-0176",
        "install-alt-0162",
        "install-alt-0176",
        "lint-explicit-config-0162",
        "format-check-explicit-config-0162",
    ]
)
TAG = "v1.1.0"
ORB = "orbss/ruff"
TOOLS = "circleci/orb-tools@12.5.0"
BRANCHES = {"ignore": r"/^ci-evidence\/ruff-110\/[0-9a-f]{40}$/"}
LINT_CALL = "orb-lint/lint"
TAG_FILTER = {
    "branches": {"ignore": "/.*/"},
    "tags": {"only": r"/^v[0-9]+\.[0-9]+\.[0-9]+$/"},
}


def configs():
    return tuple(
        yaml.safe_load(Path(".circleci", name).read_text(encoding="utf-8"))
        for name in ("config.yml", "test-deploy.yml")
    )


def values(tree, key):
    if isinstance(tree, dict):
        if key in tree:
            yield tree[key]
        tree = list(tree.values())
    if isinstance(tree, list):
        for child in tree:
            yield from values(child, key)


def capture(kind, flow):
    return (
        f"bash tests/d8/source.sh {kind} {flow} << pipeline.number >> << pipeline.id >>"
    )


def check_setup(setup):
    """Bind each runtime name to its invocation, filters and dependencies."""
    workflows = setup["workflows"]
    require(
        set(workflows) == {"lint-pack"} and set(workflows["lint-pack"]) == {"jobs"},
        "unexpected setup workflow or conditions",
    )
    jobs = workflows["lint-pack"]["jobs"]
    require(
        all(isinstance(row, dict) and len(row) == 1 for row in jobs)
        and len(jobs) == len(SETUP) + 1
        and set().union(*jobs) == SETUP | {LINT_CALL},
        "wrong setup jobs",
    )
    calls = {key: params for row in jobs for key, params in row.items()}
    require(
        calls[LINT_CALL]
        == {
            "name": ORB_LINT,
            "filters": {"branches": BRANCHES, "tags": {"ignore": "/.*/"}},
        },
        "expected one independent branch-only orb-lint job",
    )
    original_filters = {"branches": BRANCHES, "tags": {"only": "/.*/"}}
    for name in SETUP:
        params = calls[name]
        require(
            isinstance(params, dict)
            and "name" not in params
            and params.get("filters") == original_filters
            and (name == INLINE or "requires" not in params),
            f"{name}: unexpected name, filters or dependencies",
        )
    deps = calls[INLINE].get("requires")
    require(
        isinstance(deps, list)
        and len(deps) == len(SETUP) - 1
        and all(isinstance(name, str) for name in deps)
        and set(deps) == SETUP - {INLINE},
        "wrong continue dependencies",
    )
    return calls[INLINE]


def check(setup, deploy):
    require(
        setup["setup"] is True
        and setup["orbs"]
        == {
            ORB_LINT: "orbss/orb-lint@0.3.0",
            "orb-tools": TOOLS,
            "shellcheck": "circleci/shellcheck@3.1",
        }
        and deploy["orbs"] == {"orb-tools": TOOLS, "ruff": {}},
        "expected pinned setup orbs and inline Ruff",
    )
    both = [setup, deploy]
    require(list(values(both, "context")) == ["CIRCLECI_ORBS"], "unexpected context")
    require(
        not list(values(both, "orb-tools/publish-dev"))
        and list(values(both, "persist_to_workspace"))
        == [
            {"root": "/tmp", "paths": [f"environment/{job}.json"]}
            for job in ("command-tests", "executor-image-test", "resource-class-test")
        ],
        "unexpected workspace writer or development publish",
    )
    inline = check_setup(setup)
    require(
        inline["orb_name"] == "ruff"
        and inline["checkout"] is False
        and inline["attach_workspace"] is False
        and inline["pre-steps"][:2]
        == ["checkout", {"attach_workspace": {"at": "dist"}}]
        and inline["pre-steps"][2]["run"]["command"] == capture("inline", "lint-pack")
        and all(set(s) == {"store_artifacts"} for s in inline["pre-steps"][3:]),
        "injection input can change after measurement",
    )
    packs = list(values(both, PACK))
    require(len(packs) == 3, "unexpected archive producer")
    for pack, flow in zip(
        packs, ("lint-pack", "test-deploy", "command-observation"), strict=True
    ):
        step, store = pack["post-steps"]
        require(
            set(pack) == {"filters", "post-steps"}
            and step["run"]["command"] == capture("pack", flow)
            and store
            == {"store_artifacts": {"path": "/tmp/d8/pack", "destination": "d8/pack"}},
            "unexpected pack or post-steps",
        )
    attach, step, store = deploy["commands"]["capture-packed-orb"]["steps"]
    require(
        attach == {"attach_workspace": {"at": "dist"}}
        and step["run"]["command"] == capture("test", "auto")
        and store
        == {"store_artifacts": {"path": "/tmp/d8/test", "destination": "d8/test"}}
        and deploy["commands"]["locate-packed-orb"]["steps"][0] == "capture-packed-orb"
        and deploy["jobs"]["observe-command"]["steps"][2] == "capture-packed-orb",
        "unexpected test capture",
    )
    (publish,) = values(both, PUBLISH)
    require(
        publish
        == {
            "orb_name": ORB,
            "vcs_type": "<< pipeline.project.type >>",
            "pub_type": "production",
            "enable_pr_comment": False,
            "requires": publish["requires"],
            "context": "CIRCLECI_ORBS",
            "filters": TAG_FILTER,
        }
        and len(publish["requires"]) == len(REQUIRED)
        and set(publish["requires"]) == REQUIRED,
        "publish must depend on all normal jobs, with no overrides",
    )
    jobs = deploy["workflows"]["test-deploy"]["jobs"]
    names = []
    for row in jobs:
        ((job, params),) = row.items()
        if job != PUBLISH:
            names.append(params.get("name", job))
            require(params["filters"] == deploy["filters"], "wrong test filters")
    require(
        len(names) == len(REQUIRED) and set(names) == REQUIRED, "wrong mandatory jobs"
    )
    (gate,) = values(jobs, TEST)
    steps = deploy["jobs"][TEST]["steps"]
    require(
        gate
        == {"filters": deploy["filters"], "requires": [PACK, "lint-explicit-config"]}
        and steps[:2] == ["checkout", "locate-packed-orb"]
        and steps[-2]["run"]["command"] == "python -B tests/d8/gate.py"
        and steps[-1]["store_artifacts"]
        == {"path": "/tmp/d8/verdict", "destination": "d8"},
        "packed-command-tests must gate publication",
    )
