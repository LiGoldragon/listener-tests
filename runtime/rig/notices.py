"""What he is told when a recording was cut, or none began: with made-up words and played services alone.

Every scenario runs against Listener 5.3.2 too, where LISTENER_RIG_TOLD is not set: the checks that then
fail are what 5.3.3 mends. On a full disk they are what 5.3.4 mends.
"""
import os
from pathlib import Path
import signal
import threading
import time

import audio_source as A
import recording_edges as E
import rig as R
import word_audio as W

CUT = ("rig: RecordingInterrupted", "rig: recording ListenerStopped")
# As long as the Home's unit rests before it starts the two again.
REST = 2.0


def not_begun(cause):
    return ("rig: NotBegun", "rig: not begun " + cause)


def both_again(rig):
    """The Nexus has ended, and the Home's launcher ends the other too and starts both."""
    rig.kill_translator(signal.SIGTERM)
    time.sleep(REST)
    rig.start_translator()
    rig.tune()
    rig.start_nexus()


def recording_cut(rig, c, how):
    """The Nexus dies while he speaks, and he speaks on."""
    from scenarios import desk_received, kept_audio, said, stack, wait_job_gone_or_failed, wait_realtime
    stack(rig, R.config_datom(live=True, backend_timeout=30))
    rig.set_realtime_plan(ears=24000)
    wav = os.path.join(R.RUN, "speech.wav")
    W.write(wav, 24, 61)
    jid = E.start(rig, c, "cut")
    assert A.await_capture(R.PA, timeout=10)
    time.sleep(0.35)
    player = A.play_cmd(R.PA, wav, background=True)
    time.sleep(10)
    rig.kill_nexus(how)
    began = time.monotonic()
    both_again(rig)
    rig.wait_for(lambda: said(rig))
    c.note("seconds from its death until he is told", round(time.monotonic() - began, 1))
    c.ok("he is told, while he speaks on, that his recording was cut", player.poll() is None and said(rig)[:1] == [CUT],
         said(rig))
    player.wait(timeout=60)
    rc, answer, err = rig.listener("End")
    c.ok("nothing records any more", answer == "Ended.Unchanged", (rc, answer, err))
    state = wait_job_gone_or_failed(rig, jid, timeout=60)
    kept = W.heard(W.pcm_of(kept_audio(jid)))
    texts = [row["text"].split() for row in desk_received(rig, "copy")]
    c.ok("what was kept is transcribed, once and whole", state == "gone" and kept and texts == [kept],
         {"job": state, "texts": [len(text) for text in texts], "kept": len(kept)})

    # A recording he had ended himself is not one that was cut; nor is one that was told of.
    rig.set_realtime_plan(ears=24000, completion_gate="go")
    W.write(wav, 6, 62)
    ended = E.start(rig, c, "ended")
    assert A.await_capture(R.PA, timeout=10)
    time.sleep(0.35)
    A.play_cmd(R.PA, wav)
    c.ok("his key ends it", rig.listener("End")[1] == "Ended.JobId." + ended)
    wait_realtime(rig, "commit")
    rig.kill_nexus(how)
    rig.set_realtime_plan(ears=24000)
    both_again(rig)
    state = wait_job_gone_or_failed(rig, ended, timeout=60)
    time.sleep(1)
    c.ok("it is heard at the next start, and he is told of no cut", state == "gone" and said(rig).count(CUT) == 1,
         {"job": state, "told": said(rig)})


def begin(rig):
    """The key to begin. The graph is proved to be the private one first, for a server that is held or gone
    cannot be asked."""
    return rig.call("translator", "Begin")


def refused(rig, c, name, answer, cause):
    from scenarios import jobs_map, said
    told, jobs = said(rig), jobs_map(rig)[0]
    before = time.monotonic()
    rc, out, err = begin(rig)
    rig.wait_for(lambda: len(said(rig)) > len(told), timeout=5)
    c.note(name + ": seconds until he is told", round(time.monotonic() - before, 2))
    time.sleep(0.5)
    c.ok(name + ": his key is refused, and he is told why, once",
         out == "Refused." + answer and said(rig)[len(told):] == [not_begun(cause)], (out, err, said(rig)[len(told):]))
    c.ok(name + ": no job is left", jobs_map(rig)[0] == jobs, jobs_map(rig)[0])


def begin_refused(rig, c):
    """Each refusal of his key to begin."""
    from scenarios import record, said, stack, wait_job_gone_or_failed
    stack(rig)
    rig.assert_private_recording()
    rig.meta("Configure.Order.[ ]")
    refused(rig, c, "no service", "NoBackend", "NoBackend")
    rig.meta("Configure.Order.[ nosuch ]")
    refused(rig, c, "a service that is not there", "UnknownBackend.nosuch", "UnknownBackend nosuch")
    rig.meta("Configure.Order.[ fixture ]")
    rig.meta("Configure.Source.SourceName.no-such-source")
    refused(rig, c, "no such microphone", "NoMicrophone", "NoMicrophone")
    rig.meta("Configure.Source.SourceName.fixture.monitor")
    os.chmod(R.AUDIO, 0o500)
    refused(rig, c, "no writing", "Unwritable", "Unwritable")
    os.chmod(R.AUDIO, 0o700)
    server = A._pids(R.PA)["pipewire_pulse"]
    os.kill(server, signal.SIGSTOP)
    try:
        refused(rig, c, "a sound server that stands still", "StartDeadline.2", "StartDeadline 2")
    finally:
        os.kill(server, signal.SIGCONT)
    time.sleep(1)
    told = said(rig)
    job = record(rig, "after", [5])
    c.ok("then his key begins, and nothing is said of it",
         "error" not in job and wait_job_gone_or_failed(rig, job["job"]) == "gone" and said(rig) == told,
         (job, said(rig)[len(told):]))
    rig.assert_private_recording()
    A.kill_server(R.PA)
    refused(rig, c, "no sound server", "NoMicrophone", "NoMicrophone")


def one_ends_both(rig):
    """In the moment the Nexus ends, the Home's launcher ends the Translator, and its unit whatever the Translator
    had started."""
    nexus, translator = rig.nexus, rig.translator

    def together():
        nexus.wait()
        translator.send_signal(signal.SIGSTOP)
        started = [int(child) for task in Path("/proc/%d/task" % translator.pid).iterdir()
                   for child in (task / "children").read_text().split()]
        translator.kill()
        for child in started:
            os.kill(child, signal.SIGKILL)
    threading.Thread(target=together, daemon=True).start()


def small_disk():
    """The place is a small disk of its own, mounted before the rig starts."""
    size = os.statvfs(R.STATE).f_blocks * os.statvfs(R.STATE).f_frsize
    if size > 64 << 20:
        raise RuntimeError("the place is no small disk: %d MiB" % (size >> 20))


def fill():
    """No room is left on it; what is returned gives the room back."""
    balloon = Path(R.STATE) / "balloon"
    handle = os.open(balloon, os.O_WRONLY | os.O_CREAT, 0o600)
    for piece in (65536, 4096):
        try:
            while True:
                os.write(handle, b"\0" * piece)
        except OSError:
            pass
    os.close(handle)
    return balloon.unlink


def begin_refused_full_disk(rig, c):
    """No room is left, and he presses his key to begin; five times, for what is lost may be lost only now and then."""
    from scenarios import record, said, stack, wait_job_gone_or_failed
    stack(rig)
    small_disk()
    rig.assert_private_recording()
    for turn in range(1, 6):
        one_ends_both(rig)
        room = fill()
        told = said(rig)
        rc, out, err = begin(rig)
        rig.wait_for(lambda: len(said(rig)) > len(told), timeout=5)
        time.sleep(0.5)
        c.ok("press %d on the full disk: he is told, once" % turn,
             said(rig)[len(told):] == [not_begun("Unwritable")], (out, err, said(rig)[len(told):]))
        c.note("the answer of the key, and the Nexus", [out, rig.nexus.poll(), rig.log_tail("nexus", 200)])
        room()
        if rig.nexus.poll() is not None:
            both_again(rig)
    job = record(rig, "after", [5])
    c.ok("with room again his key begins", "error" not in job and wait_job_gone_or_failed(rig, job["job"]) == "gone", job)


def recording_full_disk(rig, c):
    """No room is left while he speaks."""
    from scenarios import said, stack, wait_job_gone_or_failed
    stack(rig, R.config_datom(live=True, backend_timeout=30))
    small_disk()
    rig.set_realtime_plan(ears=24000)
    wav = os.path.join(R.RUN, "speech.wav")
    W.write(wav, 24, 63)
    jid = E.start(rig, c, "full")
    assert A.await_capture(R.PA, timeout=10)
    time.sleep(0.35)
    one_ends_both(rig)
    player = A.play_cmd(R.PA, wav, background=True)
    time.sleep(6)
    room = fill()
    began = time.monotonic()
    rig.wait_for(lambda: said(rig), timeout=12)
    c.note("seconds from the full disk until he is told", round(time.monotonic() - began, 1))
    c.ok("he is told, while he speaks on, that it records no more", player.poll() is None and said(rig)[:1]
         == [("rig: RecordingInterrupted", "rig: recording Unwritable")], said(rig))
    time.sleep(1)
    room()
    c.note("the Nexus", [rig.nexus.poll(), rig.log_tail("nexus", 300)])
    if rig.nexus.poll() is not None:
        both_again(rig)
    player.wait(timeout=60)
    c.ok("what was kept is transcribed", wait_job_gone_or_failed(rig, jid, timeout=60) == "gone")
    c.note("all he was told", said(rig))


SCENARIOS = {
    "recording_cut_killed": lambda rig, c: recording_cut(rig, c, signal.SIGKILL),
    "recording_cut_ended": lambda rig, c: recording_cut(rig, c, signal.SIGTERM),
    "begin_refused": begin_refused,
}
if os.environ.get("LISTENER_RIG_SMALL_DISK") == "1":
    SCENARIOS["begin_refused_full_disk"] = begin_refused_full_disk
    SCENARIOS["recording_full_disk"] = recording_full_disk
