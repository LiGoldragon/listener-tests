"""Continuity scenarios for a candidate Listener, with no outside inputs."""
import base64
import os
from pathlib import Path
import re
import subprocess
import time

import rig as R


def limits():
    """What a store holds that nobody has set."""
    return "{ Some.300 None Some.1500 }" if R.parts() else "{ None None None }"


def settings(rig, c, pieces="None", notice="None", rotation="None"):
    shape = "{ %s %s %s }" % (pieces, notice, rotation)
    rc, reply, _ = rig.meta("SetContinuity." + shape)
    c.ok("continuity settings accepted", rc == 0 and reply == "ContinuitySet." + shape, reply)


def setup(rig, c, config):
    from scenarios import stack
    stack(rig, config)
    rc, reply, _ = rig.meta("ReadContinuity")
    c.ok("new store holds the limits it is made with", rc == 0 and reply == "ContinuityRead." + limits(), reply)


def view(rig):
    rc, answer, err = rig.listener("JobViews")
    if rc != 0 or not answer.startswith("JobsViewed."):
        raise RuntimeError((rc, answer, err))
    return " ".join(answer.split())


def failure_and_retry(rig, c):
    from scenarios import (answered, desk_received, record, restart_nexus, transcribed,
                           wait_job_gone_or_failed, wait_realtime)
    setup(rig, c, R.config_datom(live=True))
    reason = "played service rejected the first attempt"
    rig.set_realtime_plan("error", message=reason)
    job = record(rig, "initial-refusal", [3])
    jid = job["job"]
    state = wait_job_gone_or_failed(rig, jid)
    failed = view(rig)
    c.ok("failed job is retryable and has the typed reason", state == "Failed" and
         jid in failed and "Retryable" in failed and "Failure.Service." in failed and reason in failed, failed)
    log = rig.log_tail("nexus", 4096)
    c.ok("failure cause is in the Nexus log", jid in log and reason in log, log)
    rig.set_realtime_plan(transcripts=["retried words"], completion_gate="text-ready", unrelated_completion=True)
    out = Path(R.RUN) / "retry.out"
    client = rig.stream("Retranscribe." + jid, str(out))
    held = wait_realtime(rig, "completion-held")
    waiting = view(rig)
    c.ok("one menu query exposes ongoing retry: backend, phase, sent time and earlier failure",
         bool(held) and client.poll() is None and jid in waiting and "Transcribing" in waiting
         and re.search(r"Some\.\{ Some\.fixture WaitingForText [1-9][0-9]* 0 \}", waiting)
         and reason in waiting, waiting)
    (Path(R.FX) / "text-ready").touch()
    client.wait(timeout=20)
    c.ok("retry hands only its matched text, once by copy", client.returncode == 0
         and answered(out.read_text(), transcribed("retried words"))
         and [x["text"] for x in desk_received(rig, "copy")] == ["retried words"]
         and not desk_received(rig, "paste"), out.read_text())
    settled = view(rig)
    c.ok("one menu query has state, time, length, text, retryability and failure",
         re.search(r"\{ \{ " + jid + r" \w+ \} [1-9][0-9]* Some\.[1-9][0-9]* "
                   r"Some\.«retried words» Retryable None", settled) and reason in settled, settled)
    restart_nexus(rig)
    reopened = view(rig)
    c.ok("the same reason and text survive reopening", reopened == settled, reopened)


def commit_audio(entries):
    return b"".join(base64.b64decode(x["audio_base64"]) for x in entries)


def live_handover(rig, c):
    from scenarios import (desk_received, said, wait_job_gone_or_failed,
                           wait_notify, wait_realtime)
    import audio_source as audio
    # A pause of the disk longer than the stall would have the recording heard again.
    setup(rig, c, R.config_datom(live=True, stall=60))
    settings(rig, c, notice="Some.1", rotation="Some.2")
    rig.set_realtime_plan(log_audio=True, session_ceiling_seconds=6,
                          distinct_replies=True, connection_plans=[{"transcripts":["first"]},
                                            {"transcripts":["second"],"session_updated_hold":0.25},
                                            {"transcripts":["third"]}])
    rc, reply, _ = rig.listener("Begin")
    if not c.ok("capture began", rc == 0 and reply.startswith("Begun.JobId."), reply):
        return
    jid = reply.split(".")[-1]
    if not c.ok("capture attached to the private source", audio.await_capture(R.PA, timeout=10)):
        return
    time.sleep(0.35)
    rc, reply, _ = rig.listener("Begin")
    c.ok("second Begin leaves the same recording running", rc == 0 and reply == "Begun.Unchanged", reply)
    wav = R.make_wav("across-the-seam.wav", [3, 7, 5, 9])
    player = audio.play_cmd(R.PA, wav, background=True, loops=2)
    try:
        wait_realtime(rig, "session-updated-sent", count=2)
        wait_notify(rig, "rig: RecordingLong")
    finally:
        try:
            player.wait(timeout=30)
        except subprocess.TimeoutExpired:
            player.kill()
            player.wait()
    rig.listener("End")
    state = wait_job_gone_or_failed(rig, jid)
    log = rig.realtime_log()
    commits = [x for x in log if x["event"] == "commit"]
    acks = [x for x in log if x["event"] == "session-updated-sent"]
    c.ok("successor is acknowledged before the old session commits",
         len(acks) >= 2 and len(commits) >= 2 and acks[1]["at"] < commits[0]["at"]
         and not any(x["event"] == "expired" for x in log),
         {"acks": acks, "sizes": [x["bytes"] for x in commits]})
    replies = [x["text"] for x in log if x["event"] == "completed"]
    c.ok("each session and piece has its own fixture reply",
         len(replies) >= 2 and len(set(replies)) == len(replies), replies)
    c.ok("ordered session texts reach the desktop once", state == "gone" and
         [x["text"] for x in desk_received(rig, "paste")] == [" ".join(replies)], state)
    c.ok("both notices appear once", [a for a,b in said(rig)].count("rig: AlreadyRecording") == 1
         and [a for a,b in said(rig)].count("rig: RecordingLong") == 1, said(rig))
    settings(rig, c)
    rig.set_realtime_plan(transcripts=["whole"], log_audio=True)
    initial_commits = len(commits)
    rc, reply, _ = rig.listener("Retranscribe." + jid)
    whole = wait_realtime(rig, "commit", count=initial_commits + 1)[initial_commits:]
    c.ok("a retranscription without limits is one commit, byte-for-byte equal to the live pieces",
         rc == 0 and len(whole) == 1 and bool(commits) and commit_audio(whole) == commit_audio(commits),
         [x["bytes"] for x in whole])


def two_hours(rig, c):
    from scenarios import answered, kept_audio, record, transcribed, wait_job_gone_or_failed
    # 8 kHz is a supported Opus decoding rate. The played service asserts its own
    # larger-than-configured per-session sample limit, not a real provider rate.
    rate = 8000
    setup(rig, c, R.config_datom(live=True, backend_timeout=60).replace(
        "24000 100", "%d 2500" % rate))
    job = record(rig, "private-placeholder", [3])
    jid = job["job"]
    if not c.ok("a completed private job can be retried", wait_job_gone_or_failed(rig, jid) == "gone"):
        return
    # Replace only the rig's own short fixture with deterministic Opus whose
    # decoded duration is two hours. No store object is written by the test.
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi",
                    "-i", "sine=frequency=432:sample_rate=48000", "-t", "7200",
                    "-c:a", "libopus", "-application", "voip", "-b:a", "8k", kept_audio(jid)],
                   check=True, timeout=120)
    size = 2 * rate
    cases = [
        ("None", "Some.3300", [3300, 3300, 600]),
        ("Some.600", "Some.3600", [600] * 12),
    ]
    for pieces, rotation, expected in cases:
        settings(rig, c, pieces=pieces, rotation=rotation)
        start = len(rig.realtime_log())
        per_session = 1 if pieces == "None" else 6
        words = ["piece %s" % chr(ord("A") + index) for index in range(len(expected))]
        rig.set_realtime_plan(
            session_ceiling_bytes=2 * rate * 3650,
            connection_plans=[{"transcripts": words[i:i + per_session]}
                              for i in range(0, len(words), per_session)],
            distinct_replies=R.parts(),
        )
        rc, reply, _ = rig.listener("Retranscribe." + jid, timeout=180)
        log = rig.realtime_log()[start:]
        commits = [row for row in log if row["event"] == "commit"]
        found = [row["bytes"] for row in commits]
        # Since 5.3 a part ends in a pause at most half a minute before its limit.
        cut = (len(found) >= len(expected) and sum(found) == size * 7200
               and all(size * (expected[0] - 30) <= n <= size * expected[0] for n in found[:-1])
               if R.parts() else found == [size * n for n in expected])
        if R.parts():
            words = [row["text"] for row in sorted((row for row in log if row["event"] == "completed"),
                                                   key=lambda row: [int(n) for n in row["item_id"].split("-")[1:]])]
        c.ok("two hours decoded and sent without missing samples (%s piece limit)" % pieces,
             rc == 0 and reply.startswith("Retranscribed.Handed.") and cut and
             not any(row["event"] == "expired" for row in log), found)
        c.ok("commit texts concatenate in service order", answered(reply, transcribed(" ".join(words))), reply)


def migrate_v7(rig, c):
    from scenarios import restart_nexus
    rig.prepare()
    subprocess.run([R.require("PRIVATE_CREATE_V7")], input=R.config_datom(), text=True,
                   cwd=R.STATE, env=R.clean_env(), check=True, timeout=20)
    rig.start_translator()
    rig.tune()
    rig.start_nexus()
    row = view(rig)
    c.ok("5.0.4 history survives in the new format without invented data",
         re.search(r"\{ \{ 00000000000000000000000000000001 \w+ \} 100 "
                   r"None Some\.«format seven text» Unavailable None \[ *\]", row), row)
    rc, reply, _ = rig.meta("ReadContinuity")
    c.ok("migration starts with the limits of a new store", rc == 0 and reply == "ContinuityRead." + limits(), reply)
    restart_nexus(rig)
    reopened = view(rig)
    c.ok("migrated history survives a second open", reopened == row, reopened)


SCENARIOS = {
    "continuity_failure_and_retry": failure_and_retry,
    "continuity_live_handover": live_handover,
    "continuity_two_hours": two_hours,
    "continuity_migrate_v7": migrate_v7,
}
