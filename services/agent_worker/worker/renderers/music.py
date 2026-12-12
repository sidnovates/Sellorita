"""A music bed for every Reel, synthesised in code and timed to the Reel's acts.

A silent Reel reads as unfinished. Stock music needs licences and a catalogue to manage;
here each track is synthesised with numpy in about a second, so it is original,
royalty-free by construction, needs no network and fits the video length exactly:

* four moods (upbeat, chill, festive, elegant), each with its own tempo, key, chord
  progression and instruments (plucked guitar, electric piano, bells, piano, pads, bass,
  drums or dhol-style percussion);
* the bar grid is shifted so a downbeat lands exactly on the end card (`cues[-1]`), and
  every act change gets a short riser into it and a soft impact on it, so cuts in the
  video land on the music;
* a small convolution reverb, a gentle fade-out, and FFmpeg's loudness normalisation
  (`loudnorm`, -15 LUFS) when it is muxed into the MP4.

Deterministic: the same mood, length and cues always give the same audio.
"""

from __future__ import annotations

import subprocess
import wave
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

import numpy as np

from common.logger import get_logger
from common.settings import get_settings
from worker.renderers.mock_media import RenderError

log = get_logger(__name__)

SR = 44100
Mood = Literal["upbeat", "chill", "festive", "elegant", "none"]
MOODS: tuple[str, ...] = ("upbeat", "chill", "festive", "elegant")

CHORDS = {
    "maj": (0, 4, 7), "min": (0, 3, 7), "maj7": (0, 4, 7, 11), "min7": (0, 3, 7, 10),
    "dom7": (0, 4, 7, 10), "sus4": (0, 5, 7), "add9": (0, 4, 7, 14),
}  # fmt: skip


@dataclass(frozen=True)
class Style:
    bpm: float
    key: int  # MIDI note of the tonic (octave of the chords)
    progression: tuple[tuple[int, str], ...]  # (semitones above key, chord quality) per bar
    reverb: float  # wet level


STYLES = {
    "upbeat": Style(116, 62, ((0, "maj"), (7, "maj"), (9, "min"), (5, "maj")), 0.16),
    "chill": Style(84, 65, ((2, "min7"), (7, "dom7"), (0, "maj7"), (9, "min7")), 0.24),
    "festive": Style(124, 64, ((0, "maj"), (9, "min"), (5, "maj"), (7, "maj")), 0.18),
    "elegant": Style(70, 58, ((0, "maj7"), (4, "min7"), (5, "maj7"), (7, "sus4")), 0.32),
}

# Tone keywords -> mood, for freeform Reels (template Reels get the mood from the LLM).
TONE_MOODS = (
    (("premium", "luxur", "elegan", "class", "sophisticat", "calm", "fine"), "elegant"),
    (("festiv", "celebrat", "diwali", "holi", "wedding", "tradition"), "festive"),
    (("chill", "cozy", "cosy", "relax", "cafe", "warm", "homely"), "chill"),
)


def mood_for_tone(tone: str) -> str:
    tone = tone.lower()
    return next((mood for words, mood in TONE_MOODS if any(w in tone for w in words)), "upbeat")


# --- DSP helpers ------------------------------------------------------------------------------


def hz(midi: float) -> float:
    return 440.0 * 2 ** ((midi - 69) / 12)


def _t(seconds: float) -> np.ndarray:
    return np.arange(int(seconds * SR)) / SR


def fft_filter(x: np.ndarray, lo: float | None = None, hi: float | None = None) -> np.ndarray:
    """Smooth 4th-order-like high/low pass applied in the frequency domain."""
    spectrum = np.fft.rfft(x, axis=0)
    f = np.fft.rfftfreq(x.shape[0], 1 / SR)
    gain = np.ones_like(f)
    if hi:
        gain /= 1 + (f / hi) ** 4
    if lo:
        gain /= 1 + (lo / np.maximum(f, 1e-3)) ** 4
    if x.ndim == 2:
        gain = gain[:, None]
    return np.fft.irfft(spectrum * gain, n=x.shape[0], axis=0)


def _env(n: int, attack: float, decay: float) -> np.ndarray:
    t = np.arange(n) / SR
    return np.minimum(1.0, t / max(attack, 1e-4)) * np.exp(-t / decay)


def _noise(seconds: float, rng: np.random.Generator) -> np.ndarray:
    return rng.uniform(-1, 1, int(seconds * SR))


# --- Instruments (mono, start at sample 0) ------------------------------------------------------


def pluck(freq: float, seconds: float, rng: np.random.Generator, bright: float = 0.5) -> np.ndarray:
    """Karplus-Strong string, vectorised one delay-line period at a time."""
    period = max(2, int(SR / freq))
    n = int(seconds * SR)
    out = np.zeros(n + period)
    out[:period] = fft_filter(rng.uniform(-1, 1, period), hi=2000 + 6000 * bright)
    decay = 0.996
    for start in range(period, n + period, period):
        prev = out[start - period : start]
        shifted = np.concatenate(([out[start - period - 1] if start > period else 0.0], prev[:-1]))
        block = decay * 0.5 * (prev + shifted)
        out[start : start + period] = block[: len(out) - start]
    return out[:n] * np.minimum(1.0, np.arange(n) / (0.002 * SR))


def bell(freq: float, seconds: float) -> np.ndarray:
    t = _t(seconds)
    index = 2.4 * np.exp(-t * 6)
    return np.sin(2 * np.pi * freq * t + index * np.sin(2 * np.pi * freq * 3.5 * t)) * _env(
        len(t), 0.002, 0.9
    )


def e_piano(freq: float, seconds: float) -> np.ndarray:
    t = _t(seconds)
    index = 1.6 * np.exp(-t * 4)
    tine = np.sin(2 * np.pi * freq * t + index * np.sin(2 * np.pi * freq * t))
    return (tine + 0.25 * np.sin(2 * np.pi * 2 * freq * t)) * _env(len(t), 0.004, 1.1)


def piano(freq: float, seconds: float) -> np.ndarray:
    t = _t(seconds)
    out = np.zeros_like(t)
    for k in range(1, 9):
        f = freq * k * (1 + 0.0004 * k * k)  # slight string stiffness
        if f > 9000:
            break
        out += np.sin(2 * np.pi * f * t) * np.exp(-t * (0.9 + 0.55 * k)) / k**1.3
    return out * np.minimum(1.0, t / 0.003)


def pad(freqs: list[float], seconds: float, attack: float = 0.35) -> np.ndarray:
    t = _t(seconds)
    out = np.zeros_like(t)
    for f0 in freqs:
        for detune in (-0.004, 0.004):
            f = f0 * (1 + detune)
            for k in range(1, 10):
                if f * k > 6000:
                    break
                out += np.sin(2 * np.pi * f * k * t + k) * np.exp(-k / 3.5) / k
    release = np.clip((seconds - t) / 0.4, 0, 1)
    return out * np.minimum(1.0, t / attack) * release / max(len(freqs), 1)


def bass(freq: float, seconds: float) -> np.ndarray:
    t = _t(seconds)
    tone = np.sin(2 * np.pi * freq * t) + 0.3 * np.sin(2 * np.pi * 2 * freq * t)
    release = np.clip((seconds - t) / 0.04, 0, 1)
    return np.tanh(1.4 * tone) * np.minimum(1.0, t / 0.004) * (0.6 + 0.4 * np.exp(-t * 6)) * release


@lru_cache
def _drums() -> dict[str, np.ndarray]:
    rng = np.random.default_rng(3)
    t = _t(0.45)
    kick = np.sin(2 * np.pi * np.cumsum(45 + 80 * np.exp(-t * 30)) / SR) * np.exp(-t * 8)
    kick += fft_filter(_noise(0.45, rng), lo=1500) * np.exp(-t * 300) * 0.25
    ts = _t(0.25)
    snare = fft_filter(_noise(0.25, rng), lo=900, hi=6000) * np.exp(-ts * 22)
    snare += np.sin(2 * np.pi * 190 * ts) * np.exp(-ts * 30) * 0.5
    clap = np.zeros(int(0.3 * SR))
    burst = fft_filter(_noise(0.3, rng), lo=900, hi=5000)
    for offset in (0.0, 0.011, 0.022):
        i = int(offset * SR)
        clap[i:] += burst[: len(clap) - i] * np.exp(-np.arange(len(clap) - i) / SR * 40)
    th = _t(0.12)
    hat = fft_filter(_noise(0.12, rng), lo=7000) * np.exp(-th * 55)
    shaker = fft_filter(_noise(0.12, rng), lo=5000) * np.minimum(1, th / 0.012) * np.exp(-th * 30)
    tt = _t(0.5)
    dhol_lo = np.sin(2 * np.pi * np.cumsum(70 + 40 * np.exp(-tt * 25)) / SR) * np.exp(-tt * 7)
    dhol_hi = np.sin(2 * np.pi * 210 * tt) * np.exp(-tt * 14) + 0.3 * fft_filter(
        _noise(0.5, rng), lo=1500, hi=4000
    ) * np.exp(-tt * 40)
    tr = _t(0.06)
    rim = fft_filter(_noise(0.06, rng), lo=1500, hi=7000) * np.exp(-tr * 90)
    return {"kick": kick, "snare": snare, "clap": clap, "hat": hat, "shaker": shaker,
            "dhol_lo": dhol_lo, "dhol_hi": dhol_hi, "rim": rim}  # fmt: skip


def _reverb(x: np.ndarray, seconds: float, rng: np.random.Generator) -> np.ndarray:
    t = _t(seconds)
    shape = np.exp(-t * 6.9 / seconds) * np.minimum(1, t / 0.01)
    ir = np.stack([fft_filter(_noise(seconds, rng), hi=5000) * shape for _ in range(2)], axis=1)
    size = 1 << int(np.ceil(np.log2(x.shape[0] + ir.shape[0])))
    wet = np.fft.irfft(np.fft.rfft(x, size, axis=0) * np.fft.rfft(ir, size, axis=0), size, axis=0)
    return wet[: x.shape[0]] / np.sqrt(np.sum(shape**2))


# --- Arrangement --------------------------------------------------------------------------------


class _Mix:
    def __init__(self, seconds: float) -> None:
        self.n = int(seconds * SR)
        self.dry = np.zeros((self.n, 2))
        self.send = np.zeros((self.n, 2))  # goes through the reverb

    def add(self, at: float, sound: np.ndarray, gain: float, pan: float = 0.0,
            reverb: float = 0.0) -> None:  # fmt: skip
        start = int(round(at * SR))
        if start >= self.n or start + len(sound) <= 0:
            return
        if start < 0:
            sound, start = sound[-start:], 0
        sound = sound[: self.n - start] * gain
        left, right = np.cos((pan + 1) * np.pi / 4), np.sin((pan + 1) * np.pi / 4)
        stereo = np.stack([sound * left, sound * right], axis=1) * np.sqrt(2)
        if pan:  # a few ms of delay on the far side widens the image (Haas effect)
            lag = int(abs(pan) * 0.012 * SR)
            far = 1 if pan < 0 else 0
            stereo[:, far] = np.concatenate([np.zeros(lag), stereo[: len(sound) - lag, far]])
        self.dry[start : start + len(sound)] += stereo
        if reverb:
            self.send[start : start + len(sound)] += stereo * reverb


def _chord_notes(style: Style, bar: int) -> tuple[int, list[int]]:
    root_offset, quality = style.progression[bar % len(style.progression)]
    root = style.key + root_offset
    if root > style.key + 6:
        root -= 12  # keep voicings close together
    return root, [root + i for i in CHORDS[quality]]


def synthesize(mood: str, seconds: float, cues: list[float] | None = None) -> np.ndarray:
    """Stereo float32 audio, shape (seconds * SR, 2), peak <= 0.9."""
    style = STYLES[mood]
    cues = sorted(c for c in (cues or []) if 0 < c < seconds)
    rng = np.random.default_rng(len(mood) * 1009 + int(seconds * 10))
    beat = 60 / style.bpm
    bar_len = 4 * beat
    step = beat / 4
    # Music time = video time + phase, chosen so a bar starts exactly on the last cue.
    phase = (-cues[-1]) % bar_len if cues else 0.0
    mix = _Mix(seconds)
    drums = _drums()

    first_step = int(np.floor(phase / step))
    last_step = int(np.ceil((seconds + phase) / step))
    for s in range(first_step, last_step + 1):
        at = s * step - phase
        bar, pos = divmod(s, 16)  # pos: 16th note within the bar
        root, notes = _chord_notes(style, bar)
        swing = step * 0.18 if mood == "chill" and pos % 2 else 0.0
        at += swing

        if mood == "upbeat":
            if pos % 4 == 0:
                mix.add(at, drums["kick"], 0.5)
            if pos in (4, 12):
                mix.add(at, drums["clap"], 0.5, reverb=0.3)
            if pos % 2 == 0:
                mix.add(at, drums["hat"], 0.3 if pos % 4 == 2 else 0.14, pan=0.3)
            if pos % 2 == 0:
                arp = notes[(pos // 2) % len(notes)] + 12
                mix.add(at, pluck(hz(arp), beat * 1.5, rng, 0.9), 0.6, pan=-0.35, reverb=0.4)
            if pos % 2 == 0:
                mix.add(at, bass(hz(root - 12), step * 1.8), 0.22)
            if pos == 0:
                mix.add(at, pad([hz(n) for n in notes], bar_len), 0.24, reverb=0.6)
        elif mood == "chill":
            if pos in (0, 10):
                mix.add(at, drums["kick"], 0.42)
            if pos in (4, 12):
                mix.add(at, drums["rim"], 0.45, pan=0.15, reverb=0.4)
            if pos % 2 == 0:
                mix.add(at, drums["hat"], 0.2 if pos % 4 else 0.12, pan=0.35)
            if pos in (0, 6):
                for i, note in enumerate(notes):
                    mix.add(at + i * 0.012, e_piano(hz(note + 12), beat * 3), 0.2,
                            pan=-0.2 + 0.13 * i, reverb=0.6)  # fmt: skip
            if pos in (0, 7, 10):
                mix.add(at, bass(hz(root - 12), beat * 1.2), 0.24)
        elif mood == "festive":
            if pos in (0, 6, 8, 11):
                mix.add(at, drums["dhol_lo"], 0.45)
            if pos in (3, 10, 14):
                mix.add(at, drums["dhol_hi"], 0.5, pan=0.2)
            if pos in (4, 12):
                mix.add(at, drums["clap"], 0.42, reverb=0.3)
            mix.add(at, drums["shaker"], 0.18 if pos % 2 else 0.26, pan=-0.3)
            scale = [0, 2, 4, 7, 9]  # major pentatonic over the chord root
            if pos % 2 == 0:
                note = style.key + 12 + scale[(pos // 2 + bar * 3) % 5] + (12 if pos >= 8 else 0)
                mix.add(at, bell(hz(note), beat * 1.2), 0.26, pan=0.35, reverb=0.5)
            if pos in (0, 8):
                mix.add(at, bass(hz(root - 12), beat * 1.8), 0.24)
            if pos == 0:
                mix.add(at, pad([hz(n) for n in notes], bar_len), 0.13, reverb=0.6)
        else:  # elegant
            if pos % 2 == 0:
                pattern = [0, 1, 2, 3, 2, 1, 2, 3]
                note = notes[pattern[(pos // 2) % 8] % len(notes)] + (12 if pos >= 8 else 0)
                mix.add(at, piano(hz(note), beat * 2.5), 0.26, pan=-0.15, reverb=0.7)
            if pos == 0:
                mix.add(at, piano(hz(root - 12), bar_len), 0.3, reverb=0.6)
                mix.add(at, pad([hz(n) for n in notes], bar_len, attack=0.9), 0.14, reverb=0.8)

    for cue in cues:  # a riser into every act change, and an impact on it
        rise = 0.6 if mood != "elegant" else 0.9
        t = _t(rise)
        swell = fft_filter(_noise(rise, rng), lo=400, hi=6000) * (t / rise) ** 3
        mix.add(cue - rise, swell, 0.18 if mood != "elegant" else 0.1, reverb=0.5)
        boom = drums["kick"] if mood != "elegant" else drums["dhol_lo"]
        mix.add(cue, boom, 0.6 if mood != "elegant" else 0.35, reverb=0.8)

    out = mix.dry + _reverb(mix.send, 1.6 if mood == "elegant" else 1.1, rng) * style.reverb
    out = fft_filter(out, lo=30)  # no sub-sonic rumble
    fade = np.clip((seconds - _t(seconds)) / 1.2, 0, 1)[:, None]
    fade *= np.clip(_t(seconds) / 0.05, 0, 1)[:, None]
    out = np.tanh(out * 1.1) * fade
    peak = float(np.max(np.abs(out))) or 1.0
    return (out * (0.9 / peak)).astype(np.float32)


def write_wav(path: Path, audio: np.ndarray) -> Path:
    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(SR)
        wav.writeframes(pcm.tobytes())
    return path


def add_music(video: Path, out_path: Path, *, mood: str, seconds: float,
              cues: list[float]) -> Path:  # fmt: skip
    """Mux a synthesised bed for `mood` under `video` (AAC, loudness-normalised)."""
    if mood not in STYLES:
        raise ValueError(f"unknown mood {mood!r}")
    wav = write_wav(video.with_suffix(".music.wav"), synthesize(mood, seconds, cues))
    settings = get_settings()
    args = [
        settings.ffmpeg_binary, "-y", "-loglevel", "error", "-i", str(video), "-i", str(wav),
        "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k",
        "-af", "loudnorm=I=-15:TP=-1.5:LRA=11", "-ar", str(SR), "-shortest",
        "-movflags", "+faststart", str(out_path),
    ]  # fmt: skip
    try:
        result = subprocess.run(args, capture_output=True, text=True,
                                timeout=settings.render_timeout_seconds)  # fmt: skip
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise RenderError(f"ffmpeg could not add music: {exc}") from exc
    if result.returncode != 0:
        raise RenderError(f"ffmpeg could not add music: {result.stderr.strip()[-400:]}")
    log.info("music_added", mood=mood, seconds=seconds, cues=cues)
    return out_path
