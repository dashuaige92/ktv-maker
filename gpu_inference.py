"""Local Oracle inference socket relayed over the restricted PC SSH session.

Only mono 16 kHz float samples cross the bridge. The PC cannot select files,
lyrics, models by path, or publication actions. One response per request.
"""
import hashlib
import json
import logging
import os
from pathlib import Path
import socket
import struct
import sys
import time

ROOT = Path(__file__).resolve().parent
SOCKET = ROOT / "work" / "inference.sock"
MODES = {"medium-ja", "medium-auto", "base-ja", "base-auto", "nextfire"}
LIMIT = 16_000 * 610 * 4
HEADER = struct.Struct("!I32s")
LOG = logging.getLogger(__name__)


def send(stream, data):
    if not 0 < len(data) <= LIMIT:
        raise ValueError("Invalid inference size")
    stream.write(HEADER.pack(len(data), hashlib.sha256(data).digest()))
    stream.write(data)
    stream.flush()


def receive(stream):
    header = stream.read(HEADER.size)
    if len(header) != HEADER.size:
        raise EOFError("Inference stream ended")
    size, checksum = HEADER.unpack(header)
    if not 0 < size <= LIMIT:
        raise ValueError("Invalid inference size")
    data = stream.read(size)
    if hashlib.sha256(data).digest() != checksum or len(data) != size:
        raise ValueError("Incomplete inference frame")
    return data


def relay():
    from filelock import FileLock
    with FileLock(str(SOCKET) + ".lock", timeout=1), socket.socket(socket.AF_UNIX) as server:
        SOCKET.unlink(missing_ok=True)
        server.bind(str(SOCKET))
        SOCKET.chmod(0o600)
        server.listen(4)
        server.settimeout(15)
        try:
            while True:
                try:
                    conn, _ = server.accept()
                except socket.timeout:
                    send(sys.stdout.buffer, b"ping")
                    if receive(sys.stdin.buffer) != b"pong":
                        raise ValueError("Invalid heartbeat")
                    continue
                with conn, conn.makefile("rwb") as stream:
                    conn.settimeout(180)
                    try:
                        data = receive(stream)
                    except (EOFError, OSError, ValueError):
                        continue
                    send(sys.stdout.buffer, data)
                    result = receive(sys.stdin.buffer)
                    try:
                        send(stream, result)
                    except OSError:
                        pass  # An optional repair may already have timed out.
        finally:
            SOCKET.unlink(missing_ok=True)


def request(mode, audio):
    import numpy as np
    if mode not in MODES or audio.ndim != 1 or not len(audio) or (
            mode == "nextfire" and not 400 <= len(audio) <= 960000):
        raise ValueError("Invalid inference request")
    data = mode.encode() + b"\n" + np.asarray(audio, dtype="<f4").tobytes()
    started = time.monotonic()
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(150)
        conn.connect(str(SOCKET))
        with conn.makefile("rwb") as stream:
            send(stream, data)
            reply = receive(stream)
    if reply[:32] != hashlib.sha256(data).digest():
        raise ValueError("Stale GPU response")
    payload = reply[32:]
    if mode == "nextfire":
        import torch
        frames = (len(audio) - 400) // 320 + 1
        values = np.frombuffer(payload, dtype="<f4").reshape(frames, 32)
        if not np.isfinite(values).all() or not np.allclose(np.exp(values).sum(1), 1, atol=.002):
            raise ValueError("Invalid NextFire emissions")
        return torch.from_numpy(values.copy())
    words = json.loads(payload)
    if not isinstance(words, list) or len(words) > 30000:
        raise ValueError("Invalid GPU transcript")
    for row in words:
        if not isinstance(row, list) or len(row) != 3:
            raise ValueError("Invalid GPU word")
        start, end, word = row
        if not (isinstance(word, str) and len(word) <= 2048 and
                0 <= start <= end <= len(audio)/16000 + 2):
            raise ValueError("Invalid GPU timestamps")
    LOG.info("PC GPU %s returned %d words in %.1fs", mode, len(words), time.monotonic()-started)
    return words


def remote(mode, audio):
    if os.getenv("KTV_INFERENCE_REMOTE") == "1":
        try:
            return request(mode, audio)
        except (OSError, EOFError, TypeError, ValueError, RuntimeError) as error:
            LOG.warning("PC GPU %s unavailable, using local inference (%s)", mode, error)
    return None


def ctc(config, local):
    """Keep decoding, targets, forced alignment and verification on Oracle."""
    from lyric_align.languages import LANGUAGES
    path = config.models.ctc_model_path
    if (os.getenv("KTV_INFERENCE_REMOTE") != "1" or config.sample_rate != 16000 or not path or
            Path(path).resolve() != (ROOT / "work/models/nextfire").resolve() or
            LANGUAGES[config.language].acoustic_model == "mms_fa"):
        return local(config)
    vocab = json.loads((Path(path) / "vocab.json").read_text())
    added = Path(path) / "added_tokens.json"
    if added.exists():
        vocab.update(json.loads(added.read_text()))
    fallback = None

    def emit(samples):
        nonlocal fallback
        output = remote("nextfire", samples) if fallback is None else None
        if output is not None:
            return output
        if fallback is None:
            fallback = local(config)[0]
        return fallback(samples)

    return emit, vocab, vocab["[PAD]"]


def install_ctc():
    # lyric_align's preparation and offset stages call this module hook internally.
    if os.getenv("KTV_INFERENCE_REMOTE") == "1":
        import lyric_align.stages as stages
        original = stages._ctc_inference
        stages._ctc_inference = lambda config: ctc(config, original)


class CUDA:
    def __init__(self, models):
        self.models = models
        self.name = self.engine = None

    def load(self, name):
        import torch
        if name == self.name:
            return
        self.engine = self.name = None
        torch.cuda.empty_cache()
        if name == "nextfire":
            from transformers import AutoProcessor, AutoModelForCTC
            model = self.models / name
            processor = AutoProcessor.from_pretrained(model, local_files_only=True)
            engine = AutoModelForCTC.from_pretrained(model, local_files_only=True).cuda().eval()
            self.engine = processor, engine
        else:
            from faster_whisper import WhisperModel
            model = (ROOT / "work/whisper-base" if name == "base" else
                     self.models / "whisper/models--Systran--faster-whisper-medium/snapshots/08e178d48790749d25932bbc082711ddcfdfbc4f")
            self.engine = WhisperModel(str(model), device="cuda", compute_type="int8_float16",
                                       local_files_only=True)
        self.name = name
        LOG.info("Loaded %s on CUDA", name)

    def run(self, data):
        import numpy as np
        import torch
        mode, samples = data.split(b"\n", 1)
        mode = mode.decode()
        if mode not in MODES:
            raise ValueError("Invalid model")
        audio = np.frombuffer(samples, dtype="<f4").copy()
        if not len(audio) or not np.isfinite(audio).all():
            raise ValueError("Invalid samples")
        name = mode.split("-")[0]
        self.load(name)
        if mode == "nextfire":
            processor, engine = self.engine
            with torch.inference_mode():
                inputs = processor(audio, sampling_rate=16000, return_tensors="pt")
                logits = engine(**{k: v.cuda() for k, v in inputs.items()}).logits[0]
                return torch.log_softmax(logits, dim=-1).cpu().numpy().astype("<f4").tobytes()
        segments, _ = self.engine.transcribe(audio, language="ja" if mode.endswith("-ja") else None,
                                             beam_size=1 if name == "base" else 5,
                                             word_timestamps=True, condition_on_previous_text=False)
        return json.dumps([(w.start, w.end, w.word) for s in segments for w in s.words or []]).encode()


def client(host, models):
    import subprocess
    from filelock import FileLock
    ssh = Path.home() / ".ssh"
    command = ["ssh.exe", "-T", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
               "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={ssh / 'ktv-oracle.pending'}",
               "-o", "ServerAliveInterval=20", "-o", "ServerAliveCountMax=3", "-o", "ConnectTimeout=15",
               "-i", ssh / "ktv-gpu", host, "inference-v1"]
    with FileLock(str(ROOT / "work/inference-client.lock"), timeout=0):
        engine = CUDA(models)
        last_use = time.monotonic()
        while True:
            try:
                with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      creationflags=subprocess.CREATE_NO_WINDOW) as proc:
                    try:
                        LOG.info("Connecting inference relay")
                        while True:
                            data = receive(proc.stdout)
                            if data == b"ping":
                                if engine.name and time.monotonic() - last_use > 45:
                                    import torch
                                    engine = CUDA(models)
                                    torch.cuda.empty_cache()
                                send(proc.stdin, b"pong")
                                continue
                            started = time.monotonic()
                            result = engine.run(data)
                            last_use = time.monotonic()
                            send(proc.stdin, hashlib.sha256(data).digest() + result)
                            LOG.info("%s %.1fs audio in %.2fs", engine.name, len(data)/64000,
                                     time.monotonic()-started)
                    finally:
                        if proc.poll() is None:
                            proc.kill()
            except Exception:
                LOG.exception("Reconnecting inference relay")
                time.sleep(5)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("host")
    parser.add_argument("models", type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT / "work/infer-deps"))
    logging.basicConfig(filename=ROOT / "work/inference-client.log", level=logging.INFO,
                        format="%(asctime)s %(message)s")
    import torch
    lib = str(Path(torch.__file__).parent / "lib")
    os.environ["PATH"] = lib + os.pathsep + os.environ["PATH"]
    dlls = os.add_dll_directory(lib)
    if args.host == "test":
        import numpy as np
        gpu = CUDA(args.models)
        for mode in ("nextfire", "base-ja", "medium-auto"):
            result = gpu.run(mode.encode() + b"\n" + np.zeros(32000, dtype="<f4").tobytes())
            print(mode, len(result))
    else:
        client(args.host, args.models)
