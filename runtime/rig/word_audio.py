#!/usr/bin/env -S python3 -I
"""Hours of made-up words, and the ear that hears them again. Needs numpy, and ffmpeg for any file.

A word is three tones of 90 ms, distinct and from the grid of fixture_audio, so a word cut in two is no
word any more. The words come as speech does: gaps of 80 to 200 ms, a pause every few words, now and
then a minute of silence, and ten minutes of every half hour without any pause. Some are said louder
than others, all of them softly, over a faint noise.

  word_audio.py gen OUT.opus|OUT.wav SECONDS [SEED]    prints the words said, on one line
  word_audio.py hear FILE                              prints the words heard, on one line
"""
import os
import subprocess
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fixture_audio import GRID, N_TRIPLES, _ID_OF, triple_of  # noqa: E402

RATE = 16000
TONE = 1440
FADE = 80
NOISE = 10 ** (-85 / 20)


def spoken(seconds, seed=1):
    """The words, and the sample at which each begins."""
    draw = np.random.default_rng(seed)
    at, words, starts = RATE // 2, [], []
    until_pause = 8
    while at < (seconds - 2) * RATE:
        words.append(int(draw.integers(N_TRIPLES)))
        starts.append(at)
        at += 3 * TONE + int(draw.integers(80, 200)) * RATE // 1000
        until_pause -= 1
        breathless = at // RATE % 1800 >= 1200
        if until_pause <= 0 and not breathless:
            until_pause = int(draw.integers(5, 20))
            at += int(draw.integers(400, 1500)) * RATE // 1000
            if draw.random() < 0.01:
                at += 60 * RATE
    return words, starts


def samples(seconds, seed=1):
    """The sound, a minute at a time, as 16-bit samples; the words are those of spoken()."""
    words, starts = spoken(seconds, seed)
    draw = np.random.default_rng(seed + 1000)
    time = np.arange(TONE) / RATE
    envelope = np.minimum(1, np.minimum(np.arange(TONE), np.arange(TONE)[::-1]) / FADE)
    tones = [np.sin(2 * np.pi * frequency * time) * envelope for frequency in GRID]
    total, minute, carried, index = seconds * RATE, 60 * RATE, np.zeros(3 * TONE), 0
    for begin in range(0, total, minute):
        length = min(minute, total - begin)
        sound = np.zeros(length + 3 * TONE)
        sound[:3 * TONE] += carried
        while index < len(words) and starts[index] < begin + length:
            level = 10 ** (draw.uniform(-46, -24) / 20) * np.sqrt(2)
            word = np.concatenate([tones[tone] for tone in triple_of(words[index])])
            offset = starts[index] - begin
            sound[offset:offset + 3 * TONE] += level * word
            index += 1
        carried = sound[length:].copy()
        sound = sound[:length] + draw.normal(0, NOISE, length)
        yield np.clip(sound * 32768, -32768, 32767).astype("<i2").tobytes()


def write(path, seconds, seed=1):
    """Writes the sound, Opus as the recorder makes it or WAV by the name, and returns its words."""
    encode = [] if path.endswith(".wav") else ["-c:a", "libopus", "-application", "voip", "-b:a", "24k",
                                               "-ar", "48000", "-f", "ogg"]
    with subprocess.Popen(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "s16le", "-ar", str(RATE),
                           "-ac", "1", "-i", "pipe:0", *encode, path], stdin=subprocess.PIPE) as p:
        for piece in samples(seconds, seed):
            p.stdin.write(piece)
        p.stdin.close()
        if p.wait():
            raise RuntimeError("ffmpeg could not write " + path)
    return spoken(seconds, seed)[0]


def heard(pcm, rate=RATE):
    """The words in 16-bit samples, each whole word once and in its order; what is left of a word that
    was cut is written as a question mark."""
    sound = np.frombuffer(pcm[:len(pcm) // 2 * 2], dtype="<i2").astype(np.float32) / 32768
    window, hop = rate * 30 // 1000, rate // 100
    taper = np.hanning(window).astype(np.float32)
    turn = 2 * np.pi * np.outer(np.arange(window), GRID) / rate
    basis = np.concatenate([np.cos(turn), np.sin(turn)], axis=1).astype(np.float32) * taper[:, None]
    labels = []
    for begin in range(0, max(0, len(sound) - window + 1), 6000 * hop):
        piece = sound[begin:begin + 6000 * hop + window - hop]
        frames = np.lib.stride_tricks.sliding_window_view(piece, window)[::hop]
        energy = ((frames * taper) ** 2).sum(axis=1)
        turned = frames @ basis
        power = turned[:, :len(GRID)] ** 2 + turned[:, len(GRID):] ** 2
        best = power.argmax(axis=1)
        purity = power.max(axis=1) / (energy * (taper.sum() ** 2 / (2 * (taper ** 2).sum())) + 1e-12)
        loud = energy / (taper ** 2).sum() > 10 ** (-60 / 10)
        labels.append(np.where(loud & (purity > 0.45), best, -1))
    labels = np.concatenate(labels) if labels else np.zeros(0, int)
    edges = np.flatnonzero(np.diff(labels)) + 1
    begins, ends = np.concatenate([[0], edges]), np.concatenate([edges, [len(labels)]])
    words, word, last = [], [], None

    def said():
        if word:
            words.append(str(_ID_OF.get(tuple(word), "?")) if len(word) == 3 else "?")
            word.clear()
    for begin, end in zip(begins, ends):
        if len(labels) == 0 or labels[begin] < 0 or end - begin < 3:
            continue
        if last is not None and begin - last > 3:
            said()
        word.append(int(labels[begin]))
        last = end
    said()
    return words


def pcm_of(path, given=None):
    """The samples of an Opus file, by libopus, as a service has them: the decoder that is ffmpeg's own blurs
    a few words in ten thousand."""
    decoded = subprocess.run(["ffmpeg", "-v", "error", "-c:a", "libopus", "-i", path, "-f", "s16le", "-ac", "1",
                              "-ar", str(RATE), "-"], input=given or b"", capture_output=True)
    if decoded.returncode:
        raise RuntimeError("ffmpeg could not read %s: %s" % (path, decoded.stderr.decode(errors="replace")))
    return decoded.stdout


def pcm_of_bytes(blob):
    return pcm_of("pipe:0", blob)


if __name__ == "__main__":
    if sys.argv[1] == "gen":
        print(*write(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]) if len(sys.argv) > 4 else 1))
    else:
        print(*heard(pcm_of(sys.argv[2])))
