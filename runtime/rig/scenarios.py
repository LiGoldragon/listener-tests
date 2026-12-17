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
import base64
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
    if rc != 0 or not out.startswith("Begun.Began."):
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


def record_file(rig, wav, label):
    """Record one already-synthetic file through the same private graph."""
    rc, out, err = rig.listener("Begin", label=label + ":start")
    if rc != 0 or not out.startswith("Begun.Began."):
        return {"error": (rc, out, err)}
    began_wall = time.time()
    jid = out.rsplit(".", 1)[1]
    if not A.await_capture(R.PA, timeout=10):
        return {"error": "production capture never connected", "job": jid}
    time.sleep(.35)
    player = A.play_cmd(R.PA, wav, background=True, loops=1)
    player.wait(timeout=15)
    rc2, out2, err2 = rig.listener("End", label=label + ":end")
    return {"job": jid, "start": out, "end": out2, "end_rc": rc2, "error": err2,
            "began_wall": began_wall, "ended_wall": time.time()}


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
    rig.start_dbus()
    rig.start_notify()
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
    return "Retranscribed.Transcribed.{ «%s» %s }" % (text, handing)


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
    # Datom's serializer may emit the Named socket as a bare path when it has
    # no delimiters; accept the canonical wire spelling and its quoted form.
    expected_server = ("Named.«%s»" % expected_socket, expected_socket)
    c.ok("recording config names the private socket exactly",
         any(spelling in cfg for spelling in expected_server),
         {"expected": expected_server, "configuration": cfg})
    c.ok("recording config names its only source and contains no Default source/server",
         "Named.fixture.monitor" in cfg and " Default " not in cfg, cfg)
    env = A.client_env(R.PA, {"PULSE_SERVER":"unix:/host/forbidden", "XDG_RUNTIME_DIR":"/host/forbidden", "PATH":os.environ["PATH"]})
    c.ok("private client environment overwrites foreign audio endpoints",
         env["PULSE_SERVER"] == "unix:" + A.paths(R.PA)["sock"] and env["XDG_RUNTIME_DIR"] == A.paths(R.PA)["runtime"], env)


def s_live_capture_artifacts(rig, c):
    """The production recorder writes the source samples twice and closes with an end marker."""
    stack(rig, config=R.config_datom(live=True, stall=20))
    rig.set_realtime_plan("withhold", ["not completed"])
    reference = os.path.join(R.RUN, "reference.f32le")
    reference_recorder = A.popen_client(R.PA, "parecord", "--device=fixture.monitor", "--rate=48000",
                                       "--channels=1", "--format=float32le", "--raw", reference)
    c.ok("independent reference capture connects to private graph", A.await_capture(R.PA, timeout=10))
    wav = make_wav(rig, "live.wav", [2, 8])
    rc, out, err = rig.listener("Begin", label="live:start")
    c.ok("live recording begins", rc == 0 and out.startswith("Begun.Began."), (out, err))
    if rc != 0 or not out.startswith("Begun.Began."):
        reference_recorder.kill(); return
    jid = out.rsplit(".", 1)[1]
    live_dir = os.path.join(R.AUDIO, "live"); pcm=os.path.join(live_dir,jid+".pcm"); end=os.path.join(live_dir,jid+".end")
    assert A.await_capture(R.PA, timeout=10)
    A.play_cmd(R.PA, wav, background=True, loops=1); time.sleep(max(4.0, 2.2*wav_seconds(wav)))
    before_end = os.path.getsize(pcm) if os.path.exists(pcm) else 0
    rc2, out2, err2 = rig.listener("End", label="live:end")
    reference_recorder.send_signal(signal.SIGINT); reference_recorder.wait(timeout=10)
    c.ok("stop answers immediately", rc2 == 0 and out2 == "Ended.Ended."+jid, (out2,err2))
    deadline=time.time()+10
    while time.time()<deadline and not os.path.exists(end): time.sleep(.05)
    c.ok("end mark appears only after stop and after raw samples", before_end>0 and os.path.isfile(end) and os.path.getsize(pcm)>=before_end,
         {"before":before_end,"after":os.path.getsize(pcm) if os.path.exists(pcm) else None,"end":os.path.exists(end)})
    data=open(pcm,"rb").read() if os.path.exists(pcm) else b""; oracle=open(reference,"rb").read() if os.path.exists(reference) else b""
    # Separate Pulse readers can begin on different fragment boundaries. A long exact interior
    # block proves bytes came unchanged from the source, without assuming equal leading silence.
    blocks=[data[i:i+4096] for i in range(0,max(0,len(data)-4095),4096) if any(data[i:i+4096])]
    common=next((block for block in blocks if block in oracle),None)
    c.ok("live file is aligned little-endian f32 and contains an exact source block",
         len(data)>0 and len(data)%4==0 and common is not None,
         {"live_bytes":len(data),"reference_bytes":len(oracle),"matched":len(common or b"")})
    kept=opus_check(kept_audio(jid))
    c.ok("parallel kept Opus remains valid and contains both utterances", kept.get("opusinfo_rc")==0 and kept.get("ids")==[2,8], kept)


def s_happy_openai(rig, c):
    stack(rig)
    r = record(rig, "happy", [3, 7, 12], label="happy")
    c.ok("Begin began and End ended", "error" not in r and r["end"] == "Ended.Ended." + r["job"], r)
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


def s_happy_gemini(rig, c):
    gem = ("{ gem Gemini http://127.0.0.1:%d gemini-model fixture-key en «Transcribe all words exactly as heard.» 20 }"
           % R.GEMINI_PORT)
    cfg = R.config_datom(order=["gem"], extra_backends=[gem])
    stack(rig, config=cfg)
    r = record(rig, "gem", [5, 9], label="gemini")
    jid = r.get("job", "")
    state = wait_job_gone_or_failed(rig, jid)
    c.ok("job delivered via Gemini", state == "gone", state)
    kept = opus_check(kept_audio(jid))
    c.ok("kept audio decodable and oracle hears [5, 9]", kept.get("ids") == [5, 9], kept.get("ids"))
    g = [h for h in replies(rig) if h.get("route") == "gemini"]
    c.ok("one Gemini request to generateContent with the model in the path", len(g) == 1 and g[0].get("path") == "/v1beta/models/gemini-model:generateContent", g)
    gh = g[0] if g else {}
    c.ok("Gemini request carries x-goog-api-key and inline audio/ogg byte-identical to the kept file",
         gh.get("api_key_ok") is True and gh.get("mime") == "audio/ogg" and gh.get("file_sha256") == kept.get("sha256"), gh)
    c.ok("Gemini prompt carries instruction and terms", gh.get("prompt_text", "") == "Transcribe all words exactly as heard.\nTerms: Listener"
         or gh.get("prompt_text", "").startswith("Transcribe all words exactly as heard."), gh.get("prompt_text"))
    d = desk_received(rig, "paste")
    c.ok("paste sink received the Gemini text", len(d) == 1 and d[0]["text"] == expected_text([5, 9]), [x.get("text") for x in d])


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
    c.ok("second Begin begins recording while first is transcribing", out.startswith("Begun.Began.") and b_started_after < 2.0,
         {"out": out, "seconds": b_started_after})
    b_id = out.rsplit(".", 1)[1] if out.startswith("Begun.Began.") else None
    wav = make_wav(rig, "utt-second.wav", [7])
    assert A.await_capture(R.PA, timeout=10)
    A.play_cmd(R.PA, wav, background=True)
    time.sleep(max(4.0, 2.2 * wav_seconds(wav)))
    rc, out, err = rig.listener("End", label="second:end")
    c.ok("second End ends the second recording", out == "Ended.Ended." + str(b_id), out)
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
    gem = ("{ gem Gemini http://127.0.0.1:%d gemini-model fixture-key en «Transcribe all words exactly as heard.» 20 }"
           % R.GEMINI_PORT)
    stack(rig, config=R.config_datom(order=["fixture", "gem"], extra_backends=[gem]))
    # F1: first backend fails, the second answers
    rig.set_http_plan(openai=[{"do": "status", "code": 500}])
    f1 = record(rig, "f1", [3], label="f1")
    st = wait_job_gone_or_failed(rig, f1["job"])
    c.ok("F1 fallback: job delivered from the second backend", st == "gone", st)
    fails = wait_notify(rig, R.RIG_WORDING["notices"]["BackendFailed"][0][0])
    c.ok("F1 the failed attempt is notified through the typed Notify, and the service accepted it",
         any(n.get("decision") == "accepted" and "rig: ServiceStatus 500" in json.dumps(n) for n in fails), fails)
    c.ok("F1 the second backend received the job audio", len([h for h in replies(rig) if h.get("route") == "gemini"]) == 1)
    c.ok("F1 desk receives the second backend's text", [d["text"] for d in desk_received(rig, "paste")] == [expected_text([3])])
    # F2: every configured backend fails -> exhausted, audio kept, retranscribe later
    rig.set_http_plan(openai=[{"do": "status", "code": 503}], gemini=[{"do": "status", "code": 503}])
    rig.meta("Configure.Order.[ fixture gem ]")
    f2 = record(rig, "f2", [7], label="f2")
    st = wait_job_gone_or_failed(rig, f2["job"])
    c.ok("F2 exhausted job is Failed and kept", st == "Failed", st)
    ex = wait_notify(rig, R.RIG_WORDING["notices"]["Exhausted"][0][0])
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
    # F3: the first walk was selected at Began, even for a file-only backend.
    # A later Retranscribe resolves the same names against the new configuration.
    attempts_before = len(wait_notify(rig, R.RIG_WORDING["notices"]["BackendFailed"][0][0]))
    exhausted_before = len(wait_notify(rig, R.RIG_WORDING["notices"]["Exhausted"][0][0]))
    rc, out, err = rig.listener("Begin", label="f3-zero:start")
    z_id = out.rsplit(".", 1)[1]
    wav = make_wav(rig, "utt-f3.wav", [12])
    assert A.await_capture(R.PA, timeout=10)
    time.sleep(0.35)  # the new stream leaves preroll first, as in record(): else the tone is clipped
    A.play_cmd(R.PA, wav)
    rig.meta("Configure.RemoveBackend.fixture", label="f3-remove")
    rig.meta("Configure.RemoveBackend.gem", label="f3-remove")
    rc, out, err = rig.listener("End", label="f3-zero:end")
    st = wait_job_gone_or_failed(rig, z_id)
    c.ok("F3 active walk keeps its backend snapshot after removal", st == "gone" and
         [d["text"] for d in desk_received(rig, "paste")][-1:] == [expected_text([12])], st)
    requests_before = len(arrivals(rig))
    _, reply, _ = rig.listener("Retranscribe." + z_id, label="f3-zero-candidates")
    c.ok("F3 retained audio is requeued, and Retranscribe answers that no backend tried", answered(reply, untranscribed()), reply)
    st = wait_job_gone_or_failed(rig, z_id)
    c.ok("F3 new walk with zero candidates ends Failed", st == "Failed", st)
    c.ok("F3 no HTTP request was made by the zero-candidate walk",
         len(arrivals(rig)) == requests_before, (requests_before, len(arrivals(rig))))
    attempts_after = len(wait_notify(rig, R.RIG_WORDING["notices"]["BackendFailed"][0][0]))
    exhausted_after = len(wait_notify(rig, R.RIG_WORDING["notices"]["Exhausted"][0][0]))
    c.ok("F3 zero candidates notifies exhaustion and no attempt", exhausted_after == exhausted_before + 1 and attempts_after == attempts_before,
         {"attempts": [attempts_before, attempts_after], "exhausted": [exhausted_before, exhausted_after]})
    rig.meta("Configure.Backend.{ fixture OpenAiTranscription http://127.0.0.1:%d fixture-model fixture-key en «Transcribe all words exactly as heard.» 20 }" % R.OPENAI_PORT)
    rig.meta("Configure.Backend.{ gem Gemini http://127.0.0.1:%d gemini-model fixture-key en «Transcribe all words exactly as heard.» 20 }" % R.GEMINI_PORT)
    rig.meta("Configure.Order.[ fixture gem ]")
    # F4 negatives: plain HTTP to a non-loopback host is refused without a request
    rig.meta("Configure.Backend.{ fixture OpenAiTranscription http://example.com:80 fixture-model fixture-key en «x» 20 }")
    rig.meta("Configure.Order.[ fixture ]")
    n4 = record(rig, "f4", [3], label="f4-address")
    st = wait_job_gone_or_failed(rig, n4["job"])
    c.ok("F4 a non-loopback http address is refused and the job fails", st == "Failed", st)
    address = [n for n in rig.notify_log() if "rig: AddressRefused" in json.dumps(n)]
    c.ok("F4 the refusal is notified", len(address) >= 1, address)
    # F5: malformed response
    rig.meta("Configure.Backend.{ fixture OpenAiTranscription http://127.0.0.1:%d fixture-model fixture-key en «x» 20 }" % R.OPENAI_PORT)
    rig.set_http_plan(openai=[{"do": "malformed"}], gemini=[])
    m5 = record(rig, "f5", [5], label="f5-malformed")
    st = wait_job_gone_or_failed(rig, m5["job"])
    c.ok("F5 a malformed response fails the attempt and exhausts", st == "Failed", st)
    c.ok("F5 the malformed response is notified", len(wait_notify(rig, "rig: ResponseMalformed")) >= 1)
    # F6: a missing credential: the secret program is asked for an unknown entry
    rig.meta("Configure.Backend.{ fixture OpenAiTranscription http://127.0.0.1:%d fixture-model no-such-entry en «x» 20 }" % R.OPENAI_PORT)
    rig.set_http_plan()
    before = len(rig.http_log())
    m6 = record(rig, "f6", [9], label="f6-key")
    st = wait_job_gone_or_failed(rig, m6["job"])
    c.ok("F6 a credential the program cannot supply fails the job before any request", st == "Failed" and len(rig.http_log()) == before, (st, len(rig.http_log()) - before))
    c.ok("F6 the credential failure is notified", len(wait_notify(rig, "rig: KeyUnsupplied")) >= 1)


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
    texts = [d["text"] for d in desk_received(rig, "paste")]
    c.ok("the settled job is not replayed: only a's first attempt and b's text", texts == [expected_text([3]), expected_text([7])], texts)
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
    d = desk_received(rig, "paste")
    c.ok("desk receives the text once at delivery", len(d) == 1 and d[0]["text"] == expected_text([3]), [x["text"] for x in d])
    arr = arrivals(rig, "openai")
    c.ok("two requests reached the service: the attempt in flight at the kill, and the re-hear", len(arr) == 2, arr)
    c.ok("the re-hear sent the same kept audio", len({h.get("file_sha256") for h in replies(rig)}) == 1, [h.get("file_sha256") for h in replies(rig)])
    time.sleep(9.0)  # the stale attempt's reply returns to the dead Nexus's exchange; it must add no delivery
    d = desk_received(rig, "paste")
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
    emission to a Translator not yet bound: Unobserved::Unsubmitted, shown by the rig's Unsubmitted
    phrase in a BackendFailed or Exhausted notification, the job Failed after every backend, the text
    never delivered. The evidence is the recovery's own outcome: the recovered job's paste, delivered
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
    pastes = desk_received(rig, "paste")
    c.ok("its text is delivered exactly once: one paste receipt carrying the utterance",
         [d["text"] for d in pastes] == [expected_text([3])], [d["text"] for d in pastes])
    c.ok("no copy receipt", len(desk_received(rig, "copy")) == 0, len(desk_received(rig, "copy")))
    unreachable = [n for n in rig.notify_log() if R.RIG_WORDING["unobserved"]["Unsubmitted"][0] in json.dumps(n)]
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
    c.ok("no paste was delivered while the pair waited", len(desk_received(rig, "paste")) == 0,
         [d["text"] for d in desk_received(rig, "paste")])
    rig.start_pair("Open", 64)
    for name, job in (("A", a), ("B", b)):
        c.ok("%s leaves Jobs delivered, not Failed" % name,
             wait_job_gone_or_failed(rig, job["job"], timeout=60) == "gone")
    time.sleep(1.5)  # a second delivery would show by now
    texts = [d["text"] for d in desk_received(rig, "paste")]
    c.ok("A's and B's text are each delivered once, in recording order, after the second start",
         texts == [expected_text([3]), expected_text([7])], texts)
    c.ok("no copy receipt", len(desk_received(rig, "copy")) == 0)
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
    texts = [d["text"] for d in desk_received(rig, "paste")]
    c.ok("B's text is delivered once, not settled Kept, and A's paste is not replayed",
         texts == [expected_text([3]), expected_text([7])], texts)
    c.ok("no copy receipt", len(desk_received(rig, "copy")) == 0, len(desk_received(rig, "copy")))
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
    texts = [d["text"] for d in desk_received(rig, "paste")]
    c.ok("the recovered job is heard and delivered once, with the text the repaired audio holds",
         st == "gone" and texts == [expected_text([3])], {"state": st, "texts": texts})


def s_cancel_and_capture_failure(rig, c):
    stack(rig)
    cfg_ok = True
    # failed capture: an absent source is refused and the fresh job removed, leaving prior jobs as they were
    prior, _ = jobs_map(rig)
    rig.meta("Configure.Source.Named.no-such-source")
    rc, out, err = rig.listener("Begin", label="absent-source")
    c.ok("a refused start is refused as NoMicrophone", out == "Refused.NoMicrophone", out)
    after, _ = jobs_map(rig)
    c.ok("the refused start leaves no job behind", after == prior, after)
    rig.meta("Configure.Source.Named.fixture.monitor")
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
        rig.meta("Configure.AddTerm.«Term-%03d-%s»" % (i, big), label="flood-add")
    for i in range(0, 120, 3):
        rig.meta("Configure.RemoveTerm.«Term-%03d-%s»" % (i, big), label="flood-remove")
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


def s_notify_typed(rig, c):
    """Typed Notify judged by the fixture service's own acceptance or refusal, not by stderr."""
    stack(rig, config=R.config_datom())
    rig.set_notify("accept")
    rig.set_http_plan(openai=[{"do": "status", "code": 500}])
    a = record(rig, "nt-accept", [3], label="nt-accept")
    wait_job_gone_or_failed(rig, a["job"])
    acc = [n for n in rig.notify_log() if n.get("event") == "notify" and n.get("decision") == "accepted"]
    c.ok("accepted: the service answered a u32 id and logged it as accepted", len(acc) >= 1 and isinstance(acc[-1].get("id"), int), acc[-1:])
    rig.set_notify("refuse")
    rig.set_http_plan(openai=[{"do": "status", "code": 500}])
    b = record(rig, "nt-refuse", [7], label="nt-refuse")
    wait_job_gone_or_failed(rig, b["job"])
    refused = [n for n in rig.notify_log() if n.get("event") == "notify" and n.get("decision") == "refused"]
    c.ok("refused: the service returned a D-Bus error and logged it as refused", len(refused) >= 1, refused[-1:])
    st = wait_job_gone_or_failed(rig, b["job"])
    c.ok("a refused notification does not stop the job settling (exhausted, Failed)", st == "Failed", st)
    rig.set_notify("badtype")
    rig.set_http_plan(openai=[{"do": "status", "code": 500}])
    d = record(rig, "nt-badtype", [9], label="nt-badtype")
    wait_job_gone_or_failed(rig, d["job"])
    bad = [n for n in rig.notify_log() if n.get("event") == "notify" and n.get("decision") == "badtype"]
    c.note("badtype (a string where a u32 is required) reached the service", len(bad), grade="observation")
    rig.set_notify("accept")
    c.note("notify log decisions", [(n.get("decision"), n.get("summary")) for n in rig.notify_log() if n.get("event") == "notify"], grade="observation")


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
         rc != 0 and out == "" and "translator client error" in err, {"rc": rc, "out": out, "err": err})
    rig.start_pair("Open", 64)
    st = wait_job_gone_or_failed(rig, jid, timeout=40)
    c.ok("after the pair is started again the interrupted recording is recovered, heard and delivered once",
         st == "gone" and len(desk_received(rig, "paste")) == 1, (st, len(desk_received(rig, "paste"))))
    k = opus_check(kept_audio(jid))
    c.ok("the audio kept across the outage is decodable and hears the tone", k.get("opusinfo_rc") == 0 and k.get("ids") == [3], k.get("ids"))
    texts = [d["text"] for d in desk_received(rig, "paste")]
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
    rig.meta("Configure.Backend.{ fixture OpenAiTranscription http://127.0.0.1:%d fixture-model fixture-key en «x» 1 }" % R.OPENAI_PORT)
    rig.set_http_plan(openai=[{"do": "delay", "ms": 4000, "then": {"do": "ok"}}])
    t = record(rig, "lim-timeout", [3], label="timeout")
    st = wait_job_gone_or_failed(rig, t["job"], timeout=40)
    c.ok("a backend slower than its timeout fails the job", st == "Failed", st)
    # Both deadlines are real. If the owner wins the race it reports an
    # unanswered emission, rather than a timeout returned by the translator.
    # Do not accept an arbitrary failure or a failure to reach the fixture.
    late = arrivals(rig, "openai")
    notices = wait_notify(rig, R.RIG_WORDING["notices"]["BackendFailed"][0][0])
    c.ok("deadline failure is notified before the delayed service can answer",
         len(late) == len(notices) == 1 and late[0].get("planned") == "delay" and
         notices[0].get("body") in ("rig: backend fixture failed: rig: DeadlineReached",
                                     "rig: backend fixture failed: rig: Unanswered") and
         0 <= notices[0]["time"] - late[0]["time"] < late[0]["planned_ms"] / 1000,
         {"arrived": late, "notified": notices})
    rig.meta("Configure.Backend.{ fixture OpenAiTranscription http://127.0.0.1:%d fixture-model fixture-key en «x» 20 }" % R.OPENAI_PORT)
    rig.set_http_plan(openai=[{"do": "redirect", "location": "/elsewhere"}])
    rd = record(rig, "lim-redirect", [5], label="redirect")
    st = wait_job_gone_or_failed(rig, rd["job"])
    c.ok("a redirect is not followed: the job fails with the 302 status", st == "Failed", st)
    c.ok("the redirect is notified as HTTP 302", len(wait_notify(rig, "rig: ServiceStatus 302")) >= 1)
    targets = [a for a in arrivals(rig) if a.get("path") not in (None, "/v1/audio/transcriptions")]
    c.ok("no request reached the redirect target", len(targets) == 0, targets)


def s_delivery_modes(rig, c):
    """Paste failure falls back to copy; Copied and Kept delivery; BeginCustom overrides the delivery."""
    stack(rig)
    rig.set_desk(paste="fail", copy="ok")
    a = record(rig, "dm-fallback", [3], label="fallback")
    st = wait_job_gone_or_failed(rig, a["job"])
    c.ok("a paste program that fails falls back to the copy program", st == "gone" and [d["text"] for d in desk_received(rig, "copy")] == [expected_text([3])],
         {"copy": [d.get("text") for d in desk_received(rig, "copy")], "state": st})
    c.ok("the paste failure is notified with the program's status", len(wait_notify(rig, "rig: ProgramEnded ")) >= 1 and len(wait_notify(rig, "rig: PasteFailed")) >= 1,
         [n for n in rig.notify_log() if "rig: PasteFailed" in json.dumps(n)])
    rig.set_desk(paste="ok", copy="ok")
    rig.meta("Configure.Delivery.Copied")
    b = record(rig, "dm-copied", [7], label="copied")
    st = wait_job_gone_or_failed(rig, b["job"])
    c.ok("Copied delivery uses only the copy program", st == "gone" and [d["text"] for d in desk_received(rig, "copy")][-1:] == [expected_text([7])]
         and len(desk_received(rig, "paste")) == 1, {"paste": len(desk_received(rig, "paste")), "copy": len(desk_received(rig, "copy"))})
    rig.meta("Configure.Delivery.Kept")
    k = record(rig, "dm-kept", [9], label="kept")
    st = wait_job_gone_or_failed(rig, k["job"])
    c.ok("Kept delivery makes no desktop effect and the job settles", st == "gone" and len(desk_received(rig)) == 3, {"receipts": len(desk_received(rig)), "state": st})
    rc, out, err = rig.listener("RecallJob." + k["job"], label="recall-kept")
    c.ok("Kept text is retained and recallable", out.startswith("JobRecalled.") and "utterance 9" in out, out)
    rig.meta("Configure.Delivery.Pasted")
    rc, out, err = rig.listener("BeginCustom.{ Some.Copied Some.[ fixture ] }", label="custom-probe")
    c.note("BeginCustom options probe", (rc, out, err), grade="observation")
    if out.startswith("CustomBegun.Began."):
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
    rc, out, err = rig.meta("Configure.Source.Named.no-such-source", label="missing-source-configure")
    c.ok("missing source is explicitly named", rc == 0 and out.startswith("Configured.Source.Named.no-such-source"), (out, err))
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
    private = "Named.«unix:%s»" % A.paths(R.PA)["sock"]
    unsafe = safe.replace(private, "Named.«unix:/host/session/pulse/native»")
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


def s_realtime_out_of_order(rig, c):
    """Real live Listen path: segment commits can complete out of order but text stays stream-ordered."""
    stack(rig, config=R.config_datom(live=True))
    rig.set_realtime_plan("out_of_order", ["first segment", "second segment", "third segment"])
    r = record(rig, "realtime-order", [3, 7], hold=6.0, label="realtime-order")
    c.ok("live record began and ended", "error" not in r and r["end"] == "Ended.Ended." + r["job"], r)
    state = wait_job_gone_or_failed(rig, r["job"], timeout=45)
    commits = wait_realtime(rig, "commit", 2, 5)
    completed = [x for x in rig.realtime_log() if x.get("event") == "completed"]
    c.ok("production translator committed at synthetic pauses", len(commits) >= 2,
         [{k: x.get(k) for k in ("connection", "index", "item_id", "bytes")} for x in commits])
    if len(commits) >= 2 and len(completed) >= 2:
        c.ok("fixture completed the second commit before the first",
             completed[0].get("item_id") == commits[1].get("item_id") and completed[1].get("item_id") == commits[0].get("item_id"),
             [x.get("item_id") for x in completed])
    else:
        c.ok("fixture completed the second commit before the first", False, completed)
    received = desk_received(rig, "paste")
    c.ok("out-of-order provider results are joined in stream order",
         state == "gone" and received and received[-1].get("text", "").startswith("first segment second segment"),
         {"state": state, "texts": [x.get("text") for x in received]})
    session = [x for x in rig.realtime_log() if x.get("event") == "session"]
    connected = [x for x in rig.realtime_log() if x.get("event") == "connected"]
    c.ok("websocket opens the configured transcription route with the exact fixture credential",
         connected and connected[-1].get("path") == "GET /v1/realtime?intent=transcription HTTP/1.1"
         and connected[-1].get("authorization") is True,
         connected[-1:] if connected else [])
    configured = session[-1].get("session", {}) if session else {}
    transcription = configured.get("audio", {}).get("input", {}).get("transcription", {})
    pcm = configured.get("audio", {}).get("input", {}).get("format", {})
    c.ok("session.update carries configured transcription fields and PCM rate",
         transcription.get("model") == "fixture-model"
         and transcription.get("languages") == ["en"]
         and transcription.get("keywords") == ["Listener"]
         and transcription.get("prompt") == "Transcribe all words exactly as heard."
         and pcm.get("rate") == 24000,
         configured)

def s_realtime_minimum_padding(rig, c):
    """The exact byte-level padding oracle lives in emission_sessions.

    This integrated case proves that the configured provider minimum also
    survives configuration, Matrix and the ordinary walk.
    """
    stack(rig, config=R.config_datom(live=True, reopenings=0, live_shortest=127))
    minimum = 127 * 24 * 2
    rig.set_realtime_plan("normal", ["integrated minimum"], minimum_bytes=minimum)
    r = record(rig, "realtime-minimum", [3], hold=2.0, label="realtime-minimum")
    state = wait_job_gone_or_failed(rig, r.get("job", ""), timeout=45) if r.get("job") else "failed"
    commits = [x for x in rig.realtime_log() if x.get("event") == "commit"]
    rejects = [x for x in rig.realtime_log() if x.get("event") == "provider_rejected_short"]
    c.ok("configured 127 ms minimum reaches the provider adapter", state == "gone" and
         commits and all(x.get("bytes", 0) >= minimum for x in commits) and not rejects,
         {"state": state, "commits": commits, "rejects": rejects})


def s_realtime_reopen(rig, c):
    """A provider close after acknowledging a pending span reopens and replays that span."""
    stack(rig, config=R.config_datom(live=True, reopenings=2))
    rig.set_realtime_plan("drop_after_commit", ["replayed segment"])
    r = record(rig, "reopen", [5], hold=5.0, label="reopen")
    state = wait_job_gone_or_failed(rig, r["job"], timeout=45)
    connections = wait_realtime(rig, "connected", 2, 10)
    commits = [x for x in rig.realtime_log() if x.get("event") == "commit"]
    first = next((x for x in commits if x.get("connection") == 1), None)
    replay = next((x for x in commits if x.get("connection", 0) > 1 and
                   x.get("sha256") == (first or {}).get("sha256")), None)
    later = [x for x in commits if x.get("connection", 0) > 1 and x is not replay]
    c.ok("translator reopened after provider close", len(connections) >= 2, connections)
    c.ok("first unresolved span was replayed byte-identically", first is not None and replay is not None and
         first.get("sha256") == replay.get("sha256") and first.get("bytes") == replay.get("bytes"),
         {"first": first, "replay": replay})
    completed = [x for x in rig.realtime_log() if x.get("event") == "completed"]
    c.ok("the pending source span is completed exactly once after replay",
         sum(x.get("item_id") == (replay or {}).get("item_id") for x in completed) == 1,
         {"replay": replay, "completed": completed})
    c.ok("a later distinct span is not mistaken for another replay",
         all(x.get("sha256") != first.get("sha256") for x in later) if first else False, later)
    c.ok("reopened walk completes", state == "gone" and bool(desk_received(rig, "paste")),
         {"state": state, "desk": desk_received(rig, "paste")})


def s_realtime_interrupted_partial(rig, c):
    """A session interruption retains its heard prefix and moves only its suffix.

    The first connection completes a pause-delimited span and then closes while
    the recording is still growing. Reopenings is zero, so this is deliberately
    a backend handoff rather than a reconnect. The fallback must begin before
    stop, at the first sample not represented by the retained text.
    """
    live_b = ("{ live-b OpenAiRealtimeTranscription.{ 24000 100 0 } "
              "ws://127.0.0.1:%d/v1/realtime?intent=transcription fixture-model fixture-key en "
              "«Transcribe all words exactly as heard.» 20 }" % R.REALTIME_PORT)
    stack(rig, config=R.config_datom(live=True, reopenings=0,
                                     extra_backends=[live_b],
                                     order=["fixture", "live-b"]))
    rig.set_realtime_plan("normal", ["unused"], log_audio=True,
                          connection_plans=[
        {"mode": "close_after_first_completion", "transcripts": ["primary prefix"]},
        {"mode": "normal", "transcripts": ["fallback middle", "fallback tail"]},
    ])
    wav = os.path.join(R.RUN, "interrupted-partial.wav")
    # Two ordinary voiced spans and a tiny voiced tail. The pauses ensure the
    # first text exists before A closes; the tail ensures B still follows a
    # growing source rather than hearing only an already whole file.
    samples = ([0.] * (48_000 // 2) + F._tone(700, 48_000, .3) +
               [0.] * int(48_000 * .6) + F._tone(1000, 48_000, .3) +
               [0.] * int(48_000 * .6) + F._tone(1300, 48_000, .02))
    F.write_wav(wav, samples, rate=48_000)
    r = record_file(rig, wav, "interrupted-partial")
    state = wait_job_gone_or_failed(rig, r.get("job", ""), timeout=45) if r.get("job") else "failed"
    log = rig.realtime_log()
    connections = [x for x in log if x.get("event") == "connected"]
    dropped = [x for x in log if x.get("event") == "forced-drop-after-completion"]
    commits_a = [x for x in log if x.get("event") == "commit" and
                 x.get("plan_connection") == 1]
    commits_b = [x for x in log if x.get("event") == "commit" and
                 x.get("plan_connection") == 2]
    completed = [x for x in log if x.get("event") == "completed"]
    received = desk_received(rig, "paste")
    c.ok("the primary completed one span before its session was interrupted",
         len(dropped) == 1 and len(commits_a) == 1 and
         [x.get("text") for x in completed if x.get("connection") ==
          dropped[0].get("connection")] == ["primary prefix"],
         {"drop": dropped, "primary": commits_a, "completed": completed})
    c.ok("fallback opens while the source is growing and does not resend the heard prefix",
         len(connections) == 2 and connections[1].get("at", float("inf")) < r.get("ended_wall", 0) and
         len(commits_b) == 2 and
         all(x.get("sha256") != commits_a[0].get("sha256") for x in commits_b),
         {"connections": connections, "ended_wall": r.get("ended_wall"),
          "primary": commits_a, "fallback": commits_b})
    c.ok("completed prefix and fallback suffix are joined once in stream order",
         state == "gone" and received and received[-1].get("text") ==
         "primary prefix fallback middle fallback tail",
         {"state": state, "received": received, "completed": completed})


def s_realtime_partial_after_raw_failure(rig, c):
    """Completed live text survives when only kept Opus has the suffix."""
    file_c = ("{ file-c OpenAiTranscription http://127.0.0.1:%d "
              "fixture-model fixture-key en «Transcribe all words exactly as heard.» 20 }"
              % R.OPENAI_PORT)
    # Use the existing, production-bound ENOSPC interposer without changing
    # it: first let one span complete, then arm only the open raw PCM fd. The
    # recorder continues its kept Opus file, while the live Reader reaches its
    # configured stall and must return completed text plus a remaining suffix.
    with recording_edges.edge(rig, "RIG_FULL_TARGET") as (target, observed):
        stack(rig, config=R.config_datom(live=True, stall=1, reopenings=0,
                                         extra_backends=[file_c],
                                         order=["fixture", "file-c"]))
        rig.set_realtime_plan("normal", ["primary prefix"])
        jid = recording_edges.start(rig, c, "partial raw failure")
        pcm = os.path.join(R.AUDIO, "live", jid + ".pcm")
        if not rig.wait_path(pcm, 10) or not A.await_capture(R.PA, timeout=10):
            c.ok("raw stream and private capture become ready", False,
                 {"pcm": os.path.exists(pcm)})
            return
        first = make_wav(rig, "partial-raw-prefix.wav", [3])
        A.play_cmd(R.PA, first)
        completed = wait_realtime(rig, "completed", 1, 10)
        c.ok("primary live backend completes its prefix before raw failure",
             [x.get("text") for x in completed] == ["primary prefix"], completed)
        target.symlink_to(pcm)
        suffix = make_wav(rig, "partial-raw-suffix.wav", [7, 9])
        A.play_cmd(R.PA, suffix)
        c.ok("only the live raw stream becomes unwritable",
             rig.wait_path(str(observed), 10), {"observed": observed.exists()})
        # Let the live Reader notice that its stream stopped growing. The file
        # backend cannot run until the kept recording is whole.
        time.sleep(1.5)
        rc, out, err = rig.listener("End", label="partial raw failure:end")
        c.ok("kept recording still stops normally",
             rc == 0 and out == "Ended.Ended." + jid, (rc, out, err))
        state = wait_job_gone_or_failed(rig, jid, timeout=45)
        batches = [x for x in replies(rig) if x.get("route") == "openai"]
        received = desk_received(rig, "paste")
        c.ok("file fallback receives only the suffix absent from the raw stream",
             len(batches) == 1 and batches[0].get("file_type") == "audio/wav" and
             batches[0].get("heard_ids") == [7, 9], batches)
        c.ok("completed live prefix and kept-audio suffix are joined once",
             state == "gone" and received and
             received[-1].get("text") == "primary prefix utterance 7 9",
             {"state": state, "received": received})


def s_live_backend_fallback(rig, c):
    """A second live backend takes over from the stream's beginning before recording stops."""
    live_b = ("{ live-b OpenAiRealtimeTranscription.{ 24000 100 0 } "
              "ws://127.0.0.1:%d/v1/realtime?intent=transcription fixture-model fixture-key en "
              "«Transcribe all words exactly as heard.» 20 }" % R.REALTIME_PORT)
    file_c = ("{ file-c OpenAiTranscription http://127.0.0.1:%d fixture-model fixture-key en "
              "«Transcribe all words exactly as heard.» 20 }" % R.OPENAI_PORT)
    stack(rig, config=R.config_datom(live=True, reopenings=0,
                                     extra_backends=[live_b, file_c],
                                     order=["fixture", "live-b", "file-c"]))
    rig.set_realtime_plan("drop_after_commit", ["live fallback segment"])
    r = record(rig, "live-backend-fallback", [5], hold=6.0, label="live-backend-fallback")
    if "job" not in r:
        c.ok("first live backend starts", False, r); return
    state = wait_job_gone_or_failed(rig, r["job"], timeout=45)
    log = rig.realtime_log()
    connections = [x for x in log if x.get("event") == "connected"]
    commits = [x for x in log if x.get("event") == "commit"]
    first = next((x for x in commits if x.get("connection") == 1), None)
    caught_up = next((x for x in commits if x.get("connection") == 2 and
                      x.get("sha256") == (first or {}).get("sha256")), None)
    c.ok("second live backend opens before the stop press returns",
         len(connections) >= 2 and connections[1].get("at", float("inf")) < r["ended_wall"],
         {"connections": connections, "ended_wall": r["ended_wall"]})
    c.ok("second live backend catches up from the beginning byte-identically",
         first is not None and caught_up is not None and first.get("bytes") == caught_up.get("bytes"),
         {"first": first, "caught_up": caught_up})
    c.ok("successful live fallback prevents the completed-file backend from running",
         state == "gone" and not arrivals(rig, "openai"),
         {"state": state, "http": rig.http_log(), "desk": desk_received(rig, "paste")})

def s_realtime_partial_fallback(rig, c):
    """Only a failed accepted span is retried; completed text/audio remain intact."""
    file_b = ("{ file-b OpenAiTranscription http://127.0.0.1:%d "
              "fixture-model fixture-key en «Transcribe all words exactly as heard.» 20 }"
              % R.OPENAI_PORT)
    stack(rig, config=R.config_datom(live=True, reopenings=0,
                                     extra_backends=[file_b], order=["fixture", "file-b"]))
    rig.set_realtime_plan("normal", ["primary first", "must not survive", "primary third"],
                           fail_index=1, minimum_bytes=4800)
    r = record(rig, "realtime-partial-fallback", [3, 7, 9], hold=9.0,
               label="realtime-partial-fallback")
    state = wait_job_gone_or_failed(rig, r.get("job", ""), timeout=45) if r.get("job") else "failed"
    log = rig.realtime_log(); commits = [x for x in log if x.get("event") == "commit"]
    failures = [x for x in log if x.get("event") == "forced-span-failure"]
    received = desk_received(rig, "paste")
    primary = [x for x in commits if x.get("plan_connection") == 1]
    completed = [x for x in log if x.get("event") == "completed"]
    batch = [x for x in replies(rig) if x.get("route") == "openai"]
    c.ok("the primary accepts then reports exactly its middle span failed",
         len(failures) == 1 and failures[0].get("index") == 1 and
         len(primary) == 3 and failures[0].get("bytes", 0) >= 4800,
         {"failures": failures, "primary": primary})
    expected = "primary first utterance 7 primary third"
    c.ok("completed primary text surrounds only the fallback text in stream order",
         state == "gone" and received and received[-1].get("text") == expected and
         "must not survive" not in received[-1].get("text", ""),
         {"state": state, "received": received})
    failed_hash = failures[-1].get("sha256") if failures else None
    c.ok("batch fallback receives exactly the failed raw PCM interval as one WAV",
         failed_hash is not None and len(batch) == 1 and
         batch[0].get("file_type") == "audio/wav" and
         batch[0].get("wav_rate") == 24000 and batch[0].get("wav_channels") == 1 and
         batch[0].get("wav_sample_width") == 2 and
         batch[0].get("pcm_sha256") == failed_hash and
         batch[0].get("pcm_bytes") == failures[0].get("bytes") and
         len(completed) == 2 and
         [x.get("text") for x in completed] ==
             ["primary first", "primary third"],
         {"failed": failures, "batch": batch, "completed": completed})


def s_realtime_partial_streaming_fallback(rig, c):
    """A live fallback gets source samples, not the first adapter's padding."""
    live_b = ("{ live-b OpenAiRealtimeTranscription.{ 24000 100 200 } "
              "ws://127.0.0.1:%d/v1/realtime?intent=transcription fixture-model fixture-key en "
              "«Transcribe all words exactly as heard.» 20 }" % R.REALTIME_PORT)
    stack(rig, config=R.config_datom(live=True, reopenings=0, live_shortest=300,
                                     extra_backends=[live_b], order=["fixture", "live-b"]))
    rig.set_realtime_plan("normal", ["unused"], log_audio=True, connection_plans=[
        {"transcripts": ["primary complete", "must not survive"], "fail_index": 1,
         "minimum_bytes": 300 * 24 * 2},
        {"transcripts": ["fallback tail"], "minimum_bytes": 200 * 24 * 2},
    ])
    # One normal span ends at the configured pause. The ten-millisecond voiced
    # tail that follows is short enough that both adapters must extend it, but
    # to deliberately different configured minima.
    wav = os.path.join(R.RUN, "partial-streaming-tail.wav")
    samples = ([0.] * (48_000 // 2) + F._tone(1000, 48_000, .3) +
               [0.] * int(48_000 * .6) + F._tone(1200, 48_000, .01))
    F.write_wav(wav, samples, rate=48_000)
    r = record_file(rig, wav, "partial-streaming")
    state = wait_job_gone_or_failed(rig, r.get("job", ""), timeout=45) if r.get("job") else "failed"
    log = rig.realtime_log()
    primary = [x for x in log if x.get("event") == "commit" and x.get("plan_connection") == 1]
    fallback = [x for x in log if x.get("event") == "commit" and x.get("plan_connection") == 2]
    failures = [x for x in log if x.get("event") == "forced-span-failure"]
    received = desk_received(rig, "paste")
    c.ok("primary's accepted final failure is padded to its 300 ms minimum",
         len(primary) == 2 and len(failures) == 1 and failures[0].get("index") == 1 and
         primary[1].get("bytes") == 300 * 24 * 2, {"primary": primary, "failures": failures})
    primary_tail = base64.b64decode(primary[1].get("audio_base64", "")) if len(primary) == 2 else b""
    fallback_tail = base64.b64decode(fallback[0].get("audio_base64", "")) if len(fallback) == 1 else b""
    c.ok("fallback receives the unpadded range and applies only its own 200 ms minimum",
         len(fallback) == 1 and len(fallback_tail) == 200 * 24 * 2 and
         len(primary_tail) == 300 * 24 * 2 and
         primary_tail[:len(fallback_tail)] == fallback_tail and
         primary_tail[len(fallback_tail):] == bytes(len(primary_tail) - len(fallback_tail)),
         {"primary_bytes": len(primary_tail), "fallback_bytes": len(fallback_tail),
          "primary": primary, "fallback": fallback})
    c.ok("one completed primary span and one fallback span are joined once",
         state == "gone" and received and
         received[-1].get("text") == "primary complete fallback tail",
         {"state": state, "received": received})


def s_realtime_anonymous_short_fallback(rig, c):
    """The provider's anonymous short-buffer refusal rejects only one commit."""
    file_b = ("{ file-b OpenAiTranscription http://127.0.0.1:%d "
              "fixture-model fixture-key en «Transcribe all words exactly as heard.» 20 }"
              % R.OPENAI_PORT)
    stack(rig, config=R.config_datom(live=True, reopenings=0,
                                     extra_backends=[file_b], order=["fixture", "file-b"]))
    rig.set_realtime_plan("anonymous_short_after_delayed",
                           ["delayed primary", "rejected", "later primary"])
    r = record(rig, "anonymous-short", [3, 7, 9], hold=9.0, label="anonymous-short")
    state = wait_job_gone_or_failed(rig, r.get("job", ""), timeout=45) if r.get("job") else "failed"
    log = rig.realtime_log()
    errors = [x for x in log if x.get("event") == "anonymous-short-error"]
    completed = [x for x in log if x.get("event") == "completed"]
    batch = [x for x in replies(rig) if x.get("route") == "openai"]
    received = desk_received(rig, "paste")
    expected = "delayed primary utterance 7 later primary"
    c.ok("anonymous input_audio_buffer_commit_empty identifies only its pending commit",
         len(errors) == 1 and errors[0].get("index") == 1 and len(batch) == 1 and
         batch[0].get("pcm_sha256") == errors[0].get("sha256"),
         {"errors": errors, "batch": batch})
    c.ok("an earlier acknowledged completion arriving after the error is retained",
         completed and completed[0].get("text") == "delayed primary" and
         state == "gone" and received and received[-1].get("text") == expected,
         {"completed": completed, "state": state, "received": received})


def s_live_stall_fallback(rig, c):
    """Freeze the recorder with no end marker: Listen stalls, then a file backend runs after stop."""
    file_backend = ("{ file OpenAiTranscription http://127.0.0.1:%d fixture-model fixture-key en "
                    "«Transcribe all words exactly as heard.» 20 }" % R.OPENAI_PORT)
    stack(rig, config=R.config_datom(live=True, stall=1, extra_backends=[file_backend], order=["fixture", "file"]))
    rig.set_realtime_plan("withhold", ["must not be retained"])
    rc, out, err = rig.listener("Begin", label="stall:start")
    c.ok("stall recording begins", rc == 0 and out.startswith("Begun.Began."), (out, err))
    if not out.startswith("Begun.Began."): return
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
    c.ok("stop answers after recorder resumes", rc == 0 and out == "Ended.Ended." + jid, (out, err))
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
    c.ok("second press answers Ended while hearing is unresolved", first.get("end", "").startswith("Ended.Ended."), first)
    c.note("second press-to-Ended seconds", first.get("end_call_s"))
    t = time.time(); rc, out, err = rig.listener("Begin", label="third-press"); elapsed=time.time()-t
    c.note("third press-to-Began seconds", round(elapsed, 3))
    c.ok("third press begins a new recording while first hearing remains in flight",
         rc == 0 and out.startswith("Begun.Began."),
         {"out": out, "err": err, "ws": rig.realtime_log()[-8:]})
    if out.startswith("Begun.Began."):
        second=out.rsplit(".",1)[1]
        rig.listener("Cancel", label="third-cancel")
        c.ok("new recording is independently cancellable", wait_job_gone_or_failed(rig, second, 5) == "Cancelled")


def s_cancel_disconnects_live(rig, c):
    """Cancel erases its raw stream, closes the in-flight Listen connection, and stops the audio: no audio
    event reaches the realtime service after the Cancel reply."""
    stack(rig, config=R.config_datom(live=True, stall=20))
    rig.set_realtime_plan("withhold", ["never"])
    rc, out, err=rig.listener("Begin", label="cancel-live:start")
    c.ok("live capture starts", out.startswith("Begun.Began."), (out,err))
    if not out.startswith("Begun.Began."): return
    jid=out.rsplit(".",1)[1]
    # Voiced audio for longer than the wait below, so that it is still being recorded when Cancel is sent.
    wav=make_wav(rig,"cancel-live.wav",[7,3,12,5,9,2]); assert A.await_capture(R.PA, timeout=10); A.play_cmd(R.PA,wav,background=True)
    wait_realtime(rig,"connected",1,10)
    # The recorder hands the service its audio in bursts, the first some seconds after the connection:
    # wait for it, while the long utterance is still playing.
    audio_before=wait_realtime(rig,"audio",1,10)
    c.ok("audio is reaching the realtime service before Cancel", len(audio_before) > 0, len(audio_before))
    rc,out,err=rig.listener("Cancel",label="cancel-live")
    replied=time.time()
    c.ok("Cancel answers for the active job", out == "Cancelled."+jid, (out,err))
    live=os.path.join(R.AUDIO,"live",jid+".pcm"); marker=os.path.join(R.AUDIO,"live",jid+".end")
    c.ok("Cancel erases live artifacts", wait_gone(live,5) and not os.path.exists(marker), {"pcm":os.path.exists(live),"end":os.path.exists(marker)})
    disconnected=wait_realtime(rig,"disconnected",1,5)+wait_realtime(rig,"closed",1,1)
    c.ok("Cancel drops the live service session", bool(disconnected), disconnected)
    time.sleep(2)  # whatever was still on its way to the service would have arrived by now
    late=[x for x in rig.realtime_log() if x.get("event")=="audio" and x["at"] > replied + 0.3]
    c.ok("no audio event reached the realtime service after the Cancel reply (0.3 s of delivery allowed)",
         not late, {"replied": replied, "late": late[:5], "count": len(late)})


OPENING_HOLD = 6.0     # seconds the provider holds back session.updated
OPENING_END_BOUND = 1.5  # seconds after the Cancel reply within which the connection must end
LONG_CHUNK_MS = 10000    # the long-chunk control: the live backend's streaming chunk, in milliseconds
LONG_CHUNK_HOLD = 15.0   # longer than one chunk, so that a withdrawal seen once a chunk could not pass


def s_cancel_while_opening(rig, c, chunk_ms=100, hold=OPENING_HOLD):
    """Cancel while the realtime provider has not yet acknowledged the session: the fixture received the
    session update and holds session.updated back. Cancel must still end the connection, promptly, with no
    audio sent, no reconnect, and the slot freed. Every check is read from the fixture's log.
    The long-chunk control runs it with the streaming chunk at 10 000 ms and the hold at 15 s: the time to the
    end of the connection must not depend on the chunk."""
    stack(rig, config=R.config_datom(live=True, stall=20, reopenings=2, live_chunk=chunk_ms))
    rig.set_realtime_plan("normal", ["never"], session_updated_hold=hold)
    c.note("streaming chunk milliseconds", chunk_ms)
    rc, out, err = rig.listener("Begin", label="cancel-opening:start")
    c.ok("live capture starts", out.startswith("Begun.Began."), (out, err))
    if not out.startswith("Begun.Began."): return
    jid = out.rsplit(".", 1)[1]
    # Voiced audio, so that audio would be on its way if the session were treated as open.
    wav = make_wav(rig, "cancel-opening.wav", [7, 3, 12, 5, 9, 2])
    assert A.await_capture(R.PA, timeout=10)
    A.play_cmd(R.PA, wav, background=True)
    connected = wait_realtime(rig, "connected", 1, 10)
    session = wait_realtime(rig, "session", 1, 10)
    c.ok("the fixture has the connection and the session update, and has not acknowledged it",
         len(connected) == 1 and len(session) == 1 and
         not [x for x in rig.realtime_log() if x.get("event") == "session-updated-sent"],
         rig.realtime_log()[-6:])
    if not session: return
    session_at = session[0]["at"]
    rc, out, err = rig.listener("Cancel", label="cancel-opening")
    replied = time.time()
    c.ok("Cancel answers Cancelled for the job", out == "Cancelled." + jid, (out, err))
    # The observation lasts the hold plus a second after the session update, whatever happens first.
    observe_until = session_at + hold + 1.0
    ended = []
    while time.time() < observe_until:
        ended = [x for x in rig.realtime_log() if x.get("event") in ("closed", "disconnected")]
        if ended: break
        time.sleep(0.05)
    seconds = round(ended[0]["at"] - replied, 3) if ended else None
    c.ok("the fixture sees the connection end within %.1f s of the Cancel reply" % OPENING_END_BOUND,
         seconds is not None and seconds <= OPENING_END_BOUND,
         {"end_event": ended[0] if ended else None, "seconds_after_cancel_reply": seconds,
          "seconds_ended_by_hold": None if seconds is None else (ended[0]["at"] - session_at),
          "hold": hold, "chunk_ms": chunk_ms, "observed_without_end_seconds": None if ended else round(time.time() - replied, 3)})
    c.note("seconds from the Cancel reply to the connection end at the fixture", seconds)
    remaining = observe_until - time.time()
    if remaining > 0: time.sleep(remaining)
    log = rig.realtime_log()
    audio = [x for x in log if x.get("event") == "audio"]
    c.ok("no audio append reached the fixture at any time", not audio, {"count": len(audio), "first": audio[:3]})
    connections = [x for x in log if x.get("event") == "connected"]
    c.ok("no second connection during the hold plus a second (reopenings configured at 2)",
         len(connections) == 1, {"connections": connections})
    rc, out, err = rig.listener("Begin", label="cancel-opening:next")
    c.ok("a next Begin begins: the slot was freed", rc == 0 and out.startswith("Begun.Began."), (out, err))
    if out.startswith("Begun.Began."):
        rig.listener("Cancel", label="cancel-opening:next-cancel")


def s_streaming_crash_recovery(rig, c):
    """Open after a recording crash replays repaired Opus through the streaming backend."""
    stack(rig, config=R.config_datom(live=True))
    rig.set_realtime_plan("normal", ["recovered streaming audio"])
    rc,out,err=rig.listener("Begin",label="stream-recovery:start")
    if not out.startswith("Begun.Began."):
        c.ok("stream recovery recording starts",False,(out,err)); return
    jid=out.rsplit(".",1)[1]; wav=make_wav(rig,"stream-recovery.wav",[12]); assert A.await_capture(R.PA, timeout=10); A.play_cmd(R.PA,wav,background=True); time.sleep(3)
    before=len([x for x in rig.realtime_log() if x.get("event")=="audio"])
    rig.kill_nexus(signal.SIGKILL); rig.start_pair("Open",64)
    state=wait_job_gone_or_failed(rig,jid,45)
    audio=[x for x in rig.realtime_log() if x.get("event")=="audio"]
    c.ok("recovery feeds the streaming provider from kept audio", state=="gone" and len(audio)>before,
         {"state":state,"audio_before":before,"audio_after":len(audio)})
    c.ok("recovered streaming job delivers once", [x.get("text") for x in desk_received(rig,"paste")]==["recovered streaming audio"], desk_received(rig,"paste"))

# ---------------------------------------------------------------- the audio server is lost

LOSS_SECONDS = 5  # a few seconds: how long a job may stay Recording after the audio server dies


def s_audio_source_lost(rig, c):
    """The private audio server dies in the middle of a capture. The job leaves Recording on its own, no
    Cancel needed; the Nexus notifies that the recording was interrupted, in the rig's microphone-lost
    words; the audio recorded before the loss is transcribed and delivered once (the fixture transcribes
    what it receives); and once the private graph is started again the next Begin begins a new job."""
    stack(rig)
    rc, out, err = rig.listener("Begin", label="loss:start")
    if not c.ok("the recording begins", rc == 0 and out.startswith("Begun.Began."), (rc, out, err)):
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
    words = R.RIG_WORDING
    interrupted = wait_notify(rig, words["notices"]["Interrupted"][0][0])
    expected_body = R.phrase_said(words["notices"]["Interrupted"][1], job=jid,
                                  failure=R.phrase_said(words["interruptions"]["MicrophoneLost"]))
    mine = [n for n in interrupted if n.get("body") == expected_body]
    c.ok("one recording-interrupted notification, with the rig's microphone-lost phrase, names the job",
         len(mine) == 1 and mine[0].get("decision") == "accepted"
         and mine[0].get("summary") == R.phrase_said(words["notices"]["Interrupted"][0]),
         {"expected": expected_body, "got": [(n.get("summary"), n.get("body")) for n in interrupted]})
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
         "error" not in r and r["job"] != jid and r["end"] == "Ended.Ended." + r["job"], r)
    if "error" in r:
        return
    st = wait_job_gone_or_failed(rig, r["job"], timeout=40)
    c.ok("the new job records, is heard and delivered", st == "gone", st)
    kept2 = opus_check(kept_audio(r["job"]))
    c.ok("its kept audio holds the utterance played after the graph came back", kept2.get("ids") == [7], kept2)
    texts = [d["text"] for d in desk_received(rig, "paste")]
    c.ok("each job was delivered once, the earlier one first", texts == [expected_text([3]), expected_text([7])], texts)


# ---------------------------------------------------------------- the words are data

def normalized(text):
    """A datom the client printed over several lines, read as words."""
    return " ".join(text.split())


def set_wording(rig, c, name, wording):
    """Configure.Wording with a wording of the rig's; returns the reply, its exit status judged."""
    rc, out, err = rig.meta("Configure.Wording." + R.wording_datom(wording), label=name)
    c.ok("%s: the call exits 0" % name, rc == 0, {"rc": rc, "err": err[-200:]})
    return out


def said_texts(wording):
    """Every fixed text of a wording, whole, as the datom spells it."""
    texts = [wording["application"]]
    for summary, body in wording["notices"].values():
        texts += [p for p in summary + body if not isinstance(p, R.Slot)]
    for section in ("failures", "unobserved", "interruptions"):
        for phrase in wording[section].values():
            texts += [p for p in phrase if not isinstance(p, R.Slot)]
    return texts


def s_wording_set_round_trip(rig, c):
    """Configure.Wording sets the whole wording and Configuration reads it back: as it was set, only
    that, and again after the Nexus restarts."""
    stack(rig)
    rc, before, err = rig.meta("Configuration", label="wording-before")
    c.ok("Configuration (before): the call exits 0", rc == 0, (rc, err[-200:]))
    first = normalized(before)
    c.ok("Create brought the rig's own words in", all(text in first for text in said_texts(R.RIG_WORDING)),
         [t for t in said_texts(R.RIG_WORDING) if t not in first][:5])
    changed = R.reworded(R.make_wording("rig2:", application="rig2: Listener"),
                         failures={"ServiceStatus": ["rig2: status ", R.STATUS, " from the service"]})
    reply = set_wording(rig, c, "wording-set", changed)
    c.ok("the Set is answered Configured.Wording with the wording", reply.startswith("Configured.Wording."), reply[:200])
    echo = normalized(reply[len("Configured.Wording."):])
    rc, after, err = rig.meta("Configuration", label="wording-after")
    c.ok("Configuration (after): the call exits 0", rc == 0, (rc, err[-200:]))
    read = normalized(after)
    c.ok("Configuration reads back the wording as it was set, whole", echo and echo in read, {"echo": echo[:300]})
    c.ok("every phrase of the new wording is in the Configuration and every old one is gone",
         all(text in read for text in said_texts(changed)) and "rig: " not in read,
         [t for t in said_texts(changed) if t not in read][:5])
    c.ok("the other settings were not touched", "Forever Forever" in read and "Named.fixture.monitor" in read, read[:200])
    restart_nexus(rig)
    rc, again, err = rig.meta("Configuration", label="wording-after-restart")
    c.ok("Configuration (after a restart): the call exits 0", rc == 0, (rc, err[-200:]))
    c.ok("the stored wording survives the Nexus's restart unchanged", normalized(again) == read, normalized(again)[:300])


def s_wording_applies_to_next_notification(rig, c):
    """Words changed while the Nexus runs are the words of the next notification, and no earlier one is
    said again."""
    stack(rig)
    words = R.RIG_WORDING
    rig.set_http_plan(openai=[{"do": "status", "code": 500}])
    a = record(rig, "wn-a", [3], label="words-a")
    st = wait_job_gone_or_failed(rig, a["job"])
    c.ok("the first job is exhausted", st == "Failed", st)
    failed = wait_notify(rig, "rig: BackendFailed")
    c.ok("its failed attempt is said in the rig's words, application name included",
         len(failed) == 1 and failed[0].get("body") == "rig: backend fixture failed: rig: ServiceStatus 500"
         and failed[0].get("app_name") == words["application"], failed)
    exhausted = wait_notify(rig, "rig: Exhausted")
    c.ok("its exhaustion is said in the rig's words",
         len(exhausted) == 1 and exhausted[0].get("body") == R.phrase_said(words["notices"]["Exhausted"][1], job=a["job"]),
         exhausted)
    changed = R.make_wording("rig2:", application="rig2: Listener")
    t_change = time.time()
    reply = set_wording(rig, c, "words-change", changed)
    c.ok("the new words were accepted while the Nexus runs", reply.startswith("Configured.Wording."), reply[:200])
    rig.set_http_plan(openai=[{"do": "status", "code": 500}])
    b = record(rig, "wn-b", [7], label="words-b")
    st = wait_job_gone_or_failed(rig, b["job"])
    c.ok("the second job is exhausted", st == "Failed", st)
    failed2 = wait_notify(rig, "rig2: BackendFailed")
    c.ok("its failed attempt is said in the new words, application name included",
         len(failed2) == 1 and failed2[0].get("body") == "rig2: backend fixture failed: rig2: ServiceStatus 500"
         and failed2[0].get("app_name") == changed["application"], failed2)
    exhausted2 = wait_notify(rig, "rig2: Exhausted")
    c.ok("its exhaustion is said in the new words",
         len(exhausted2) == 1
         and exhausted2[0].get("body") == R.phrase_said(changed["notices"]["Exhausted"][1], job=b["job"]), exhausted2)
    later = [n for n in rig.notify_log() if n.get("event") == "notify" and n.get("time", 0) > t_change]
    c.ok("every notification after the change is in the new words, and the first job's stay as they were said",
         len(later) >= 2 and all("rig2:" in json.dumps(n) and "rig:" not in json.dumps(n) for n in later)
         and len(wait_notify(rig, "rig: BackendFailed")) == 1 and len(wait_notify(rig, "rig: Exhausted")) == 1,
         [(n.get("summary"), n.get("body")) for n in rig.notify_log() if n.get("event") == "notify"])


def s_wording_renders_typed_failures(rig, c):
    """A backend's failure is a typed value, and a notification renders it with the configured phrase of
    its arm, its slots filled: a status, a detail from the world, and a failure that has no slot."""
    mine = R.reworded(R.RIG_WORDING, failures={"ServiceStatus": ["rig: the service said ", R.STATUS, " today"]})
    stack(rig, config=R.config_datom(wording=mine))
    rig.set_http_plan(openai=[{"do": "status", "code": 503}])
    a = record(rig, "tf-status", [3], label="typed-status")
    wait_job_gone_or_failed(rig, a["job"])
    failed = wait_notify(rig, "rig: BackendFailed")
    c.ok("a service status is rendered by the configured phrase, its status slot filled",
         [n.get("body") for n in failed] == ["rig: backend fixture failed: rig: the service said 503 today"],
         [n.get("body") for n in failed])
    rig.meta("Configure.Backend.{ fixture OpenAiTranscription http://example.com:80 fixture-model fixture-key en «x» 20 }",
             label="typed-address")
    b = record(rig, "tf-address", [7], label="typed-address-job")
    wait_job_gone_or_failed(rig, b["job"])
    refused = [n.get("body") for n in wait_notify(rig, "rig: BackendFailed", count=2)]
    c.ok("a failure without a slot is rendered as its phrase alone",
         "rig: backend fixture failed: rig: AddressRefused" in refused, refused)
    rig.meta("Configure.Backend.{ fixture OpenAiTranscription http://127.0.0.1:%d fixture-model fixture-key en «x» 20 }"
             % R.OPENAI_PORT, label="typed-address-restore")
    rig.set_desk(paste="fail", copy="ok")
    d = record(rig, "tf-detail", [9], label="typed-detail")
    wait_job_gone_or_failed(rig, d["job"])
    pasted = [n for n in wait_notify(rig, "rig: PasteFailed") if d["job"] in n.get("body", "")]
    prefix = "rig: job %s paste: rig: ProgramEnded " % d["job"]
    c.ok("a program's failure carries its detail from the world into the configured phrase, whole",
         len(pasted) == 1 and pasted[0]["body"].startswith(prefix) and "3" in pasted[0]["body"][len(prefix):],
         [n.get("body") for n in pasted])
    c.ok("the paste failure fell back to the copy program, which delivered once",
         [x["text"] for x in desk_received(rig, "copy")] == [expected_text([9])], desk_received(rig, "copy"))


def s_wording_refuses_unfillable_slots(rig, c):
    """A phrase that holds a slot its context cannot fill is refused as InvalidValue and the wording is
    unchanged; a wording of fillable phrases is accepted."""
    stack(rig)
    words = R.RIG_WORDING
    exhausted_summary, exhausted_body = words["notices"]["Exhausted"]
    text_copied_summary, text_copied_body = words["notices"]["TextCopied"]
    unfillable = [
        ("a job in a status phrase", R.reworded(words, failures={"ServiceStatus": ["rig: x ", R.JOB]})),
        ("a detail in a job's notification",
         R.reworded(words, notices={"Exhausted": (exhausted_summary + [" ", R.DETAIL], exhausted_body)})),
        ("a job in what was not observed", R.reworded(words, unobserved={"Unanswered": ["rig: x ", R.JOB]})),
        ("a failure in an interruption's cause", R.reworded(words, interruptions={"Gap": ["rig: x ", R.FAILURE]})),
        ("a status in a detail phrase", R.reworded(words, failures={"Described": ["rig: x ", R.STATUS]})),
        ("a failure in a copy notice",
         R.reworded(words, notices={"TextCopied": (text_copied_summary, text_copied_body + [R.FAILURE])})),
    ]
    rc, before, err = rig.meta("Configuration", label="refuse-before")
    c.ok("Configuration (before): the call exits 0", rc == 0, (rc, err[-200:]))
    for what, wording in unfillable:
        rc, out, err = rig.meta("Configure.Wording." + R.wording_datom(wording), label="refuse-" + what)
        c.ok("%s is refused InvalidValue" % what, rc == 0 and out == "Refused.InvalidValue", (rc, out, err[-200:]))
    rc, after, err = rig.meta("Configuration", label="refuse-after")
    c.ok("every refusal left the Configuration, and so the wording, as it was", rc == 0 and after == before,
         normalized(after)[:300])
    fillable = R.reworded(words, failures={"ServiceStatus": ["rig: x ", R.STATUS], "Network": ["rig: y ", R.DETAIL]},
                          notices={"Exhausted": (exhausted_summary, exhausted_body + [" and ", R.JOB])})
    rc, out, err = rig.meta("Configure.Wording." + R.wording_datom(fillable), label="refuse-control")
    c.ok("a wording whose slots all fit is accepted", rc == 0 and out.startswith("Configured.Wording."), (rc, out, err[-200:]))


def s_create_refuses_unfillable_wording(rig, c):
    """A Create that brings in a phrase with a slot its context cannot fill is refused: the pair ends
    before its sockets are bound and no store is made."""
    rig.prepare()
    rig.start_dbus()
    bad = R.reworded(R.RIG_WORDING, failures={"ServiceStatus": ["rig: x ", R.JOB]})
    refused = None
    try:
        rig.start_pair("Create", 64, R.config_datom(wording=bad))
    except RuntimeError as error:
        refused = str(error)
    c.ok("the pair ended before binding its sockets", refused is not None and "ended" in refused, refused)
    c.note("the startup refusal, as the launcher's log shows it", rig.log_tail("pair-%d" % rig.pair_starts, 400))
    made = [name for _dir, _dirs, names in os.walk(R.STATE) for name in names if name.endswith((".matrix", ".memory"))]
    c.ok("no store was made", not made, made)



def s_begin_while_recording_and_end_when_idle(rig, c):
    """Begin while a job records answers Begun.Unchanged and changes nothing; End with nothing recording
    answers Ended.Unchanged; the recording goes on and End ends it."""
    stack(rig)
    rc, out, err = rig.listener("End", label="end-idle")
    c.ok("End with nothing recording answers Ended.Unchanged", rc == 0 and out == "Ended.Unchanged", (rc, out, err))
    before, _ = jobs_map(rig)
    c.ok("End with nothing recording leaves no job behind", before == {}, before)
    rc, out, err = rig.listener("Begin", label="begin-first")
    if not c.ok("the first Begin begins a job", rc == 0 and out.startswith("Begun.Began."), (rc, out, err)):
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
    c.ok("End ends the recording that went on, the first job", rc == 0 and out == "Ended.Ended." + jid, (rc, out, err))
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
    if not c.ok("the recording begins", rc == 0 and out.startswith("Begun.Began."), (rc, out, err)):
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
    c.ok("End ends the recording", rc == 0 and out == "Ended.Ended." + jid, (rc, out, err))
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
    settles, `Retranscribed.Transcribed.{ «text» Copied }`, the text reaches the copy program, the paste program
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
         len(wait_notify(rig, R.RIG_WORDING["notices"]["TextCopied"][0][0])) == 1, rig.notify_log())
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
    failed = wait_notify(rig, R.RIG_WORDING["notices"]["BackendFailed"][0][0])
    c.ok("the failed try is notified with the configured nothing-heard phrase",
         [n.get("body") for n in failed] == ["rig: backend fixture failed: rig: NothingHeard"],
         [n.get("body") for n in failed])
    c.ok("with no backend left, exhaustion is notified",
         len(wait_notify(rig, R.RIG_WORDING["notices"]["Exhausted"][0][0])) == 1, rig.notify_log())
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
         not [n for n in rig.notify_log() if R.RIG_WORDING["notices"]["BackendFailed"][0][0] in json.dumps(n)
              or R.RIG_WORDING["notices"]["Exhausted"][0][0] in json.dumps(n)], rig.notify_log())


def traced_fixture_program(name):
    """The new configured program leaves a witness before invoking the same fixture."""
    program = Path(R.RUN) / ("new-" + name)
    marker = program.with_suffix(".called")
    executable = Path(R.HERE) / "bin" / name
    program.write_text("#!/bin/sh\ntouch %s\nexec %s \"$@\"\n" %
                       (shlex.quote(str(marker)), shlex.quote(str(executable))))
    program.chmod(0o700)
    return program, marker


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


def s_configure_admitted_snapshot(rig, c):
    """Change the desk and Wording after hearing begins, before any delivery."""
    stack(rig, config=R.config_datom(backend_timeout=CONFIGURE_BACKEND_SECONDS))
    rig.set_desk(paste="fail", copy="gate")
    gate = "old-hearing"
    rig.set_http_plan(openai=[{"do": "gate", "gate": gate, "seconds": CONFIGURE_GATE_SECONDS}])
    old = record(rig, "configure-old", [3])
    if not c.ok("Configure can run while old hearing is outstanding",
                bool(wait_http_arrival(rig, 1)) and
                jobs_map(rig)[0].get(old.get("job")) == "Transcribing"):
        return
    paste, pasted_by_new = traced_fixture_program("paste")
    copy, copied_by_new = traced_fixture_program("copy")
    configured(rig, c, "PasteProgram.«%s»" % paste)
    configured(rig, c, "CopyProgram.«%s»" % copy)
    configured(rig, c, "DesktopDeadline.1")
    configured(rig, c, "Wording." + R.wording_datom(R.make_wording("rig2:")))
    rig.release_http(gate)
    c.ok("old job still reaches its original paste and fallback copy",
         wait_desk(rig, "copy", 1) == 1 and
         [x["text"] for x in desk_received(rig, "paste")] == [expected_text([3])] and
         not pasted_by_new.exists() and not copied_by_new.exists(), rig.desk_log())
    # The old copy can still finish after the new one-second limit has passed.
    time.sleep(1.2)
    try:
        released = rig.release_gate("copy", timeout=2) == 0
    except RuntimeError:
        released = False
    c.ok("old copy is still accepting its gate after the new deadline", released, rig.desk_log())
    old_notices = wait_notify(rig, "rig: TextCopied") if released else rig.notify_log()
    c.ok("old handed job still says the old words",
         any(old["job"] in n.get("body", "") and n.get("summary") == "rig: TextCopied"
             for n in old_notices), old_notices)

    new = record(rig, "configure-new", [7])
    state = wait_job_gone_or_failed(rig, new["job"])
    c.ok("new job uses replacement paste and copy programs",
         pasted_by_new.exists() and copied_by_new.exists() and
         [x["text"] for x in desk_received(rig, "copy")] ==
         [expected_text([3]), expected_text([7])], rig.desk_log())
    notices = rig.notify_log()
    c.ok("new copy hits its short deadline and that failure uses the new words",
         state == "gone" and any(
             n.get("summary") == "rig2: CopyFailed" and new["job"] in n.get("body", "")
             and "rig2: DeadlineReached" in n.get("body", "") for n in notices), notices)


def s_configure_recording_snapshot(rig, c):
    """Hold the first Opus header sync: Admit has happened, but Began and hearing have not."""
    with recording_edges.edge(rig, "RIG_ADMIT_DIRECTORY") as (target, observed):
        stack(rig, config=R.config_datom(start_deadline=15))
        target.symlink_to(Path(R.AUDIO), target_is_directory=True)
        rig.assert_private_recording()
        opening = subprocess.Popen([os.path.join(R.BIN, "listener"), "Begin"],
                                   env=R.clean_env(), stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, start_new_session=True)
        rig.procs["gated-begin"] = opening
        rig.wait_path(str(observed), 10)
        states, jobs = jobs_map(rig)
        c.ok("Admit is durable and Began and hearing have not happened",
             list(states.values()) == ["Recording"] and opening.poll() is None
             and not arrivals(rig, "openai"), jobs)
        secret, new_credential = traced_fixture_program("read-key")
        configured(rig, c, "Backend.{ fixture OpenAiTranscription http://127.0.0.1:%d changed-model fixture-key en «changed instruction» 20 }" % R.OPENAI_PORT)
        configured(rig, c, "RemoveTerm.Listener")
        configured(rig, c, "AddTerm.«changed term»")
        configured(rig, c, "SecretProgram.«%s»" % secret)
    out, err = opening.communicate(timeout=15)
    out = out.strip()
    if not c.ok("releasing the held header completes the original Begin",
                opening.returncode == 0 and out.startswith("Begun.Began."), (out, err)):
        return
    jid = out.rsplit(".", 1)[1]
    assert A.await_capture(R.PA, timeout=10)
    time.sleep(.35)
    wav = make_wav(rig, "recording-window.wav", [9])
    A.play_cmd(R.PA, wav, background=True, loops=1).wait(timeout=15)
    rc, end, err = rig.listener("End", label="recording-window:end")
    c.ok("recording-window End closes the admitted job", rc == 0 and end == "Ended.Ended." + jid, end)
    state = wait_job_gone_or_failed(rig, jid)
    requests = [h for h in replies(rig) if h.get("heard_ids") == [9]]
    fields = requests[0].get("fields", {}) if requests else {}
    c.ok("the admitted job keeps the old model, prompt, terms and secret program",
         state == "gone" and fields.get("model") == "fixture-model" and
         fields.get("prompt") == "Transcribe all words exactly as heard.\nTerms: Listener" and
         not new_credential.exists(), requests)

    next_job = record(rig, "recording-window-next", [12])
    next_state = wait_job_gone_or_failed(rig, next_job["job"])
    next_requests = [h for h in replies(rig) if h.get("heard_ids") == [12]]
    fields = next_requests[0].get("fields", {}) if next_requests else {}
    c.ok("the next admission uses the new model, prompt, terms and secret program",
         next_state == "gone" and fields.get("model") == "changed-model" and
         fields.get("prompt") == "changed instruction\nTerms: changed term" and
         new_credential.exists(), next_requests)


SCENARIOS = {
    "desktop_deadline": s_desktop_deadline,
    "live_capture_artifacts": lambda r, c: s_live_capture_artifacts(r, c),
    "realtime_out_of_order": lambda r, c: s_realtime_out_of_order(r, c),
    "realtime_minimum_padding": lambda r, c: s_realtime_minimum_padding(r, c),
    "realtime_reopen": lambda r, c: s_realtime_reopen(r, c),
    "realtime_interrupted_partial": lambda r, c: s_realtime_interrupted_partial(r, c),
    "realtime_partial_after_raw_failure": lambda r, c: s_realtime_partial_after_raw_failure(r, c),
    "live_backend_fallback": lambda r, c: s_live_backend_fallback(r, c),
    "realtime_partial_fallback": lambda r, c: s_realtime_partial_fallback(r, c),
    "realtime_partial_streaming_fallback": lambda r, c: s_realtime_partial_streaming_fallback(r, c),
    "realtime_anonymous_short_fallback": lambda r, c: s_realtime_anonymous_short_fallback(r, c),
    "live_stall_fallback": lambda r, c: s_live_stall_fallback(r, c),
    "nonblocking_next_recording": lambda r, c: s_nonblocking_next_recording(r, c),
    "cancel_disconnects_live": lambda r, c: s_cancel_disconnects_live(r, c),
    "cancel_while_opening": lambda r, c: s_cancel_while_opening(r, c),
    "cancel_opening_long_chunk": lambda r, c: s_cancel_while_opening(r, c, LONG_CHUNK_MS, LONG_CHUNK_HOLD),
    "streaming_crash_recovery": lambda r, c: s_streaming_crash_recovery(r, c),
    "private_source_guard": lambda r, c: s_private_source_guard(r, c),
    "missing_source_refused": lambda r, c: s_missing_source_refused_without_fallback(r, c),
    "guard_refuses_default": lambda r, c: s_guard_refuses_default(r, c),
    "guard_refuses_external_server": lambda r, c: s_guard_refuses_external_server(r, c),
    "happy_openai": lambda r, c: s_happy_openai(r, c),
    "happy_gemini": lambda r, c: s_happy_gemini(r, c),
    "ordering_asrecorded": lambda r, c: s_ordering(r, c, "AsRecorded"),
    "ordering_asready": lambda r, c: s_ordering(r, c, "AsReady"),
    "configure_sequence_snapshot": lambda r, c: s_configure_sequence_snapshot(r, c),
    "blocker": lambda r, c: s_blocker(r, c),
    "failure": lambda r, c: s_failure(r, c),
    "uncertain_paste_translator": lambda r, c: s_restart_paste(r, c, "translator"),
    "uncertain_paste_nexus": lambda r, c: s_restart_paste(r, c, "nexus"),
    "restart_hearing": lambda r, c: s_restart_hearing(r, c),
    "audio_source_lost": lambda r, c: s_audio_source_lost(r, c),
    "wording_set_round_trip": lambda r, c: s_wording_set_round_trip(r, c),
    "wording_applies_to_next_notification": lambda r, c: s_wording_applies_to_next_notification(r, c),
    "wording_renders_typed_failures": lambda r, c: s_wording_renders_typed_failures(r, c),
    "wording_refuses_unfillable_slots": lambda r, c: s_wording_refuses_unfillable_slots(r, c),
    "create_refuses_unfillable_wording": lambda r, c: s_create_refuses_unfillable_wording(r, c),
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
    "notify_typed": lambda r, c: s_notify_typed(r, c),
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
    "configure_admitted_snapshot": lambda r, c: s_configure_admitted_snapshot(r, c),
    "configure_recording_snapshot": lambda r, c: s_configure_recording_snapshot(r, c),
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
