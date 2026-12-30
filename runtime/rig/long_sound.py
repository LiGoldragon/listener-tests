"""Hours of sound, a slow disk, a broken first answer: with made-up words and played services alone.

Every scenario runs against Listener 5.2 too, where LISTENER_RIG_PARTS is not set: what it then finds is
what the later version mends.
"""
from pathlib import Path
import os
import re
import signal
import subprocess
import tempfile
import time

import audio_source as A
import continuity as C
import recording_edges as E
import rig as R
import word_audio as W

HOUR = 3600
# What the played services take, as the real ones say it of themselves.
FILE_BYTES = 25 * 1024 * 1024
FILE_SECONDS = 1500
SESSION_SECONDS = 60 * 60
EXPIRED = "Your session hit the maximum duration of 60 minutes."


def text_of(answer):
    """The words of the text in an answer, and the answer without them."""
    found = re.search(r"«([^»]*)»", answer)
    return (found.group(1).split() if found else [], re.sub(r"«[^»]*»", "«…»", " ".join(answer.split()))[:300])


def seams(said, heard):
    """How the words heard differ from the words said: lost, said twice or made up, and cut in two."""
    if said == heard:
        return {"said": len(said), "heard": len(heard), "lost": 0, "added": 0, "cut": 0}
    with tempfile.TemporaryDirectory() as tmp:
        files = []
        for name, words in (("said", said), ("heard", heard)):
            files.append(os.path.join(tmp, name))
            Path(files[-1]).write_text("".join(word + "\n" for word in words))
        lines = subprocess.run(["diff", *files], capture_output=True, text=True).stdout.splitlines()
    return {"said": len(said), "heard": len(heard), "lost": sum(line[:1] == "<" for line in lines),
            "added": sum(line[:1] == ">" for line in lines), "cut": heard.count("?")}


def peak(process, reset=False):
    """The most memory the process has held since the last reset, in MiB."""
    if reset:
        Path("/proc/%d/clear_refs" % process.pid).write_text("5")
        return 0
    status = Path("/proc/%d/status" % process.pid).read_text()
    return int(re.search(r"VmHWM:\s+(\d+)", status).group(1)) // 1024


def kept_long(rig, c, hours, seed):
    """A finished job of the rig's own whose kept sound is now hours of made-up words."""
    from scenarios import kept_audio, record, wait_job_gone_or_failed
    jid = record(rig, "placeholder-%s" % seed, [3]).get("job")
    if not c.ok("a private job is finished", jid and wait_job_gone_or_failed(rig, jid) in ("gone", "Failed")):
        raise RuntimeError("no job")
    said = [str(word) for word in W.write(kept_audio(jid), int(hours * HOUR), seed)]
    c.note("%s h of made-up speech" % hours, {"words": len(said), "bytes": os.path.getsize(kept_audio(jid))})
    return jid, said


def heard_again(rig, c, name, jid, said):
    """The job is transcribed again: every word comes back once and in its order."""
    peak(rig.translator, reset=True)
    began = time.monotonic()
    rc, answer, err = rig.listener("Retranscribe." + jid, timeout=1200)
    heard, shape = text_of(answer) if rc == 0 else ([], (answer + err)[:300])
    found = seams(said, heard)
    c.note(name + ": answer", shape)
    c.note(name + ": seconds, and the Translator's peak in MiB",
           [round(time.monotonic() - began, 1), peak(rig.translator)])
    c.ok(name + ": every word once and in its order",
         rc == 0 and shape.startswith("Retranscribed.Handed.") and heard == said, found)


def cases():
    """The limits of a store as it is made, and those that are the same in both versions."""
    made = C.limits().split()[1:4]
    asked = ["Some.300", "None", "Some.1500"]
    return [("as it stands", made)] + ([("parts of 300 s asked for", asked)] if made != asked else [])


def file_service(rig, c):
    from scenarios import replies, stack
    stack(rig, R.config_datom(backend_timeout=180))
    for hours, seed in ((1, 11), (3, 13)):
        rig.http_control("service", {})
        jid, said = kept_long(rig, c, hours, seed)
        rig.http_control("service", {"bytes": FILE_BYTES, "seconds": FILE_SECONDS, "ears": "words"})
        for name, limits in cases():
            C.settings(rig, c, *limits)
            before = len(replies(rig))
            heard_again(rig, c, "%d h, file service, %s" % (hours, name), jid, said)
            asked = replies(rig)[before:]
            c.note("files sent: count, largest in bytes", [len(asked), max(a["file_bytes"] for a in asked)])
            c.ok("%d h, file service, %s: no file is refused" % (hours, name),
                 all(a["status"] == 200 for a in asked), [a.get("why") for a in asked if a["status"] != 200])


def session_service(rig, c):
    from scenarios import stack
    rate = 24000
    stack(rig, R.config_datom(live=True, backend_timeout=180))
    for hours, seed in ((1, 21), (3, 23)):
        rig.set_realtime_plan()
        jid, said = kept_long(rig, c, hours, seed)
        for name, limits in cases():
            C.settings(rig, c, *limits)
            rig.set_realtime_plan(ears=rate, session_ceiling_bytes=2 * rate * SESSION_SECONDS,
                                  session_expired=EXPIRED)
            before = len(rig.realtime_log())
            heard_again(rig, c, "%d h, session service, %s" % (hours, name), jid, said)
            log = rig.realtime_log()[before:]
            sizes = [row["bytes"] / 2 / rate for row in log if row["event"] == "commit"]
            c.note("sessions, parts, longest part in seconds",
                   [sum(row["event"] == "connected" for row in log), len(sizes), round(max(sizes, default=0), 1)])
            c.ok("%d h, session service, %s: no session meets its end" % (hours, name),
                 not any(row["event"] == "expired" for row in log),
                 [row["why"] for row in log if row["event"] == "expired"])


def live(rig, c, seconds, ceiling, limits, stall):
    """One recording as he makes it, heard while it is made, by a service that ends its sessions by the clock."""
    from scenarios import desk_received, kept_audio, stack, wait_job_gone_or_failed
    rate = 24000
    stack(rig, R.config_datom(live=True, backend_timeout=180, stall=stall))
    if limits:
        C.settings(rig, c, pieces=limits[0], rotation=limits[1])
    rig.set_realtime_plan(ears=rate, session_ceiling_seconds=ceiling, session_expired=EXPIRED)
    wav = os.path.join(R.RUN, "speech.wav")
    said = [str(word) for word in W.write(wav, seconds, 31)]
    peak(rig.translator, reset=True)
    peak(rig.nexus, reset=True)
    jid = E.start(rig, c, "long live")
    if not c.ok("capture attached to the private source", A.await_capture(R.PA, timeout=10)):
        return
    time.sleep(0.35)
    player = A.play_cmd(R.PA, wav, background=True)
    player.wait(timeout=seconds + 120)
    time.sleep(0.5)
    rc, answer, err = rig.listener("End")
    c.ok("the recording ended when he ended it", rc == 0 and answer == "Ended.JobId." + jid, (answer, err))
    state = wait_job_gone_or_failed(rig, jid, timeout=400)
    c.note("the job, and the peaks of Translator and Nexus in MiB",
           [state, peak(rig.translator), peak(rig.nexus)])
    log = rig.realtime_log()
    c.note("sessions, parts", [sum(row["event"] == kind for row in log) for kind in ("connected", "commit")])
    pasted = [row["text"] for row in desk_received(rig, "paste")]
    c.note("the words kept in the file", seams(said, W.heard(W.pcm_of(kept_audio(jid)))))
    c.ok("no session meets its end", not any(row["event"] == "expired" for row in log),
         [row["why"] for row in log if row["event"] == "expired"])
    c.ok("his text comes once, every word once and in its order",
         len(pasted) == 1 and pasted[0].split() == said,
         {"job": state, "texts": len(pasted), **seams(said, " ".join(pasted).split())})
    if state == "Failed":
        c.note("what is said of the failure", re.sub(r"«[^»]{80,}»", "«…»", C.view(rig))[-300:])


def slow_disk(rig, c, held, bound):
    """The disk takes nothing for a while: for so many seconds, or, where a bound is given, for good."""
    from scenarios import (desk_received, jobs_map, kept_audio, said, stack,
                           wait_job_gone_or_failed)
    with E.edge(rig, "RIG_FINISH_TARGET") as (target, observed):
        # Where the recording goes on, its live hearing ends as his does: no new sound for 5 s.
        stack(rig, R.config_datom(live=True, backend_timeout=30, stall=60 if bound else 5))
        shape = "{ 8192 %d }" % (bound or 1048576)
        reply = rig.meta("SetWaitingSound." + shape)
        c.ok("how much may wait for the disk is set", reply[1] == "WaitingSoundSet." + shape, reply)
        rig.set_realtime_plan(ears=24000)
        wav = os.path.join(R.RUN, "speech.wav")
        words = [str(word) for word in W.write(wav, 60, 41)]
        jid = E.start(rig, c, "slow disk")
        assert A.await_capture(R.PA, timeout=10)
        time.sleep(0.35)
        player = A.play_cmd(R.PA, wav, background=True)
        time.sleep(5)
        target.symlink_to(Path(kept_audio(jid)))
        rig.wait_path(str(observed), 10)
        began, told, ended = time.monotonic(), None, None
        on_disk = os.path.getsize(kept_audio(jid))
        while time.monotonic() - began < held:
            told = told or ("rig: SoundWaiting" in [a for a, _ in said(rig)] and time.monotonic() - began) or None
            if ended is None and jobs_map(rig)[0].get(jid) != "Recording":
                ended = time.monotonic() - began
            time.sleep(0.5)
        c.note("seconds of a disk that takes nothing until he is told, and until the recording ends", [told, ended])
        c.note("bytes on the disk when it stopped, and now", [on_disk, os.path.getsize(kept_audio(jid))])
        c.ok("he is told while the sound still waits, before anything is lost", told is not None and
             (ended is None or told < ended), said(rig))
        if bound:
            c.ok("at its bound the recording ends, and says so", ended is not None and
                 any("DiskSlow" in body for _, body in said(rig)), said(rig))
        else:
            c.ok("the recording goes on", ended is None, ended)
        release = os.open(target.parent / "gate", os.O_WRONLY | os.O_NONBLOCK)
        target.unlink()
        os.write(release, b"1")
        os.close(release)
        player.wait(timeout=90)
        time.sleep(0.5)
        if ended is None:
            rig.listener("End")
        state = wait_job_gone_or_failed(rig, jid, timeout=60)
        kept = W.heard(W.pcm_of(kept_audio(jid)))
        c.ok("every word until the end of the recording is on the disk",
             kept == words if ended is None else len(kept) > 20 and kept[:-1] == words[:len(kept) - 1],
             seams(words, kept))
        texts = [row["text"].split() for row in desk_received(rig, "paste")]
        c.ok("what was recorded is transcribed, once and whole", state == "gone" and texts == [kept],
             {"job": state, "texts": [len(text) for text in texts], "kept": len(kept),
              "why": re.findall(r"Failure\.\w+", C.view(rig))})
        c.note("what he was told", [body for _, body in said(rig)])


def killed_while_waiting(rig, c):
    """The Nexus dies while the disk takes nothing. What waited is gone, whichever version: how much it
    was, and whether he was told of it."""
    from scenarios import kept_audio, said, stack
    with E.edge(rig, "RIG_FINISH_TARGET") as (target, observed):
        stack(rig, R.config_datom(live=True, backend_timeout=30, stall=90))
        rig.meta("SetWaitingSound.{ 8192 32768 }")
        rig.set_realtime_plan(ears=24000)
        wav = os.path.join(R.RUN, "speech.wav")
        words = [str(word) for word in W.write(wav, 60, 43)]
        jid = E.start(rig, c, "killed")
        assert A.await_capture(R.PA, timeout=10)
        time.sleep(0.35)
        player = A.play_cmd(R.PA, wav, background=True)
        time.sleep(5)
        target.symlink_to(Path(kept_audio(jid)))
        rig.wait_path(str(observed), 10)
        player.wait(timeout=90)
        told = [body for _, body in said(rig)]
        rig.kill_nexus(signal.SIGKILL)
        kept = W.heard(W.pcm_of(kept_audio(jid)))
        c.note("words played, words left on the disk", [len(words), len(kept)])
        c.ok("he was told, long before, that his sound waits and that the recording ended",
             len(told) == 2 and "DiskSlow" in told[1], told)
        target.unlink()


PASSAGE = " ".join("w%d" % (index * 7919 % 100003) for index in range(763))


def broken_answer(rig, c):
    """The first service answers, and its answer is empty, or goes round and round, or is no answer."""
    from scenarios import desk_received, record, replies, stack, wait_job_gone_or_failed
    second = ("{ second OpenAiTranscription http://127.0.0.1:%d second-model fixture-key en "
              "«Transcribe all words exactly as heard.» 20 }" % R.OPENAI_PORT)
    stack(rig, R.config_datom(live=True, extra_backends=[second], order=["fixture", "second"]))
    cases = (("an empty answer", [""], [5, 7]),
             ("a passage of 763 words sixteen times", [" ".join([PASSAGE] * 16)], [8, 2]))
    c.ok("a passage of up to a thousand words counts as repeated from its sixth copy",
         rig.meta("SetRepeatLimit.Some.{ 6 1000 }")[1] == "RepeatLimitSet.Some.{ 6 1000 }")
    pasted = asked = 0
    for name, transcripts, ids in cases:
        rig.set_realtime_plan(transcripts=transcripts)
        jid = record(rig, "broken-%d" % ids[0], ids)["job"]
        state = wait_job_gone_or_failed(rig, jid)
        new = [row["text"] for row in desk_received(rig, "paste")][pasted:]
        pasted += len(new)
        requests = len(replies(rig)) - asked
        asked += requests
        c.ok("%s: the next service is asked, and its text is his" % name,
             state == "gone" and requests == 1 and new == ["utterance %d %d" % tuple(ids)],
             {"job": state, "second service asked": requests, "texts": [text[:60] for text in new]})
    rig.set_realtime_plan(transcripts=["a whole answer"])
    jid = record(rig, "whole", [4])["job"]
    state = wait_job_gone_or_failed(rig, jid)
    c.ok("a whole answer of the first is his, and the second is not asked", state == "gone" and
         len(replies(rig)) == asked and
         [row["text"] for row in desk_received(rig, "paste")][pasted:] == ["a whole answer"], state)
    rig.set_realtime_plan(transcripts=[" ".join([PASSAGE] * 16)])
    rig.set_http_plan(openai=[{"do": "status", "code": 500}] * 4)
    rc, answer, err = rig.listener("Retranscribe." + jid)
    words, shape = text_of(answer)
    c.ok("where the second fails, the first's answer is handed with its warning",
         rc == 0 and shape.startswith("Retranscribed.Suspect.{ Some.{ «…» Copied } [ RepeatedPhrase ]")
         and len(words) == 763 * 16, (shape, err))
    rig.set_http_plan(openai=[{"do": "empty"}])
    rig.set_realtime_plan(transcripts=[""])
    rc, answer, err = rig.listener("Retranscribe." + jid)
    c.ok("where both hear nothing in sound with speech in it, no text is handed and it is said",
         rc == 0 and text_of(answer)[1].startswith("Retranscribed.Suspect.{ None [ EmptyPiece ]"),
         (answer[:200], err))


def broken_file_answer(rig, c):
    """The same of a file service that is asked first."""
    from scenarios import desk_received, record, replies, stack, wait_job_gone_or_failed
    second = ("{ second OpenAiTranscription http://127.0.0.1:%d second-model fixture-key en "
              "«Transcribe all words exactly as heard.» 20 }" % R.OPENAI_PORT)
    stack(rig, R.config_datom(extra_backends=[second], order=["fixture", "second"]))
    for number, (name, action) in enumerate((("an empty answer", "empty"), ("no JSON", "malformed"))):
        rig.set_http_plan(openai=[{"do": action}])
        jid = record(rig, "file-" + action, [6, 9])["job"]
        state = wait_job_gone_or_failed(rig, jid)
        models = [row["fields"].get("model") for row in replies(rig)][2 * number:]
        texts = [row["text"] for row in desk_received(rig, "paste")][number:]
        c.ok("%s: the next service is asked, and its text is his" % name, state == "gone" and
             models == ["fixture-model", "second-model"] and texts == ["utterance 6 9"],
             {"job": state, "asked": models, "texts": texts})


def quiet_recording(rig, c):
    """Nothing was said: each service is asked, none has a text, and he is told so."""
    from scenarios import desk_received, replies, said, stack, wait_job_gone_or_failed
    second = ("{ second OpenAiTranscription http://127.0.0.1:%d second-model fixture-key en x 20 }" % R.OPENAI_PORT)
    stack(rig, R.config_datom(live=True, extra_backends=[second], order=["fixture", "second"]))
    rig.set_realtime_plan(transcripts=[""])
    rig.set_http_plan(openai=[{"do": "empty"}])
    jid = E.start(rig, c, "quiet")
    assert A.await_capture(R.PA, timeout=10)
    time.sleep(3)
    rig.listener("End")
    state = wait_job_gone_or_failed(rig, jid)
    c.ok("both are asked, nothing is pasted, and he is told that nothing was heard",
         len(replies(rig)) == 1 and not desk_received(rig, "paste") and
         [body for _, body in said(rig)] == ["rig: fixture NothingHeard", "rig: second NothingHeard"],
         {"job": state, "second service asked": len(replies(rig)), "told": said(rig)})


def upgrade(rig, c):
    """The store of Listener 5.2, made and used by it, opens in 5.3 with nothing of it lost."""
    from scenarios import record, stack, wait_job_gone_or_failed
    newer, older = R.BIN, R.require("LISTENER_RIG_OLDER_BIN")
    R.BIN = older
    newer_words = {name: os.environ.pop(name) for name in ("LISTENER_RIG_PARTS", "LISTENER_RIG_TOLD")
                   if name in os.environ}
    stack(rig, R.config_datom(live=True))
    C.settings(rig, c, pieces="Some.420")
    rig.set_realtime_plan(transcripts=["words of the older version"])
    jid = record(rig, "older", [3])["job"]
    c.ok("the older version finished a job", wait_job_gone_or_failed(rig, jid) == "gone")
    before = [C.view(rig), rig.meta("Configuration")[1], rig.meta("ReadRepeatLimit")[1]]
    rig.kill_nexus(signal.SIGTERM)
    rig.kill_translator(signal.SIGTERM)
    R.BIN = newer
    os.environ.update(newer_words)
    rig.set_words(R.words())
    rig.start_translator()
    rig.tune()
    rig.start_nexus()
    after = [C.view(rig), rig.meta("Configuration")[1], rig.meta("ReadRepeatLimit")[1]]
    c.ok("its jobs, texts and settings are as they were", after == before, (before, after))
    limits = rig.meta("ReadContinuity")[1]
    c.ok("a limit he set is kept, and one he did not is the new store's",
         limits == "ContinuityRead.{ Some.420 None Some.1500 }", limits)
    c.note("the settings that are new", [" ".join(rig.meta(what)[1].split()) for what in
                                         ("ReadHearingRules", "ReadWaitingSound")])
    rc, answer, err = rig.listener("Retranscribe." + jid)
    c.ok("a job of the older version is heard again", rc == 0 and "Handed" in answer, (answer, err))


SCENARIOS = {
    "long_file_service": file_service,
    "long_session_service": session_service,
    "long_live": lambda rig, c: live(rig, c, 180, 100, ("Some.30", "Some.70"), 60),
    "slow_disk_recovers": lambda rig, c: slow_disk(rig, c, 14, None),
    "slow_disk_bound": lambda rig, c: slow_disk(rig, c, 40, 40960),
    "slow_disk_killed": killed_while_waiting,
    "broken_answer": broken_answer,
    "broken_file_answer": broken_file_answer,
    "quiet_recording": quiet_recording,
}
if R.parts():
    SCENARIOS["upgrade_from_5_2"] = upgrade
if os.environ.get("LISTENER_RIG_HOURS") == "1":
    # As long as the one of his that failed on 29 December, by the clock. A pause of the disk ends no
    # hearing in the first; the second lets it wait no longer than his configuration does.
    SCENARIOS["long_live_hours"] = lambda rig, c: live(rig, c, 6530, SESSION_SECONDS, None, 300)
    SCENARIOS["long_live_hours_stall_5"] = lambda rig, c: live(rig, c, 6530, SESSION_SECONDS, None, 5)
