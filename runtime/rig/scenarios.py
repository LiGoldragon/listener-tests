#!/usr/bin/env python3 -I
"""Scenarios for the Listener runtime.

Each scenario runs in a process of its own (LISTENER_RIG_SCENARIO=<name>), starts the isolated
stack, drives the built clients, and judges the outcome from logs the rig does not write itself:
the kept audio file, the HTTP fixture log, the desktop sink receipts, the notification fixture
log, the Jobs view, and the subscriber's frames. Results are appended to results.jsonl under the
work directory, one JSON line per scenario.

  scenarios.py --list
  scenarios.py NAME [NAME...]
"""
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
import wave
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rig as R  # noqa: E402
import audio_source as A  # noqa: E402
import fixture_audio as F  # noqa: E402
import recording_edges  # noqa: E402

RESULTS = os.path.join(R.WORK, "results.jsonl")
os.makedirs(R.WORK, exist_ok=True)
os.environ["PULSE_BIN_DIR"] = R.PULSE_BIN
GATE_WAIT = 20

JOB_RE = re.compile(r"\{ ([0-9a-f]{32}) (\w+) \}")


class Check:
    def __init__(self, scenario):
        self.scenario = scenario
        self.items = []
        self.observations = []

    def ok(self, name, cond, detail=None, grade="exercised-production-path"):
        self.items.append({"check": name, "pass": bool(cond), "detail": detail, "grade": grade})
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  detail=%s" % (str(detail)[:400])), flush=True)
        return cond

    def note(self, name, value, grade="exercised-production-path"):
        self.observations.append({"observation": name, "value": value, "grade": grade})
        print("OBS  %s = %s" % (name, str(value)[:400]), flush=True)

    def finish(self):
        rec = {"scenario": self.scenario, "checks": self.items, "observations": self.observations,
               "passed": sum(1 for c in self.items if c["pass"]), "failed": sum(1 for c in self.items if not c["pass"])}
        with open(RESULTS, "a") as f:
            f.write(json.dumps(rec) + "\n")
        print("== %s: %d passed, %d failed" % (self.scenario, rec["passed"], rec["failed"]), flush=True)
        return rec


def wav_seconds(path):
    with wave.open(path) as w:
        return w.getnframes() / float(w.getframerate())


def sha(path_or_bytes):
    data = open(path_or_bytes, "rb").read() if isinstance(path_or_bytes, str) else path_or_bytes
    return hashlib.sha256(data).hexdigest()


def jobs_map(rig):
    rc, out, err = rig.listener("Jobs", label="jobs")
    return {jid: state for jid, state in JOB_RE.findall(out)}, out


def wait_job_gone_or_failed(rig, jid, timeout=GATE_WAIT):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        m, out = jobs_map(rig)
        last = m.get(jid, "gone")
        if last in ("gone", "Failed", "Cancelled"):
            return last
        time.sleep(0.5)
    return last


def wait_desk(rig, kind, count, timeout=GATE_WAIT):
    end = time.time() + timeout
    while time.time() < end:
        n = len([e for e in rig.desk_log() if e.get("event") == "received" and e.get("kind") == kind])
        if n >= count:
            return n
        time.sleep(0.2)
    return len([e for e in rig.desk_log() if e.get("event") == "received" and e.get("kind") == kind])


def desk_received(rig, kind=None):
    return [e for e in rig.desk_log() if e.get("event") == "received" and (kind is None or e.get("kind") == kind)]


def wait_gone(path, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if not os.path.exists(path):
            return True
        time.sleep(0.2)
    return not os.path.exists(path)


def wait_notify(rig, needle, count=1, timeout=GATE_WAIT):
    end = time.time() + timeout
    while time.time() < end:
        hits = [n for n in rig.notify_log() if needle in json.dumps(n)]
        if len(hits) >= count:
            return hits
        time.sleep(0.3)
    return [n for n in rig.notify_log() if needle in json.dumps(n)]


def replies(rig):
    return [h for h in rig.http_log() if h.get("phase") != "arrival"]


def arrivals(rig, route=None):
    return [h for h in rig.http_log() if h.get("phase") == "arrival" and (route is None or h.get("route") == route)]


def make_wav(rig, name, ids):
    return R.make_wav(name, ids)


def record(rig, name, ids, hold=None, label=None):
    """Begin, play the tone utterances into the private sink, End."""
    wav = make_wav(rig, "utt-%s.wav" % name, ids)
    dur = wav_seconds(wav)
    rc, out, err = rig.listener("Begin", label=(label or name) + ":start")
    if rc != 0 or not out.startswith("Begun.JobId."):
        return {"error": (rc, out, err)}
    jid = out.rsplit(".", 1)[1]
    t_began = time.time()
    if not A.await_capture(R.PA, timeout=10):
        return {"error": "production capture never connected to private source", "job": jid}
    # Allow the newly-linked PipeWire stream to leave preroll before injecting
    # the first deterministic tone; otherwise the first utterance can be
    # clipped even though source-output readiness has been observed.
    time.sleep(0.35)
    player = A.play_cmd(R.PA, wav, background=True, loops=1)
    # Wait for paplay to drain the synthetic utterance instead of estimating
    # duration; PipeWire scheduling/preroll can otherwise truncate the final
    # tone and make the independent oracle miss an utterance.
    if hold is None:
        try:
            player.wait(timeout=max(10.0, 3.0 * dur))
        except subprocess.TimeoutExpired:
            player.kill()
            player.wait()
    else:
        time.sleep(hold)
    t_end_call = time.time()
    rc2, out2, err2 = rig.listener("End", label=(label or name) + ":end")
    t_ended = time.time()
    return {"job": jid, "start": out, "end": out2, "end_rc": rc2, "played": ids, "wav": wav,
            "wav_seconds": round(dur, 2), "held_s": round(t_end_call - t_began, 2),
            "end_call_s": round(t_ended - t_end_call, 3), "began_wall": t_began, "ended_wall": t_ended}


def kept_audio(jid):
    return R.AUDIO + "/" + jid + ".opus"


def opus_check(path):
    if not os.path.exists(path):
        return {"exists": False}
    p = subprocess.run([R.OPUSINFO, path], capture_output=True, text=True)
    res = F.decode_file(path)
    return {"exists": True, "bytes": os.path.getsize(path), "sha256": sha(path), "opusinfo_rc": p.returncode,
            "duration": res["duration"], "ids": res["ids"], "unmatched": len(res.get("unmatched_tones", []))}


def stack(rig, config=None, capacity=64, pulse=True):
    rig.prepare()
    rig.start_http()
    rig.start_realtime()
    rig.start_pulse()
    rig.start_pair("Create", capacity, config or R.config_datom())
    rig.set_desk(paste="ok", copy="ok")


def restart_nexus(rig, capacity=64):
    """Kill the Nexus; the launcher stops the Translator and ends; the pair is started again, Open."""
    rig.kill_nexus(signal.SIGKILL)
    rig.start_pair("Open", capacity)


def expected_text(ids):
    return "utterance " + " ".join(str(i) for i in ids)


def squashed(text):
    """A datom the client printed, its whitespace (and the line breaks of a long one) made single spaces."""
    return " ".join(text.split())


def transcribed(text, handing="Copied"):
    """What Retranscribe answers when its job is heard and handed (Listener 1.5.0)."""
    return "Retranscribed.Handed.{ «%s» %s }" % (text, handing)


def untranscribed(*tries):
    """What Retranscribe answers when every backend failed: each try as `{ <backend> Failure.<arm> }`.
    With no try at all (no backend was left to try) the vector is empty."""
    if not tries:
        return "Retranscribed.Untranscribed.[]"
    return "Retranscribed.Untranscribed.[ %s ]" % " ".join("{ %s Failure.%s }" % t for t in tries)


def answered(out, expected):
    """The client's answer is the expected datom, whitespace aside (an empty vector may print as `[ ]`)."""
    return squashed(out).replace("[ ]", "[]") == expected


# ---------------------------------------------------------------- scenarios

def s_private_source_guard(rig, c):
    """Prove the graph is private and hardware-free before any capture is requested."""
    rig.prepare()
    info = rig.start_pulse()
    listed = A.run_client(R.PA, "pactl", "list", "short", "sources", capture_output=True, text=True)
    sources = [line for line in listed.stdout.splitlines() if line.strip()]
    cfg = R.config_datom()
    c.ok("private daemon has exactly one synthetic monitor and no hardware source",
         listed.returncode == 0 and len(sources) == 1 and info["source"] in sources[0], sources)
    expected_socket = "unix:%s" % A.paths(R.PA)["sock"]
    expected_server = "AudioServerAddress.%s" % expected_socket
    c.ok("recording config names the private socket exactly",
         expected_server in cfg.split(),
         {"expected": expected_server, "configuration": cfg})
    c.ok("recording config names its only source and contains no Default source/server",
         "SourceName.fixture.monitor" in cfg and " Default " not in cfg, cfg)
    env = A.client_env(R.PA, {"PULSE_SERVER":"unix:/host/forbidden", "XDG_RUNTIME_DIR":"/host/forbidden", "PATH":os.environ["PATH"]})
    c.ok("private client environment overwrites foreign audio endpoints",
         env["PULSE_SERVER"] == "unix:" + A.paths(R.PA)["sock"] and env["XDG_RUNTIME_DIR"] == A.paths(R.PA)["runtime"], env)


def s_happy_openai(rig, c):
    stack(rig)
    r = record(rig, "happy", [3, 7, 12], label="happy")
    c.ok("Begin began and End ended", "error" not in r and r["end"] == "Ended.JobId." + r["job"], r)
    jid = r["job"]
    state = wait_job_gone_or_failed(rig, jid)
    c.ok("job delivered and retired from Jobs", state == "gone", state)
    kept = opus_check(kept_audio(jid))
    c.note("kept audio", {k: v for k, v in kept.items() if k != "ids"})
    c.ok("kept audio is a decodable Ogg Opus file", kept.get("exists") and kept.get("opusinfo_rc") == 0 and kept.get("duration", 0) > 0, kept)
    c.ok("independent oracle hears the played utterances in the kept file", kept.get("ids") == r["played"], kept.get("ids"))
    http = [h for h in replies(rig) if h.get("route") == "openai"]
    c.ok("exactly one transcription request for the job", len(http) == 1, len(http))
    h = http[0] if http else {}
    c.ok("request is multipart to /v1/audio/transcriptions with bearer auth", h.get("path") == "/v1/audio/transcriptions" and h.get("bearer_ok") is True, h)
    c.ok("request carries model, language, prompt (with terms), response_format=json",
         h.get("fields", {}).get("model") == "fixture-model" and h.get("fields", {}).get("language") == "en"
         and h.get("fields", {}).get("response_format") == "json"
         and h.get("fields", {}).get("prompt") == "Transcribe all words exactly as heard.\nTerms: Listener", h.get("fields"))
    c.ok("uploaded file is audio/ogg, byte-identical to the kept file", h.get("file_type") == "audio/ogg" and h.get("file_sha256") == kept.get("sha256"), (h.get("file_sha256"), kept.get("sha256")))
    c.ok("service heard the uploaded tones", h.get("heard_ids") == r["played"], h.get("heard_ids"))
    d = desk_received(rig, "paste")
    c.ok("focused delivery: paste sink received the exact text once", len(d) == 1 and d[0]["text"] == expected_text(r["played"]), [x.get("text") for x in d])
    c.ok("no copy fallback on successful paste", len(desk_received(rig, "copy")) == 0)
    rc, out, err = rig.listener("History", label="history")
    c.ok("text is persisted and listed in History", ("utterance" in out) and jid in out, out[:300])
    rc, out, err = rig.listener("RecallJob." + jid, label="recall-job")
    c.ok("retained text is recallable by job id", out.startswith("JobRecalled.") and "utterance 3 7 12" in out, out)
    c.note("delivered text (desk receipt)", d[0]["text"] if d else None)
    c.note("latency toggle end (s)", r["end_call_s"])
    rc, out, err = rig.listener("Recall", label="recall-last")
    c.ok("Recall returns the last text", out.startswith("Recalled.") and "utterance 3 7 12" in out, out)
    d2 = desk_received(rig, "paste")
    c.note("Recall is an explicit repeat of the paste effect (receipts now)", len(d2), grade="observation")


def s_ordering(rig, c, sequence):
    cfg = R.config_datom(sequence=sequence)
    stack(rig, config=cfg)
    # first request slow, so the second recording happens during the first transcription
    rig.set_http_plan(openai=[{"do": "delay", "ms": 7000, "then": {"do": "ok"}}])
    a = record(rig, "first", [3], label="first")
    t0 = time.time()
    rc, out, err = rig.listener("Jobs", label="during-first-transcription")
    jobs_latency = round(time.time() - t0, 3)
    c.ok("Jobs answers while the first transcription is in flight", rc == 0 and "Transcribing" in out, out[:200])
    c.note("Jobs latency while transcribing (s)", jobs_latency)
    b_start = time.time()
    rc, out, err = rig.listener("Begin", label="second:start")
    b_started_after = round(time.time() - b_start, 3)
    c.ok("second Begin begins recording while first is transcribing", out.startswith("Begun.JobId.") and b_started_after < 2.0,
         {"out": out, "seconds": b_started_after})
    b_id = out.rsplit(".", 1)[1] if out.startswith("Begun.JobId.") else None
    wav = make_wav(rig, "utt-second.wav", [7])
    assert A.await_capture(R.PA, timeout=10)
    A.play_cmd(R.PA, wav, background=True)
    time.sleep(max(4.0, 2.2 * wav_seconds(wav)))
    rc, out, err = rig.listener("End", label="second:end")
    c.ok("second End ends the second recording", out == "Ended.JobId." + str(b_id), out)
    # wait for both to drain
    end = time.time() + 45
    order = []
    while time.time() < end:
        got = desk_received(rig, "paste")
        if len(got) >= 2:
            break
        time.sleep(0.5)
    got = desk_received(rig, "paste")
    texts = [g["text"] for g in got]
    c.note("paste order (receipts)", texts, grade="observation")
    if sequence == "AsRecorded":
        c.ok("AsRecorded delivers the first recording before the second", texts == [expected_text([3]), expected_text([7])], texts)
    else:
        c.ok("AsReady delivers both recordings", sorted(texts) == sorted([expected_text([3]), expected_text([7])]), texts)
        c.note("AsReady order is not asserted (no readiness-FIFO guarantee)", texts, grade="observation")
    c.ok("both jobs delivered and retired", wait_job_gone_or_failed(rig, a["job"]) == "gone" and wait_job_gone_or_failed(rig, b_id) == "gone")
    http = [h for h in replies(rig) if h.get("route") == "openai"]
    c.note("request arrival order (heard ids)", [h.get("heard_ids") for h in http], grade="observation")


CONFIGURE_GATE_SECONDS = 40
CONFIGURE_BACKEND_SECONDS = 50


def s_configure_sequence_snapshot(rig, c):
    """A sequence change snapshots each admitted job, including jobs Waiting.

    A is deliberately held in transcription.  B is admitted under AsRecorded
    and reaches Waiting behind A.  Changing the live setting must not promote B;
    C, admitted afterwards under AsReady, is nevertheless eligible to pass A.
    """
    stack(rig, config=R.config_datom(sequence="AsRecorded", backend_timeout=CONFIGURE_BACKEND_SECONDS))
    gate = "first-recording"
    rig.set_http_plan(openai=[{"do": "gate", "gate": gate, "seconds": CONFIGURE_GATE_SECONDS}])
    a = record(rig, "sequence-old-a", [3], label="sequence-old-a")
    assert wait_http_arrival(rig, 1)
    b = record(rig, "sequence-old-b", [7], label="sequence-old-b")
    # Wait until B has completed its quick transcription and is held by A.
    deadline = time.time() + 12
    state_b = None
    while time.time() < deadline:
        states, _ = jobs_map(rig)
        state_b = states.get(b.get("job"))
        if state_b == "Waiting":
            break
        time.sleep(.2)
    c.ok("the old AsRecorded job reaches Waiting behind unfinished A", state_b == "Waiting", state_b)
    rc, out, err = rig.meta("Configure.Sequence.AsReady", label="sequence-change")
    c.ok("live sequence change is accepted", rc == 0 and out.startswith("Configured.Sequence"), (rc, out, err))
    time.sleep(.8)
    states, jobs = jobs_map(rig)
    c.ok("the already waiting AsRecorded job does not advance on Configure", states.get(b["job"]) == "Waiting", jobs[:300])

    # C is admitted after the change and can be delivered with A still held.
    cc = record(rig, "sequence-new-c", [12], label="sequence-new-c")
    c_wait = wait_desk(rig, "paste", 1, timeout=12)
    texts = [d["text"] for d in desk_received(rig, "paste")]
    c.ok("new AsReady job can pass the unfinished older job", c_wait >= 1 and texts == [expected_text([12])],
         {"texts": texts, "jobs": jobs_map(rig)[1][:300]})
    states, jobs = jobs_map(rig)
    c.ok("old Waiting job remains held until its own snapshot predecessor finishes",
         states.get(b["job"]) == "Waiting", jobs[:300])
    rig.release_http(gate)
    wait_desk(rig, "paste", 3, timeout=25)
    texts = [d["text"] for d in desk_received(rig, "paste")]
    c.ok("after A finishes, the old Waiting job drains once",
         texts == [expected_text([12]), expected_text([3]), expected_text([7])], texts)
    c.ok("all three jobs retire", all(wait_job_gone_or_failed(rig, j) == "gone"
                                      for j in (a["job"], b["job"], cc["job"])))


def s_blocker(rig, c):
    """Removing a blocker advances eligible delivery: jobs wait behind an occupied claim, drain in recording order."""
    # The occupied desktop claim is released explicitly below; keep the
    # production deadline longer than this intentional gate window.
    stack(rig, config=R.config_datom(desktop_deadline=60))
    rig.set_desk(paste="gate")
    a = record(rig, "blk-a", [3], label="blocker-a")
    wait_desk(rig, "paste", 1)
    c.ok("paste of the first job is blocked on the desktop gate", len(desk_received(rig, "paste")) == 1)
    b = record(rig, "blk-b", [7], label="blocker-b")
    cc = record(rig, "blk-c", [12], label="blocker-c")
    time.sleep(3)
    m, out = jobs_map(rig)
    c.ok("waiting jobs stay waiting while the claim is occupied", m.get(b["job"]) in ("Waiting", "Transcribing") and m.get(cc["job"]) in ("Waiting", "Transcribing"), out[:300])
    c.note("states behind the blocker", {a["job"][:6]: m.get(a["job"]), b["job"][:6]: m.get(b["job"]), cc["job"][:6]: m.get(cc["job"])}, grade="observation")
    rig.set_desk(paste="ok")
    rig.release_gate("paste")
    end = time.time() + 40
    while time.time() < end and len(desk_received(rig, "paste")) < 3:
        time.sleep(0.3)
    texts = [d["text"] for d in desk_received(rig, "paste")]
    c.ok("releasing the blocker drains the waiting jobs in recording order", texts == [expected_text([3]), expected_text([7]), expected_text([12])], texts)
    c.ok("all three jobs retired", all(wait_job_gone_or_failed(rig, j) == "gone" for j in (a["job"], b["job"], cc["job"])))


def s_desktop_deadline(rig, c):
    """The owner releases an unanswered paste without a copy or a second paste, and the deadline ends the
    program's whole process group: the gated paste program starts a grandchild of its own group, and the
    grandchild is gone as well as the program."""
    stack(rig, config=R.config_datom(desktop_deadline=2))
    rig.set_desk(paste="gate", copy="ok", fork=True)
    first = record(rig, "deadline-first", [3])
    assert wait_desk(rig, "paste", 1) == 1
    receipt = desk_received(rig, "paste")[0]
    c.ok("the first desktop operation reached the deliberately blocked program",
         receipt["planned"] == "gate" and receipt["text"] == expected_text([3]), receipt)
    until = time.monotonic() + 10
    grandchildren = []
    while not grandchildren and time.monotonic() < until:
        grandchildren = [x for x in rig.desk_log() if x["event"] == "grandchild"]
        time.sleep(.05)
    c.ok("the blocked program started a grandchild in its own process group",
         len(grandchildren) == 1 and grandchildren[0]["parent"] == receipt["pid"]
         and grandchildren[0]["group"] == os.getpgid(receipt["pid"]) and A._alive(grandchildren[0]["pid"]),
         grandchildren)
    first_state = wait_job_gone_or_failed(rig, first["job"])
    c.ok("the stalled desktop operation retires without the gate being opened",
         first_state == "gone" and not desk_received(rig, "copy"), rig.desk_log())
    until = time.monotonic() + 5
    while any(A._alive(pid) for pid in [receipt["pid"]] + [x["pid"] for x in grandchildren]) \
            and time.monotonic() < until:
        time.sleep(.05)
    c.ok("the unanswered child did not outlive its caller",
         not A._alive(receipt["pid"]) and not any(x["event"] == "released" for x in rig.desk_log()),
         rig.desk_log())
    c.ok("the grandchild did not outlive it either: the deadline ended the program's whole process group",
         bool(grandchildren) and not any(A._alive(x["pid"]) for x in grandchildren), grandchildren)
    rig.set_desk(paste="ok", fork=False)
    second = record(rig, "deadline-next", [7])
    second_state = wait_job_gone_or_failed(rig, second["job"])
    c.ok("a later job delivers normally without replaying the first paste",
         second_state == "gone" and [r["text"] for r in desk_received(rig, "paste")] ==
         [expected_text([3]), expected_text([7])] and not desk_received(rig, "copy"),
         rig.desk_log())


def s_failure(rig, c):
    second = ("{ second OpenAiTranscription http://127.0.0.1:%d second-model fixture-key en «Transcribe all words exactly as heard.» 20 }"
              % R.OPENAI_PORT)
    stack(rig, config=R.config_datom(order=["fixture", "second"], extra_backends=[second]))
    # F1: first backend fails, the second answers
    rig.set_http_plan(openai=[{"do": "status", "code": 500}])
    f1 = record(rig, "f1", [3], label="f1")
    st = wait_job_gone_or_failed(rig, f1["job"])
    c.ok("F1 fallback: job delivered from the second backend", st == "gone", st)
    fails = wait_notify(rig, "rig: BackendFailed")
    c.ok("F1 the failed attempt is told", any("rig: fixture Service 500" in json.dumps(n) for n in fails), fails)
    c.ok("F1 the second backend received the job audio", [h["fields"]["model"] for h in replies(rig)] == ["fixture-model", "second-model"])
    c.ok("F1 desk receives the second backend's text", [d["text"] for d in desk_received(rig, "paste")] == [expected_text([3])])
    # F2: every configured backend fails -> exhausted, audio kept, retranscribe later
    rig.set_http_plan(openai=[{"do": "status", "code": 503}] * 2)
    f2 = record(rig, "f2", [7], label="f2")
    st = wait_job_gone_or_failed(rig, f2["job"])
    c.ok("F2 exhausted job is Failed and kept", st == "Failed", st)
    ex = wait_notify(rig, "rig: Exhausted")
    c.ok("F2 exhaustion is notified", len(ex) >= 1, ex)
    kept = opus_check(kept_audio(f2["job"]))
    c.ok("F2 audio remains kept and decodable after exhaustion", kept.get("exists") and kept.get("ids") == [7], kept.get("ids"))
    rig.set_http_plan()
    rc, out, err = rig.listener("Retranscribe." + f2["job"], label="retranscribe-f2")
    c.ok("F2 Retranscribe answers once the job settles, with its text and how it was handed",
         answered(out, transcribed(expected_text([7]))), out)
    st = wait_job_gone_or_failed(rig, f2["job"])
    c.ok("F2 retranscription delivers the text", st == "gone", st)
    c.ok("F2 desk receives the retranscribed text on the copy program, and the paste program is not run for it",
         [d["text"] for d in desk_received(rig, "copy")] == [expected_text([7])]
         and [d["text"] for d in desk_received(rig, "paste")] == [expected_text([3])],
         {"copy": [d["text"] for d in desk_received(rig, "copy")],
          "paste": [d["text"] for d in desk_received(rig, "paste")]})
    # F3: a backend that the Order names is not removed; without an Order there is nobody to hear it again
    _, reply, _ = rig.meta("Configure.RemoveBackend.second", label="f3-remove")
    c.ok("F3 a backend of the Order is not removed", reply == "Refused.UnknownBackend.second", reply)
    rig.meta("Configure.Order.[ ]")
    requests_before = len(arrivals(rig))
    _, reply, _ = rig.listener("Retranscribe." + f2["job"], label="f3-no-backend")
    c.ok("F3 Retranscribe without an Order is refused, and the job stays as it was",
         reply == "Refused.NoBackend" and wait_job_gone_or_failed(rig, f2["job"]) == "gone"
         and len(arrivals(rig)) == requests_before, reply)
    # F4 negatives: plain HTTP to a non-loopback host is refused without a request
    rig.meta("Configure.Backend.{ fixture OpenAiTranscription http://example.com:80 fixture-model fixture-key en x 20 }")
    rig.meta("Configure.Order.[ fixture ]")
    n4 = record(rig, "f4", [3], label="f4-address")
    st = wait_job_gone_or_failed(rig, n4["job"])
    c.ok("F4 a non-loopback http address is refused and the job fails", st == "Failed", st)
    address = [n for n in rig.notify_log() if "rig: fixture AddressRefused" in json.dumps(n)]
    c.ok("F4 the refusal is notified", len(address) >= 1, address)
    # F5: malformed response
    rig.meta("Configure.Backend.{ fixture OpenAiTranscription http://127.0.0.1:%d fixture-model fixture-key en x 20 }" % R.OPENAI_PORT)
    rig.set_http_plan(openai=[{"do": "malformed"}])
    m5 = record(rig, "f5", [5], label="f5-malformed")
    st = wait_job_gone_or_failed(rig, m5["job"])
    c.ok("F5 a malformed response fails the attempt and exhausts", st == "Failed", st)
    c.ok("F5 the malformed response is notified", len(wait_notify(rig, "rig: fixture ResponseMalformed")) >= 1)
    # F6: a missing credential: the secret program is asked for an unknown entry
    rig.meta("Configure.Backend.{ fixture OpenAiTranscription http://127.0.0.1:%d fixture-model no-such-entry en x 20 }" % R.OPENAI_PORT)
    rig.set_http_plan()
    before = len(rig.http_log())
    m6 = record(rig, "f6", [9], label="f6-key")
    st = wait_job_gone_or_failed(rig, m6["job"])
    c.ok("F6 a credential the program cannot supply fails the job before any request", st == "Failed" and len(rig.http_log()) == before, (st, len(rig.http_log()) - before))
    c.ok("F6 the credential failure is notified", len(wait_notify(rig, "rig: fixture FailedTool 4")) >= 1)


def assert_paste_ended(rig, c, what):
    entry = desk_received(rig, "paste")[0]
    # Whichever side died, the pair launcher stops the other with SIGTERM, and neither death leaves
    # the Translator alive to drop its paste program: the program outlives the pair, blocked at its
    # gate. Opening the gate lets its single effect complete; the pair, started again, never starts it again.
    rig.release_gate("paste")
    until = time.monotonic() + 10
    while A._alive(entry["pid"]) and time.monotonic() < until:
        time.sleep(.05)
    exited = [x for x in rig.desk_log() if x["pid"] == entry["pid"] and x["event"] == "exit"]
    c.ok("the original paste process ends once, without automatic replay",
         not A._alive(entry["pid"]) and len(exited) == 1 and exited[0]["status"] == 0,
         {"kind": what, "pid": entry["pid"], "exit": exited})


def s_restart_paste(rig, c, what):
    """Uncertainty: a paste whose outcome is unknowable when the process dies is never replayed."""
    stack(rig, config=R.config_datom(desktop_deadline=120))
    rig.set_desk(paste="gate", copy="ok")
    a = record(rig, "unc-a", [3], label="unc-a")
    n = wait_desk(rig, "paste", 1)
    c.ok("the paste program has received the text and is blocked", n == 1, n)
    if what == "translator":
        # The launcher stops the Nexus when the Translator dies, so the Nexus cannot observe the death
        # and settle the paste while it runs: the pair ends and is started again, and the open settles it.
        rig.kill_translator(signal.SIGKILL)
        time.sleep(2)
        rig.start_pair("Open", 64)
        st = wait_job_gone_or_failed(rig, a["job"])
        c.ok("translator killed mid-paste, pair restarted: the open settles the unanswered paste as Kept (no fallback copy)", st == "gone", st)
        c.ok("no copy program was started for the unanswered paste", len(desk_received(rig, "copy")) == 0)
    else:  # nexus killed mid-paste: the delivery claim is persisted and settled on Open
        rig.kill_nexus(signal.SIGKILL)
        time.sleep(1)
        rig.start_pair("Open", 64)
        m, out = jobs_map(rig)
        c.ok("after Open the claimed job is settled and not reported as pending", a["job"] not in m, out[:300])
    rig.set_desk(paste="ok")
    assert_paste_ended(rig, c, what)
    c.ok("no replayed paste after restart", len(desk_received(rig, "paste")) == 1, [d["text"] for d in desk_received(rig, "paste")])
    c.ok("no copy after restart", len(desk_received(rig, "copy")) == 0)
    rc, out, err = rig.listener("Jobs", label="after-restart")
    c.ok("Jobs empty after the settled claim", out == "JobsListed.[]", out)
    # An explicit recall is a fresh instruction: it delivers the retained text once, even though the
    # earlier paste was unanswered. Nothing else delivers it.
    rc, out, err = rig.listener("RecallJob." + a["job"], label="recall-settled")
    texts = [d["text"] for d in desk_received(rig, "paste")]
    c.ok("an explicit RecallJob of the settled job hands its text to the desk once more",
         out.startswith("JobRecalled.") and "utterance 3" in out and texts == [expected_text([3]), expected_text([3])], (out, texts))


def s_settled_paste_never_replayed(rig, c, what):
    """A paste unanswered when the Nexus or the Translator dies is settled Kept on each open, and no
    open replays it: the desk receipts stay at the one invocation across three Nexus restarts, and
    the original program is never started again."""
    stack(rig, config=R.config_datom(desktop_deadline=120))
    rig.set_desk(paste="gate", copy="ok")
    a = record(rig, "zr-a", [3], label="zero-repeats-a")
    c.ok("the paste program has received the text and is blocked", wait_desk(rig, "paste", 1) == 1)
    if what == "translator":
        rig.kill_translator(signal.SIGKILL)  # the launcher stops the Nexus and ends
        rig.start_pair("Open", 64)
        st = wait_job_gone_or_failed(rig, a["job"])
        c.ok("translator killed mid-paste, pair restarted: the unanswered paste is settled Kept", st == "gone", st)
        c.ok("no copy program was started for the unanswered paste", len(desk_received(rig, "copy")) == 0)
    for i in range(3):
        # Three kills and opens of the Nexus. Under the nexus kind the first is the mid-paste kill.
        restart_nexus(rig)
        time.sleep(0.5)
        m, out = jobs_map(rig)
        pastes = len(desk_received(rig, "paste"))
        c.ok("Open %d: the settled job is not pending and no paste is replayed" % (i + 1),
             a["job"] not in m and pastes == 1, {"pending": a["job"] in m, "receipts": pastes})
    rig.set_desk(paste="ok")
    assert_paste_ended(rig, c, what)
    texts = [d["text"] for d in desk_received(rig, "paste")]
    c.ok("no paste replay across three restarts", texts == [expected_text([3])], texts)
    rc, out, err = rig.listener("Jobs", label="after-restarts")
    c.ok("Jobs is empty after the settled claim", out == "JobsListed.[]", out)


def s_recall_after_unanswered_paste(rig, c):
    """An explicit RecallJob and an explicit Recall each hand the retained text to the desk exactly
    once: one new handoff per request. A restart in between adds none."""
    stack(rig, config=R.config_datom(desktop_deadline=120))
    rig.set_desk(paste="gate", copy="ok")
    a = record(rig, "rc-a", [3], label="recall-a")
    wait_desk(rig, "paste", 1)
    restart_nexus(rig)  # mid-paste: the claim is settled Kept on this open
    time.sleep(0.5)
    c.ok("the restart settles the unanswered paste with no replay", len(desk_received(rig, "paste")) == 1,
         len(desk_received(rig, "paste")))
    rig.set_desk(paste="ok")
    rc, out, err = rig.listener("RecallJob." + a["job"], label="recall-job")
    c.ok("RecallJob answers with the retained text", out.startswith("JobRecalled.") and "utterance 3" in out, out)
    c.ok("RecallJob adds exactly one paste", wait_desk(rig, "paste", 2) == 2 and len(desk_received(rig, "paste")) == 2,
         len(desk_received(rig, "paste")))
    rc, out, err = rig.listener("Recall", label="recall-last")
    c.ok("Recall answers with the last retained text", out.startswith("Recalled.") and "utterance 3" in out, out)
    c.ok("Recall adds exactly one paste", wait_desk(rig, "paste", 3) == 3 and len(desk_received(rig, "paste")) == 3,
         len(desk_received(rig, "paste")))
    restart_nexus(rig)
    time.sleep(0.5)
    c.ok("a restart after the explicit recalls adds no paste", len(desk_received(rig, "paste")) == 3,
         len(desk_received(rig, "paste")))
    assert_paste_ended(rig, c, "nexus")
    texts = [d["text"] for d in desk_received(rig, "paste")]
    c.ok("three pastes in all: the orphan once, then one per explicit request, all the same text",
         texts == [expected_text([3])] * 3, texts)


def s_restart_drains_later_jobs(rig, c):
    """The claim settled on open does not hold the order: the job waiting behind it is offered once,
    after the open, and the settled job's paste is not replayed."""
    stack(rig, config=R.config_datom(desktop_deadline=120))
    rig.set_desk(paste="gate", copy="ok")
    a = record(rig, "dl-a", [3], label="drain-a")
    wait_desk(rig, "paste", 1)
    b = record(rig, "dl-b", [7], label="drain-b")
    time.sleep(2)
    m, out = jobs_map(rig)
    c.ok("the later job waits behind the outstanding claim", m.get(b["job"]) == "Waiting", out[:300])
    rig.kill_nexus(signal.SIGKILL)  # mid-paste of a; b waits
    rig.set_desk(paste="ok")
    rig.start_pair("Open", 64)
    st = wait_job_gone_or_failed(rig, b["job"])
    c.ok("the later job is delivered once after the open", st == "gone", st)
    texts = [(d["kind"], d["text"]) for d in desk_received(rig)]
    c.ok("the settled job is not replayed: only a's first attempt, and b's text, which is copied",
         texts == [("paste", expected_text([3])), ("copy", expected_text([7]))], texts)
    assert_paste_ended(rig, c, "nexus")
    m, out = jobs_map(rig)
    c.ok("after the interrupted paste ends, Jobs is empty", out == "JobsListed.[]", out)


def s_restart_hearing(rig, c):
    """A transcription in flight when the Nexus dies: Open re-hears the job; a repeated attempt is allowed."""
    stack(rig)
    rig.set_http_plan(openai=[{"do": "delay", "ms": 8000, "then": {"do": "ok"}}])
    a = record(rig, "rh", [3], label="rh")
    # The attempt is in flight once the service has its request, not after a fixed pause: the
    # Translator reads the key and the kept audio before it sends.
    until = time.time() + 15
    while len(arrivals(rig, "openai")) < 1 and time.time() < until:
        time.sleep(0.1)
    m, out = jobs_map(rig)
    c.ok("job is in flight (Transcribing) before the kill", m.get(a["job"]) == "Transcribing", out[:200])
    rig.kill_nexus(signal.SIGKILL)
    rig.start_pair("Open", 64)
    st = wait_job_gone_or_failed(rig, a["job"], timeout=40)
    c.ok("Open re-hears the job and delivers its text", st == "gone", st)
    d = desk_received(rig, "copy")
    c.ok("desk receives the text once at delivery", len(d) == 1 and d[0]["text"] == expected_text([3]), [x["text"] for x in d])
    arr = arrivals(rig, "openai")
    c.ok("two requests reached the service: the attempt in flight at the kill, and the re-hear", len(arr) == 2, arr)
    c.ok("the re-hear sent the same kept audio", len({h.get("file_sha256") for h in replies(rig)}) == 1, [h.get("file_sha256") for h in replies(rig)])
    time.sleep(9.0)  # the stale attempt's reply returns to the dead Nexus's exchange; it must add no delivery
    d = desk_received(rig, "copy")
    c.ok("the stale reply of the killed hearing adds no second delivery", len(d) == 1, [x["text"] for x in d])
    c.ok("the stale attempt's reply was received by the service path (its own reply is logged)", len(replies(rig)) >= 2, len(replies(rig)))


def called(rig, c, name, datom, ask=None, **kw):
    """One client call whose exit status is judged: `ask` is the client method (listener by default).
    Returns (rc, out, err)."""
    rc, out, err = (ask or rig.listener)(datom, **kw)
    c.ok("%s: the call exits 0" % name, rc == 0, {"rc": rc, "out": out[:200], "err": err[-200:]})
    return rc, out, err


def s_recovery_waits_for_translator(rig, c):
    """Listener 1.2.3: the Nexus holds its recovery emissions until the Translator's public socket
    listens. A job in hearing when the Nexus dies is recovered on Open; the pair is started with the
    Translator late (a wrapper sleeps, then execs it), so a Nexus that did not wait would send its
    emission to a Translator not yet bound: Unobserved::Unsubmitted, said in a BackendFailed
    notification, the job Failed after every backend, the text never delivered. The evidence is the recovery's own outcome: the recovered job's copy, made
    once. The stored tries are not read: Jobs and History do not show them."""
    stack(rig)
    rig.set_http_plan(openai=[{"do": "delay", "ms": 8000, "then": {"do": "ok"}}])
    a = record(rig, "rw", [3], label="rw")
    until = time.time() + 15
    while len(arrivals(rig, "openai")) < 1 and time.time() < until:
        time.sleep(0.1)
    rc, out, err = called(rig, c, "before the kill, Jobs", "Jobs", label="rw-jobs-before")
    m = {jid: state for jid, state in JOB_RE.findall(out)}
    c.ok("job is in flight (Transcribing) before the kill", m.get(a["job"]) == "Transcribing", out[:200])
    rig.kill_nexus(signal.SIGKILL)
    began = time.time()
    rig.start_pair("Open", 64, translator_delay=R.TRANSLATOR_DELAY_SECONDS)
    c.ok("the Translator bound its sockets only after its delay: the start waited for all four sockets",
         time.time() - began >= R.TRANSLATOR_DELAY_SECONDS, round(time.time() - began, 2))
    st = wait_job_gone_or_failed(rig, a["job"], timeout=40)
    c.ok("the recovered job is transcribed and delivered (not Failed)", st == "gone", st)
    time.sleep(1.5)  # a late notification or a second delivery would show by now
    copies = desk_received(rig, "copy")
    c.ok("its text is delivered exactly once: one copy receipt carrying the utterance",
         [d["text"] for d in copies] == [expected_text([3])], [d["text"] for d in copies])
    c.ok("no paste receipt", len(desk_received(rig, "paste")) == 0, len(desk_received(rig, "paste")))
    unreachable = [n for n in rig.notify_log() if "Unsubmitted" in json.dumps(n)]
    c.ok("no notification says the Translator could not be reached", not unreachable, unreachable)
    rc, out, err = called(rig, c, "after the recovery, Jobs", "Jobs", label="rw-jobs-after")
    c.ok("nothing is pending after the recovered job's delivery", out == "JobsListed.[]", out)
    # The recovery's own second attempt is the one that reached the service: the re-hear arrived after the
    # Translator had bound, never before the pair's start plus its delay.
    arr = arrivals(rig, "openai")
    c.ok("the re-hear reached the service only after the delayed Translator was up",
         len(arr) == 2 and arr[1]["time"] >= began + R.TRANSLATOR_DELAY_SECONDS, {"began": began, "arrivals": arr})


def s_recovery_delivers_waiting_job_behind_translator_delay(rig, c):
    """Stopping the pair while it waits for a delayed Translator: the job B that waits behind the job A
    in hearing is delivered after the next start, not skipped as Kept.

    A is in hearing (a slow backend) when the Nexus is killed, and B, recorded after A, is heard and waits
    behind it (AsRecorded). The pair is started again with the Translator very late, and stopped (TERM)
    while the Nexus still waits for the Translator's sockets; it is started once more, on time. Each job's
    text is delivered once, A before B, and no job was settled Kept."""
    stack(rig)
    rig.set_http_plan(openai=[{"do": "delay", "ms": 25000, "then": {"do": "ok"}}])
    a = record(rig, "wa", [3], label="wait-a")
    until = time.time() + 15
    while len(arrivals(rig, "openai")) < 1 and time.time() < until:
        time.sleep(0.1)
    b = record(rig, "wb", [7], label="wait-b")
    rc, out, err = called(rig, c, "before the kill, Jobs", "Jobs", label="wait-jobs-before")
    m = {jid: state for jid, state in JOB_RE.findall(out)}
    c.ok("A is in hearing and B has been recorded behind it", m.get(a["job"]) == "Transcribing"
         and m.get(b["job"]) in ("Transcribing", "Waiting"), out[:300])
    rig.kill_nexus(signal.SIGKILL)
    left = rig.socket_identities()
    # The Translator takes far longer to bind than the rig's usual delay: the pair is stopped before it does.
    rig.start_pair("Open", 64, translator_delay=R.TRANSLATOR_DELAY_SECONDS * 5, wait=False)
    time.sleep(R.TRANSLATOR_DELAY_SECONDS)
    bound = rig.socket_identities()
    translator_sockets = ("listener-translator.sock", "listener-meta-translator.sock")
    c.ok("the pair is still waiting for its Translator: the launcher runs, the Translator's sockets are the old ones",
         rig.pair.poll() is None and all(bound.get(n) == left.get(n) for n in translator_sockets),
         {"launcher": rig.pair.poll(), "left": left, "bound": bound})
    rig.stop_pair(signal.SIGTERM)
    c.ok("nothing was delivered while the pair waited", not desk_received(rig), rig.desk_log())
    rig.start_pair("Open", 64)
    for name, job in (("A", a), ("B", b)):
        c.ok("%s leaves Jobs delivered, not Failed" % name,
             wait_job_gone_or_failed(rig, job["job"], timeout=60) == "gone")
    time.sleep(1.5)  # a second delivery would show by now
    texts = [d["text"] for d in desk_received(rig, "copy")]
    c.ok("A's and B's text are each delivered once, in recording order, after the second start",
         texts == [expected_text([3]), expected_text([7])], texts)
    c.ok("no paste receipt", len(desk_received(rig, "paste")) == 0)
    rc, out, err = called(rig, c, "after, Jobs", "Jobs", label="wait-jobs-after")
    c.ok("nothing is pending", out == "JobsListed.[]", out)
    rc, out, err = called(rig, c, "History", "History", label="wait-history")
    c.ok("both texts are in History", "utterance 3" in out and "utterance 7" in out, out[:300])


def s_recovery_claims_wait_for_bind(rig, c):
    """Listener 1.3.2: nothing is claimed before the Translator is bound. A job B that waits behind a
    claimed paste A is not claimed by the next start's recovery while the Translator is still unbound:
    the pair is stopped during that wait, and B is delivered, once, after the start that follows.

    A's paste is in flight (gated) when the Nexus is killed, and B, heard after A, waits behind it. The
    pair is started with the Translator very late and stopped (TERM) while the Nexus still waits for the
    Translator's sockets. Listener 1.3.1 recovered first: it settled A's claim as Kept and claimed B at
    once, so the pair stopped in the wait left B claimed and the next start settled B Kept, never
    delivered. The evidence is the pastes the desk received: B's text exactly once, A's not replayed."""
    stack(rig, config=R.config_datom(desktop_deadline=120))
    rig.set_desk(paste="gate", copy="ok")
    a = record(rig, "cw-a", [3], label="claim-a")
    wait_desk(rig, "paste", 1)
    b = record(rig, "cw-b", [7], label="claim-b")
    time.sleep(2)
    m, out = jobs_map(rig)
    c.ok("B waits behind A's outstanding claim", m.get(b["job"]) == "Waiting", out[:300])
    rig.kill_nexus(signal.SIGKILL)  # mid-paste of A; B waits
    rig.set_desk(paste="ok")
    left = rig.socket_identities()
    rig.start_pair("Open", 64, translator_delay=R.TRANSLATOR_DELAY_SECONDS * 5, wait=False)
    time.sleep(R.TRANSLATOR_DELAY_SECONDS)
    bound = rig.socket_identities()
    translator_sockets = ("listener-translator.sock", "listener-meta-translator.sock")
    c.ok("the pair is still waiting for its Translator: the launcher runs, the Translator's sockets are the old ones",
         rig.pair.poll() is None and all(bound.get(n) == left.get(n) for n in translator_sockets),
         {"launcher": rig.pair.poll(), "left": left, "bound": bound})
    c.ok("nothing is delivered while the pair waits for its Translator",
         [d["text"] for d in desk_received(rig, "paste")] == [expected_text([3])],
         [d["text"] for d in desk_received(rig, "paste")])
    rig.stop_pair(signal.SIGTERM)
    rig.start_pair("Open", 64)
    st = wait_job_gone_or_failed(rig, b["job"], timeout=60)
    c.ok("B leaves Jobs after the start that follows", st == "gone", st)
    time.sleep(1.5)  # a second delivery would show by now
    texts = [(d["kind"], d["text"]) for d in desk_received(rig)]
    c.ok("B's text is copied once, not settled Kept, and A's paste is not replayed",
         texts == [("paste", expected_text([3])), ("copy", expected_text([7]))], texts)
    rc, out, err = called(rig, c, "after, Jobs", "Jobs", label="claim-jobs-after")
    c.ok("nothing is pending", out == "JobsListed.[]", out)


def s_partial_capture(rig, c):
    """Kill the Nexus during a recording: the tail is repaired and the recording is heard on Open."""
    stack(rig)
    rc, out, err = rig.listener("Begin", label="pc:start")
    jid = out.rsplit(".", 1)[1]
    wav = make_wav(rig, "utt-pc.wav", [3])
    assert A.await_capture(R.PA, timeout=10)
    A.play_cmd(R.PA, wav, background=True)
    time.sleep(3.5)
    rig.kill_nexus(signal.SIGKILL)
    before = opus_check(kept_audio(jid))
    c.note("file before Open (partial recording)", {k: v for k, v in before.items() if k != "ids"}, grade="observation")
    rig.start_pair("Open", 64)
    st = wait_job_gone_or_failed(rig, jid, timeout=40)
    after = opus_check(kept_audio(jid))
    c.note("file after Open (repaired)", {k: v for k, v in after.items() if k != "ids"})
    c.ok("the interrupted recording is repaired to a decodable Ogg Opus file", after.get("opusinfo_rc") == 0 and after.get("duration", 0) > 0, after)
    texts = [d["text"] for d in desk_received(rig, "copy")]
    c.ok("the recovered job is heard and delivered once, with the text the repaired audio holds",
         st == "gone" and texts == [expected_text([3])], {"state": st, "texts": texts})


def s_cancel_and_capture_failure(rig, c):
    stack(rig)
    cfg_ok = True
    # failed capture: an absent source is refused and the fresh job removed, leaving prior jobs as they were
    prior, _ = jobs_map(rig)
    rig.meta("Configure.Source.SourceName.no-such-source")
    rc, out, err = rig.listener("Begin", label="absent-source")
    c.ok("a refused start is refused as NoMicrophone", out == "Refused.NoMicrophone", out)
    after, _ = jobs_map(rig)
    c.ok("the refused start leaves no job behind", after == prior, after)
    rig.meta("Configure.Source.SourceName.fixture.monitor")
    # cancel keeps job and audio, and skips hearing
    rc, out, err = rig.listener("Begin", label="cancel:start")
    jid = out.rsplit(".", 1)[1]
    wav = make_wav(rig, "utt-cx.wav", [7])
    assert A.await_capture(R.PA, timeout=10)
    A.play_cmd(R.PA, wav, background=True)
    time.sleep(6.0)
    rc, out, err = rig.listener("Cancel", label="cancel")
    c.ok("Cancel ends the capture", out == "Cancelled." + jid, out)
    time.sleep(1.5)
    m, _ = jobs_map(rig)
    c.ok("cancelled job stays in Jobs as Cancelled", m.get(jid) == "Cancelled", m.get(jid))
    k = opus_check(kept_audio(jid))
    c.ok("cancelled job keeps its audio, decodable", k.get("opusinfo_rc") == 0 and k.get("ids") == [7], k.get("ids"))
    c.ok("cancel skips hearing (no request for the job)", not any(h.get("heard_ids") == [7] for h in rig.http_log()))
    rc, out, err = rig.listener("Retranscribe." + jid, label="retranscribe-cancelled")
    c.ok("a cancelled job can be retranscribed from its kept audio, and the answer is its text",
         answered(out, transcribed(expected_text([7]))), out)
    st = wait_job_gone_or_failed(rig, jid)
    c.ok("retranscription delivers the cancelled job", st == "gone", st)
    c.ok("the cancelled job's text reached the copy program, not the paste program",
         [d["text"] for d in desk_received(rig, "copy")] == [expected_text([7])] and not desk_received(rig, "paste"),
         rig.desk_log())
    rc, out, err = rig.listener("Cancel", label="cancel-nothing")
    c.ok("Cancel with nothing recording is refused", out == "Refused.NothingRecording", out)
    rc, out, err = rig.listener("Retranscribe.zzzz", label="retranscribe-unknown")
    c.ok("Retranscribe of an unknown job is refused NoSuchJob", out == "Refused.NoSuchJob.zzzz", out)


def s_retention(rig, c, which):
    if which == "audio":
        cfg = R.config_datom(audio_kept="Days.0", text_kept="Forever")
    else:
        cfg = R.config_datom(audio_kept="Forever", text_kept="Days.0")
    stack(rig, config=cfg)
    a = record(rig, "ret-a", [3], label="ret-a")
    st = wait_job_gone_or_failed(rig, a["job"])
    c.ok("job delivered", st == "gone", st)
    c.ok("before the next start the kept audio exists", os.path.exists(kept_audio(a["job"])))
    b = record(rig, "ret-b", [7], label="ret-b")   # the next start prunes after its Began reply
    gone = wait_gone(kept_audio(a["job"]), 5)
    rc, out, err = rig.listener("RecallJob." + a["job"], label="recall-a")
    rc2, out2, err2 = rig.listener("Retranscribe." + a["job"], label="retranscribe-a")
    if which == "audio":
        c.ok("audio retention expired: the file of the old job is removed", gone)
        c.ok("text retention forever: the old job's text is still recallable", out.startswith("JobRecalled.") and "utterance 3" in out, out)
        c.ok("retranscription of erased audio is refused NoAudio", out2 == "Refused.NoAudio." + a["job"], out2)
    else:
        c.ok("text retention expired: the old job's text is no longer recallable", out == "Refused.NothingKept", out)
        c.ok("audio retention forever: the old job's audio is kept", os.path.exists(kept_audio(a["job"])))
        c.ok("retranscription uses the kept audio, and the answer is its text",
             answered(out2, transcribed(expected_text([3]))), out2)
        st = wait_job_gone_or_failed(rig, a["job"])
        c.ok("the retranscribed text is delivered", st == "gone", st)
    rig.listener("Cancel", label="close-open-b")
    time.sleep(0.5)


def s_subscribe(rig, c):
    stack(rig, config=R.config_datom(audio_kept="Days.0", text_kept="Days.0"))
    outfile = R.RUN + "/subscription.txt"
    sub = rig.subscribe(outfile)
    time.sleep(1.0)
    a = record(rig, "sub-a", [3], label="sub-a")
    st = wait_job_gone_or_failed(rig, a["job"])
    c.ok("job delivered while subscribed", st == "gone", st)
    b = record(rig, "sub-b", [7], label="sub-b")  # prunes a: audio and text both expire, job is forgotten
    time.sleep(1.5)
    rig.listener("Cancel", label="close-b")
    time.sleep(1.0)
    sub.kill()
    lines = subscription_frames(outfile)
    c.note("subscriber frames", lines[:40], grade="observation")
    c.ok("subscription opened on the retained snapshot", lines and lines[0].startswith("Subscribed.Opened."), lines[:1])
    c.ok("removal of a Delivered job reaches the subscriber", any(("Delivered" in x) and a["job"] in x for x in lines), [x for x in lines if a["job"] in x])
    c.ok("forgetting a job reaches the subscriber as Forgotten.JobId", any(x.startswith("Subscribed.Changed.Forgotten.") and a["job"] in x for x in lines), [x for x in lines if a["job"] in x])
    # fold the frames as a subscriber would, and compare with the Jobs view
    view = fold(lines)
    m, _ = jobs_map(rig)
    c.ok("the subscriber fold equals the Jobs view", view == m, {"fold": view, "jobs": m})


def subscription_frames(path):
    """The frames a subscriber printed, one string each. The client breaks a long datom over several
    lines, indenting every line after the first, so a frame is a line and the indented lines after
    it, joined with single spaces."""
    frames = []
    for line in open(path).read().splitlines():
        if not line.strip():
            continue
        if frames and line[0].isspace():
            frames[-1] += " " + line.strip()
        else:
            frames.append(line.strip())
    return frames


def fold(lines):
    view = {}
    for x in lines:
        if x.startswith("Subscribed.Opened."):
            view = {jid: st for jid, st in JOB_RE.findall(x)}
        elif x.startswith("Subscribed.Lagged."):
            view = {jid: st for jid, st in JOB_RE.findall(x)}
        elif x.startswith("Subscribed.Changed.JobState."):
            for jid, st in JOB_RE.findall(x):
                if st == "Delivered":
                    view.pop(jid, None)
                else:
                    view[jid] = st
        elif x.startswith("Subscribed.Changed.Forgotten."):
            jid = x.rsplit(".", 1)[1]
            view.pop(jid, None)
    return view


def s_slow_subscriber_meta(rig, c):
    """A stopped subscriber past publisher capacity converges by replacement snapshot; no removal is missed."""
    stack(rig, capacity=2)
    outfile = R.RUN + "/meta-subscription.txt"
    sub = subprocess.Popen([R.BIN + "/listener-meta", "Subscribe"], env=R.clean_env(),
                           stdout=open(outfile, "w"), stderr=subprocess.STDOUT, stdin=subprocess.PIPE)
    time.sleep(1.0)
    os.kill(sub.pid, signal.SIGSTOP)
    big = "x" * 4000
    for i in range(120):
        rig.meta("Configure.Term.Term-%03d-%s" % (i, big), label="flood-add")
    for i in range(0, 120, 3):
        rig.meta("Configure.RemoveTerm.Term-%03d-%s" % (i, big), label="flood-remove")
    os.kill(sub.pid, signal.SIGCONT)
    time.sleep(4.0)
    sub.kill()
    frames = subscription_frames(outfile)
    lagged = [x for x in frames if x.startswith("Subscribed.Lagged.")]
    rc, out, err = rig.meta("Configuration", label="final-config")
    terms_final = re.findall(r"Term-(\d{3})-x", out)
    snap_terms = []
    if lagged:
        snap_terms = re.findall(r"Term-(\d{3})-x", lagged[-1])
    c.note("subscriber frame counts", {"total": len(frames), "lagged": len(lagged), "changed": len([x for x in frames if x.startswith("Subscribed.Changed.")])}, grade="observation")
    c.ok("the stopped subscriber observed the capacity overflow as a replacement snapshot", len(lagged) >= 1, len(lagged))
    c.ok("final lagged snapshot equals the committed terms (no removal missed)", sorted(snap_terms) == sorted(terms_final) if lagged else False,
         {"snapshot": len(snap_terms), "final": len(terms_final)})
    c.ok("the final configuration retains exactly the terms not removed", sorted(terms_final) == sorted("%03d" % i for i in range(120) if i % 3 != 0), (len(terms_final)))


def s_slow_subscriber_ordinary(rig, c):
    """Overflow past publisher capacity with a removal in the middle: the subscriber converges and misses no removal."""
    stack(rig, config=R.config_datom(audio_kept="Days.0", text_kept="Days.0"), capacity=2)
    rc, out, err = rig.listener("Begin", label="x-start")
    x_id = out.rsplit(".", 1)[1]
    time.sleep(0.5)
    rig.listener("Cancel", label="x-cancel")          # X: Cancelled, audio kept, live until the next start prunes it
    outfile = R.RUN + "/ordinary-subscription.txt"
    sub = rig.subscribe(outfile)
    time.sleep(1.0)
    os.kill(sub.pid, signal.SIGSTOP)
    for i in range(1100):                              # small changes until the socket buffer is full
        rig.meta("Remember.{ %d «flood %d» }" % (1700000000 + i, i), label="flood-remember")
    rc, out, err = rig.listener("Begin", label="y-start")   # this start prunes X (Forgotten) and the flood
    y_id = out.rsplit(".", 1)[1]
    rig.listener("Cancel", label="y-cancel")
    time.sleep(0.5)
    os.kill(sub.pid, signal.SIGCONT)
    time.sleep(5)
    sub.kill()
    lines = subscription_frames(outfile)
    kinds = {k: sum(1 for x in lines if x.startswith(k)) for k in ("Subscribed.Opened", "Subscribed.Changed", "Subscribed.Lagged")}
    c.note("ordinary subscriber frame kinds", kinds, grade="observation")
    m, _ = jobs_map(rig)
    view = fold(lines)
    c.ok("the removal of X (Forgotten) during overflow is not missed", x_id not in view and x_id not in m, {"fold": list(view), "jobs": list(m)})
    c.ok("the subscriber converges on the Jobs view after overflow", view == m, {"fold": view, "jobs": m})
    c.ok("overflow reached the subscriber as a replacement snapshot or a full frame sequence", kinds["Subscribed.Lagged"] >= 1 or kinds["Subscribed.Changed"] > 1000, kinds)


def s_notify_program(rig, c):
    """A notice is a call of the notify program; one that fails, does not end or is not set stops nothing."""
    stack(rig, config=R.config_datom(desktop_deadline=1))
    for mode, ids in (("accept", [3]), ("refuse", [7]), ("hang", [9])):
        rig.set_notify(mode)
        rig.set_http_plan(openai=[{"do": "status", "code": 500}])
        job = record(rig, "nt-" + mode, ids, label="notify-" + mode)
        c.ok("%s: the job settles" % mode, wait_job_gone_or_failed(rig, job["job"]) == "Failed")
        both = [wait_notify(rig, '"decision": "%s", "summary": "rig: %s"' % (mode, title)) for title in ("BackendFailed", "Exhausted")]
        c.ok("%s: the notify program was given both notices" % mode, all(both), both)
    told = len(rig.notify_log())
    held = rig.tune(notify=None)
    c.ok("the tuning answers with what is held", squashed(held) == R.programs(notify=None).replace("[  ]", "[]"), held)
    rig.set_http_plan(openai=[{"do": "status", "code": 500}])
    job = record(rig, "nt-none", [3], label="notify-none")
    c.ok("with no notify program set the job settles, and nothing is told",
         wait_job_gone_or_failed(rig, job["job"]) == "Failed" and len(rig.notify_log()) == told)


def s_calls_end_by_name(rig, c):
    """Each way the call of a program can end is answered and told by its name; the programs are tuned
    while the Listener runs, and read at each call."""
    stack(rig, config=R.config_datom(desktop_deadline=1))
    job = record(rig, "ce", [3], label="calls")
    c.ok("the text is pasted", wait_job_gone_or_failed(rig, job["job"]) == "gone")
    sh = lambda script: ["/bin/sh", "-c", script]
    ends = [
        ("Untuned", None),
        ("Unstarted.NotFound", "/no/such/program"),
        ("Unstarted.NotPermitted", R.STATE),
        ("Stopped.TimedOut", sh("cat; sleep 9")),
        ("Stopped.OutputTooLarge", sh("cat; exec yes")),
        ("TextNotTakenWhole", sh("true")),
        ("ProcessSignal.Terminate", sh("cat; kill -TERM $$")),
    ]
    paste = ends + [
        ("PasteExit.WrongArguments", sh("cat; exit 2")),
        ("PasteExit.NoFocusedWindow", sh("cat; exit 3")),
        ("PasteExit.FocusUnknown", sh("cat; exit 4")),
        ("PasteExit.FocusMoved", sh("cat; exit 5")),
        ("PasteExit.FailedTool.{ 6 why }", sh("cat; printf why >&2; exit 6")),
    ]
    copy = ends + [("CopyExit.FailedTool.{ 3 why }", sh("cat; printf why >&2; exit 3"))]
    for call, name, head, cases in (("PasteCallEnd", "paste", "NotPasted", paste), ("CopyCallEnd", "copy", "NotCopied", copy)):
        if name == "copy":
            rig.meta("Configure.Delivery.Copied")
            copied = record(rig, "ce-copy", [7], label="calls-copy")
            wait_job_gone_or_failed(rig, copied["job"])
            text = expected_text([7])
        else:
            text = expected_text([3])
        for end, program in cases:
            rig.tune(**{name: program})
            told = len(said(rig))
            _, out, _ = rig.listener("Recall", label="%s-%s" % (name, end))
            c.ok("%s: %s is answered" % (name, end), answered(out, "Recalled.{ «%s» %s.%s.%s }" % (text, head, call, end)), out)
            rig.wait_for(lambda: len(said(rig)) > told)
            cause = next(word for word in end.replace(".", " ").split() if word not in ("PasteExit", "CopyExit"))
            c.ok("%s: %s is told by its name" % (name, end),
                 len(said(rig)) == told + 1 and said(rig)[told][1].startswith("rig: %s %s" % (name, cause)), said(rig)[told:])
        rig.tune()
        _, out, _ = rig.listener("Recall", label=name + "-tuned-back")
        c.ok("%s: tuned back, the text is handed" % name, answered(out, "Recalled.{ «%s» %s }" % (text, {"paste": "Pasted", "copy": "Copied"}[name])), out)
    for end, program in (("Untuned", None), ("NoKey", sh("true")), ("FailedTool.{ 1 why }", sh("printf why >&2; exit 1"))):
        rig.tune(key=program)
        _, out, _ = rig.listener("Retranscribe." + job["job"], label="key-" + end)
        c.ok("key: %s is answered" % end, answered(out, untranscribed(("fixture", "KeyUnsupplied." + end))), out)


def s_repeated_restart(rig, c):
    stack(rig)
    a = record(rig, "rr-a", [3], label="rr-a")
    st = wait_job_gone_or_failed(rig, a["job"])
    c.ok("baseline job delivered", st == "gone", st)
    before = desk_received(rig, "paste")
    # Each stop leaves the pair's four sockets in place; the next start replaces them itself.
    stops = (("the Nexus killed", lambda: rig.kill_nexus(signal.SIGKILL)),
             ("the Translator killed", lambda: rig.kill_translator(signal.SIGKILL)),
             ("the launcher told to end (TERM)", lambda: rig.stop_pair(signal.SIGTERM)))
    for how, stop in stops:
        stop()
        rig.start_pair("Open", 64)
        time.sleep(0.5)
        m, out = jobs_map(rig)
        c.ok("a restart after %s, its sockets left in place, leaves Jobs unchanged and empty" % how,
             out == "JobsListed.[]", out)
    c.ok("restarts do not replay any delivered text", len(desk_received(rig, "paste")) == len(before) == 1)
    rc, out, err = rig.listener("History", label="history-after-restarts")
    c.ok("the retained text survives repeated restarts", "utterance 3" in out, out[:200])


def s_unsubmitted(rig, c):
    """Translator killed while a recording runs. The launcher stops the Nexus with it, so the recording
    does not continue and no end press follows. While the pair is down a read-only request reaches
    nothing; once the pair is started again, Open recovers the interrupted recording from its kept
    audio, and the job is heard and delivered once."""
    stack(rig)
    rc, out, err = rig.listener("Begin", label="uns:start")
    jid = out.rsplit(".", 1)[1]
    wav = make_wav(rig, "utt-uns.wav", [3])
    assert A.await_capture(R.PA, timeout=10)
    A.play_cmd(R.PA, wav, background=True)
    time.sleep(max(4.0, 2.2 * wav_seconds(wav)))
    rig.kill_translator(signal.SIGKILL)
    # Configuration cannot be proved through a dead translator. Don't bypass
    # the capture guard merely to exercise the shared unavailable-client path.
    rc, out, err = rig.listener("Jobs", label="uns:jobs-while-pair-down")
    c.ok("the read-only request cannot reach the downed pair: the client reports its error, prints no answer, exits nonzero",
         rc != 0 and out == "" and err != "", {"rc": rc, "out": out, "err": err})
    rig.start_pair("Open", 64)
    st = wait_job_gone_or_failed(rig, jid, timeout=40)
    c.ok("after the pair is started again the interrupted recording is recovered, heard and delivered once",
         st == "gone" and len(desk_received(rig, "copy")) == 1, (st, len(desk_received(rig, "copy"))))
    k = opus_check(kept_audio(jid))
    c.ok("the audio kept across the outage is decodable and hears the tone", k.get("opusinfo_rc") == 0 and k.get("ids") == [3], k.get("ids"))
    texts = [d["text"] for d in desk_received(rig, "copy")]
    c.ok("the delivered text is the one the kept audio holds", texts == [expected_text([3])], texts)


def s_subscribe_race(rig, c):
    """A subscriber opened while changes are being committed: snapshot plus committed changes leave no gap."""
    import threading
    stack(rig, config=R.config_datom(audio_kept="Days.0", text_kept="Days.0"))
    outfile = R.RUN + "/race-subscription.txt"

    def flood():
        for i in range(40):
            rig.listener("Begin", label="race-toggle")
            rig.listener("Cancel", label="race-cancel")

    t = threading.Thread(target=flood)
    t.start()
    time.sleep(0.3)
    sub = rig.subscribe(outfile)
    t.join()
    time.sleep(2.0)
    sub.kill()
    lines = subscription_frames(outfile)
    c.note("race subscriber frame kinds", {k: sum(1 for x in lines if x.startswith(k)) for k in ("Subscribed.Opened", "Subscribed.Changed", "Subscribed.Lagged")}, grade="observation")
    m, _ = jobs_map(rig)
    view = fold(lines)
    c.ok("a subscriber opened mid-flood folds to exactly the committed Jobs view", view == m, {"fold": len(view), "jobs": len(m)})
    c.ok("the subscription opened with a snapshot", lines and lines[0].startswith("Subscribed.Opened."), lines[:1])


def s_failure_limits(rig, c):
    """Backend timeout and redirect refusal, both judged by the fixture's own record."""
    stack(rig)
    rig.meta("Configure.Backend.{ fixture OpenAiTranscription http://127.0.0.1:%d fixture-model fixture-key en x 1 }" % R.OPENAI_PORT)
    rig.set_http_plan(openai=[{"do": "delay", "ms": 4000, "then": {"do": "ok"}}])
    t = record(rig, "lim-timeout", [3], label="timeout")
    st = wait_job_gone_or_failed(rig, t["job"], timeout=40)
    c.ok("a backend slower than its timeout fails the job", st == "Failed", st)
    late = arrivals(rig, "openai")
    notices = wait_notify(rig, "rig: BackendFailed")
    c.ok("deadline failure is notified before the delayed service can answer",
         len(late) == len(notices) == 1 and late[0].get("planned") == "delay" and
         notices[0].get("body") == "rig: fixture DeadlineReached" and
         0 <= notices[0]["time"] - late[0]["time"] < late[0]["planned_ms"] / 1000,
         {"arrived": late, "notified": notices})
    rig.meta("Configure.Backend.{ fixture OpenAiTranscription http://127.0.0.1:%d fixture-model fixture-key en x 20 }" % R.OPENAI_PORT)
    rig.set_http_plan(openai=[{"do": "redirect", "location": "/elsewhere"}])
    rd = record(rig, "lim-redirect", [5], label="redirect")
    st = wait_job_gone_or_failed(rig, rd["job"])
    c.ok("a redirect is not followed: the job fails with the 302 status", st == "Failed", st)
    c.ok("the redirect is notified as HTTP 302", len(wait_notify(rig, "rig: fixture Service 302")) >= 1)
    targets = [a for a in arrivals(rig) if a.get("path") not in (None, "/v1/audio/transcriptions")]
    c.ok("no request reached the redirect target", len(targets) == 0, targets)


def s_delivery_modes(rig, c):
    """A failed paste is said and not copied; Copied and Kept delivery; BeginCustom overrides the delivery."""
    stack(rig)
    rig.set_desk(paste="fail", copy="ok")
    a = record(rig, "dm-failed", [3], label="failed-paste")
    st = wait_job_gone_or_failed(rig, a["job"])
    c.ok("a paste program that fails is not followed by a copy: the text is kept", st == "gone" and not desk_received(rig, "copy"),
         {"copy": [d.get("text") for d in desk_received(rig, "copy")], "state": st})
    c.ok("the paste failure is notified with the program's status, and nothing else is",
         bool(wait_notify(rig, "rig: paste FailedTool ")) and len(said(rig)) == 1, said(rig))
    rc, out, err = rig.listener("History", label="history-after-failed-paste")
    c.ok("the text is in History", "utterance 3" in out, out)
    rig.set_desk(paste="ok", copy="ok")
    rig.meta("Configure.Delivery.Copied")
    b = record(rig, "dm-copied", [7], label="copied")
    st = wait_job_gone_or_failed(rig, b["job"])
    c.ok("Copied delivery uses only the copy program", st == "gone" and [d["text"] for d in desk_received(rig, "copy")][-1:] == [expected_text([7])]
         and len(desk_received(rig, "paste")) == 1, {"paste": len(desk_received(rig, "paste")), "copy": len(desk_received(rig, "copy"))})
    rig.meta("Configure.Delivery.Kept")
    k = record(rig, "dm-kept", [9], label="kept")
    st = wait_job_gone_or_failed(rig, k["job"])
    c.ok("Kept delivery makes no desktop effect and the job settles", st == "gone" and len(desk_received(rig)) == 2, {"receipts": len(desk_received(rig)), "state": st})
    rc, out, err = rig.listener("RecallJob." + k["job"], label="recall-kept")
    c.ok("Kept text is retained and recallable", out.startswith("JobRecalled.") and "utterance 9" in out, out)
    rig.meta("Configure.Delivery.Pasted")
    rc, out, err = rig.listener("BeginCustom.{ Some.Copied Some.[ fixture ] }", label="custom-probe")
    c.note("BeginCustom options probe", (rc, out, err), grade="observation")
    if out.startswith("CustomBegun.JobId."):
        cid = out.rsplit(".", 1)[1]
        wav = make_wav(rig, "utt-dm-custom.wav", [12])
        assert A.await_capture(R.PA, timeout=10)
        A.play_cmd(R.PA, wav, background=True)
        time.sleep(max(4.0, 2.2 * wav_seconds(wav)))
        rig.listener("End", label="custom-end")
        st = wait_job_gone_or_failed(rig, cid)
        c.ok("BeginCustom with a Copied override copies instead of pasting", st == "gone" and [d["text"] for d in desk_received(rig, "copy")][-1:] == [expected_text([12])], st)


def s_refusals(rig, c):
    """Typed refusals of the ordinary and meta surfaces, each refused without effect."""
    stack(rig)
    rc, out, err = rig.listener("BeginCustom.{ None Some.[ nosuch ] }", label="unknown-backend")
    c.ok("a BeginCustom naming an unknown backend is refused UnknownBackend and starts nothing", out == "Refused.UnknownBackend.nosuch", (out, err))
    rc, out, err = rig.meta("Configure.Order.[ nosuch ]", label="order-unknown")
    c.ok("an Order naming an unknown backend is refused UnknownBackend by meta",
         rc == 0 and out == "Refused.UnknownBackend.nosuch", (rc, out, err))
    rig.meta("Configure.Order.[ ]", label="order-empty")
    rc, out, err = rig.listener("Begin", label="no-backend")
    c.ok("a Begin with no backend order is refused NoBackend", out == "Refused.NoBackend", (out, err))
    rig.meta("Configure.Order.[ fixture ]", label="order-restore")
    rc, out, err = rig.listener("Recall", label="recall-empty")
    c.ok("Recall with nothing kept is refused NothingKept", out == "Refused.NothingKept", out)
    rc, out, err = rig.listener("RecallJob.zzzz", label="recall-unknown")
    c.ok("RecallJob of an unknown job is refused NoSuchJob", out == "Refused.NoSuchJob.zzzz", out)
    rc, out, err = rig.listener("Jobs", label="jobs-after-refusals")
    c.ok("refusals leave no job behind", out == "JobsListed.[]", out)
    rc, out, err = rig.meta("Configure.AudioKept.Days.-1", label="invalid-retention")
    c.ok("an invalid retention is refused InvalidValue and the setting is unchanged",
         rc == 0 and out == "Refused.InvalidValue", (rc, out, err))
    rc, out, err = rig.meta("Configuration", label="configuration-after")
    # The client prints a long datom over several lines; the check reads it as words.
    c.ok("the configuration still holds the valid retention", "Forever Forever" in " ".join(out.split()), out[:200])



def s_missing_source_refused_without_fallback(rig, c):
    """A missing explicit source on the private graph never falls back to its only monitor."""
    stack(rig)
    rc, out, err = rig.meta("Configure.Source.SourceName.no-such-source", label="missing-source-configure")
    c.ok("missing source is explicitly named", rc == 0 and out.startswith("Configured.Source.SourceName.no-such-source"), (out, err))
    before, _ = jobs_map(rig)
    rc, out, err = rig.listener("Begin", label="missing-source-toggle")
    after, _ = jobs_map(rig)
    c.ok("missing source is refused NoMicrophone instead of falling back", out == "Refused.NoMicrophone" and before == after,
         {"out": out, "error": err, "before": before, "after": after})
    c.ok("private graph still contains only fixture.monitor",
         len(A.run_client(R.PA, "pactl", "list", "short", "sources", capture_output=True, text=True).stdout.splitlines()) == 1)


def s_guard_refuses_default(rig, c):
    """Changing Source to Default is refused by the fail-closed harness before Begin executes."""
    stack(rig)
    rc, out, err = rig.meta("Configure.Source.Default", label="unsafe-default")
    c.ok("unsafe Default was installed for the negative guard probe", rc == 0 and out.startswith("Configured.Source.Default"), (out, err))
    before, _ = jobs_map(rig)
    try:
        rig.listener("Begin", label="must-not-run-default")
    except RuntimeError as error:
        refused = "Default source/server is forbidden" in str(error)
    else:
        refused = False
    after, _ = jobs_map(rig)
    c.ok("preflight refuses Default without opening any recording", refused and before == after, {"before": before, "after": after})


def s_guard_refuses_external_server(rig, c):
    """A named but non-private Pulse socket is refused before Begin executes."""
    safe = R.config_datom()
    private = "AudioServerAddress.unix:%s" % A.paths(R.PA)["sock"]
    unsafe = safe.replace(private, "AudioServerAddress.unix:/host/session/pulse/native")
    stack(rig, config=unsafe)
    before, _ = jobs_map(rig)
    try:
        rig.listener("Begin", label="must-not-run-external")
    except RuntimeError as error:
        refused = "not the private PipeWire Pulse socket" in str(error)
    else:
        refused = False
    after, _ = jobs_map(rig)
    c.ok("preflight refuses external named server without opening any recording", refused and before == after,
         {"before": before, "after": after})

def wait_realtime(rig, event, count=1, timeout=GATE_WAIT):
    deadline = time.time() + timeout
    while time.time() < deadline:
        hits = [x for x in rig.realtime_log() if x.get("event") == event]
        if len(hits) >= count:
            return hits
        time.sleep(0.1)
    return [x for x in rig.realtime_log() if x.get("event") == event]


def s_realtime_session(rig, c):
    """A streaming service hears the recording as it grows: one connection, one session, the whole sound, one
    commit at the end, one text."""
    stack(rig, config=R.config_datom(live=True))
    rig.set_realtime_plan("normal", ["the words of the recording"])
    r = record(rig, "realtime-session", [3, 7], label="realtime-session")
    if not c.ok("the recording began and ended", "error" not in r and r["end"] == "Ended.JobId." + r["job"], r):
        return
    state = wait_job_gone_or_failed(rig, r["job"])
    c.ok("its one text is pasted once", state == "gone" and
         [x["text"] for x in desk_received(rig, "paste")] == ["the words of the recording"], (state, rig.desk_log()))
    log = rig.realtime_log()
    connected, session, audio, commits = ([x for x in log if x.get("event") == event]
                                          for event in ("connected", "session", "audio", "commit"))
    c.ok("one connection, to the configured route, with the fixture's credential", len(connected) == 1 and
         connected[0]["path"] == "GET /v1/realtime?intent=transcription HTTP/1.1" and connected[0]["authorization"] is True, connected)
    c.ok("the sound reaches the service while the recording goes on", audio and audio[0]["at"] < r["ended_wall"],
         {"first": audio[:1], "ended": r["ended_wall"]})
    c.ok("one commit, after the recording ended", len(commits) == 1 and commits[0]["at"] > r["ended_wall"] - r["end_call_s"], commits)
    kept = opus_check(kept_audio(r["job"]))
    sent = sum(x["bytes"] for x in audio) / 48000.0  # seconds, of 24 000 Hz, 16 bits
    c.ok("what was sent is as long as the kept recording, which holds both utterances", kept.get("ids") == [3, 7] and
         abs(sent - kept["duration"]) < .1, {"sent": sent, "kept": kept})
    configured = session[0].get("session", {}).get("audio", {}).get("input", {}) if session else {}
    transcription = configured.get("transcription", {})
    c.ok("session.update carries the model, the language, the terms, the instruction and the rate",
         len(session) == 1 and transcription.get("model") == "fixture-model" and transcription.get("languages") == ["en"]
         and transcription.get("keywords") == ["Listener"]
         and transcription.get("prompt") == "Transcribe all words exactly as heard."
         and configured.get("format", {}).get("rate") == 24000, session)


def s_realtime_failures(rig, c):
    """What a streaming service does wrong fails its try with its cause, and nothing is tried again."""
    backend = ("Configure.Backend.{ fixture OpenAiRealtimeTranscription.{ 24000 100 0 } "
               "ws://127.0.0.1:%d/v1/realtime?intent=transcription fixture-model fixture-key en x 3 }" % R.REALTIME_PORT)
    stack(rig, config=R.config_datom(live=True))
    rig.meta(backend, label="three-seconds")
    for mode, cause in (("stall_handshake", "DeadlineReached"), ("withhold", "DeadlineReached"),
                        ("drop_after_commit", "Network")):
        told, connected = len(said(rig)), len([x for x in rig.realtime_log() if x["event"] in ("connected", "handshake-stalled")])
        rig.set_realtime_plan(mode, ["unheard"])
        job = record(rig, "realtime-" + mode, [3], label=mode)
        c.ok("%s: the job fails" % mode, wait_job_gone_or_failed(rig, job["job"]) == "Failed")
        wait_notify(rig, "rig: Exhausted", count=told // 2 + 1)
        wait_notify(rig, "rig: BackendFailed", count=told // 2 + 1)
        failed = [body for title, body in said(rig)[told:] if title == "rig: BackendFailed"]
        c.ok("%s: it is said once, as %s" % (mode, cause), len(failed) == 1 and
             failed[0].startswith("rig: fixture " + cause), said(rig)[told:])
        c.ok("%s: the service was reached once" % mode, len([
            x for x in rig.realtime_log() if x["event"] in ("connected", "handshake-stalled")]) == connected + 1)
    c.ok("nothing was pasted", not desk_received(rig), rig.desk_log())


def s_live_stall_fallback(rig, c):
    """The recorder is held still: its file stops growing, the live backend gives up, and the file backend hears the
    whole recording once it has ended."""
    file_backend = ("{ file OpenAiTranscription http://127.0.0.1:%d fixture-model fixture-key en "
                    "«Transcribe all words exactly as heard.» 20 }" % R.OPENAI_PORT)
    stack(rig, config=R.config_datom(live=True, stall=1, extra_backends=[file_backend], order=["fixture", "file"]))
    rig.set_realtime_plan("withhold", ["must not be retained"])
    rc, out, err = rig.listener("Begin", label="stall:start")
    c.ok("stall recording begins", rc == 0 and out.startswith("Begun.JobId."), (out, err))
    if not out.startswith("Begun.JobId."): return
    jid = out.rsplit(".", 1)[1]
    wav = make_wav(rig, "stall.wav", [9])
    assert A.await_capture(R.PA, timeout=10)
    A.play_cmd(R.PA, wav, background=True)
    time.sleep(1.5)
    nexus_pid = rig.nexus_pid()
    os.kill(nexus_pid, signal.SIGSTOP)
    time.sleep(2.5)
    os.kill(nexus_pid, signal.SIGCONT)
    rc, out, err = rig.listener("End", label="stall:end")
    c.ok("stop answers after recorder resumes", rc == 0 and out == "Ended.JobId." + jid, (out, err))
    state = wait_job_gone_or_failed(rig, jid, timeout=45)
    c.ok("stalled live backend falls through to file backend after stop", state == "gone" and
         len([x for x in replies(rig) if x.get("route") == "openai"]) >= 1,
         {"state": state, "http": rig.http_log(), "ws": rig.realtime_log()[-12:]})
    c.ok("failed live backend partial text was not delivered",
         all("must not be retained" not in x.get("text", "") for x in desk_received(rig)), desk_received(rig))


def s_nonblocking_next_recording(rig, c):
    """A stopped job remains in live hearing while the next press starts recording immediately."""
    stack(rig, config=R.config_datom(live=True, desktop_deadline=1))
    rig.set_realtime_plan("withhold", ["late"])
    first = record(rig, "nonblocking-first", [3], hold=3.0, label="first")
    c.ok("second press answers Ended while hearing is unresolved", first.get("end", "").startswith("Ended.JobId."), first)
    c.note("second press-to-Ended seconds", first.get("end_call_s"))
    t = time.time(); rc, out, err = rig.listener("Begin", label="third-press"); elapsed=time.time()-t
    c.note("third press-to-Began seconds", round(elapsed, 3))
    c.ok("third press begins a new recording while first hearing remains in flight",
         rc == 0 and out.startswith("Begun.JobId."),
         {"out": out, "err": err, "ws": rig.realtime_log()[-8:]})
    if out.startswith("Begun.JobId."):
        second=out.rsplit(".",1)[1]
        rig.listener("Cancel", label="third-cancel")
        c.ok("new recording is independently cancellable", wait_job_gone_or_failed(rig, second, 5) == "Cancelled")




def s_streaming_crash_recovery(rig, c):
    """Open after a recording crash replays repaired Opus through the streaming backend."""
    stack(rig, config=R.config_datom(live=True))
    rig.set_realtime_plan("normal", ["recovered streaming audio"])
    rc,out,err=rig.listener("Begin",label="stream-recovery:start")
    if not out.startswith("Begun.JobId."):
        c.ok("stream recovery recording starts",False,(out,err)); return
    jid=out.rsplit(".",1)[1]; wav=make_wav(rig,"stream-recovery.wav",[12]); assert A.await_capture(R.PA, timeout=10); A.play_cmd(R.PA,wav,background=True); time.sleep(3)
    before=len([x for x in rig.realtime_log() if x.get("event")=="audio"])
    rig.kill_nexus(signal.SIGKILL); rig.start_pair("Open",64)
    state=wait_job_gone_or_failed(rig,jid,45)
    audio=[x for x in rig.realtime_log() if x.get("event")=="audio"]
    c.ok("recovery feeds the streaming provider from kept audio", state=="gone" and len(audio)>before,
         {"state":state,"audio_before":before,"audio_after":len(audio)})
    c.ok("the recovered job is copied once, and not pasted into whatever has the focus", [x.get("text") for x in desk_received(rig,"copy")]==["recovered streaming audio"], desk_received(rig,"copy"))

# ---------------------------------------------------------------- the audio server is lost

LOSS_SECONDS = 5  # a few seconds: how long a job may stay Recording after the audio server dies


def s_audio_source_lost(rig, c):
    """The private audio server dies in the middle of a capture. The job leaves Recording on its own, no
    Cancel needed; he is told that the recording was interrupted, its microphone lost; the audio recorded
    before the loss is transcribed and delivered once (the fixture transcribes what it receives); and once
    the private graph is started again the next Begin begins a new job."""
    stack(rig)
    rc, out, err = rig.listener("Begin", label="loss:start")
    if not c.ok("the recording begins", rc == 0 and out.startswith("Begun.JobId."), (rc, out, err)):
        return
    jid = out.rsplit(".", 1)[1]
    c.ok("the capture connected to the private source", A.await_capture(R.PA, timeout=10))
    time.sleep(0.35)
    wav = make_wav(rig, "utt-loss.wav", [3])
    player = A.play_cmd(R.PA, wav, background=True, loops=1)
    try:
        player.wait(timeout=max(10.0, 3.0 * wav_seconds(wav)))
    except subprocess.TimeoutExpired:
        player.kill()
        player.wait()
    time.sleep(1.0)  # the utterance is in the file before the server goes
    t_lost = time.time()
    killed = A.kill_server(R.PA)
    c.ok("the private graph's pipewire-pulse and pipewire were killed mid-capture", len(killed) >= 2, killed)
    # The job leaves Recording by itself: Jobs is the judge, polled; no Cancel and no End is sent.
    state, left_after, calls = "Recording", None, []
    while time.time() < t_lost + 3 * LOSS_SECONDS:
        rc, out, err = rig.listener("Jobs", label="loss:jobs")
        calls.append(rc)
        state = {j: st for j, st in JOB_RE.findall(out)}.get(jid, "gone")
        if state != "Recording":
            left_after = round(time.time() - t_lost, 2)
            break
        time.sleep(0.25)
    c.ok("every Jobs call exits 0", calls and all(rc == 0 for rc in calls), calls)
    c.ok("the job leaves Recording on its own within %d seconds" % LOSS_SECONDS,
         left_after is not None and left_after <= LOSS_SECONDS, {"state": state, "seconds": left_after})
    c.note("seconds from the loss to the job leaving Recording", left_after)
    c.ok("it did not fail or cancel: it goes on to be heard", state in ("Transcribing", "Waiting", "gone"), state)
    interrupted = wait_notify(rig, "rig: RecordingInterrupted")
    c.ok("one notification says the recording was interrupted, by the loss of its microphone",
         [(n.get("body"), n.get("decision")) for n in interrupted] == [("rig: recording MicrophoneLost", "accept")],
         interrupted)
    st = wait_job_gone_or_failed(rig, jid, timeout=40)
    c.ok("the audio recorded before the loss is transcribed and delivered", st == "gone", st)
    kept = opus_check(kept_audio(jid))
    c.ok("the kept audio is a decodable Ogg Opus file and holds the utterance played before the loss",
         kept.get("exists") and kept.get("opusinfo_rc") == 0 and kept.get("ids") == [3], kept)
    heard = [h for h in replies(rig) if h.get("route") == "openai"]
    c.ok("one transcription request, carrying the kept file, heard the utterance",
         len(heard) == 1 and heard[0].get("heard_ids") == [3] and heard[0].get("file_sha256") == kept.get("sha256"),
         heard)
    time.sleep(1.0)
    texts = [d["text"] for d in desk_received(rig, "paste")]
    c.ok("its text is delivered exactly once", texts == [expected_text([3])], texts)
    rc, out, err = rig.listener("Cancel", label="loss:cancel-after")
    c.ok("nothing is recording any more: Cancel is refused NothingRecording", rc == 0 and out == "Refused.NothingRecording",
         (rc, out, err))
    # The graph is started again: nothing in the Nexus is waiting for the lost server.
    rig.start_pulse()
    r = record(rig, "after-loss", [7], label="after-loss")
    c.ok("the next Begin begins a new job, and End ends it",
         "error" not in r and r["job"] != jid and r["end"] == "Ended.JobId." + r["job"], r)
    if "error" in r:
        return
    st = wait_job_gone_or_failed(rig, r["job"], timeout=40)
    c.ok("the new job records, is heard and delivered", st == "gone", st)
    kept2 = opus_check(kept_audio(r["job"]))
    c.ok("its kept audio holds the utterance played after the graph came back", kept2.get("ids") == [7], kept2)
    texts = [d["text"] for d in desk_received(rig, "paste")]
    c.ok("each job was delivered once, the earlier one first", texts == [expected_text([3]), expected_text([7])], texts)


# ---------------------------------------------------------------- the words are a file

def said(rig):
    """The title and the sentence of every notification so far, in order."""
    return [(n.get("summary"), n.get("body")) for n in rig.notify_log() if n.get("event") == "notify"]


def s_words_changed_while_running(rig, c):
    """The words file is changed while the Listener runs: the next notification is in the new words, and no
    earlier one is said again."""
    stack(rig)
    rig.set_http_plan(openai=[{"do": "status", "code": 500}])
    a = record(rig, "wn-a", [3], label="words-a")
    c.ok("the first job is exhausted", wait_job_gone_or_failed(rig, a["job"]) == "Failed")
    wait_notify(rig, "rig: Exhausted")
    wait_notify(rig, "rig: BackendFailed")
    # Nothing waits for a notice, so two of them come in either order.
    first = [("rig: BackendFailed", "rig: fixture Service 500 Internal Server Error: fixture status 500"), ("rig: Exhausted", "rig: nothing heard")]
    c.ok("its failed attempt and its exhaustion are said in the first words", sorted(said(rig)) == first, said(rig))
    rig.set_words(R.words("rig2:"))
    rig.set_http_plan(openai=[{"do": "status", "code": 500}])
    b = record(rig, "wn-b", [7], label="words-b")
    c.ok("the second job is exhausted", wait_job_gone_or_failed(rig, b["job"]) == "Failed")
    wait_notify(rig, "rig2: Exhausted")
    wait_notify(rig, "rig2: BackendFailed")
    second = [("rig2: BackendFailed", "rig2: fixture Service 500 Internal Server Error: fixture status 500"), ("rig2: Exhausted", "rig2: nothing heard")]
    c.ok("the second job's are said in the new words, and nothing is said twice", sorted(said(rig)) == sorted(first + second), said(rig))


def s_words_say_what_happened(rig, c):
    """What happened is typed, and its sentence is found by its name: one with a detail from the world, one
    without, and one the words file has no sentence for, which is said by its name."""
    stack(rig)
    rig.set_words(R.words(Service="rig: {backend} said {detail} today", ResponseMalformed=None))
    rig.set_http_plan(openai=[{"do": "status", "code": 503}, {"do": "malformed"}])
    for name, ids in (("tf-status", [3]), ("tf-unsaid", [7])):
        wait_job_gone_or_failed(rig, record(rig, name, ids, label=name)["job"])
    rig.meta("Configure.Backend.{ fixture OpenAiTranscription http://example.com:80 fixture-model fixture-key en x 20 }",
             label="typed-address")
    wait_job_gone_or_failed(rig, record(rig, "tf-address", [5], label="typed-address-job")["job"])
    wait_notify(rig, "rig: BackendFailed", count=3)
    failed = [body for title, body in said(rig) if title == "rig: BackendFailed"]
    c.ok("a status, a cause without a sentence and a cause without a detail are each said whole",
         failed == ["rig: fixture said 503 Service Unavailable: fixture status 503 today", "Failure ResponseMalformed", "rig: fixture AddressRefused"], failed)
    rig.meta("Configure.Backend.{ fixture OpenAiTranscription http://127.0.0.1:%d fixture-model fixture-key en x 20 }"
             % R.OPENAI_PORT, label="typed-address-restore")
    rig.set_desk(paste="fail", copy="ok")
    wait_job_gone_or_failed(rig, record(rig, "tf-detail", [9], label="typed-detail")["job"])
    wait_notify(rig, "rig: NotPasted")
    last = said(rig)[-1:]
    c.ok("a program's failure is said with what the program said",
         last == [("rig: NotPasted", "rig: paste FailedTool 7 planned failure")], last)


def s_words_unreadable_refuse_start(rig, c):
    """A Translator that cannot read its words does not start: the pair ends before its sockets are bound."""
    rig.prepare()
    rig.set_words("{ rig }")
    refused = None
    try:
        rig.start_pair("Create", 64, R.config_datom())
    except RuntimeError as error:
        refused = str(error)
    c.ok("the pair ended before binding its sockets", refused is not None and "ended" in refused, refused)
    c.note("the refusal, as the launcher's log shows it", rig.log_tail("pair-%d" % rig.pair_starts, 400))


def s_begin_while_recording_and_end_when_idle(rig, c):
    """Begin while a job records answers Begun.Unchanged and changes nothing; End with nothing recording
    answers Ended.Unchanged; the recording goes on and End ends it."""
    stack(rig)
    rc, out, err = rig.listener("End", label="end-idle")
    c.ok("End with nothing recording answers Ended.Unchanged", rc == 0 and out == "Ended.Unchanged", (rc, out, err))
    before, _ = jobs_map(rig)
    c.ok("End with nothing recording leaves no job behind", before == {}, before)
    rc, out, err = rig.listener("Begin", label="begin-first")
    if not c.ok("the first Begin begins a job", rc == 0 and out.startswith("Begun.JobId."), (rc, out, err)):
        return
    jid = out.rsplit(".", 1)[1]
    if not A.await_capture(R.PA, timeout=10):
        c.ok("production capture connected to the private source", False)
        return
    time.sleep(0.35)
    rc, out, err = rig.listener("Begin", label="begin-second")
    c.ok("Begin while recording answers Begun.Unchanged", rc == 0 and out == "Begun.Unchanged", (rc, out, err))
    rc, out, err = rig.listener("BeginCustom.{ Some.Copied Some.[ fixture ] }", label="begin-custom-second")
    c.ok("BeginCustom while recording answers CustomBegun.Unchanged", rc == 0 and out == "CustomBegun.Unchanged", (rc, out, err))
    during, _ = jobs_map(rig)
    c.ok("the refused Begins started no job: the first job alone is Recording", during == {jid: "Recording"}, during)
    wav = make_wav(rig, "utt-begin-twice.wav", [3, 7])
    player = A.play_cmd(R.PA, wav, background=True, loops=1)
    try:
        player.wait(timeout=max(10.0, 3.0 * wav_seconds(wav)))
    except subprocess.TimeoutExpired:
        player.kill()
        player.wait()
    rc, out, err = rig.listener("End", label="end-first")
    c.ok("End ends the recording that went on, the first job", rc == 0 and out == "Ended.JobId." + jid, (rc, out, err))
    st = wait_job_gone_or_failed(rig, jid)
    c.ok("the job is heard and delivered once", st == "gone" and len(desk_received(rig, "paste")) == 1,
         (st, len(desk_received(rig, "paste"))))
    kept = opus_check(kept_audio(jid))
    c.ok("the kept audio holds both utterances: the second Begin did not restart the recording",
         kept.get("opusinfo_rc") == 0 and kept.get("ids") == [3, 7], kept.get("ids"))
    rc, out, err = rig.listener("End", label="end-after")
    c.ok("End after the job ended answers Ended.Unchanged", rc == 0 and out == "Ended.Unchanged", (rc, out, err))


def s_levels_stream(rig, c):
    """Levels during a recording with sound playing: Level.Opened.<n>, then Level.Changed.<n> frames, some
    above zero, none above 1000."""
    stack(rig)
    rc, out, err = rig.listener("Begin", label="levels:start")
    if not c.ok("the recording begins", rc == 0 and out.startswith("Begun.JobId."), (rc, out, err)):
        return
    jid = out.rsplit(".", 1)[1]
    if not A.await_capture(R.PA, timeout=10):
        c.ok("production capture connected to the private source", False)
        return
    outfile = R.RUN + "/levels.txt"
    levels = rig.stream("Levels", outfile)
    time.sleep(0.35)
    wav = make_wav(rig, "utt-levels.wav", [3, 7, 12])
    player = A.play_cmd(R.PA, wav, background=True, loops=1)
    try:
        player.wait(timeout=max(10.0, 3.0 * wav_seconds(wav)))
    except subprocess.TimeoutExpired:
        player.kill()
        player.wait()
    time.sleep(0.5)
    levels.kill()
    levels.wait()
    rc, out, err = rig.listener("End", label="levels:end")
    c.ok("End ends the recording", rc == 0 and out == "Ended.JobId." + jid, (rc, out, err))
    frames = subscription_frames(outfile)
    values = []
    for frame in frames:
        m = re.fullmatch(r"Level\.(Opened|Changed)\.(\d+)", frame)
        if m:
            values.append((m.group(1), int(m.group(2))))
    c.note("level frames", {"count": len(frames), "frames": frames[:40]}, grade="observation")
    c.ok("every frame is a Level.Opened.<n> or Level.Changed.<n> line", len(values) == len(frames) and frames != [], frames[:10])
    c.ok("the first frame is Level.Opened.<n>", bool(values) and values[0][0] == "Opened", frames[:3])
    changed = [n for kind, n in values if kind == "Changed"]
    c.ok("at least a few Level.Changed frames arrive while the capture runs", len(changed) >= 3, len(changed))
    c.ok("some Level.Changed is above zero while sound plays", any(n > 0 for n in changed), changed[:40])
    c.ok("no Level is above 1000", all(0 <= n <= 1000 for _, n in values), max([n for _, n in values] or [0]))
    st = wait_job_gone_or_failed(rig, jid)
    c.ok("the job is heard and delivered", st == "gone", st)


def s_retranscribe_copies_only(rig, c):
    """Listener 1.5.0: a retranscription is handed by its own delivery (the rig's is Copied) whatever the first
    dictation was handed by (Pasted). A job delivered by paste is retranscribed: Retranscribe answers when the job
    settles, `Retranscribed.Transcribed.{ text Copied }`, the text reaches the copy program, the paste program
    is not run for it, and the job ends Delivered. Set.RetranscriptionDelivery then changes what the next one is
    handed by."""
    stack(rig)
    outfile = R.RUN + "/subscription.txt"
    sub = rig.subscribe(outfile)
    time.sleep(1.0)
    a = record(rig, "rc-first", [3], label="rc-first")
    st = wait_job_gone_or_failed(rig, a["job"])
    c.ok("the first dictation is delivered by paste, as configured",
         st == "gone" and [d["text"] for d in desk_received(rig, "paste")] == [expected_text([3])]
         and not desk_received(rig, "copy"), {"state": st, "desk": rig.desk_log()})
    rc, out, err = rig.listener("Retranscribe." + a["job"], label="retranscribe-copy")
    c.ok("Retranscribe answers its text and that it was Copied", rc == 0 and answered(out, transcribed(expected_text([3]))),
         (rc, out, err))
    c.ok("the text reached the copy program once",
         [d["text"] for d in desk_received(rig, "copy")] == [expected_text([3])], desk_received(rig, "copy"))
    c.ok("the paste program was not run for the retranscription", len(desk_received(rig, "paste")) == 1,
         desk_received(rig, "paste"))
    c.ok("the retranscription made a second request to the backend, on the kept audio",
         len(arrivals(rig, "openai")) == 2, arrivals(rig, "openai"))
    st = wait_job_gone_or_failed(rig, a["job"])
    c.ok("the job leaves Jobs: it ended Delivered", st == "gone", st)
    time.sleep(1.0)
    lines = subscription_frames(outfile)
    changes = [x for x in lines if a["job"] in x]
    delivered = [i for i, x in enumerate(changes) if "Delivered" in x]
    c.note("the job's frames", changes, grade="observation")
    c.ok("the subscriber saw the job Transcribing again after its first Delivered, and Delivered once more",
         len(delivered) >= 2 and any("Transcribing" in x for x in changes[delivered[0] + 1:delivered[-1]]), changes)
    c.ok("the copy notice was shown for the retranscription",
         len(wait_notify(rig, "rig: Copied")) == 1, rig.notify_log())
    rc, out, err = rig.listener("RecallJob." + a["job"], label="recall-after-copy")
    c.ok("the text stays recallable", out.startswith("JobRecalled.") and "utterance 3" in out, out)
    # The retranscription delivery is a setting of its own; Delivery is untouched by it.
    rc, out, err = rig.meta("Configure.RetranscriptionDelivery.Pasted", label="set-retranscription-delivery")
    c.note("Configure.RetranscriptionDelivery.Pasted", (rc, out, err), grade="observation")
    rc, out, err = rig.meta("Configuration", label="configuration")
    c.ok("Configuration reads the retranscription delivery back, beside the unchanged delivery",
         rc == 0 and re.search(r"\] Pasted Pasted AsRecorded", squashed(out)), squashed(out)[:300])
    copies_before = len(desk_received(rig, "copy"))  # the first retranscription and the explicit RecallJob
    rc, out, err = rig.listener("Retranscribe." + a["job"], label="retranscribe-paste")
    c.ok("with RetranscriptionDelivery Pasted the retranscription is pasted and the answer says Pasted",
         answered(out, transcribed(expected_text([3]), "Pasted")), out)
    c.ok("the paste program received it, and the copy program received no more",
         [d["text"] for d in desk_received(rig, "paste")] == [expected_text([3])] * 2
         and len(desk_received(rig, "copy")) == copies_before, rig.desk_log())
    sub.kill()


def s_nothing_heard(rig, c):
    """Listener 1.5.0: a backend that answers with no words has failed its try, `Failure.NothingHeard`: a fresh
    dictation ends Failed with nothing delivered, and Retranscribe of that job answers each backend's failure."""
    stack(rig)
    rig.set_http_plan(openai=[{"do": "empty"}])
    a = record(rig, "nh-first", [3], label="nh-first")
    st = wait_job_gone_or_failed(rig, a["job"])
    c.ok("a backend that answered with no words leaves the job Failed", st == "Failed", st)
    c.ok("one request reached the backend, and its reply was an empty text",
         len(replies(rig)) == 1 and replies(rig)[0].get("text") == "" and replies(rig)[0].get("status") == 200,
         replies(rig))
    failed = wait_notify(rig, "rig: BackendFailed")
    c.ok("the failed try is notified as one that heard nothing",
         [n.get("body") for n in failed] == ["rig: fixture NothingHeard"],
         [n.get("body") for n in failed])
    c.ok("with no backend left, exhaustion is notified",
         len(wait_notify(rig, "rig: Exhausted")) == 1, rig.notify_log())
    time.sleep(1.0)
    c.ok("nothing was pasted and nothing was copied", not desk_received(rig), rig.desk_log())
    kept = opus_check(kept_audio(a["job"]))
    c.ok("the audio stays kept for a retranscription", kept.get("exists") and kept.get("ids") == [3], kept.get("ids"))
    rig.set_http_plan(openai=[{"do": "empty"}])
    rc, out, err = rig.listener("Retranscribe." + a["job"], label="retranscribe-empty")
    c.ok("Retranscribe answers Untranscribed with the backend's NothingHeard",
         rc == 0 and answered(out, untranscribed(("fixture", "NothingHeard"))), (rc, out, err))
    st = wait_job_gone_or_failed(rig, a["job"])
    c.ok("the retranscribed job is Failed again, with nothing delivered",
         st == "Failed" and not desk_received(rig), {"state": st, "desk": rig.desk_log()})
    # The same job, once the service hears words, is delivered by the retranscription delivery.
    rig.set_http_plan()
    rc, out, err = rig.listener("Retranscribe." + a["job"], label="retranscribe-heard")
    c.ok("a later retranscription that hears words answers Transcribed",
         answered(out, transcribed(expected_text([3]))), out)
    st = wait_job_gone_or_failed(rig, a["job"])
    c.ok("and delivers it on the copy program alone",
         st == "gone" and [d["text"] for d in desk_received(rig, "copy")] == [expected_text([3])]
         and not desk_received(rig, "paste"), {"state": st, "desk": rig.desk_log()})


# The service answers a retranscription this long after it was asked, past the admission deadline of the
# rig's launch (FRAME_DEADLINE_MILLISECONDS, 70 s): what the client then sees is what the scenario reports.
SLOW_RETRANSCRIPTION_MS = R.FRAME_DEADLINE_MILLISECONDS + 10000


def s_slow_retranscription(rig, c):
    """Retranscribe waits for its job to settle. The fixture backend answers the retranscription only after a
    delay beyond the rig's admission deadline (the frame deadline of the pair launcher), and the scenario
    records whether the answer still arrives, when, and what the client printed. The checks are the facts that
    hold either way: the Listener stays responsive while it waits, the backend is asked once, the job ends
    delivered by copy alone, and the client returns."""
    stack(rig)
    # The backend's own timeout must outlast the delay, or the try fails by that and not by the admission.
    timeout = 2 * SLOW_RETRANSCRIPTION_MS // 1000
    rig.meta("Configure.Backend.{ fixture OpenAiTranscription http://127.0.0.1:%d fixture-model fixture-key en "
             "«Transcribe all words exactly as heard.» %d }" % (R.OPENAI_PORT, timeout), label="slow-backend")
    a = record(rig, "slow-first", [3], label="slow-first")
    st = wait_job_gone_or_failed(rig, a["job"])
    c.ok("the first dictation is delivered", st == "gone", st)
    rig.set_http_plan(openai=[{"do": "delay", "ms": SLOW_RETRANSCRIPTION_MS, "then": {"do": "ok"}}])
    outfile = R.RUN + "/slow-retranscribe.out"
    started = time.time()
    with open(outfile, "wb") as out_file:
        client = subprocess.Popen([os.path.join(R.BIN, "listener"), "Retranscribe." + a["job"]], env=R.clean_env(),
                                  stdout=out_file, stderr=subprocess.STDOUT)
    mid = None
    while client.poll() is None and time.time() - started < SLOW_RETRANSCRIPTION_MS / 1000.0 / 2:
        time.sleep(0.5)
    if client.poll() is None:
        m, mid = jobs_map(rig)
        mid = m.get(a["job"])
    c.ok("while the retranscription waits for the backend the Listener still answers, and the job is Transcribing",
         mid == "Transcribing", mid)
    try:
        client.wait(timeout=2 * SLOW_RETRANSCRIPTION_MS / 1000.0)
        timed_out = False
    except subprocess.TimeoutExpired:
        client.kill()
        client.wait()
        timed_out = True
    seconds = round(time.time() - started, 1)
    printed = squashed(open(outfile, "rb").read().decode("utf-8", "replace"))
    rig.receipt(event="client", binary="listener", argv=["Retranscribe." + a["job"]], rc=client.returncode,
                out=printed, seconds=seconds, label="slow-retranscribe")
    outcome = ("answered after %.1f s: %s" % (seconds, printed)) if answered(printed, transcribed(expected_text([3]))) \
        else ("ended after %.1f s with exit %s: %s" % (seconds, client.returncode, printed))
    c.note("what the client saw of the slow Retranscribe (admission deadline %d ms, backend delay %d ms)"
           % (R.FRAME_DEADLINE_MILLISECONDS, SLOW_RETRANSCRIPTION_MS), outcome, grade="observation")
    c.ok("the client returned and did not hang", not timed_out, outcome)
    st = wait_job_gone_or_failed(rig, a["job"], timeout=GATE_WAIT + 10)
    c.ok("whatever the client saw, the job ends Delivered by copy alone, once",
         st == "gone" and [d["text"] for d in desk_received(rig, "copy")] == [expected_text([3])]
         and len(desk_received(rig, "paste")) == 1, {"state": st, "desk": rig.desk_log()})
    c.ok("the backend was asked once for the retranscription", len(arrivals(rig, "openai")) == 2,
         arrivals(rig, "openai"))
    c.ok("no try failed on the way: no failed-try or exhaustion notice was shown",
         not [n for n in rig.notify_log() if "rig: BackendFailed" in json.dumps(n)
              or "rig: Exhausted" in json.dumps(n)], rig.notify_log())


def configured(rig, c, request):
    rc, out, err = rig.meta("Configure." + request, label=request.split(".", 1)[0])
    return c.ok("Configure." + request.split(".", 1)[0] + " answers Configured",
                rc == 0 and out.startswith("Configured."), (rc, out[:160], err))


def wait_http_arrival(rig, count):
    deadline = time.monotonic() + GATE_WAIT
    while time.monotonic() < deadline:
        seen = arrivals(rig, "openai")
        if len(seen) >= count:
            return seen
        time.sleep(.05)
    return arrivals(rig, "openai")


def s_configure_while_recording(rig, c):
    """A setting is read when it is used: a recording is heard from its beginning, so a change is taken by
    the next hearing, here the same recording heard again."""
    stack(rig)
    rc, out, err = rig.listener("Begin", label="configure:start")
    if not c.ok("the recording begins", out.startswith("Begun.JobId."), (out, err)):
        return
    jid = out.rsplit(".", 1)[1]
    assert A.await_capture(R.PA, timeout=10)
    time.sleep(.35)
    A.play_cmd(R.PA, make_wav(rig, "configure.wav", [9]), background=True, loops=1).wait(timeout=15)
    configured(rig, c, "Backend.{ fixture OpenAiTranscription http://127.0.0.1:%d changed-model fixture-key en «changed instruction» 20 }" % R.OPENAI_PORT)
    configured(rig, c, "RemoveTerm.Listener")
    configured(rig, c, "Term.«changed term»")
    rig.listener("End", label="configure:end")
    c.ok("the job is delivered", wait_job_gone_or_failed(rig, jid) == "gone")
    rig.listener("Retranscribe.%s" % jid, label="configure:again")
    asked = [(h["fields"].get("model"), h["fields"].get("prompt")) for h in replies(rig)]
    c.ok("it is heard with the settings it began with, and heard again with the changed ones",
         asked == [("fixture-model", "Transcribe all words exactly as heard.\nTerms: Listener"),
                   ("changed-model", "changed instruction\nTerms: changed term")], asked)


SCENARIOS = {
    "desktop_deadline": s_desktop_deadline,
    "realtime_session": lambda r, c: s_realtime_session(r, c),
    "realtime_failures": lambda r, c: s_realtime_failures(r, c),
    "live_stall_fallback": lambda r, c: s_live_stall_fallback(r, c),
    "nonblocking_next_recording": lambda r, c: s_nonblocking_next_recording(r, c),
    "streaming_crash_recovery": lambda r, c: s_streaming_crash_recovery(r, c),
    "private_source_guard": lambda r, c: s_private_source_guard(r, c),
    "missing_source_refused": lambda r, c: s_missing_source_refused_without_fallback(r, c),
    "guard_refuses_default": lambda r, c: s_guard_refuses_default(r, c),
    "guard_refuses_external_server": lambda r, c: s_guard_refuses_external_server(r, c),
    "happy_openai": lambda r, c: s_happy_openai(r, c),
    "ordering_asrecorded": lambda r, c: s_ordering(r, c, "AsRecorded"),
    "ordering_asready": lambda r, c: s_ordering(r, c, "AsReady"),
    "configure_sequence_snapshot": lambda r, c: s_configure_sequence_snapshot(r, c),
    "blocker": lambda r, c: s_blocker(r, c),
    "failure": lambda r, c: s_failure(r, c),
    "uncertain_paste_translator": lambda r, c: s_restart_paste(r, c, "translator"),
    "uncertain_paste_nexus": lambda r, c: s_restart_paste(r, c, "nexus"),
    "restart_hearing": lambda r, c: s_restart_hearing(r, c),
    "audio_source_lost": lambda r, c: s_audio_source_lost(r, c),
    "words_changed_while_running": s_words_changed_while_running,
    "words_say_what_happened": s_words_say_what_happened,
    "words_unreadable_refuse_start": s_words_unreadable_refuse_start,
    "recovery_waits_for_translator": lambda r, c: s_recovery_waits_for_translator(r, c),
    "recovery_stopped_while_waiting": lambda r, c: s_recovery_delivers_waiting_job_behind_translator_delay(r, c),
    "recovery_claims_wait_for_bind": lambda r, c: s_recovery_claims_wait_for_bind(r, c),
    "partial_capture": lambda r, c: s_partial_capture(r, c),
    "cancel_capture_failure": lambda r, c: s_cancel_and_capture_failure(r, c),
    "retention_audio": lambda r, c: s_retention(r, c, "audio"),
    "retention_text": lambda r, c: s_retention(r, c, "text"),
    "subscribe_fold": lambda r, c: s_subscribe(r, c),
    "slow_subscriber_meta": lambda r, c: s_slow_subscriber_meta(r, c),
    "slow_subscriber_ordinary": lambda r, c: s_slow_subscriber_ordinary(r, c),
    "notify_program": s_notify_program,
    "calls_end_by_name": s_calls_end_by_name,
    "repeated_restart": lambda r, c: s_repeated_restart(r, c),
    "unsubmitted": lambda r, c: s_unsubmitted(r, c),
    "subscribe_race": lambda r, c: s_subscribe_race(r, c),
    "failure_limits": lambda r, c: s_failure_limits(r, c),
    "delivery_modes": lambda r, c: s_delivery_modes(r, c),
    "refusals": lambda r, c: s_refusals(r, c),
    "restart_settles_paste_nexus": lambda r, c: s_settled_paste_never_replayed(r, c, "nexus"),
    "restart_settles_paste_translator": lambda r, c: s_settled_paste_never_replayed(r, c, "translator"),
    "recall_after_unanswered_paste": lambda r, c: s_recall_after_unanswered_paste(r, c),
    "begin_while_recording_end_when_idle": lambda r, c: s_begin_while_recording_and_end_when_idle(r, c),
    "levels_stream": lambda r, c: s_levels_stream(r, c),
    "retranscribe_copies_only": lambda r, c: s_retranscribe_copies_only(r, c),
    "nothing_heard": lambda r, c: s_nothing_heard(r, c),
    "slow_retranscription": lambda r, c: s_slow_retranscription(r, c),
    "configure_while_recording": lambda r, c: s_configure_while_recording(r, c),
    "restart_drains_later_jobs": lambda r, c: s_restart_drains_later_jobs(r, c),
}

SCENARIOS.update(recording_edges.SCENARIOS)


def run(name):
    """Run one scenario in its own process, so its run directory is its own."""
    env = dict(os.environ)
    env["LISTENER_RIG_SCENARIO"] = name
    t0 = time.time()
    p = subprocess.run([R.PY, "-I", __file__, "--one", name], env=env, timeout=900)
    return {"scenario": name, "rc": p.returncode, "seconds": round(time.time() - t0, 1)}


def run_one(name):
    rig = R.Rig(name)
    c = Check(name)
    print("######## scenario %s" % name, flush=True)
    try:
        SCENARIOS[name](rig, c)
    except Exception:
        import traceback
        c.ok("scenario ran to completion", False, traceback.format_exc()[-1500:])
    finally:
        rig.teardown()
    return c.finish()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--list"]:
        print("\n".join(SCENARIOS))
    elif sys.argv[1:2] == ["--one"]:
        R.check_tools()
        record = run_one(sys.argv[2])
        sys.exit(0 if record["failed"] == 0 else 1)
    else:
        R.check_tools()
        unknown = [name for name in sys.argv[1:] if name not in SCENARIOS]
        if unknown:
            sys.exit("unknown scenarios: " + ", ".join(unknown))
        failed = False
        for name in sys.argv[1:]:
            result = run(name)
            print(json.dumps(result), flush=True)
            failed = failed or result["rc"] != 0
        sys.exit(1 if failed else 0)
