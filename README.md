# Ruff Orb

[![CircleCI Build Status](https://circleci.com/gh/circleci-orbs-mamono210/ruff.svg?style=shield)](https://circleci.com/gh/circleci-orbs-mamono210/ruff) [![CircleCI Orb Version](https://badges.circleci.com/orbs/orbss/ruff.svg)](https://circleci.com/orbs/registry/orb/orbss/ruff) [![GitHub License](https://img.shields.io/badge/license-MIT-lightgrey.svg)](https://github.com/circleci-orbs-mamono210/ruff/blob/main/LICENSE)

Run [Ruff](https://docs.astral.sh/ruff/) on CircleCI. Choose `ruff/lint` to find Python lint violations and `ruff/format-check` to flag files that need formatting. Each job checks out the project and installs Ruff in a private virtual environment. Both jobs leave source files unchanged.

For custom rules, diffs or a shared installation, [combine commands in your own job](#combine-commands-in-one-job).

## Orb Registry

The [CircleCI Orb Registry](https://circleci.com/developer/orbs/orb/orbss/ruff) lists published versions and their parameters. The examples below use `orbss/ruff@1.1.0`. Before publication, [try the packed Orb inline](#trying-an-example-before-it-is-published).

## Quick Start

Put this workflow in `.circleci/config.yml` to run both checks. With no dependency between the jobs, you get both results even when one fails.

```yaml
version: 2.1
orbs:
  ruff: orbss/ruff@1.1.0
workflows:
  verify:
    jobs:
      - ruff/lint:
          version: "0.17.6"
          save_json: true
      - ruff/format-check:
          version: "0.17.6"
```

Here `1.1.0` selects the Orb and `0.17.6` selects Ruff. Omit both job-level `version` settings to use Ruff **0.16.2**. Omit `save_json` to run lint once and read diagnostics in the log.

### Reusable lint job (v1.1.0)

For lint alone, use the following configuration. By default `ruff/lint` runs a single concise check. Violations fail the job with exit 1. Even if the project enables `fix` or `fix-only`, the job leaves the files unchanged.

```yaml
version: 2.1
orbs:
  ruff: orbss/ruff@1.1.0
workflows:
  verify:
    jobs:
      - ruff/lint
```

### Reusable format-check job (v1.1.0)

Use `ruff/format-check` alone to check formatting without running lint.

```yaml
version: 2.1
orbs:
  ruff: orbss/ruff@1.1.0
workflows:
  verify:
    jobs:
      - ruff/format-check
```

The formatter runs once in `check` mode. It returns 0 for formatted files, 1 when a file would change and 2 for an invalid Ruff configuration. If installation fails, the formatter never starts.

### Job parameters

Both jobs pass `no_cache: true`. They share the first five inputs. Only `ruff/lint` accepts `save_json`.

| Parameter | Default | Meaning |
| --- | --- | --- |
| `version` | `"0.16.2"` | Exact Ruff release in ASCII `X.Y.Z` form with no leading zeroes |
| `targets` | `"."` | Paths separated by spaces, tabs or newlines. Blank means the checkout. Paths and links below them must resolve inside the checkout. |
| `config_file` | `""` | Discover project settings or specify one readable configuration file. Its name can contain spaces. |
| `image` | `cimg/python:3.14` | Linux Docker image with Bash, Python, venv and ensurepip |
| `resource_class` | `small` | `small`, `medium`, `medium+` or `large` |
| `save_json` | `false` | Save the lint report under **Artifacts → ruff/ruff.json** |

### Reading a failed lint job

With `save_json: true` the first check uses `output_format: json`, `tee: false` and `exit_zero: true` to capture violations without printing JSON to the log. The job parses the entire array, logs its count, size and SHA-256, then registers the upload. A **second check** prints concise diagnostics and decides whether lint passes. The job verifies the sealed bytes again before transfer.

| What happened | How to read the result |
| --- | --- |
| Clean input | Both checks pass. The report is `[]`, a valid empty array. |
| Lint violations | The final check exits 1. Open **Artifacts → ruff/ruff.json** on the failed job after transfer. The test with one unused import produced one `F401` entry, and the 64-file test produced all 64 entries. |
| Installation, invalid configuration or report validation failed before registration | The job fails without a report. Read the first failing step. A zero-byte file is never a clean result. |
| The final check failed after the report was sealed | A valid report can still be available, even `[]`. It describes the first pass. Check the final step's status and log. |
| The sealed file changed or transfer failed | The job fails. A changed file fails verification before upload. Check the teardown and artifact steps even if lint passed. |

Leave `RUFF_OUTPUT_FILE` unset or empty. Saving JSON requires a fresh `/tmp/orbss-ruff-lint` outside the checkout. Cancellation or timeout can prevent delivery.

### Combine commands in one job

Use this pattern to share one installation across steps. CircleCI skips the ordinary format step if lint fails. Use the two independent jobs above when you need both results.

```yaml
version: 2.1
orbs:
  ruff: orbss/ruff@1.1.0
jobs:
  verify-python:
    executor: ruff/default
    steps:
      - checkout
      - ruff/install:
          use_venv: true
          version: "0.17.6"
      - ruff/check
      - ruff/format:
          mode: check
workflows:
  verify:
    jobs:
      - verify-python
```

For the original installation path, replace the install step with `- ruff/install`. This uses the executor's `python -m pip` and the default Ruff. See the [minimal command example](src/examples/minimal.yml), [installation requirements](#ruffinstall) and [custom report example](#saving-the-report-as-an-artifact).

## Pin the Version

`ruff/install`, `ruff/lint` and `ruff/format-check` all default to Ruff **0.16.2**. Set `version` explicitly to keep a particular release across Orb upgrades. The executor's Python runs the installer. The command input `target_version` selects the Python language version Ruff should assume for the code.

```yaml
- ruff/install:
    version: "0.17.6"
```

Only the original installation path accepts an empty `version` to request the latest release from pip. This is unreproducible and outside the tested versions. Both jobs and `use_venv: true` require a fixed version.

```yaml
- ruff/install:
    version: ""
```

### Verified Ruff versions

| Ruff | Coverage | Formatting in `mode: write` |
| --- | --- | --- |
| **0.16.2** (default) | Both install paths, both jobs, the four command checks below and the original regression suite, including the executor, settings precedence and six v1.0.0 examples | Rewriting a file returns 0 by default and 1 with `exit_non_zero_on_format: true`. |
| **0.17.6** (explicit) | Both install paths, both jobs, the same four command checks and version-specific expectations for diagnostics, formatting and reports | Tested for input acceptance on an already formatted file. Rewrites and their exit status, including `exit_non_zero_on_format`, are outside this version's guarantee. |

Both versions accepted the public `ruff/check` and `ruff/format` inputs and enum values in the [compatibility tests](tests/README.md#existing-command-compatibility). The following four checks apply to **each version** when using the commands directly in a custom job (H2(a)).

| Check | `ruff/check` with `fix: never` | `ruff/format` in each of `check` and `diff` |
| --- | --- | --- |
| 1. Input refusal | `extra_args: "@name"` exits 1 before even `ruff --version` runs. | Same refusal and zero Ruff invocations. |
| 2. Exit status | Clean, unused import (`F401`) and invalid TOML setting (`line-length = "broken"`) give **0, 1, 2**. With `exit_zero: true` they give **0, 0, 2**. | Formatted, would change and the same invalid setting give **0, 1, 2** in each mode. |
| 3. Explicit `config_file` | Ignoring `F401` changes the same input from 1 to 0. | Setting `line-length = 40` in place of the default 88 changes the [40-column fixture](tests/line-length/formatted_at_40.py) from 1 to 0 and removes the diff. |
| 4. Unchanged source | The fixable import stays byte-for-byte intact and still fails with 1 when the configuration enables `fix` or `fix-only` separately. | The file that needs formatting stays byte-for-byte intact after each mode exits 1. |

Check results can differ between releases. With default rules, the test using `datetime.datetime.now()` reported `DTZ005` only on 0.16.2. A function containing `from math import *` reported `F406` only on 0.17.6. The two versions also proposed different quotes for a nested f-string and emitted different JUnit attributes. Compare diagnostics and parsed report contents when upgrading.

Coverage is limited to these two releases and the [tested environments](#ruffinstall). It excludes arbitrary `extra_args`, identical output across releases and recovery of partial JSON. See [the test cases and expected differences](docs/design/v1.1.0-install-and-jobs.md) and [how to verify the jobs](tests/README.md#isolated-installations-and-reusable-jobs).

### Diagnostic colour

For predictable human-readable stdout, set `color: always` or `color: never` on `ruff/check` or `ruff/format` in a custom job. These values pass `--color always` or `--color never`. The explicit flag took precedence in every case below on both terminals and pipes. The reusable jobs have no `color` parameter.

`color: auto` omits the flag. The table shows where ANSI colour appeared for concise F401 diagnostics and formatter diffs with `TERM=xterm-256color`. **Both** means terminal and pipe. Only the named variables were set. An empty value (`""`) differs from the string `0`.

| Environment with `auto` | Ruff 0.16.2 | Ruff 0.17.6 |
| --- | --- | --- |
| All unset, `CLICOLOR=1` or `CLICOLOR=""` | Terminal only | Terminal only |
| `CLICOLOR=0`, `NO_COLOR=1` or `NO_COLOR=0` | Neither | Neither |
| `NO_COLOR=""` or `FORCE_COLOR=""` | Neither | Terminal only |
| `FORCE_COLOR=1`, `FORCE_COLOR=0` or `CLICOLOR_FORCE=1` | Both | Both |
| `CLICOLOR_FORCE=0` | Terminal only | Both |
| `CLICOLOR_FORCE=""` | Both | Terminal only |
| `NO_COLOR=1` with `FORCE_COLOR=1` or with `CLICOLOR_FORCE=1` | Both | Neither |
| `NO_COLOR=0` with `CLICOLOR_FORCE=1`, or all four set to `0` | Both | Neither |
| `NO_COLOR=""` with `FORCE_COLOR=1` | Both | Both |
| `CLICOLOR=0` with `FORCE_COLOR=1` or with `CLICOLOR_FORCE=1` | Both | Both |

On 0.17.6 a non-empty `NO_COLOR` wins even when set to `0`. Otherwise either non-empty force variable enables colour. On 0.16.2 the tested conflicts favour forced colour. JSON files written with `output_file` on both versions contained no ANSI colour even with `always`.

### Keeping the older rule set

Ruff 0.16.0 expanded the default set from 59 rules to 413. To keep the 59 rules enabled by default in Ruff 0.15 when using Ruff 0.16.2, select them explicitly.

```yaml
- ruff/check:
    selected_rules: E4,E7,E9,F
```

## Coming from flake8 and isort

Ruff can take over the work of flake8, isort and Black with a single binary, so an Orb that mirrors the flake8 Orb one-to-one would misrepresent the tool. The differences worth planning around, as of flake8 7.5.0 and Ruff 0.16.2:

| Topic | flake8 | Ruff |
| ----- | ------ | ---- |
| Plugins | Separate pip packages | None; every rule is built in and selected with `selected_rules` |
| Default rules | pycodestyle and pyflakes, plus mccabe once `max-complexity` is set | 413 rules from 34 linters; 59 in Ruff 0.15 |
| Line length | `E501` on by default, at 79 | `E501` is **not** in the default set; add it with `extend_selected_rules` |
| Import sorting | `isort` as a separate tool | `I001`, in the default set since Ruff 0.16.0 |
| Formatting | Black as a separate tool | `ruff/format` |
| Per-file ignores | `pattern:CODE,CODE` pairs, separated by whitespace | Comma-separated `pattern:CODE` pairs, one code each; `pattern:F401,E501` is a configuration error |
| Config file | `setup.cfg`, `tox.ini`, `.flake8` | `pyproject.toml`, `ruff.toml`, `.ruff.toml` |
| Ignored files | Its own exclusion list | Also honours `.gitignore` by default |

A migration that keeps each change reviewable usually goes like this:

1. Replace the flake8 and isort steps with `ruff/install` and `ruff/check`, and a Black step with `ruff/format`.
2. Gate on a narrow set first: `E4,E7,E9,F`, the rules Ruff 0.15 enabled by default, plus `E501` and `I` for what flake8's line length check and isort covered. Set `line_length` to flake8's `max-line-length`.
3. Move the settings that matter. `extend-ignore` becomes `ignored_rules`, `per-file-ignores` becomes `per_file_ignores` in Ruff's form, `exclude` becomes `extend_excluded_paths`, and isort's settings go under `[tool.ruff.lint.isort]` in a Ruff configuration file. Ruff does not read flake8's or isort's settings: with Ruff 0.16.2, `max-line-length` in the `[flake8]` section of `setup.cfg` has no effect.
4. Report on Ruff's default set in a second step that does not gate on violations, and store the report.
5. Widen the gate once the report is manageable.

Steps 2 and 4 look like this:

```yaml
- ruff/check:
    extend_selected_rules: E501,I
    line_length: "100"
    selected_rules: E4,E7,E9,F
    targets: src

- ruff/check:
    exit_zero: true
    output_file: reports/ruff-full.txt
    statistics: true
    targets: src

- store_artifacts:
    path: reports
```

The second step shows how much work adopting Ruff's default set would be. `exit_zero` keeps the violations it reports from failing it, but it still fails on a configuration or command-line error (exit 2), on an input the Orb refuses (exit 1) and when `output_file` cannot be prepared (exit 2); see [Exit Codes](#exit-codes). It runs only when the first step passed, because CircleCI skips the ordinary steps after a failed one. `store_artifacts` runs either way.

With Ruff 0.16.2 the default set does not contain all of the old one: 18 rules of `E4,E7,E9,F`, among them `E402`, `E731` and `F403`, are left out. The report of the second step therefore does not show them, and a gate that moves to the default set later drops them unless `extend_selected_rules` adds them back.

The Orb's own tests check how its parameters reach Ruff, on the Orb's test files. They do not compare Ruff's findings with those of flake8 or isort. A Ruff rule with the same code as a flake8 check is Ruff's own implementation and can report differently, so compare the reports on your own code before removing the old steps. Ruff honours flake8-style `# noqa` and `# noqa: CODE` comments.

## Linting

`ruff/check` runs the linter.

```yaml
- ruff/check:
    extend_selected_rules: E501,D
    ignored_rules: D203,D213
    line_length: "100"
    targets: src tests
```

`selected_rules` **replaces** the selection, so prefer `extend_selected_rules` when the intent is to add rules. `ignored_rules` is applied after the selection and removes rules that either of them turned on.

`line_length` is passed as a `--config "line-length = N"` override rather than as a command-line flag, because `ruff check --line-length` is absent from the help output of Ruff 0.16.2 and is not part of its documented interface. The limit is only *reported* when `E501` is selected. On its own it still changes what other rules expect, for example where `I001` wants a long import wrapped. It does not reach `ruff/format`, which takes its own `line_length`. When `config_overrides` sets `line-length` as well, the value from `config_overrides` wins; see [Which setting wins](#which-setting-wins).

### Per-file ignores

```yaml
- ruff/check:
    extend_per_file_ignores: "__init__.py:F401,tests/*:S101"
```

Two differences from flake8 catch people out. Ruff separates the pairs with commas rather than whitespace, and each pair carries exactly **one** rule code on the command line, so covering several rules under one pattern means repeating the pattern:

```yaml
- ruff/check:
    extend_per_file_ignores: "tests/*:S101,tests/*:F401"
```

The list form used in a config file, `"tests/*" = ["S101", "F401"]`, is not accepted on the command line.

## Formatting

`ruff/format` runs the formatter. The default mode is `check`, which passes `--check`: Ruff reports the files that would be reformatted and fails the step instead of rewriting them, which is what a CI gate wants.

```yaml
- ruff/format:
    color: always
    mode: diff
    targets: src tests
```

| Mode | Behaviour |
| ---- | --------- |
| `check` | Reports every file that would be reformatted, in `output_format`; with Ruff 0.16.2 the default `full` report also shows the change. Fails the step if there are any |
| `diff` | Prints the changes as a unified diff instead, with the summary on standard error, and ignores `output_format`. Fails the step if there are any |
| `write` | **Rewrites the files in place**; only useful when the job goes on to commit the result |

> Since Ruff 0.16.0 the formatter also reformats Python code blocks inside Markdown files, so `targets: .` reaches every `.md` file in the repository. Add `*.md` to `extend_excluded_paths` when that is not wanted.

Both `check` and `diff` preserved the input files in the [tests on each Ruff version](#verified-ruff-versions). The guarantee excludes arbitrary `extra_args` and cache writes. In `write` mode, only Ruff 0.16.2 has verified exit codes for rewritten files.

`line_length` is a first-class formatter flag here. Keep it in step with the `line_length` given to `ruff/check`, because the two commands configure it independently. Unlike in `ruff/check`, it wins over a `line-length` in `config_overrides`; see [Which setting wins](#which-setting-wins).

## Configuration Files

Ruff reads `pyproject.toml`, `ruff.toml` or `.ruff.toml` automatically.

```toml
[tool.ruff]
line-length = 100

[tool.ruff.lint]
extend-select = ["E501", "D"]
ignore = ["D203", "D213"]

[tool.ruff.lint.per-file-ignores]
"__init__.py" = ["F401"]
```

The Orb only passes a flag when the parameter differs from Ruff's own default, so settings in the configuration file are preserved unless the Orb parameter explicitly overrides them.

Use `config_file` to point at a different file:

```yaml
- ruff/check:
    config_file: build/ruff.toml
```

Use `config_overrides` for individual settings. Each line becomes its own `--config` argument, and these take precedence over every configuration file:

```yaml
- ruff/check:
    config_overrides: |
      lint.dummy-variable-rgx = "^_$"
      lint.extend-select = ["E501"]
```

The parameter is split on **newlines** rather than on whitespace, because a TOML pair contains whitespace of its own.

`isolated: true` ignores every configuration file. Unlike flake8, Ruff rejects that in combination with a `config_file` path itself, so the Orb does not need to guard against it.

Ruff draws the line at files, not at settings, so `config_overrides` and `line_length` are still applied under `isolated`:

```yaml
- ruff/check:
    config_overrides: |
      lint.extend-select = ["E501"]
    isolated: true
    line_length: "100"
```

### Which setting wins

When two places set the same thing, Ruff 0.16.2 resolves it as follows, run through the Orb's commands:

* `config_overrides` wins over the configuration file, including one named by `config_file`.
* A parameter that passes a command-line flag wins over the same setting in `config_overrides`: `selected_rules`, which passes `--select`, over `lint.select`, and `line_length` of `ruff/format`, which passes `--line-length`, over `line-length`.
* When `config_overrides` sets the same key on two lines, the first line wins.
* `line_length` of `ruff/check` is itself a `--config` override, passed after the lines of `config_overrides`. When both set the line length, `ruff/check` therefore uses the value from `config_overrides`, while `ruff/format` uses `line_length`. Set the line length in one place only.

## Choosing the Files

`targets` names the files and directories that `ruff/check` and `ruff/format` work on. Separate the items with spaces, tabs or newlines, so a YAML block with one path per line works:

```yaml
- ruff/check:
    targets: |
      src
      tests
      tools/release.py
```

Both commands read `targets` the same way:

* Empty lines are ignored. An empty or blank value means `.`, the working directory, which is also the default.
* Every item is a path. The paths are passed after `--`, and a relative path that starts with `-` or `@` is passed as `./<path>`. A file named `-`, `--help` or `@args` is therefore checked or formatted as that file; it never makes Ruff read standard input, run an option or expand an argument file. Absolute paths and other relative paths are passed unchanged.
* Nothing is evaluated. Quotes, backslashes, `$`, `~` and glob characters reach Ruff as they are, so `"my file.py"` is the two paths `"my` and `file.py"`. Ruff does not expand glob characters either, so name a directory rather than a pattern such as `src/*.py`.
* A path that contains whitespace cannot be given. Name a directory that contains it instead.
* A path that does not exist is passed on like any other. With Ruff 0.16.2, `ruff/check` reports it as `E902` and exits 1, which `exit_zero` turns into 0, and `ruff/format` exits 2 in every mode.
* Options do not belong in `targets`. Pass them through `extra_args`.

`extensions` is split the same way, and each `extension:language` mapping is passed as its own `--extension`:

```yaml
- ruff/check:
    extensions: |
      pyw:python
      ipy:ipynb
```

Version 0.0.1 read `targets` and `extensions` only up to the first newline, so every later line was silently ignored. It also passed the paths without `--`, so an item that started with `-` reached Ruff as an option, `-` read standard input and `@name` was expanded as an argument file. An option written into `targets` is now looked up as a file instead and is not applied: `ruff/check` reports it as a missing file (`E902`, exit 1, which `exit_zero` masks) and `ruff/format` exits 2. Move such options to `extra_args`.

## Excluding Paths

`extend_excluded_paths` adds to Ruff's built-in exclusions, which in Ruff 0.16.2 cover `.git`, `.venv`, `venv`, `dist`, `node_modules` and similar directories.

```yaml
- ruff/check:
    extend_excluded_paths: migrations,vendor
```

`excluded_paths` replaces the built-in list entirely, so use it only when that is intended.

Ruff also honours `.gitignore` and other standard ignore files by default, which flake8 does not. Set `respect_gitignore: disabled` when generated code is both ignored by Git and expected to be linted.

`force_exclude: enabled` makes the exclusions apply to paths named directly in `targets` as well; Ruff otherwise checks an explicitly named file even when it is excluded.

## Fixing

`ruff/check` defaults to `fix: never`, which passes both `--no-fix` and `--no-fix-only`. With the two flags the linter applies no fixes **even when the configuration sets `fix = true` or `fix-only = true`**, whether in `ruff.toml`, in `pyproject.toml` or through `config_overrides`. `--no-fix` alone is not enough, because `fix-only = true` implies fixing and wins over it. This is the behaviour a CI gate wants.

The [unchanged-file check](#verified-ruff-versions) covers Ruff 0.16.2 and 0.17.6 with the Orb's own parameters. The guarantee covers the source files. Report and cache writes are separate. The Orb refuses [specific extra arguments](#extra-arguments). Other `extra_args` are outside this guarantee.

| Value | Behaviour |
| ----- | --------- |
| `never` | Passes `--no-fix --no-fix-only`; the linter applies no fixes, within the scope described above |
| `auto` | Passes nothing; the configuration file decides |
| `safe` | Passes `--fix --no-unsafe-fixes` |
| `unsafe` | Passes `--fix --unsafe-fixes`; may not preserve the original intent of the code |

To see what fixing *would* change, use `diff`. Ruff then prints the fixes instead of applying them, also under `fix: never`:

```yaml
- ruff/check:
    diff: true
```

`diff` shows fixes, not violations. With Ruff 0.16.2 a violation that has no fix, such as `F821`, produces no diff, so a step whose files have only such violations exits 0. Keep a gating `ruff/check` without `diff`.

With `output_file` as well, the diff still goes to the job log, and the file receives only Ruff's summary, for example `Would fix 1 error.`. When there is nothing to fix, the file stays empty. With `tee: true` the Orb prints the summary after the diff. The step exits 1 when there is something to fix, unless `exit_zero` is set.

`fix_only: true` asks Ruff to rewrite files, which `fix: never` forbids. The Orb refuses that combination before Ruff is started rather than modifying files a job was told to leave alone; set `fix` explicitly when a fixing run is intended.

## Extra Arguments

`extra_args` appends options that the Orb does not expose as parameters. Separate the items with spaces, tabs or newlines; empty lines are ignored:

```yaml
- ruff/check:
    extra_args: |
      --extend-fixable F401
      --no-show-fixes
```

For example, `--show-settings` makes Ruff print the settings it resolved instead of checking:

```yaml
- ruff/check:
    extra_args: --show-settings
    targets: src/app.py
```

Nothing is evaluated: quotes, backslashes, `$`, `~` and glob characters reach Ruff as they are, so an argument that contains whitespace cannot be given.

The items are passed to Ruff as written, with these exceptions:

| Command | Refused item | Reason |
| ------- | ------------ | ------ |
| `ruff/check` and `ruff/format`, always | `--` | The Orb puts `--` before the paths from `targets` itself |
| `ruff/check` and `ruff/format`, always | Any item that starts with `@` | Ruff expands it as an argument file |
| `ruff/check` with `fix: never` | `--fix`, `--fix-only`, `--add-noqa`, `--add-ignore`, and each of them followed by `=` and a value | They rewrite the checked files |

When an item is refused, the step exits 1 and names the item. This happens before Ruff is started, even for `ruff --version`, and before `output_file` is prepared, so no file is touched.

The rule looks at each item on its own, by its exact text:

* `--fixable` is not `--fix`, and `--fix=false` is refused like `--fix=true`.
* Combined short options such as `-ne`, and `NAME=VALUE` forms such as `--output-file=x`, are not taken apart or interpreted.
* An item that starts with `@` is refused even where Ruff would read it as the value of another option.

Being accepted is not a guarantee. An extra argument can still override a parameter, skip checks, change the exit status or send output elsewhere; Ruff decides how the arguments combine, and the Orb does not try to rule that out. With Ruff 0.16.2, for example:

* `--show-settings` replaces the check. Ruff prints its settings, and the step exits 0 even when the files have violations.
* `--exit-zero` turns reported violations into success, like `exit_zero`.
* `--output-file elsewhere.txt` sends the report to that file, and nothing of it reaches the job log. Together with `output_file`, Ruff exits 2, because it accepts the option only once.
* `--check` in `ruff/format` with `mode: write` makes the step report instead of rewriting.

Version 0.0.1 read `extra_args` only up to the first newline and passed every item on. Under `fix: never` it also passed `--no-fix` alone, so `fix-only = true` in a configuration, or `--fix` in `extra_args`, made the linter rewrite files.

## Saving the Report as an Artifact

For automatic validation and storage, see [the lint job](#reading-a-failed-lint-job). In your own job, use `output_file` to select the path and `store_artifacts` to upload it. Choose a fresh directory for each run. The following example reports first and then runs a separate check that fails on violations.

```yaml
version: 2.1

orbs:
  ruff: orbss/ruff@1.1.0

jobs:
  execute-ruff:
    executor: ruff/default
    steps:
      - checkout
      - ruff/install:
          version: "0.16.2"

      - ruff/check:
          exit_zero: true
          output_file: reports/ruff.json
          output_format: json
          tee: false

      - store_artifacts:
          path: reports

      - ruff/check:
          color: always

workflows:
  ruff:
    jobs:
      - execute-ruff
```

`exit_zero: true` keeps the violations it reports from failing the reporting step, so the job goes on to the ordinary steps after it, among them the second run, which decides whether the job passes. Without it, a violation would end the job at the reporting step, because CircleCI skips the ordinary steps after a failed one. `exit_zero` does not decide whether the report is stored: CircleCI runs `store_artifacts` even after an earlier step failed, but not when the job is cancelled or reaches its time limit. That the step runs does not mean every file is stored either; CircleCI may skip an empty file. A configuration error, an input the Orb refuses or a report file it cannot prepare still fails the reporting step; see [Exit Codes](#exit-codes).

Ruff writes to the file **instead of** standard output and has no `--tee` of its own, so the Orb prints the file back to the job log afterwards. The `tee` parameter, which defaults to `true`, controls that. The [tested JSON reports](#diagnostic-colour) contain no ANSI colour. To colour the human-readable diagnostics, set `color: always` on the final check.

`output_format: github` emits workflow annotations, and `junit` or `sarif` suit report ingestion.

### Report handling and exit status

Ruff leaves `output_file` untouched when it stops on a configuration or command-line error and exits 2. Because the Orb has already emptied the file, such a run leaves an empty file, so neither the log nor the artifact shows an earlier run's report.

| Situation | `output_file` afterwards | Log with `tee: true` | Exit status |
| --------- | ------------------------ | -------------------- | ----------- |
| Ruff wrote a report | The report of this run | `Report written to <path>:` followed by the report | Ruff's |
| Ruff wrote nothing, for example after a configuration error, or with `verbosity: quiet` when nothing is reported | Empty | `Report <path> is empty.` | Ruff's |
| The Orb cannot create the parent directory or empty the file | Left as it was; Ruff is not run | An error message | 2 |
| Ruff exited 0 but the report cannot be read back | Whatever is at the path | An error message | 2 |
| Ruff exited non-zero and the report cannot be read back | Whatever is at the path | An error message | Ruff's |

With `tee: false` the Orb neither prints nor reads the report, so the last two rows do not apply.

The Orb never changes a non-zero status from Ruff, so printing the report cannot hide a failure. The status 2 for a file that cannot be prepared matches what Ruff itself returns when it cannot create the output file. In that case the Orb does not delete the file. A later `store_artifacts` step, which CircleCI runs even after the failed step, can therefore store whatever the file already held, including a report from an earlier run.

## Exit Codes

Read the step name as well as the numeric status. These are the usual command results with fixing disabled and the formatter in `check` or `diff` mode.

| Code | Meaning |
| ---- | ------- |
| 0 | Clean, already formatted, or a lint violation with `exit_zero: true` |
| 1 | A lint violation or a file that needs formatting |
| 2 | Ruff rejected the configuration or command line, or the isolated executable failed verification |

A step also exits 1, before Ruff is started, when the Orb refuses its input: an item in `extra_args` that is [not accepted](#extra-arguments), or `fix_only: true` together with `fix: never`.

`exit_zero` turns reported violations into success, and nothing else. With Ruff 0.16.2, `ruff/check` exits as follows:

| Situation | Without `exit_zero` | With `exit_zero` |
| --------- | ------------------- | ---------------- |
| Violations reported | 1 | 0 |
| A path in `targets` that does not exist, reported as `E902` | 1 | 0 |
| `diff: true` with something to fix | 1 | 0 |
| A `config_file` that does not exist, or a line of `config_overrides` that is not a valid setting | 2 | 2 |
| An option Ruff does not know, given in `extra_args` | 2 | 2 |
| An input the Orb refuses; Ruff is not started | 1 | 1 |
| `output_file` cannot be prepared; Ruff is not run | 2 | 2 |

Because a path that does not exist counts as a violation, `exit_zero` **does** mask a mistyped target. A reporting step that uses `exit_zero` should therefore always be paired with a gating step that does not.

With `output_file`, `ruff/check` also exits 2 when Ruff exited 0 but `tee` cannot read the report back. A non-zero status from Ruff is always passed through unchanged. See [Report handling and exit status](#report-handling-and-exit-status).

`ruff format` has no `--exit-zero`. In `check` and `diff` mode it exits 1 when a file would be reformatted, and in every mode it exits 2 for a path that does not exist.

## Upgrading from 0.0.1

Three kinds of change separate 1.0.0 from 0.0.1: every parameter name made of several words was renamed, `ruff/install` installs a fixed Ruff version by default, and a few bugs were fixed in ways that change what a step does.

### Renamed parameters

Parameter names now use underscores instead of hyphens, as CircleCI's own configuration keys do. Only the names changed: the types, defaults, accepted values and behaviour of these parameters are the same. The old names are not kept as aliases, so a configuration that still uses one is rejected when CircleCI compiles it, before any job starts. Rename them when moving to 1.0.0:

| 0.0.1 | 1.0.0 | Command |
| ----- | ----- | ------- |
| `cache-dir` | `cache_dir` | `ruff/check` and `ruff/format` |
| `config-file` | `config_file` | `ruff/check` and `ruff/format` |
| `config-overrides` | `config_overrides` | `ruff/check` and `ruff/format` |
| `excluded-paths` | `excluded_paths` | `ruff/check` and `ruff/format` |
| `exit-non-zero-on-fix` | `exit_non_zero_on_fix` | `ruff/check` |
| `exit-non-zero-on-format` | `exit_non_zero_on_format` | `ruff/format` |
| `exit-zero` | `exit_zero` | `ruff/check` |
| `extend-excluded-paths` | `extend_excluded_paths` | `ruff/check` and `ruff/format` |
| `extend-per-file-ignores` | `extend_per_file_ignores` | `ruff/check` |
| `extend-selected-rules` | `extend_selected_rules` | `ruff/check` |
| `extra-args` | `extra_args` | `ruff/check` and `ruff/format` |
| `fix-only` | `fix_only` | `ruff/check` |
| `force-exclude` | `force_exclude` | `ruff/check` and `ruff/format` |
| `ignore-noqa` | `ignore_noqa` | `ruff/check` |
| `ignored-rules` | `ignored_rules` | `ruff/check` |
| `line-length` | `line_length` | `ruff/check` and `ruff/format` |
| `no-cache` | `no_cache` | `ruff/check` and `ruff/format` |
| `output-file` | `output_file` | `ruff/check` |
| `output-format` | `output_format` | `ruff/check` and `ruff/format` |
| `per-file-ignores` | `per_file_ignores` | `ruff/check` |
| `respect-gitignore` | `respect_gitignore` | `ruff/check` and `ruff/format` |
| `selected-rules` | `selected_rules` | `ruff/check` |
| `show-fixes` | `show_fixes` | `ruff/check` |
| `target-version` | `target_version` | `ruff/check` and `ruff/format` |

`color`, `diff`, `extensions`, `fix`, `fixable`, `isolated`, `mode`, `preview`, `statistics`, `targets`, `tee`, `unfixable`, `verbosity` keep their names, as do `version` of `ruff/install` and `image` and `resource_class` of the executor.

The rename applies to the Orb's parameters only. Ruff's own command-line options and configuration keys keep their hyphens: `--output-file`, `--fix-only`, `line-length = 100` and `[tool.ruff.lint.per-file-ignores]` are written as before, including inside `extra_args` and `config_overrides`.

### Changed behaviour

These changes are independent of the rename. The first is a new default, the others are bug fixes. Each links to the section that describes the current behaviour.

* `ruff/install` without `version` installs Ruff 0.16.2 instead of the latest release. Set `version: ""` to keep installing the latest release. See [Pin the Version](#pin-the-version).
* `output_file` is emptied before Ruff runs, so a report left by an earlier run is no longer shown or stored when Ruff stops on an error. The step exits 2 when the file cannot be prepared. See [Report handling and exit status](#report-handling-and-exit-status).
* `targets`, `extensions` and `extra_args` take every line, not only the first. `targets` is always a list of paths, so options written there are no longer applied. See [Choosing the Files](#choosing-the-files).
* `fix: never` also passes `--no-fix-only`, and some `extra_args` items are refused before Ruff is started. See [Fixing](#fixing) and [Extra Arguments](#extra-arguments).
* `ruff/check` and `ruff/format` are one step each, which prints the Ruff version after checking its input.

## Commands

### `ruff/install`

By default the command uses the executor's `python -m pip` to install Ruff.

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `version` | string | `"0.16.2"` | Fixed Ruff version. On the default path an explicit empty string requests the latest release. |
| `use_venv` | boolean | `false` | Install Ruff in a private Python venv for this job. Requires a fixed ASCII `X.Y.Z` with no leading zeroes. |

```yaml
steps:
  - checkout
  - ruff/install:
      use_venv: true
      version: "0.17.6"
  - ruff/check:
      fix: never
  - ruff/format:
      mode: check
```

The isolated path runs on CircleCI Cloud Linux Docker (x86_64, glibc). Both Ruff versions were exercised on `cimg/python:3.14` with `small` for both install paths and both jobs, and on `cimg/python:3.13` with `medium` for isolated installation and both jobs. Other images, architectures and resource classes are unverified.

* Provide Bash, Python with `venv` and `ensurepip`, executable space under `/tmp` and a writable, user-owned, job-specific `BASH_ENV` outside the checkout. Keep the normal Bash startup behaviour so later steps read it.
* Provide a compatible wheel on PyPI or one unauthenticated HTTPS index trusted by the system CA, selected with `PIP_INDEX_URL`. Leave `PIP_CONFIG_FILE` unset or set it to `/dev/null`. Extra indexes, trusted hosts and pip destination settings such as `PIP_TARGET` (even empty) fail before installation. The installer disables pip configuration files, caching, prompts and update checks.
* The installer creates a private venv under `/tmp` outside the checkout and installs the wheel without dependencies. It appends to `BASH_ENV` and prepends a directory containing only Ruff to `PATH`. The caller's Python, pip, packages and active venv stay in place. For a reusable job, the comparison starts after pre-steps and checkout. The installer leaves a pre-existing Ruff in place too.

After input validation, `ruff/check` and `ruff/format` verify the selected executable's physical path, device, inode and version against the installation record. They run the verified absolute path. A conflicting executable, even of the same version, fails with exit 2. Repeating an isolated install of the same version verifies and reuses it. Use a new job for another version.

Both reusable jobs require the handoff from `BASH_ENV`. Custom jobs perform this check while the handoff is active. Removing it completely restores ordinary `PATH` lookup in a custom job. User steps that subsequently replace the installation or change `PATH` fall outside the guarantee. CI compares the caller's environment before and after installation. Each command checks the Ruff executable only.

The `isolated` input of `ruff/check` and `ruff/format` controls configuration discovery independently of `use_venv`. See the [installation and environment contract](docs/design/v1.1.0-install-and-jobs.md).

### `ruff/check`

Runs `ruff check` against the selected source files or directories.

| Parameter                  | Type    | Default   | Description                                                                |
| -------------------------- | ------- | --------- | -------------------------------------------------------------------------- |
| `cache_dir`                | string  | `""`      | Path to Ruff's cache directory                                             |
| `color`                    | enum    | `auto`    | [Diagnostic colour](#diagnostic-colour) on stdout. Choose `auto`, `always` or `never`.                             |
| `config_file`              | string  | `""`      | Path of a TOML configuration file                                          |
| `config_overrides`         | string  | `""`      | Newline-separated TOML `KEY = VALUE` pairs, each passed as `--config`       |
| `diff`                     | boolean | `false`   | Print the diff each fix would produce instead of applying it               |
| `excluded_paths`           | string  | `""`      | Comma-separated exclusion globs, replaces the built-in list                |
| `exit_non_zero_on_fix`     | boolean | `false`   | Fail the step when any file was modified by fixing                         |
| `exit_zero`                | boolean | `false`   | Exit successfully when violations are reported                             |
| `extend_excluded_paths`    | string  | `""`      | Comma-separated exclusion globs, added to the built-in list               |
| `extend_per_file_ignores`  | string  | `""`      | Comma-separated `pattern:rule` pairs, added to the configured ones          |
| `extend_selected_rules`    | string  | `""`      | Rule codes added to the current selection                                  |
| `extensions`               | string  | `""`      | `extension:language` mappings separated by spaces, tabs or newlines, each passed as `--extension` |
| `extra_args`               | string  | `""`      | Additional arguments separated by spaces, tabs or newlines; some items are refused, see [Extra Arguments](#extra-arguments) |
| `fix`                      | enum    | `never`   | Whether Ruff may rewrite files: `never`, `auto`, `safe` or `unsafe`; see [Fixing](#fixing) |
| `fix_only`                 | boolean | `false`   | Apply fixes without reporting the remaining violations                     |
| `fixable`                  | string  | `""`      | Rule codes that may be fixed                                              |
| `force_exclude`            | enum    | `auto`    | Apply exclusions to paths named on the command line                        |
| `ignore_noqa`              | boolean | `false`   | Report violations on `# noqa` lines as well                                |
| `ignored_rules`            | string  | `""`      | Rule codes to disable                                                     |
| `isolated`                 | boolean | `false`   | Ignore every configuration file                                           |
| `line_length`              | string  | `""`      | Maximum line length, applied as a configuration override                   |
| `no_cache`                 | boolean | `false`   | Disable cache reads                                                       |
| `output_file`              | string  | `""`      | Path to write the report to                                               |
| `output_format`            | enum    | `default` | Serialization format for the reported violations                          |
| `per_file_ignores`         | string  | `""`      | Comma-separated `pattern:rule` pairs, replaces the configured ones          |
| `preview`                  | enum    | `auto`    | Enable unstable rules and fixes                                           |
| `respect_gitignore`        | enum    | `auto`    | Honour `.gitignore` and other standard ignore files                        |
| `selected_rules`           | string  | `""`      | Rule codes to enable, or `ALL`; replaces the selection                    |
| `show_fixes`               | enum    | `auto`    | Print an enumeration of the applied fixes                                 |
| `statistics`               | boolean | `false`   | Print a count per rule instead of the individual violations               |
| `target_version`           | enum    | `default` | Minimum Python version the code must support                              |
| `targets`                  | string  | `.`       | Files or directories separated by spaces, tabs or newlines; every item is a path, see [Choosing the Files](#choosing-the-files) |
| `tee`                      | boolean | `true`    | With `output_file`, also print the report to the job log                   |
| `unfixable`                | string  | `""`      | Rule codes that must never be fixed                                       |
| `verbosity`                | enum    | `default` | Log verbosity: `default`, `verbose`, `quiet` or `silent`                  |

The `auto` value of the `force_exclude`, `preview`, `respect_gitignore` and `show_fixes` enums passes no flag, so the configuration file decides. `enabled` and `disabled` pass the `--flag` and `--no-flag` forms respectively, which makes it possible to override a configuration file in either direction.

### `ruff/format`

Runs `ruff format` against the selected source files or directories.

| Parameter                  | Type    | Default   | Description                                                     |
| -------------------------- | ------- | --------- | --------------------------------------------------------------- |
| `cache_dir`                | string  | `""`      | Path to Ruff's cache directory                                  |
| `color`                    | enum    | `auto`    | [Diagnostic colour](#diagnostic-colour) on stdout. Choose `auto`, `always` or `never`.                  |
| `config_file`              | string  | `""`      | Path of a TOML configuration file                               |
| `config_overrides`         | string  | `""`      | Newline-separated TOML `KEY = VALUE` pairs, each passed as `--config` |
| `excluded_paths`           | string  | `""`      | Comma-separated exclusion globs, replaces the built-in list     |
| `exit_non_zero_on_format`  | boolean | `false`   | Fail the step when any file was reformatted                     |
| `extend_excluded_paths`    | string  | `""`      | Comma-separated exclusion globs, added to the built-in list     |
| `extensions`               | string  | `""`      | `extension:language` mappings separated by spaces, tabs or newlines, each passed as `--extension` |
| `extra_args`               | string  | `""`      | Additional arguments separated by spaces, tabs or newlines; `--` and items starting with `@` are refused, see [Extra Arguments](#extra-arguments) |
| `force_exclude`            | enum    | `auto`    | Apply exclusions to paths named on the command line             |
| `isolated`                 | boolean | `false`   | Ignore every configuration file                                 |
| `line_length`              | string  | `""`      | Maximum line length the formatter wraps to                      |
| `mode`                     | enum    | `check`   | `check`, `diff` or `write`                                      |
| `no_cache`                 | boolean | `false`   | Disable cache reads                                             |
| `output_format`            | enum    | `default` | Serialization format used in `check` mode                       |
| `preview`                  | enum    | `auto`    | Enable unstable formatting                                      |
| `respect_gitignore`        | enum    | `auto`    | Honour `.gitignore` and other standard ignore files             |
| `target_version`           | enum    | `default` | Minimum Python version the code must support                    |
| `targets`                  | string  | `.`       | Files or directories separated by spaces, tabs or newlines; every item is a path, see [Choosing the Files](#choosing-the-files) |
| `verbosity`                | enum    | `default` | Log verbosity: `default`, `verbose`, `quiet` or `silent`        |

`ruff format` has no `--output-file`, so there is no `output_file` or `tee` parameter here.

## Executor

### `ruff/default`

A configurable CircleCI Python executor for running Ruff.

In your own job, run `ruff/install` before `ruff/check` or `ruff/format`. The default image does not include Ruff.

| Parameter        | Type   | Default            | Description                       |
| ---------------- | ------ | ------------------ | --------------------------------- |
| `image`          | string | `cimg/python:3.14` | Docker image used by the executor |
| `resource_class` | enum   | `small`            | CircleCI resource class           |

Supported resource classes are `small`, `medium`, `medium+` and `large`.

```yaml
executor:
  name: ruff/default
  image: cimg/python:3.13
  resource_class: medium
```

The Python image supplies the interpreter for installation and, on the isolated path, for creating the private venv. Use `target_version` on the commands to control the Python version Ruff assumes for your code.

## Changelog

Release history and notable changes are recorded in [CHANGELOG.md](https://github.com/circleci-orbs-mamono210/ruff/blob/main/CHANGELOG.md).

## Development

The `lint-pack` workflow in [the setup configuration](.circleci/config.yml) lints, packs and reviews `src/` and runs ShellCheck. The pipeline uses `circleci/orb-tools@12.5.0` to inject the packed Orb into [the continuation configuration](.circleci/test-deploy.yml) as `ruff`. Branches test it inline without publishing a development version. Only the production publisher uses the `CIRCLECI_ORBS` context.

### Trying an example before it is published

Check out the candidate commit in a clean working tree. With the CircleCI CLI and `yq` v4, run these commands from the repository root. Change `combined.yml` to try another example.

```sh
work=$(mktemp -d) &&
circleci orb pack src > "$work/orb.yml" &&
  ORB_FILE="$work/orb.yml" yq '.usage | .orbs.ruff = load(strenv(ORB_FILE))' \
    src/examples/combined.yml > "$work/config.yml" &&
  printf 'Generated %s\n' "$work/config.yml"
```

Inspect `$work/config.yml` and use it as `.circleci/config.yml` in a test project. Its `orbs.ruff` contains the candidate from this checkout in place of the Registry reference. Keep `orbss/ruff@1.1.0` in the published examples. Regenerate the inline configuration whenever the candidate changes.

### Updating the Ruff version

Start with the [version matrix and expected results](docs/design/v1.1.0-install-and-jobs.md) (sections 8–12). Read the intervening Ruff release notes. Compare both commands' help, accepted options, output formats and target versions with the scripts and the public enums. Review default rules, target Python, diagnostic text, report formats, colour and formatter output against direct runs of the same binary.

#### Changing the default

1. Assess the impact on workflows that omit `version`. Change the three defaults together in `src/commands/install.yml`, `src/jobs/lint.yml` and `src/jobs/format-check.yml`. Update `&ruff_version` in `.circleci/test-deploy.yml`. Review all other pins with `git grep -nF 0.16.2`, including version-specific CI job names, test matrices and `tests/d8/policy.py`.
2. Update `RUFF_VERSION` in `tests/arguments/check-parameters.py` and `tests/arguments/format-parameters.py`. Recheck the entire default suite, including the install without a version, packed defaults, fixtures, settings precedence, executor, write-mode exits and frozen v1.0.0 examples. Investigate every change before revising expectations.
3. Run both `verify-enums` checks against the new default. Review any API change for compatibility with both tested versions. Document migration steps, user-visible changes and the Orb version decision in the changelog.

#### Changing only the additional version

1. Keep all three defaults, `&ruff_version` and the existing default regression suite fixed. Locate the additional pins with `git grep -nF 0.17.6`. Update the explicit install and job versions and the independently expected versions in the CI matrix.
2. Rebuild only the additional version's expectations in `tests/compatibility/` and `tests/integration/`. Check version-specific case names and the job inventory in `tests/d8/policy.py`. Verify every public input and enum value. Record upstream-only values separately. If Ruff rejects a public value, resolve the incompatibility before adopting it.
3. Compare both install paths, environment protection, executable identity, both jobs and all four command checks. Verify diagnostic colour on terminals and pipes, complete JSON, failure statuses and unchanged inputs. Describe any untested behaviour explicitly, especially write-mode exits.

For either change, update the version matrix, current examples, parameter descriptions, test documentation and README. Preserve earlier release entries and frozen test inputs. Repeat normal and same-commit observation runs for **both** versions using the [test guide](tests/README.md).

### Verification records

The implementation baseline [`5fc62ca5`](https://github.com/circleci-orbs-mamono210/ruff/commit/5fc62ca56fbc1430a6d2f4e998fcdc557f9c5c75) ran the [normal checks on main](https://app.circleci.com/pipelines/gh/circleci-orbs-mamono210/ruff/71) and [same-commit observations](https://app.circleci.com/pipelines/gh/circleci-orbs-mamono210/ruff/67). The observation run covered 44 command cases, 50 lint cases and 26 formatting cases across both versions, including intentional failures. Read the individual exit codes and artifacts. Every new candidate needs its own results.

### Verifying the reusable lint job

On a normal branch, `lint-explicit-config` runs the packed candidate with
Ruff 0.17.6, `cimg/python:3.13`, `medium` and a config file that ignores the
fixture's F401. For the failure observations, the branch
`verify/ruff-110/<40-character candidate SHA>` must point at that exact commit.
The `lint-observation` workflow runs 25 cases per version on that branch.
The [integration test guide](tests/README.md#isolated-installations-and-reusable-jobs)
lists the installation, executor and report controls and how to verify both runs.

In `lint-f401-json`, the final check must fail. Download `ruff/ruff.json` from
that failed job's Artifacts tab and compare its SHA-256 with the verification
step. Expect one F401 at line 3, column 8 of `tests/violations/unused_import.py`.
The clean job must succeed with `[]`. The invalid-config, install-failure and
stale-report jobs must fail before transfer registration. In `lint-corrupt-report`,
lint must pass and transfer preparation must fail without providing the artifact.

### Verifying the reusable format-check job

On a normal branch, `format-check-explicit-config` uses Ruff 0.17.6 on
`cimg/python:3.13` with `medium` resources. Its fixture is formatted at the
explicit line length of 40 and needs formatting at Ruff's default of 88.
On the same exact-SHA observation branch described above, `format-observation`
runs 13 cases per version. Expect `format-clean` to pass, `format-needs-formatting`
to fail in the formatter with 1, `format-invalid-config` to fail there with 2,
and `format-install-failure` to stop during installation with 2. Each job checks
the tracked fixtures against the candidate commit even after a failure.

### Releasing

1. Prepare the dated changelog section and comparison links, keep earlier entries intact and check the full Orb version in the README and every usage example. Run the [example check](#checking-the-usage-examples-before-a-release-tag) on this final commit.
2. Follow the [non-publishing verification procedure](tests/README.md#non-publishing-verification). The candidate, `verify/ruff-110/<S>` observations and eventual `main` must identify the same commit `S`. The authorized operator records evidence on `ci-evidence/ruff-110/<S>`. A new commit, including one that only changes documentation, requires new observations and evidence.
3. Check the completed `main` workflow and the collectors. Verify `d8/main.json` and the `Ruff-Main-Receipt` line as described under [Final candidate](tests/README.md#final-candidate). Keep the evidence and original artifacts available. Rehearsal receipts cannot authorize a release.
4. Only after approval, use an annotated `v1.1.0` tag pointing directly to that commit with the verified receipt line. The tag pipeline checks the publish input against `main` before publication. If it fails, inspect the tag, job results and Registry before taking further action. The pipeline never moves or deletes the tag.

### Checking the usage examples before a release tag

The release examples must pin `orbss/ruff@1.1.0` exactly. RC011 checks just the major version and normally skips branch pipelines. Simulate the planned tag locally on the final candidate with `bats-core` and `yq` v4 on `PATH`. These commands do not create a tag.

```sh
(
set -e
review=$(mktemp -d)
git clone --depth 1 --branch v12.5.0 https://github.com/CircleCI-Public/orb-tools-orb.git "$review/orb-tools"
CIRCLE_TAG=v1.1.0 ORB_VAL_ORB_NAME=ruff ORB_VAL_SOURCE_DIR=src \
  bats --filter RC011 "$review/orb-tools/src/scripts/review.bats"
for file in src/examples/*.yml; do
  yq -e '.usage.orbs.ruff == "orbss/ruff@1.1.0"' "$file"
done
)
```

Require `ok 1 RC011` without `# skip` and a true result for every exact reference. Check all complete README configurations as well.

## License

This project is released under the [MIT License](https://github.com/circleci-orbs-mamono210/ruff/blob/main/LICENSE).
