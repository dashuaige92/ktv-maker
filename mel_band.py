"""Isolated Mel-Band Karaoke runtime. Run with --install to provision the weights."""

import hashlib
import logging
import os
from pathlib import Path
import shutil
import sys
from urllib.request import urlopen

WORK = Path(__file__).resolve().parent / "work"
HOME = WORK / "mel-band"
if not HOME.exists() and (WORK / "listen" / "env").is_dir():
    HOME = WORK / "listen"
PYTHON = HOME / "env" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
MODELS = HOME / "models"
NAME = "mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956"
WEIGHTS = NAME + ".ckpt"
CONFIG = NAME + "_config.yaml"
FILES = {
    WEIGHTS: "1de20d459332fe8869aeb01327a31df0032262706e1365114e852dc271779813",
    CONFIG: "b35077d94861f068097cce1a5e54633c055e7dcc2613eade4e4dc7c7c9c3f48b",
}


def verify(install=False):
    for name, digest in FILES.items():
        path = MODELS / name
        candidate = path
        if install and not path.exists():
            MODELS.mkdir(parents=True, exist_ok=True)
            candidate = path.with_suffix(".part")
            url = "https://github.com/nomadkaraoke/python-audio-separator/releases/download/model-configs/"
            with urlopen(url + name, timeout=120) as response, candidate.open("wb") as dest:
                shutil.copyfileobj(response, dest)
        with candidate.open("rb") as handle:
            checksum = hashlib.sha256()
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                checksum.update(block)
        if checksum.hexdigest() != digest:
            raise ValueError(f"Mel-Band checksum mismatch for {candidate}")
        if candidate != path:
            candidate.replace(path)


def separate(directory):
    import torch
    from audio_separator.separator import Separator

    class KaraokeSeparator(Separator):
        def download_model_files(self, model_filename):
            # Skip the upstream registry and use only the verified local pair.
            return WEIGHTS, "MDXC", NAME, str(MODELS / WEIGHTS), str(MODELS / CONFIG)

    if not torch.cuda.is_available():
        raise ValueError("CUDA unavailable")
    verify()
    separator = KaraokeSeparator(model_file_dir=str(MODELS), output_dir=str(directory),
                                 output_format="FLAC", use_autocast=True,
                                 log_level=logging.WARNING)
    if separator.torch_device.type != "cuda":
        raise ValueError("Mel-Band requires a CUDA device")
    separator.load_model(model_filename=WEIGHTS)
    separator.separate(str(directory / "input.flac"),
                       custom_output_names={"Instrumental": "backing-track", "Vocals": "lead-vocal"})


if __name__ == "__main__":
    if sys.argv[1:] == ["--install"]:
        verify(install=True)
    else:
        separate(Path(sys.argv[1]))
