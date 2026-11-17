#!/bin/sh
#
# run.sh — tests for the lxmd unsend hook, against the rns/lxmf versions install.sh installs.
# The hook lives inside install.sh (heredoc LXMDEOF), so it is extracted first.
#
# Usage: sh Tests/run.sh          (needs network the first time, to build Tests/.venv)
#
set -eu
cd "$(dirname "$0")/.."

RNS_VERSION="${RNS_VERSION-$(sed -n 's/^RNS_VERSION="\${RNS_VERSION-\(.*\)}"$/\1/p' install.sh)}"
LXMF_VERSION="${LXMF_VERSION-$(sed -n 's/^LXMF_VERSION="\${LXMF_VERSION-\(.*\)}"$/\1/p' install.sh)}"
SPEC="rns${RNS_VERSION:+==${RNS_VERSION}} lxmf${LXMF_VERSION:+==${LXMF_VERSION}}"
VENV=Tests/.venv
PY="${VENV}/bin/python"

# Rebuild the venv only when the requested versions change.
if [ ! -x "${PY}" ] || [ "$(cat "${VENV}/spec" 2>/dev/null)" != "${SPEC}" ]; then
    echo "[run] building ${VENV} for: ${SPEC}"
    rm -rf "${VENV}"
    python3 -m venv "${VENV}"
    # shellcheck disable=SC2086
    "${PY}" -m pip install -q ${SPEC}
    echo "${SPEC}" > "${VENV}/spec"
fi
echo "[run] $("${PY}" -m pip show rns lxmf 2>/dev/null | sed -n -E 's/^(Name|Version): //p' | paste -sd' ' -)"

WORK="$(mktemp -d)"
trap 'rm -rf "${WORK}"' EXIT
sed -n "/<<'LXMDEOF'\$/,/^LXMDEOF\$/p" install.sh | sed '1d;$d' > "${WORK}/analog_lxmd.py"
[ -s "${WORK}/analog_lxmd.py" ] || { echo "[run] FAIL: hook not found in install.sh (heredoc LXMDEOF)"; exit 1; }
export ANALOG_LXMD="${WORK}/analog_lxmd.py"

"${PY}" -m unittest -v Tests/test_unsend_hook.py
if [ -f Tests/unsend_e2e.py ]; then
    "${PY}" Tests/unsend_e2e.py "${WORK}"
fi
echo "[run] all passed"
