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


FULL_VOCAL_FILES = {
    "MelBandRoformer.ckpt": "87201f4d31afb5bc79993230fc49446918425574db48c01c405e44f365c7559e",
    "config.yaml": "4e7958b9ee02189ea48f4f4e300b72c56f9d2871386186b1ca3731e85ee435fb",
}


def verify(install=False, *, full_vocal=False):
    models = MODELS / "full-vocal" if full_vocal else MODELS
    files = FULL_VOCAL_FILES if full_vocal else FILES
    for name, digest in files.items():
        path = models / name
        if full_vocal and not path.is_file():
            raise ValueError(f"Full-vocal weights/config missing: {path}. See README.md.")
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


def separate(directory, *, full_vocal=False):
    import torch
    from audio_separator.separator import Separator

    models = MODELS / "full-vocal" if full_vocal else MODELS
    weights, config = FULL_VOCAL_FILES if full_vocal else FILES

    class VocalSeparator(Separator):
        def download_model_files(self, model_filename):
            # Skip the upstream registry and use only the verified local pair.
            name = "Kimberley Jensen Vocals" if full_vocal else NAME
            return weights, "MDXC", name, str(models / weights), str(models / config)

    if not torch.cuda.is_available():
        raise ValueError("CUDA unavailable")
    verify(full_vocal=full_vocal)
    separator = VocalSeparator(model_file_dir=str(models), output_dir=str(directory),
                               output_format="FLAC", use_autocast=True,
                               output_single_stem="Vocals" if full_vocal else None,
                               log_level=logging.WARNING)
    if separator.torch_device.type != "cuda":
        raise ValueError("Mel-Band requires a CUDA device")
    separator.load_model(model_filename=weights)
    names = ({"Vocals": "full-vocal"} if full_vocal
             else {"Instrumental": "backing-track", "Vocals": "lead-vocal"})
    separator.separate(str(directory / "input.flac"), custom_output_names=names)


if __name__ == "__main__":
    if sys.argv[1:] == ["--install"]:
        verify(install=True)
    else:
        separate(Path(sys.argv[1]), full_vocal=sys.argv[2:] == ["--full-vocal"])
