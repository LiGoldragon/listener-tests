"""The four defects of the continuity audit, against private fixtures only."""
import os
from pathlib import Path
import shutil
import struct
import subprocess

import continuity as C
import rig as R


def complete_pages(blob):
    cursor = 0
    while cursor < len(blob):
        if blob[cursor:cursor + 4] != b"OggS":
            raise ValueError("expected Ogg page")
        laces = blob[cursor + 26]
        cursor += 27 + laces + sum(blob[cursor + 27:cursor + 27 + laces])
        yield cursor


def partial_page(rig, c):
    from scenarios import answered, kept_audio, record, transcribed, wait_job_gone_or_failed
    C.setup(rig, c, R.config_datom(live=True))
    first = record(rig, "page-fixture", [3, 7, 5])
    jid = first["job"]
    if not c.ok("fixture capture kept and settled", wait_job_gone_or_failed(rig, jid) == "gone"):
        return
    file = Path(kept_audio(jid))
    saved = file.read_bytes()
    ends = list(complete_pages(saved))
    if not c.ok("two distinct truncations share the same complete pages",
                ends[-1] == len(saved) and ends[-1] - ends[-2] > 30, ends[-2:]):
        return
    for rate, chunk in ((24000, 100), (8000, 2500)):
        reply = rig.meta(
            "Configure.Backend.{ fixture OpenAiRealtimeTranscription.{ %d %d } "
            "ws://127.0.0.1:%d/v1/realtime?intent=transcription fixture-model fixture-key en x 20 }"
            % (rate, chunk, R.REALTIME_PORT))
        c.ok("fixture server and chunk accepted", reply[0] == 0 and reply[1].startswith("Configured."), reply)
        pcm = []
        for stop in (ends[-2], ends[-1] - 1):
            file.write_bytes(saved[:stop])
            before = len(rig.realtime_log())
            rig.set_realtime_plan(transcripts=["the complete pages"], log_audio=True)
            rc, text, err = rig.listener("Retranscribe." + jid)
            commits = [x for x in rig.realtime_log()[before:] if x["event"] == "commit"]
            c.ok("retry hands one complete-page reply", rc == 0 and len(commits) == 1
                 and answered(text, transcribed("the complete pages")), (text, err))
            pcm.append(C.commit_audio(commits))
            c.ok("source audio bytes are not rewritten", file.read_bytes() == saved[:stop])
        c.ok("%s Hz: unfinished page changes no complete-page PCM" % rate,
             bool(pcm[0]) and pcm[0] == pcm[1], [len(samples) // 2 for samples in pcm])


def quality(rig, c):
    from scenarios import (answered, desk_received, record, restart_nexus, transcribed,
                           wait_job_gone_or_failed, wait_notify)
    C.setup(rig, c, R.config_datom(live=True))
    rc, reply, _ = rig.meta("SetRepeatLimit.Some.{ 4 4 }")
    c.ok("repeat count and phrase bound are set together", rc == 0 and reply == "RepeatLimitSet.Some.{ 4 4 }", reply)
    rc, reply, _ = rig.meta("SetRepeatLimit.Some.{ 1 4 }")
    c.ok("one copy is not a repeat limit", rc == 0 and reply == "Refused.InvalidValue", reply)
    C.settings(rig, c, pieces="Some.3")
    rig.set_realtime_plan(transcripts=["", "ordinary tail"], log_audio=True)
    first = record(rig, "silent-answer", [3, 7, 5])
    jid = first["job"]
    state = wait_job_gone_or_failed(rig, jid)
    log = rig.realtime_log()
    blank_ids = {x["item_id"] for x in log if x["event"] == "completed" and not x["text"]}
    audible = any(abs(sample) > 1000 for (sample,) in struct.iter_unpack(
        "<h", C.commit_audio([x for x in log if x["event"] == "commit" and x["item_id"] in blank_ids])))
    returned = " ".join(x["text"] for x in log if x["event"] == "completed" and x["text"])
    warnings = wait_notify(rig, "EmptyPiece")
    row = C.view(rig)
    c.ok("an empty audible piece warns, hands the rest and remains retryable",
         audible and bool(returned) and state == "Failed" and len(warnings) == 1
         and [x["text"] for x in desk_received(rig, "paste")] == [returned]
         and all(word in row for word in ("EmptyPiece", "Retryable", returned)), row)
    C.settings(rig, c)
    rig.set_realtime_plan(transcripts=[""])
    rc, reply, _ = rig.listener("Retranscribe." + jid)
    c.ok("all-empty audible retry warns without overwriting the clipboard",
         rc == 0 and answered(reply, "Retranscribed.Suspect.{ None [ EmptyPiece ] }")
         and not desk_received(rig, "copy") and len(wait_notify(rig, "EmptyPiece", count=2)) == 2, reply)

    repeated = "The lamp turns! the lamp turns, THE LAMP TURNS. The lamp turns."
    rig.set_realtime_plan(transcripts=[repeated], unrelated_completion=True)
    rc, reply, _ = rig.listener("Retranscribe." + jid)
    row = C.view(rig)
    c.ok("matched repeated reply is marked, neither edited nor withheld",
         rc == 0 and answered(reply, "Retranscribed.Suspect.{ Some.{ «%s» Copied } [ RepeatedPhrase ] }" % repeated)
         and len(wait_notify(rig, "RepeatedPhrase")) == 1
         and [x["text"] for x in desk_received(rig, "copy")] == [repeated]
         and all(word in row for word in ("Failed", "RepeatedPhrase", "Retryable", repeated)), row)
    restart_nexus(rig)
    c.ok("the suspect classification and configured limit survive reopen",
         C.view(rig) == row and rig.meta("ReadRepeatLimit")[1] == "RepeatLimitRead.Some.{ 4 4 }")
    near_limit = "the lamp turns the lamp turns the lamp turns"
    rig.set_realtime_plan(transcripts=[near_limit])
    rc, reply, _ = rig.listener("Retranscribe." + jid)
    row = C.view(rig)
    c.ok("below-limit reply hands normally and clears the suspect mark",
         rc == 0 and answered(reply, transcribed(near_limit)) and
         "Delivered" in row and "RepeatedPhrase" not in row, row)


def legacy(rig, c, version):
    from scenarios import restart_nexus
    source = Path(R.require("LISTENER_RIG_LEGACY_FIXTURES"))
    rig.prepare()
    original = source / version / "listener.matrix"
    store = Path(R.STATE) / "listener.matrix"
    before = original.read_bytes()
    shutil.copyfile(original, store)
    audio = sorted((source / "audio").glob("*.opus"))
    audio_before = {file: file.read_bytes() for file in audio}
    rig.start_translator()
    rig.tune()
    rig.start_nexus()
    row = C.view(rig)
    receipts = rig.meta("Configuration")[1]
    c.ok("%s: keeps the recorded legacy reason, retained text and retryable audio" % version,
         bool(audio) and "Retryable" in row and "[ { realtime Failure.Service.quota } ]" in row
         and "Some.1000 Some.«kept text»" in row, row)
    c.ok("%s: only the unsupported Gemini backend and order entry were removed" % version,
         "old-gemini" not in receipts and "[ realtime ]" in receipts and
         "realtime OpenAiRealtimeTranscription." in receipts, receipts)
    c.note("supported backend settings", receipts)
    restart_nexus(rig)
    c.ok("%s: same jobs and failure reasons after second open" % version, C.view(rig) == row, C.view(rig))
    c.ok("%s: opening the copy did not change any source or recording" % version,
         original.read_bytes() == before and all(f.read_bytes() == data for f, data in audio_before.items())
         and store.read_bytes() != before)


def unreadable(rig, c):
    rig.prepare()
    store = Path(R.STATE) / "listener.matrix"
    source = Path(R.require("LISTENER_RIG_LEGACY_FIXTURES"))
    data = (source / "v6" / "listener.matrix").read_bytes()
    rig.start_translator()
    rig.tune()
    cases = (("not a database", b"not a Matrix store\n", False),
             ("empty store", b"", False),
             ("short header", data[:16], True),
             ("half a Matrix", data[:len(data) // 2], True),
             ("one byte short", data[:-1], True))
    for name, content, truncated in cases:
        store.write_bytes(content)
        inode = store.stat().st_ino
        notice_count = len(rig.notify_log())
        nexus = subprocess.run([os.path.join(R.BIN, "listener-nexus")], cwd=R.STATE,
                               env=R.clean_env(), check=False, capture_output=True, text=True, timeout=15)
        c.ok("%s: Listener refuses rather than panics, before binding and without writing" % name,
             nexus.returncode == (78 if truncated else 1) and bool(nexus.stderr)
             and "panicked" not in nexus.stderr and "assertion failed" not in nexus.stderr
             and not any((Path(R.STATE) / s).exists() for s in R.NEXUS_SOCKETS)
             and store.stat().st_ino == inode and store.read_bytes() == content,
             {"exit": nexus.returncode, "stderr": nexus.stderr.strip()})
        if truncated:
            c.ok("%s: startup error names the store, damage and recovery" % name,
                 all(mark in nexus.stderr for mark in (str(store), "truncated", "complete backup")),
                 nexus.stderr.strip())
            notices = rig.notify_log()[notice_count:]
            c.ok("%s: Translator shows the same advice once at the desktop" % name,
                 len(notices) == 1 and "Listener did not start" in notices[0]["summary"]
                 and all(mark in notices[0]["body"] for mark in
                         (str(store), "truncated", "complete backup")), notices)
        (Path(R.STATE) / "configuration.datom").write_text(R.config_datom())
        create = subprocess.run([os.path.join(R.BIN, "listener-create")], cwd=R.STATE,
                                env=R.clean_env(), check=False, capture_output=True, text=True, timeout=15)
        c.ok("%s: explicit create also refuses the existing store" % name,
             create.returncode == 1 and "StoreAlreadyExists" in create.stderr
             and store.stat().st_ino == inode and store.read_bytes() == content, create.stderr.strip())


SCENARIOS = {
    "audit_partial_page": partial_page,
    "audit_suspect_text": quality,
    "audit_migrate_160": lambda rig, c: legacy(rig, c, "v5"),
    "audit_migrate_190": lambda rig, c: legacy(rig, c, "v6"),
    "audit_unreadable_store": unreadable,
}
