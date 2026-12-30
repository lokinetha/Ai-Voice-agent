# Speech models

The model files are too large for Git. Download them (3.2 GB) from the repository root:

```
python scripts/download_models.py
```

The script resumes interrupted downloads, verifies checksums and skips files that are already there. `--whisper
large-v3-turbo` or `--whisper small` fetches a smaller speech recognition model instead; the README in the repository
root explains the trade-off.

Expected layout (the defaults in `.env.example`):

```
models/
├── en_US-lessac-medium.onnx          # Piper, English voice
├── en_US-lessac-medium.onnx.json
├── te_IN-maya-medium.onnx            # Piper, Telugu voice
├── te_IN-maya-medium.onnx.json
└── faster-whisper-large-v3/          # speech recognition
    ├── model.bin                     # 3.1 GB
    ├── config.json
    ├── preprocessor_config.json
    ├── tokenizer.json
    └── vocabulary.json
```

## Sources

| Model | Source | Pinned commit |
|---|---|---|
| Piper voices | [rhasspy/piper-voices](https://huggingface.co/rhasspy/piper-voices) | `ea046e8458f6` |
| `faster-whisper-large-v3` | [Systran/faster-whisper-large-v3](https://huggingface.co/Systran/faster-whisper-large-v3) | `edaa852ec7e1` |
| `faster-whisper-large-v3-turbo` | [dropbox-dash/faster-whisper-large-v3-turbo](https://huggingface.co/dropbox-dash/faster-whisper-large-v3-turbo) | `0a363e9161cb` |
| `faster-whisper-small` | [Systran/faster-whisper-small](https://huggingface.co/Systran/faster-whisper-small) | `536b0662742c` |

The voices are pinned because upstream retrains them in place: the current `te_IN-maya-medium` is a different model.

Files kept elsewhere can be named in `.env` with `PIPER_EN_MODEL_PATH`, `PIPER_TE_MODEL_PATH` and `WHISPER_MODEL_PATH`.
Docker only sees this folder, so keep the paths relative to the repository root and inside `models/`.
