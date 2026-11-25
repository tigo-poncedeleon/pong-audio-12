#!/usr/bin/env bash
# Usage: source ./install.sh [python_version]

VERSION=${1:-}

if [[ "$OSTYPE" == darwin* ]]; then
    PYTHON="python${VERSION:+$VERSION}"
    "$PYTHON" -m venv .venv &&
    brew install portaudio &&
    source .venv/bin/activate
else
    if [[ -n "$VERSION" ]]; then
        py -"$VERSION" -m venv .venv
    else
        python -m venv .venv
    fi &&
    source .venv/Scripts/activate
fi && python -m pip install -r requirements-host.txt -r requirements-player.txt