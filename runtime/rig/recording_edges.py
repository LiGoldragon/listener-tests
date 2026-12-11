"""Observe a real recording worker stalled in final fdatasync or raw write(ENOSPC).

Only the isolated Nexus receives the interposer; the synthetic source, service and
client do not. A watchdog bounds broken tests, never the asserted press latency.
"""
from contextlib import contextmanager
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import time

import rig as R
import audio_source as A


@contextmanager
def edge(rig, kind):
    with tempfile.TemporaryDirectory(prefix="listener-edge-") as tmp:
        scratch = Path(tmp)
        library = scratch / "edge.so"
        subprocess.run([os.environ.get("CC", "cc"), "-O2", "-shared", "-fPIC", "-Wall", "-Werror",
                        str(Path(__file__).with_suffix(".c")), "-o", str(library)], check=True)
        target, observed, gate = (scratch / part for part in ("target", "observed", "gate"))
        os.mkfifo(gate, 0o600)
        gate_handle = os.open(gate, os.O_RDWR | os.O_NONBLOCK)
        rig.nexus_env.update({"LD_PRELOAD": str(library), kind: str(target),
                              "RIG_EDGE_OBSERVED": str(observed), "RIG_FINISH_GATE": str(gate)})
        try:
            yield target, observed
        finally:
            target.unlink(missing_ok=True)
            os.write(gate_handle, b"1")
            os.close(gate_handle)


def start(rig, c, label):
    before = time.monotonic()
    rc, out, err = rig.listener("Toggle", label=label)
    c.note(label + " press-to-answer seconds", time.monotonic() - before)
    if not c.ok(label + " answered Began", rc == 0 and out.startswith("Toggled.Began."), (out, err)):
        raise RuntimeError("recording was refused")
    return out.split(".")[-1]


def gated_finish(rig, c):
    from scenarios import stack, wait_realtime
    with edge(rig, "RIG_FINISH_TARGET") as (target, observed):
        cfg = R.config_datom(live=True, stall=30).replace("SyncEachPage", "SyncAtStop")
        stack(rig, config=cfg)
        rig.set_realtime_plan("withhold", ["unused"])
        first = start(rig, c, "first")
        assert A.await_capture(R.PA, timeout=10)
        wav = R.make_wav("gated.wav", [2])
        A.play_cmd(R.PA, wav)
        if not c.ok("live hearing began before stop", bool(wait_realtime(rig, "connected", timeout=10))):
            return
        target.symlink_to(Path(R.AUDIO) / (first + ".opus"))
        before = time.monotonic()
        rc, out, err = rig.listener("Toggle", timeout=10, label="stop while finalization gated")
        c.note("stop press-to-answer seconds", time.monotonic() - before)
        c.ok("Ended arrives before the final sync is released", rc == 0 and out == "Toggled.Ended." + first, (out, err))
        rig.wait_path(str(observed), 10)
        second = start(rig, c, "third")
        c.ok("new recording began while first final fdatasync was still held",
             first != second and observed.exists() and target.is_symlink(), {"first":first, "second":second})
        rig.listener("Cancel", label="cancel new recording")


def full_live_stream(rig, c):
    from scenarios import stack, kept_audio, opus_check, wait_job_gone_or_failed, arrivals
    file_backend = ("{ file OpenAiTranscription http://127.0.0.1:%d file-model fixture-key en "
                    "«Return the fixture words.» 20 }" % R.OPENAI_PORT)
    with edge(rig, "RIG_FULL_TARGET") as (target, observed):
        stack(rig, config=R.config_datom(live=True, stall=1, extra_backends=[file_backend], order=["fixture","file"]))
        rig.set_realtime_plan("withhold", ["unheard"])
        job = start(rig, c, "raw ENOSPC")
        pcm = Path(R.AUDIO) / "live" / (job + ".pcm")
        rig.wait_path(str(pcm), 10)
        target.symlink_to(pcm)
        assert A.await_capture(R.PA, timeout=10)
        wav = R.make_wav("enospc.wav", [9])
        A.play_cmd(R.PA, wav)
        rig.wait_path(str(observed), 10)
        c.ok("raw write to the open stream returned ENOSPC", observed.is_file())
        c.ok("batch service has not received an incomplete recording", not arrivals(rig,"openai"))
        rc, out, err = rig.listener("Toggle", label="stop after failed raw write")
        c.ok("Opus capture remains active until explicit stop", rc == 0 and out == "Toggled.Ended." + job, (out,err))
        state = wait_job_gone_or_failed(rig,job,timeout=45)
        decoded = opus_check(kept_audio(job))
        c.ok("finished Opus contains the synthetic utterance", decoded.get("opusinfo_rc")==0 and decoded.get("ids")==[9], decoded)
        c.ok("batch fallback heard the completed recording", state=="gone" and len(arrivals(rig,"openai"))==1, state)


def _source_outputs():
    result = A.run_client(R.PA, "pactl", "list", "short", "source-outputs",
                          capture_output=True, text=True)
    return [line for line in result.stdout.splitlines() if line.strip()]


def _raw_ids(raw, output):
    """Decode the recorder's configured 48 kHz mono f32le stream independently."""
    import fixture_audio as F
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "f32le",
                    "-ar", "48000", "-ac", "1", "-i", str(raw), str(output)],
                   check=True)
    return F.decode_file(str(output))


def page_sync_writer(rig, c):
    """A normal page sync may block its writer, never the capture mainloop."""
    import signal
    import fixture_audio as F
    from scenarios import stack, opus_check, kept_audio, wait_job_gone_or_failed

    with edge(rig, "RIG_FINISH_TARGET") as (target, observed):
        # The live listener is withheld so that its private PCM remains long
        # enough to copy, but its provider cannot decide this recording's oracle.
        stack(rig, config=R.config_datom(live=True, stall=30))
        rig.set_realtime_plan("withhold", ["unused"])
        first = start(rig, c, "page sync:first")
        assert A.await_capture(R.PA, timeout=10)

        reference = Path(R.RUN) / "page-sync-reference.wav"
        witness = A.popen_client(R.PA, "parecord", "--device=fixture.monitor",
                                 "--rate=16000", "--channels=1", "--format=s16le",
                                 "--file-format=wav", str(reference))
        deadline = time.time() + 10
        while time.time() < deadline and len(_source_outputs()) < 2:
            time.sleep(.05)
        c.ok("private source feeds both the recorder and independent witness",
             len(_source_outputs()) >= 2, _source_outputs())

        wav = R.make_wav("page-sync-source.wav", [3, 7, 12])
        player = A.play_cmd(R.PA, wav, background=True, loops=1)
        # Arm after Began and after sound starts: this is a normal sound page,
        # not the header durability handshake or final sync.
        time.sleep(.35)
        target.symlink_to(Path(R.AUDIO) / (first + ".opus"))
        c.ok("a normal post-Began page fdatasync is held",
             rig.wait_path(str(observed), 10), observed.exists())
        held_at = time.monotonic()
        player.wait(timeout=30)
        time.sleep(.5)

        witness.send_signal(signal.SIGINT)
        witness.wait(timeout=10)
        witness_audio = F.decode_file(str(reference))
        c.ok("independent witness hears the whole source while page sync is held",
             witness_audio.get("ids") == [3, 7, 12], witness_audio)

        pcm = Path(R.AUDIO) / "live" / (first + ".pcm")
        rig.wait_path(str(pcm), 10)
        import wave
        with wave.open(wav, "rb") as source:
            expected = round(source.getnframes() / source.getframerate() * 48000) * 4
        deadline = time.time() + 10
        while time.time() < deadline and pcm.stat().st_size < expected:
            time.sleep(.05)
        raw_copy = Path(R.RUN) / "page-sync.f32le"
        shutil.copyfile(pcm, raw_copy)
        raw_audio = _raw_ids(raw_copy, Path(R.RUN) / "page-sync-raw.wav")
        c.ok("raw live stream keeps the whole source while Opus sync is held",
             raw_audio.get("ids") == [3, 7, 12], raw_audio)

        rc, out, err = rig.listener("Toggle", label="page sync:first stop")
        c.ok("first stop answers before the blocked writer completes",
             rc == 0 and out == "Toggled.Ended." + first, (rc, out, err))
        second = start(rig, c, "page sync:next")
        c.ok("the next recording begins while the old page sync is held",
             second != first and observed.exists() and target.is_symlink(),
             {"first": first, "second": second})

        held_seconds = time.monotonic() - held_at
        c.note("ordinary page fdatasync held seconds", held_seconds)
        c.ok("the old writer stays blocked for at least three seconds while capture continues",
             held_seconds >= 3 and observed.exists() and target.is_symlink(), held_seconds)

        # Release exactly this blocked call, then disarm before any later sync.
        gate_writer = os.open(target.parent / "gate", os.O_WRONLY | os.O_NONBLOCK)
        os.write(gate_writer, b"1")
        os.close(gate_writer)
        target.unlink(missing_ok=True)
        rig.listener("Cancel", label="page sync:cancel next")
        wait_job_gone_or_failed(rig, first, timeout=45)
        production = opus_check(kept_audio(first))
        c.ok("kept Opus also retains the whole source after delayed page sync",
             production.get("opusinfo_rc") == 0
             and production.get("ids") == [3, 7, 12], production)


SCENARIOS = {
    "gated_finish": gated_finish,
    "full_live_stream": full_live_stream,
    "page_sync_writer": page_sync_writer,
}
