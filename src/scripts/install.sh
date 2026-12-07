#!/bin/bash
set -eo pipefail

if [[ ${PARAM_USE_VENV:-false} == true || ${PARAM_USE_VENV:-false} == 1 ]]; then
  # Only a numeric request can be printed verbatim in a prerequisite error.
  case ${PARAM_VERSION-} in
    '' | *[!0123456789.]*) requested='(invalid)' ;;
    *) requested=${PARAM_VERSION} ;;
  esac
  if [[ -z ${ORBSS_RUFF_DRIVER:-} ]]; then
    printf 'ruff/install %s: missing isolated installer\n' "${requested}" >&2
    exit 2
  fi
  if [[ -v ORBSS_RUFF_ROOT || -v ORBSS_RUFF_VERSION || -v ORBSS_RUFF_PROOF ]] &&
    ! declare -F orbss_ruff_verify >/dev/null; then
    printf 'ruff/install %s: incomplete isolated Ruff handoff (missing verifier)\n' "${requested}" >&2
    exit 2
  fi
  if ! command -v python >/dev/null; then
    printf 'ruff/install %s: isolated install requires python with venv and ensurepip\n' "${requested}" >&2
    exit 2
  fi
  status=0
  command python -I -B -c "${ORBSS_RUFF_DRIVER}" install \
    "$(type -t ruff || :)" "$(command -v ruff || :)" || status=$?
  if ((status != 0)); then
    if ((status != 2)); then
      printf 'ruff/install %s: isolated Python exited %d\n' "${requested}" "${status}" >&2
    fi
    exit 2
  fi
  exit 0
fi

PACKAGES=()

if [ -n "${PARAM_VERSION}" ]; then
  PACKAGES+=("ruff==${PARAM_VERSION}")
else
  # Only an explicit empty 'version' gets here; the default names a version.
  echo 'version is empty: installing the latest Ruff release, which this Orb is not tested with.'
  PACKAGES+=('ruff')
fi

printf 'Installing:'
printf ' %q' "${PACKAGES[@]}"
printf '\n'

python -m pip install --upgrade "${PACKAGES[@]}"
