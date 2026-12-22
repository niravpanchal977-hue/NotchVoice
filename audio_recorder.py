import os
import tempfile
import threading
from pathlib import Path
from typing import List, Optional

import numpy as np
import sounddevice as sd
import soundfile as sf

SAMPLE_RATE = 16000
CHANNELS = 1


class AudioRecorder:
    """Thread-safe microphone recorder writing 16 kHz mono WAV temp files."""

    def __init__(self, sample_rate: int = SAMPLE_RATE, channels: int = CHANNELS) -> None:
        self.sample_rate = sample_rate
        self.channels = channels
        self._lock = threading.Lock()
        self._stream: Optional[sd.InputStream] = None
        self._frames: List[np.ndarray] = []
        self._path: Optional[Path] = None
        self._sample_count = 0
        self.level = 0.0  # smoothed mic loudness 0..1 for the notch waveform

    def _callback(self, indata, frames, time_info, status) -> None:
        if status:
            print(f"[audio] status: {status}")
        if indata.size:
            copy = indata.copy()
            with self._lock:
                self._frames.append(copy)
                self._sample_count += int(indata.shape[0])
            peak = float(np.max(np.abs(indata)))
            rms = float(np.sqrt(np.mean(np.square(indata))))
            # Blend RMS + peak for responsive, natural-looking speech bars.
            target = min(1.0, rms * 5.2 + peak * 0.9)
            self.level = target if target > self.level else self.level * 0.80

    def start(self) -> None:
        with self._lock:
            self._frames = []
            self._sample_count = 0
            self.level = 0.0
            stream = sd.InputStream(
                samplerate=self.sample_rate,
                channels=self.channels,
                dtype="float32",
                callback=self._callback,
            )
            self._stream = stream
        try:
            stream.start()
        except Exception:
            with self._lock:
                self._stream = None
            try:
                stream.close()
            except Exception:
                pass
            raise

    def stop(self) -> Path:
        with self._lock:
            stream = self._stream
            self._stream = None
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()

        with self._lock:
            frames = self._frames
            self._frames = []
            self._sample_count = 0

        if frames:
            audio = np.concatenate(frames, axis=0)
        else:
            audio = np.zeros((0, self.channels), dtype=np.float32)

        path = tempfile_path()
        sf.write(path, audio, self.sample_rate)
        self._path = Path(path)
        self.level = 0.0
        return self._path

    @property
    def duration_seconds(self) -> float:
        with self._lock:
            return self._sample_count / float(self.sample_rate) if self.sample_rate else 0.0

    @property
    def path(self) -> Optional[Path]:
        return self._path


def tempfile_path(suffix: str = ".wav", prefix: str = "dictation_") -> str:
    fd, path = tempfile.mkstemp(suffix=suffix, prefix=prefix)
    os.close(fd)
    return path
