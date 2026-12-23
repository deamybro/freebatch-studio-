"""Optional Kokoro narration using a locally installed voice pack."""

from __future__ import annotations

import re
import sys
import threading
import wave
from pathlib import Path
from zipfile import BadZipFile, ZipFile


class LocalNarrationError(RuntimeError):
    pass


class KokoroNarrator:
    def __init__(self, bundle: Path) -> None:
        self.bundle = bundle
        self.model = bundle / "kokoro-v1.0.fp16.onnx"
        self.pack = bundle / "voices-v1.0.bin"
        self._engine = None
        self._lock = threading.Lock()
        self.voices = self._voice_names()

    def _voice_names(self) -> tuple[str, ...]:
        if not self.model.is_file() or not (self.bundle / "runtime" / "kokoro_onnx").is_dir():
            return ()
        try:
            with ZipFile(self.pack) as pack:
                return tuple(sorted(name[:-4] for name in pack.namelist()
                                    if re.fullmatch(r"[ab][fm]_[a-z]+\.npy", name)))
        except (OSError, BadZipFile):
            return ()

    def synthesize(self, text: str, destination: Path, voice: str, pace: str | None) -> Path:
        if voice not in self.voices:
            raise LocalNarrationError("This Kokoro voice is not installed on the Studio server.")
        with self._lock:
            runtime = str(self.bundle / "runtime")
            if runtime not in sys.path:
                sys.path.append(runtime)
            try:
                import numpy as np
                import onnxruntime as ort
                from kokoro_onnx import Kokoro

                if self._engine is None:
                    options = ort.SessionOptions()
                    options.intra_op_num_threads = 4
                    options.inter_op_num_threads = 1
                    options.log_severity_level = 3
                    session = ort.InferenceSession(str(self.model), sess_options=options,
                                                   providers=["CPUExecutionProvider"])
                    self._engine = Kokoro.from_session(session, str(self.pack))
                speed = {"Measured": 0.9, "Conversational": 0.98, "Brisk": 1.08}.get(pace, 0.98)
                language = "en-gb" if voice.startswith("b") else "en-us"
                audio, rate = self._engine.create(text, voice=voice, speed=speed, lang=language)
                samples = np.asarray(audio).reshape(-1)
                if not samples.size or not np.isfinite(samples).all() or not np.any(samples):
                    raise LocalNarrationError("Kokoro returned no usable speech.")
                pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes()
                destination.parent.mkdir(parents=True, exist_ok=True)
                temporary = destination.with_suffix(".part.wav")
                try:
                    with wave.open(str(temporary), "wb") as handle:
                        handle.setparams((1, 2, int(rate), 0, "NONE", "not compressed"))
                        handle.writeframes(pcm)
                    temporary.replace(destination)
                finally:
                    temporary.unlink(missing_ok=True)
            except LocalNarrationError:
                raise
            except Exception as exc:
                raise LocalNarrationError("Kokoro could not generate this voice take.") from exc
        return destination
