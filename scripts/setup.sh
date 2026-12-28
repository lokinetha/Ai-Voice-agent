#!/bin/sh
# Prepares .env and checks the speech models. Safe to run again: existing values are never changed.
# Usage:  sh scripts/setup.sh
set -eu
umask 077
root=$(cd "$(dirname "$0")/.." && pwd)
env_file=$root/.env

if [ ! -f "$env_file" ]; then
    cp "$root/.env.example" "$env_file"
    echo "Created .env from .env.example"
fi

env_value() {
    sed -nE "s/^[[:space:]]*(export[[:space:]]+)?$1[[:space:]]*=[[:space:]]*//p" "$env_file" |
        tail -n 1 | tr -d '\r' | sed -E "s/[[:space:]]+\$//; s/^[\"']//; s/[\"']\$//"
}

add_secret_if_missing() {
    if [ -n "$(env_value "$1")" ]; then
        echo "$1 is already set, left unchanged"
        return
    fi
    # Appending to a file without a final newline would corrupt its last value.
    if [ -s "$env_file" ] && [ -n "$(tail -c 1 "$env_file")" ]; then
        echo >>"$env_file"
    fi
    secret=$(od -An -tx1 -N "$2" /dev/urandom | tr -d ' \n')
    echo "$1=$secret" >>"$env_file"
    echo "$1 was missing, added a random value to .env"
}

add_secret_if_missing JWT_SECRET 32
add_secret_if_missing POSTGRES_PASSWORD 24

problems=0
case $(env_value GEMINI_API_KEY) in
'' | YOUR_GEMINI_API_KEY)
    echo "TODO: put your Gemini API key in .env as GEMINI_API_KEY=... (https://aistudio.google.com/apikey)"
    problems=$((problems + 1))
    ;;
esac

check_model() {
    path=$(env_value "$1")
    path=${path:-$2}$3
    case $path in
    /* | [A-Za-z]:*) ;;
    *) path=$root/$path ;;
    esac
    if [ -f "$path" ]; then
        echo "Found $path"
    else
        echo "TODO: missing $path - run: python3 scripts/download_models.py (see models/README.md)"
        problems=$((problems + 1))
    fi
}
check_model PIPER_EN_MODEL_PATH models/en_US-lessac-medium.onnx ''
check_model PIPER_TE_MODEL_PATH models/te_IN-maya-medium.onnx ''
check_model WHISPER_MODEL_PATH models/faster-whisper-large-v3 /model.bin

if [ "$problems" -gt 0 ]; then
    echo "$problems item(s) left to do, see TODO above."
    exit 1
fi
gpu=''
if command -v nvidia-smi >/dev/null 2>&1; then gpu='-f compose.yaml -f compose.gpu.yaml '; fi
echo "Ready. Start with: docker compose ${gpu}up -d --build"
