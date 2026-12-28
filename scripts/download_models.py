"""Download the speech models listed in models/README.md from Hugging Face.

Needs only the Python standard library. Interrupted downloads resume; files that are
already complete are skipped. Revisions are pinned because the voices are retrained in place.

    python scripts/download_models.py                            # Piper voices + Whisper large-v3
    python scripts/download_models.py --whisper large-v3-turbo   # smaller, faster Whisper
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

HUB = "https://huggingface.co"
MODELS_DIR = Path(__file__).resolve().parent.parent / "models"
CHUNK = 1024 * 1024
ATTEMPTS = 5


@dataclass(frozen=True)
class Source:
    """One directory of a Hugging Face repository at a fixed commit."""

    repo: str
    revision: str
    remote_dir: str
    local_dir: str
    suffixes: tuple[str, ...]


PIPER_REVISION = "ea046e8458f6acd997706d6e6066a022b42f6fb1"
VOICES = [
    Source("rhasspy/piper-voices", PIPER_REVISION, remote_dir, "", (".onnx", ".onnx.json"))
    for remote_dir in ("en/en_US/lessac/medium", "te/te_IN/maya/medium")
]
WHISPER = {
    size: Source(repo, revision, "", f"faster-whisper-{size}", (".bin", ".json", ".txt"))
    for size, repo, revision in (
        (
            "large-v3",
            "Systran/faster-whisper-large-v3",
            "edaa852ec7e145841d8ffdb056a99866b5f0a478",
        ),
        (
            "large-v3-turbo",
            "dropbox-dash/faster-whisper-large-v3-turbo",
            "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf",
        ),
        (
            "small",
            "Systran/faster-whisper-small",
            "536b0662742c02347bc0e980a01041f333bce120",
        ),
    )
}


def list_files(source: Source) -> list[dict]:
    """Names, sizes and checksums of the files to fetch."""
    url = f"{HUB}/api/models/{source.repo}/tree/{source.revision}/{source.remote_dir}".rstrip("/")
    with urllib.request.urlopen(url, timeout=30) as response:
        entries = json.load(response)
    return [
        entry
        for entry in entries
        if entry["type"] == "file" and entry["path"].endswith(source.suffixes)
    ]


def checksum_matches(path: Path, entry: dict) -> bool:
    """Large files are listed with their SHA-256, small ones with their git blob id."""
    if "lfs" in entry:
        digest, expected = hashlib.sha256(), entry["lfs"]["oid"]
    else:
        digest, expected = hashlib.sha1(b"blob %d\0" % entry["size"]), entry["oid"]
    with path.open("rb") as file:
        while block := file.read(CHUNK):
            digest.update(block)
    return digest.hexdigest() == expected


def fetch(url: str, part: Path, size: int) -> None:
    """Append the missing bytes of ``url`` to ``part``."""
    done = part.stat().st_size if part.exists() else 0
    if done >= size:
        return
    request = urllib.request.Request(url, headers={"Range": f"bytes={done}-"} if done else {})
    with urllib.request.urlopen(request, timeout=60) as response:
        if response.status != 206:
            done = 0  # the server ignored the range and sends the whole file
        with part.open("ab" if done else "wb") as file:
            while block := response.read(CHUNK):
                file.write(block)
                done += len(block)
                print(f"\r  {done / size:6.1%} of {size / 1e6:.0f} MB", end="", flush=True)
    print()


def download(source: Source, entry: dict) -> None:
    target = MODELS_DIR / source.local_dir / Path(entry["path"]).name
    if target.exists() and target.stat().st_size == entry["size"]:
        print(f"ok       {target}")
        return
    print(f"download {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    url = f"{HUB}/{source.repo}/resolve/{source.revision}/{entry['path']}"
    for attempt in range(1, ATTEMPTS + 1):
        try:
            fetch(url, part, entry["size"])
        except (OSError, http.client.HTTPException) as exc:
            print(f"\n  attempt {attempt} failed: {exc}")
            time.sleep(2 * attempt)
            continue
        if part.stat().st_size == entry["size"] and checksum_matches(part, entry):
            part.replace(target)
            return
        if part.stat().st_size >= entry["size"]:
            print("  checksum mismatch, starting over")
            part.unlink()
    sys.exit(f"Could not download {target}. Run the script again to resume.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Download the speech models.")
    parser.add_argument("--whisper", choices=[*WHISPER, "none"], default="large-v3")
    args = parser.parse_args()

    sources = [*VOICES]
    if args.whisper != "none":
        sources.append(WHISPER[args.whisper])
    for source in sources:
        for entry in list_files(source):
            download(source, entry)
    if args.whisper not in ("large-v3", "none"):
        print(f"Set WHISPER_MODEL_PATH=models/faster-whisper-{args.whisper} in .env to use it.")


if __name__ == "__main__":
    main()
