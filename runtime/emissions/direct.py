#!/usr/bin/env python3
"""Black-box Listener emission checks; no recorder or audio device is opened."""
import json
import base64
import hashlib
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
RIG = HERE.parent / "rig"
sys.path.insert(0, str(RIG))
import rig as R  # noqa: E402


# The emission lane's write and read timeout, in seconds, given to the probe: longer than any case
# below, whose own deadlines (the probe's TIMEOUT_SECONDS) are what the cases judge.
EMISSION_TIMEOUT_SECONDS = 30


def wait_for(probe, seconds=5):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        found = probe()
        if found:
            return found
        time.sleep(.02)
    raise AssertionError("expected fixture event did not arrive")


def events(kind=None):
    path = Path(R.WS_LOG)
    rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
    return [row for row in rows if kind is None or row.get("event") == kind]


def samples(sound_seconds=.35, quiet_seconds=.3):
    sound = [0.2 * math.sin(2 * math.pi * 440 * i / 48_000)
             for i in range(round(sound_seconds * 48_000))]
    quiet = [0.0] * round(quiet_seconds * 48_000)
    return b"".join(struct.pack("<f", x) for x in sound + quiet)


def padding_case():
    """Exact f32 source and its exact 24 kHz PCM16 provider spans."""
    sound_frames = 120 * 48
    quiet_frames = 300 * 48
    tail_frames = 37 * 48
    source = (struct.pack("<f", .25) * sound_frames +
              struct.pack("<f", 0.) * quiet_frames +
              struct.pack("<f", -.25) * tail_frames)
    first = struct.pack("<h", 8192) * (sound_frames // 2)
    first += struct.pack("<h", 0) * (quiet_frames // 2)
    tail = struct.pack("<h", -8192) * (tail_frames // 2)
    minimum_samples = 127 * 24
    padded = tail + bytes(2 * (minimum_samples - len(tail) // 2))
    return source, first, tail, padded


def silent_tail_case():
    """One voiced span followed by a wholly quiet uncommitted tail."""
    sound_frames = 120 * 48
    pause_frames = 300 * 48
    tail_frames = 37 * 48
    source = (struct.pack("<f", .25) * sound_frames +
              struct.pack("<f", 0.) * (pause_frames + tail_frames))
    committed = (struct.pack("<h", 8192) * (sound_frames // 2) +
                 struct.pack("<h", 0) * (pause_frames // 2))
    return source, committed


class Direct:
    def __init__(self, binary):
        self.binary = binary
        self.rig = R.Rig("emission-direct")
        self.probes = []
        self.live = Path(R.RUN) / "live"
        self.live.mkdir(parents=True, exist_ok=True)

    def start(self):
        self.rig.prepare()
        self.live.mkdir(parents=True, exist_ok=True)
        self.rig.start_realtime()
        # The Translator follows configuration through the Nexus it is paired with, but no
        # ordinary request is made and the configured nonexistent source is never opened.
        config = R.config_datom(live=True)
        self.rig.start_pair("Create", 16, config)

    def plan(self, mode, transcripts, **options):
        self.rig.set_realtime_plan(mode, transcripts, **options)

    def probe(self, job, timeout=4, shortest=0, directory=None):
        environment = R.service_env()
        environment.update({
            "EMISSION_SOCKET": str(Path(R.RUNTIME) / "listener-translator.sock"),
            "LIVE_DIRECTORY": str(self.live if directory is None else directory), "JOB_ID": job,
            "SECRET_PROGRAM": str(RIG / "bin" / "read-key"),
            "SERVICE_ADDRESS": "ws://127.0.0.1:%d/v1/realtime?intent=transcription" % R.REALTIME_PORT,
            "TIMEOUT_SECONDS": str(timeout),
            "SHORTEST_MILLISECONDS": str(shortest),
            "EMISSION_TIMEOUT_SECONDS": str(EMISSION_TIMEOUT_SECONDS),
            "EMISSION_FRAME_CAPACITY": str(R.FRAME_CAPACITY_BYTES),
        })
        process = subprocess.Popen([self.binary], env=environment, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        self.probes.append(process)
        return process

    def listen(self, job, timeout=4, shortest=0):
        """Start a Listen the way the Nexus does: the job's live pcm exists before the Listen.

        Listener's Nexus makes a job's live pcm before it sends the Listen and erases it only when
        the job is heard or cancelled. For Listener 1.3.3 and later a Listen whose pcm is missing
        has therefore been withdrawn, and the Translator answers LiveAudioUnreadable at once; it
        no longer waits for the file to appear. A direct emission client must do what the Nexus
        does, so the pcm comes first and is empty until the case writes into it. Only the case
        that tests a missing file starts its Listen with `probe`, without a pcm.
        """
        (self.live / (job + ".pcm")).touch()
        return self.probe(job, timeout, shortest)

    def close(self):
        for probe in self.probes:
            if probe.poll() is None:
                probe.kill()
            probe.wait()
        self.rig.teardown()

    def write(self, job, chunks, end=True):
        pcm = self.live / (job + ".pcm")
        with pcm.open("wb", buffering=0) as stream:
            for chunk in chunks:
                stream.write(chunk)
                time.sleep(.15)
        if end:
            (self.live / (job + ".end")).touch()


def finish(process, seconds=12):
    out, err = process.communicate(timeout=seconds)
    return process.returncode, out.strip(), err.strip()


def main():
    binary = os.environ["EMISSION_PROBE"]
    direct = Direct(binary)
    try:
        direct.start()
        return checks(direct)
    finally:
        direct.close()


def checks(direct):
    result = {}

    # Reopening is first because the fixture deliberately drops its first
    # accepted connection exactly once.
    direct.plan("drop_after_commit", ["replayed"], drop_count=2, log_audio=True)
    job = "b" * 32
    process = direct.listen(job, shortest=127)
    direct.write(job, [samples()])
    result["reopen"] = finish(process)
    commits = events("commit")[-3:]
    result["replay_commits"] = [{k: row[k] for k in ("connection", "bytes", "sha256")}
                                for row in commits]

    direct.plan("out_of_order", ["first", "second"])
    job = "a" * 32
    process = direct.listen(job)
    audio_before = len(events("audio"))
    pcm = direct.live / (job + ".pcm")
    with pcm.open("wb", buffering=0) as stream:
        stream.write(samples())
        until = time.monotonic() + 5
        while time.monotonic() < until and len(events("audio")) == audio_before:
            time.sleep(.02)
        result["audio_before_end"] = (len(events("audio")) > audio_before and
                                      not (direct.live / (job + ".end")).exists())
        stream.write(samples())
    (direct.live / (job + ".end")).touch()
    result["ordered"] = finish(process)
    session = events("session")[-1]["session"]
    result["session_shape"] = {
        "format": session["audio"]["input"]["format"],
        "transcription": session["audio"]["input"]["transcription"],
        "turn_detection": session["audio"]["input"]["turn_detection"],
    }
    result["completion_order"] = [x["item_id"] for x in events("completed")[-2:]]

    # A boundary span is sent byte-for-byte. Only the final short span is
    # extended, and the extension is exact PCM silence owned by this adapter.
    direct.plan("normal", ["boundary", "tail"], minimum_bytes=127 * 24 * 2,
                log_audio=True)
    job = "9" * 32
    source, boundary, tail, padded = padding_case()
    process = direct.listen(job, shortest=127)
    before = len(events("commit"))
    direct.write(job, [source])
    result["minimum"] = finish(process)
    minimum_commits = events("commit")[before:]
    actual = [base64.b64decode(x["audio_base64"]) for x in minimum_commits]
    pcm = direct.live / (job + ".pcm")
    result["minimum_oracle"] = {
        "commit_lengths": [len(x) for x in actual],
        "commit_hashes": [hashlib.sha256(x).hexdigest() for x in actual],
        "boundary_exact": len(actual) == 2 and actual[0] == boundary,
        "tail_prefix_exact": len(actual) == 2 and actual[1][:len(tail)] == tail,
        "padding_exact_silence": len(actual) == 2 and actual[1] == padded,
        "source_unchanged": pcm.read_bytes() == source,
        "source_hash": hashlib.sha256(pcm.read_bytes()).hexdigest(),
    }

    # Once the pause committed the voiced span, a final tail that never held
    # sound is not another span. It must neither be padded nor sent to a
    # provider that can invent text for silence. The adjacent minimum case
    # above proves that a 37 ms *voiced* tail is retained and padded.
    direct.plan("normal", ["voiced", "invented silence"], log_audio=True)
    job = "8" * 32
    source, committed = silent_tail_case()
    process = direct.listen(job, shortest=127)
    before = len(events("commit"))
    direct.write(job, [source])
    result["silent_tail"] = finish(process)
    quiet_commits = events("commit")[before:]
    quiet_audio = [base64.b64decode(x["audio_base64"]) for x in quiet_commits]
    result["silent_tail_oracle"] = {
        "commit_count": len(quiet_audio),
        "only_commit_exact": quiet_audio == [committed],
        "source_unchanged": (direct.live / (job + ".pcm")).read_bytes() == source,
    }

    direct.plan("normal", ["unused"])
    job = "c" * 32
    process = direct.listen(job, timeout=5)
    direct.write(job, [samples(.2, 0)], end=False)
    result["stall"] = finish(process)

    direct.plan("withhold", ["unused"])
    job = "d" * 32
    process = direct.listen(job, timeout=1)
    direct.write(job, [samples()])
    result["deadline"] = finish(process)

    direct.plan("withhold", ["unused"])
    job = "e" * 32
    known_connections = {r["connection"] for r in events("connected")}
    process = direct.listen(job, timeout=20)
    direct.write(job, [samples(.3, 0)], end=False)
    connection = wait_for(lambda: next((r["connection"] for r in events("audio")
                                       if r["connection"] not in known_connections), None))
    process.kill()
    process.wait(timeout=5)
    result["drop_caller"] = wait_for(lambda: any(r.get("connection") == connection
        for kind in ("disconnected", "closed") for r in events(kind)))

    direct.plan("stall_handshake", [])
    job = "f" * 32
    process = direct.listen(job, timeout=1)
    direct.write(job, [samples(.3, 0)], end=False)
    result["handshake"] = finish(process, seconds=5)
    wait_for(lambda: events("handshake-peer-closed"))

    direct.plan("normal", ["unexpected"])
    # A whole, maximum-length silent span is deliberately not transmitted.
    # It is a completed empty transcript, not a failed backend attempt.
    before_quiet = len(events("commit"))
    job = "0" * 32
    process = direct.listen(job)
    direct.write(job, [bytes(10 * 48_000 * 4)])
    result["quiet"] = finish(process)
    result["silence_commits"] = len(events("commit")) - before_quiet

    job = "1" * 32
    (direct.live / (job + ".end")).touch()
    result["missing_audio"] = finish(direct.probe(job))

    # The live stream and its whole directory are absent: a fresh path under the probe's own
    # private root, never created. Listener 1.3.4 could not arm its inotify watch on it and
    # waited out the stall (3 s) with one provider connection open; 1.3.5 looks for the stream
    # even when the watch cannot be armed, so the answer is LiveAudioUnreadable at once and the
    # provider is never connected. The connection count is the fixture's own `connected` rows.
    direct.plan("normal", ["unused"])
    job = "2" * 32
    absent = Path(R.RUN) / "absent-live"
    assert not absent.exists()
    known_connections = {r["connection"] for r in events("connected")}
    started = time.monotonic()
    process = direct.probe(job, directory=absent)
    answer = finish(process)
    answered_seconds = time.monotonic() - started
    time.sleep(.5)
    result["missing_directory"] = answer
    result["missing_directory_oracle"] = {
        "answered_seconds": round(answered_seconds, 3),
        "new_connections": len({r["connection"] for r in events("connected")} - known_connections),
        "directory_still_absent": not absent.exists(),
    }

    print(json.dumps(result, indent=2, sort_keys=True))
    shape = result["session_shape"]
    transcription = shape["transcription"]
    shape_ok = (shape["format"] == {"type": "audio/pcm", "rate": 24000} and
                transcription.get("model") == "configured-model" and
                transcription.get("languages") == ["en"] and
                transcription.get("keywords") == ["Criome", "Listener"] and
                transcription.get("prompt") == "Keep every restart." and
                shape["turn_detection"] is None)
    ordered = (result["ordered"][0] == 0 and
               result["ordered"][1] == "HEARD\tfirst | second" and
               result["audio_before_end"] and shape_ok)
    reopened = result["reopen"][0] == 0 and result["reopen"][1] == "HEARD\treplayed"
    replay = result["replay_commits"]
    replayed_identically = (len(replay) == 3 and len({x["bytes"] for x in replay}) == 1 and
                            len({x["sha256"] for x in replay}) == 1 and
                            len({x["connection"] for x in replay}) == 3 and
                            replay[0]["bytes"] == 31_200)
    minimum = result["minimum_oracle"]
    minimum_exact = (result["minimum"][:2] == (0, "HEARD\tboundary | tail") and
                     minimum["commit_lengths"] == [20_160, 6_096] and
                     minimum["boundary_exact"] and minimum["tail_prefix_exact"] and
                     minimum["padding_exact_silence"] and minimum["source_unchanged"])
    silent_tail = result["silent_tail_oracle"]
    silent_tail_dropped = (result["silent_tail"][:2] == (0, "HEARD\tvoiced") and
                           silent_tail["commit_count"] == 1 and
                           silent_tail["only_commit_exact"] and
                           silent_tail["source_unchanged"])
    absent_oracle = result["missing_directory_oracle"]
    missing_directory = (result["missing_directory"][:2] == (3, "FAILURE\tLiveAudioUnreadable") and
                         absent_oracle["answered_seconds"] < 1.0 and
                         absent_oracle["new_connections"] == 0 and
                         absent_oracle["directory_still_absent"])
    deadline = (3, "FAILURE\tLiveDeadlineReached")
    stall = (3, "FAILURE\tStreamStalled")
    return 0 if all((ordered, reopened, replayed_identically, minimum_exact,
                     silent_tail_dropped,
                     result["drop_caller"],
                     result["stall"][:2] == stall, result["deadline"][:2] == deadline,
                     result["handshake"][:2] == deadline, result["quiet"][:2] == (0, "HEARD"),
                     result["silence_commits"] == 0, result["missing_audio"][:2] ==
                     (3, "FAILURE\tLiveAudioUnreadable"),
                     missing_directory)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
