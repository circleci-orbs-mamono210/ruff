#!/bin/bash
# Sourced once per native step, including with pyenv's child Bash shells.
# The job name is a fixed literal in the workflow, never a pipeline argument.
probe=$(cat /tmp/ruff-job/name) || exit 97
probe=${probe%-0176}

if [[ -v JOB_TARGETS ]]; then
  python -B tests/integration/probe.py begin "$PATH" || exit 97
  if [[ $probe == lint-redirect ]]; then
    echo 'export RUFF_OUTPUT_FILE=/tmp/ruff-job/redirected' >> "$BASH_ENV" || exit 97
  fi
elif [[ -v PARAM_USE_VENV ]]; then
  case "$probe" in
    *-blocked-pip) export PIP_TARGET=/tmp/ruff-job/forbidden ;;
    *-install-failure) export PIP_INDEX_URL=https://127.0.0.1:1/simple ;;
    *-wrong-binary|*-missing-handoff|*-wrong-version|*-final-mismatch|*-missing-report|*-empty-report|*-partial-report)
      # The installer appends its handoff last. Put the test after it, and
      # only after this shell's own successful native install.
      after_install() {
        local result=$?
        if ((result == 0)); then
          printf '%s\n' \
            'if [[ -v PARAM_TARGETS && ! -v RUFF_COMMAND_PROBE ]]; then' \
            '  export RUFF_COMMAND_PROBE=1' \
            '  source tests/integration/probe.sh || exit 97' \
            'fi' >> "$BASH_ENV" || exit 97
        fi
        exit "$result"
      }
      trap after_install EXIT
      ;;
  esac
elif [[ -v PARAM_TARGETS ]]; then
  case "$probe" in
    *-wrong-binary|*-final-mismatch)
      if [[ $probe != *-final-mismatch || ${PARAM_OUTPUT_FORMAT-} == concise ]]; then
        mkdir /tmp/ruff-job/other || exit 97
        cp "$ORBSS_RUFF_ROOT/venv/bin/ruff" /tmp/ruff-job/other/ruff || exit 97
        export PATH="/tmp/ruff-job/other:$PATH"
      fi
      ;;
    *-missing-handoff) unset -f orbss_ruff_verify || exit 97 ;;
    *-wrong-version)
      if [[ $ORBSS_RUFF_VERSION == 0.16.2 ]]; then
        export ORBSS_RUFF_VERSION=0.17.6
      else
        export ORBSS_RUFF_VERSION=0.16.2
      fi
      ;;
    *-missing-report|*-empty-report|*-partial-report)
      if [[ ${PARAM_OUTPUT_FORMAT-} == json && ${PARAM_OUTPUT_FILE-} == /tmp/orbss-ruff-lint/current.part ]]; then
        after_report() {
          local result=$?
          if ((result == 0)); then
            python -B tests/integration/probe.py damage || echo 'Report fault injection failed' >&2
          fi
          exit "$result"
        }
        trap after_report EXIT
      fi
      ;;
  esac
fi
