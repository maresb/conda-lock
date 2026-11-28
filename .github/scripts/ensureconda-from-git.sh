#!/usr/bin/env bash
# TEMPORARY, drop before merging: ensureconda 1.8.0 is not released yet.
#
# Build a wheel of ensureconda from git, labelled 1.8.0 so that it satisfies
# conda-lock's requirement, and put it in $RUNNER_TEMP/ensureconda-wheel.
set -euo pipefail

ref="${ENSURECONDA_REF:-main}"
wheel_dir="${RUNNER_TEMP:-.}/ensureconda-wheel"

echo "ensureconda under test:"
git ls-remote https://github.com/conda-incubator/ensureconda "$ref"

SETUPTOOLS_SCM_PRETEND_VERSION=1.8.0 python -m pip wheel --no-deps \
  --wheel-dir "$wheel_dir" \
  "git+https://github.com/conda-incubator/ensureconda@${ref}"

if [ "${1:-}" = "--install" ]; then
  python -m pip install --no-deps --no-index --force-reinstall \
    --find-links "$wheel_dir" "ensureconda==1.8.0"
  python -c "import ensureconda; print('ensureconda', ensureconda.__version__, ensureconda.__file__)"
fi
