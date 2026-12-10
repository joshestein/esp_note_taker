"""Speech-to-text: Parakeet TDT 0.6B v3 through onnx-asr, on the CPU.

Long audio is cut into pieces of at most MAX_PIECE_S. Unchunked recognition
on a 103 s file ran a 24 GB Mac out of memory: attention memory grows with
the square of the length. Each cut is at the quietest moment near the end of
the piece, so cuts land in pauses, not in words.
"""

import wave
from pathlib import Path

import numpy as np

MODEL_ID = "nemo-parakeet-tdt-0.6b-v3"
MAX_PIECE_S = 60.0
# Where to look for a quiet cut: the last SEARCH_S seconds of each piece.
SEARCH_S = 15.0
FRAME_S = 0.1


def load_model(threads: int):
    # Imported here so tests of the pure helpers below need no model.
    import onnx_asr
    import onnxruntime as rt

    opts = rt.SessionOptions()
    opts.intra_op_num_threads = threads
    opts.inter_op_num_threads = 1
    return onnx_asr.load_model(
        MODEL_ID, sess_options=opts, providers=["CPUExecutionProvider"]
    )


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    """Mono 16-bit PCM WAV as float32 in [-1, 1], and its sample rate.

    Anything else raises, which makes the Capture a Broken Capture.
    """
    with wave.open(str(path), "rb") as w:
        if w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError(
                f"expected mono 16-bit PCM, got {w.getnchannels()} channel(s), "
                f"{8 * w.getsampwidth()}-bit"
            )
        rate = w.getframerate()
        frame_count = w.getnframes()
        frames = w.readframes(frame_count)
        if not frame_count or len(frames) != frame_count * w.getsampwidth():
            raise ValueError("empty or incomplete WAV sample data")
    audio = np.frombuffer(frames, dtype="<i2").astype(np.float32)
    audio /= 32768.0  # in place: no second full-length copy
    return audio, rate


def cut_points(audio: np.ndarray, rate: int) -> list[int]:
    """Sample offsets [0, ..., len(audio)] that split audio into pieces.

    Every piece is at most MAX_PIECE_S long. Each cut is at the centre of the
    quietest FRAME_S frame in the last SEARCH_S seconds of its piece.
    """
    max_n = int(MAX_PIECE_S * rate)
    search_n = int(SEARCH_S * rate)
    frame_n = max(1, int(FRAME_S * rate))
    cuts = [0]
    start = 0
    while len(audio) - start > max_n:
        lo = start + max_n - search_n
        window = audio[lo : start + max_n]
        frames = len(window) // frame_n
        energy = (window[: frames * frame_n].reshape(frames, frame_n) ** 2).mean(axis=1)
        start = lo + int(energy.argmin()) * frame_n + frame_n // 2
        cuts.append(start)
    cuts.append(len(audio))
    return cuts


def transcribe(model, path: Path) -> str:
    audio, rate = read_wav(path)
    cuts = cut_points(audio, rate)
    min_n = int(FRAME_S * rate)
    # One piece at a time: a batch would hold every piece's activations at once.
    # A piece shorter than one frame holds no speech (an empty WAV has none).
    texts = (
        model.recognize(audio[a:b], sample_rate=rate).strip()
        for a, b in zip(cuts, cuts[1:])
        if b - a >= min_n
    )
    return " ".join(t for t in texts if t)
