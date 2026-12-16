# Orb Source

This directory holds the Orb in unpacked form. `orb-tools/pack` packs it into a single `orb.yml` with `circleci orb pack`, the integration tests run that packed Orb, and a release tag publishes it. "Development" in the [README](../README.md#development) describes the pipeline and the release steps.

| Path | Content |
| ---- | ------- |
| `@orb.yml` | The Orb's `version`, `description` and `display.source_url` |
| `commands/` | `install`, `check` and `format`: their parameters, descriptions and steps, as the Orb Registry shows them |
| `scripts/` | Bash and Python implementations embedded into commands and jobs by `circleci orb pack` |
| `executors/` | `default`, the Python executor |
| `jobs/` | The standalone `lint` and `format-check` workflow jobs |
| `examples/` | The usage examples the Orb Registry shows |

## Commands and scripts

Each command passes its parameters to its script as `PARAM_*` environment variables, for example `output_file` as `PARAM_OUTPUT_FILE`. Parameter names use underscores, which the review check RC010 requires. The variable names did not change with the rename in 1.0.0.

The review job applies the RC010 naming check with one exception for the
v1.1.0 interface name `jobs/format-check`. It checks every parameter of
that job and all other command, executor and job names.

When a parameter or a default changes, change these as well:

* `tests/defaults/check.sh` or `tests/defaults/format.sh`. The `packed-command-tests` job compares them with the packed commands.
* The parameter tables in the README.
* `tests/arguments/check-parameters.md` or `tests/arguments/format-parameters.md`, which list where each parameter is tested.

## Usage examples

All current examples pin `orbss/ruff@1.1.0`. Use `lint` for JSON, `format-check` for formatting alone and `combined` for independent jobs. The `minimal` and `isolated` examples show the two installation paths in a custom job.

Before publication, [run an example with the matching inline pack](../README.md#trying-an-example-before-it-is-published). [Check both RC011 and the exact version](../README.md#checking-the-usage-examples-before-a-release-tag) on the final candidate. The frozen v1.0.0 examples in the regression suite retain their original inputs.
