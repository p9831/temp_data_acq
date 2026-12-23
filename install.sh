#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"

if [[ ${1:-} == --skip-apt ]]; then
    shift
elif [[ $# -eq 0 ]]; then
    sudo apt-get update
    sudo apt-get install -y python3 python3-venv ffmpeg libgl1 libegl1 libxkbcommon-x11-0 \
        libxcb-cursor0 libxcb-icccm4 libxcb-keysyms1 libxcb-shape0 libxcb-render-util0 \
        libxcb-xinerama0 fonts-noto-cjk
fi
if [[ $# -ne 0 ]]; then
    printf 'Usage: bash install.sh [--skip-apt]\n' >&2
    exit 2
fi

python_bin=${ACQ_INSTALL_PYTHON:-python3}
version_check='import platform, sys; sys.exit(0 if sys.implementation.name == "cpython" and (3, 10) <= sys.version_info[:2] <= (3, 14) and platform.machine() == "x86_64" else 1)'
if ! "$python_bin" -c "$version_check"; then
    printf 'Use x86-64 CPython 3.10–3.14.\n' >&2
    exit 1
fi
if [[ ! -x .venv/bin/python ]]; then
    "$python_bin" -m venv .venv
fi
.venv/bin/python -c "$version_check"
.venv/bin/python -m pip --disable-pip-version-check install --only-binary=:all: -r requirements.txt
.venv/bin/python -m pip check
printf 'Ready. Activate with: source .venv/bin/activate\nThen start: python -m acq\n'
