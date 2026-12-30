"""Isolated rig for the Listener runtime: each scenario starts a private stack and tears it down.

Everything the rig starts, it starts with an explicit environment: loopback transcription fixtures, a
private PipeWire graph with one synthetic monitor source, and the Listener's two programs, the Nexus and
the Translator, each started and ended by itself in one place: the scenario's `state` directory, where
their files and their sockets are.

The driver (runtime/run.sh) sets, and this module requires:

  LISTENER_BIN_DIR    directory holding listener, listener-nexus, listener-translator and listener-create
  PULSE_BIN_DIR       directory holding paplay, parecord and pactl
  LISTENER_RIG_WORK   directory for run logs and receipts, one subdirectory per scenario
  LISTENER_RIG_SOCK   a fresh, short directory for the sound server's socket (a Unix socket path must
                      stay under 108 bytes), one subdirectory per scenario
  LISTENER_RIG_SCENARIO  the scenario name (set by scenarios.py for each scenario process)
"""
import errno
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))


def require(name):
    value = os.environ.get(name)
    if not value:
        raise SystemExit("%s must be set; see runtime/README.md" % name)
    return value


BIN = require("LISTENER_BIN_DIR")
PULSE_BIN = require("PULSE_BIN_DIR")
WORK = require("LISTENER_RIG_WORK")
SOCK = require("LISTENER_RIG_SOCK")
SCENARIO = os.environ.get("LISTENER_RIG_SCENARIO", "scratch")

PY = sys.executable
OPUSINFO = shutil.which("opusinfo")

# The sockets of the place: the Nexus's two, then the Translator's three.
NEXUS_SOCKETS = ("nexus", "nexus-meta")
TRANSLATOR_SOCKETS = ("translator", "translator-meta", "tuning")
# How long a started program may take to bind its sockets, in seconds. The Nexus opens its store
# (fsync) first, so a loaded disk stretches it.
START_SECONDS = 90
# The kernel assigns each scenario process fresh loopback endpoints. A stale fixture
# therefore cannot pass another scenario's readiness probe.
def _loopback_port():
    candidate = socket.socket()
    candidate.bind(("127.0.0.1", 0))
    port = candidate.getsockname()[1]
    candidate.close()
    return port
OPENAI_PORT = _loopback_port()
REALTIME_PORT = _loopback_port()
# A fixture key for the loopback services only; it is not a credential.
KEY = "rig-dummy-key-not-a-credential"

RUN = os.path.join(WORK, SCENARIO)  # this scenario's files: state, audio, logs, receipts
SOCKS = os.path.join(SOCK, SCENARIO)  # this scenario's private sound server
# The place: both programs run in it, and find their files and their sockets by name.
STATE = os.path.join(RUN, "state")
AUDIO = os.path.join(STATE, "audio")
PA = os.path.join(SOCKS, "pa")  # the private PipeWire runtime and Pulse compatibility socket
DESK = os.path.join(RUN, "desk")
FX = os.path.join(RUN, "fx")
KEY_FILE = os.path.join(FX, "expected-key")
LOGS = os.path.join(RUN, "logs")
RECEIPTS = os.path.join(RUN, "receipts.jsonl")  # this scenario's own receipts
WS_CONTROL = os.path.join(FX, "ws-control.json")
WS_LOG = os.path.join(FX, "ws.jsonl")


def clean_env():
    return {
        "PATH": os.environ["PATH"],
        "HOME": os.path.join(RUN, "home"),
        "LANG": "C.UTF-8",
    }


def service_env():
    """The environment of the services that reach the desk."""
    env = clean_env()
    env["LISTENER_RIG_FX"] = FX
    env["LISTENER_RIG_DESK"] = DESK
    env["LISTENER_RIG_PYTHON"] = PY
    env["LISTENER_RIG_KEY_FILE"] = KEY_FILE
    return env


def check_tools():
    """Refuse to start a run whose tools or binaries are missing, naming each one."""
    missing = []
    if not OPUSINFO:
        missing.append("opusinfo (opus-tools) on PATH")
    for name in ("paplay", "parecord", "pactl"):
        if not os.path.exists(os.path.join(PULSE_BIN, name)):
            missing.append("%s in PULSE_BIN_DIR" % name)
    for name in ("pipewire", "pipewire-pulse", "pw-cli", "pw-dump", "wireplumber"):
        if not shutil.which(name):
            missing.append("%s on PATH" % name)
    for name in ("listener", "listener-nexus", "listener-translator", "listener-create"):
        if not os.path.exists(os.path.join(BIN, name)):
            missing.append("%s in LISTENER_BIN_DIR" % name)
    if missing:
        raise SystemExit("missing: " + "; ".join(missing))
    if len(os.path.join(PA, "xdg", "pulse", "native").encode()) > 107:
        raise SystemExit("LISTENER_RIG_SOCK is too long for Unix socket paths: " + SOCK)


def now():
    return time.time()


class Rig:
    def __init__(self, label):
        self.label = label
        self.procs = {}
        self.nexus = None
        self.translator = None
        self.pulse_pid = None
        self.nexus_env = {}
        os.makedirs(RUN, exist_ok=True)
        os.makedirs(LOGS, exist_ok=True)

    # ---------- receipts ----------
    def receipt(self, **kw):
        # The scenario is recorded as its own key; a step's label, when it has one, stays the label.
        kw["scenario"] = self.label
        kw["t"] = round(now(), 3)
        with open(RECEIPTS, "a") as f:
            f.write(json.dumps(kw, sort_keys=True) + "\n")

    # ---------- setup ----------
    def prepare(self):
        # A fresh run: nothing from an earlier run of this scenario survives.
        shutil.rmtree(RUN, ignore_errors=True)
        shutil.rmtree(SOCKS, ignore_errors=True)
        for d in (RUN, LOGS, DESK, FX, STATE, AUDIO, SOCKS, os.path.join(RUN, "home")):
            os.makedirs(d, exist_ok=True)
        os.chmod(STATE, 0o700)
        with open(KEY_FILE, "w") as f:
            f.write(KEY + "\n")
        self.set_words(words())
        with open(os.path.join(DESK, "desk-control.json"), "w") as f:
            json.dump({"paste": "ok", "copy": "ok"}, f)
        with open(os.path.join(FX, "notify-mode"), "w") as f:
            f.write("accept\n")
        with open(WS_CONTROL, "w") as f:
            json.dump({"mode": "normal", "transcripts": ["fixture live transcript"], "key": KEY}, f)

    def create(self, configuration):
        """The store, before the first start."""
        with open(os.path.join(STATE, "configuration.datom"), "w", encoding="utf-8") as f:
            f.write(configuration)
        subprocess.run([os.path.join(BIN, "listener-create")], cwd=STATE, env=clean_env(), check=True)

    def start_http(self):
        self.proc("http", [PY, "-I", os.path.join(HERE, "http_fixture.py"), str(OPENAI_PORT), FX], service_env())
        for _ in range(100):
            try:
                urllib.request.urlopen("http://127.0.0.1:%d/__control/log" % OPENAI_PORT, timeout=1).read()
                return True
            except Exception:
                time.sleep(0.1)
        raise RuntimeError("http fixture did not come up")

    def start_realtime(self):
        self.proc("realtime", [PY, "-I", os.path.join(HERE, "ws_fixture.py"),
                                str(REALTIME_PORT), WS_CONTROL, WS_LOG], service_env())
        self.wait_file_contains(WS_LOG, '"event": "listening"', 10)

    def set_realtime_plan(self, mode="normal", transcripts=None, **options):
        temporary = WS_CONTROL + ".new"
        with open(temporary, "w") as f:
            plan = {"mode": mode, "transcripts": transcripts or ["fixture live transcript"],
                    "key": KEY, "plan_id": str(time.time_ns())}
            plan.update(options)
            json.dump(plan, f)
        os.replace(temporary, WS_CONTROL)
        self.receipt(event="realtime-plan", mode=mode, transcripts=transcripts or [])

    def realtime_log(self):
        if not os.path.exists(WS_LOG):
            return []
        return [json.loads(x) for x in open(WS_LOG).read().splitlines() if x.strip()]

    def start_pulse(self):
        env = dict(os.environ)
        env["PULSE_BIN_DIR"] = PULSE_BIN
        out = subprocess.run([PY, "-I", os.path.join(HERE, "audio_source.py"), "start", PA, "--sink", "fixture"],
                             capture_output=True, text=True, env=env, timeout=120)
        self.receipt(event="pulse-start", rc=out.returncode, out=out.stdout, err=out.stderr[-800:])
        if out.returncode:
            raise RuntimeError("pulse start failed: " + out.stderr[-800:])
        info = json.loads(out.stdout.strip().splitlines()[-1])
        self.pulse_pid = info["pid"]
        return info

    def set_desk(self, paste=None, copy=None, fork=None):
        """Plan the desk programs: paste and copy are ok, fail or gate; fork=True makes a gated program
        start a grandchild of its own process group (desk_sink.py)."""
        path = os.path.join(DESK, "desk-control.json")
        cur = json.load(open(path))
        if paste:
            cur["paste"] = paste
        if copy:
            cur["copy"] = copy
        if fork is not None:
            cur["fork"] = bool(fork)
        with open(path, "w") as f:
            json.dump(cur, f)
        for kind in ("paste", "copy"):
            fifo = os.path.join(DESK, "gate-" + kind)
            if not os.path.exists(fifo):
                os.mkfifo(fifo)

    def set_words(self, text):
        """Replace the words file, which the Translator reads at its start and for every notice."""
        path = os.path.join(STATE, "words.datom")
        with open(path + ".new", "w", encoding="utf-8") as f:
            f.write(text + "\n")
        os.replace(path + ".new", path)

    def tune(self, **changed):
        """Set the translator's programs, whole, on its tuning socket; what it answers it holds."""
        _, held, _ = self.call("tuning", programs(**changed))
        self.receipt(event="tuned", asked=programs(**changed), held=held)
        return held

    def set_notify(self, mode):
        with open(os.path.join(FX, "notify-mode"), "w") as f:
            f.write(mode + "\n")

    def http_control(self, operation, payload):
        body = json.dumps(payload).encode()
        req = urllib.request.Request("http://127.0.0.1:%d/__control/%s" % (OPENAI_PORT, operation), data=body,
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as reply:
            return reply.read().decode()

    def set_http_plan(self, openai=None):
        r = self.http_control("plan", {"openai": openai or []})
        self.receipt(event="http-plan", openai=openai or [], reply=r)
        return r

    def release_http(self, gate):
        self.receipt(event="http-release", gate=gate, reply=self.http_control("release", {"gate": gate}))

    def http_log(self):
        try:
            return json.loads(urllib.request.urlopen("http://127.0.0.1:%d/__control/log" % OPENAI_PORT,
                                                     timeout=5).read().decode())
        except Exception:
            return []

    def release_gate(self, kind, timeout=15):
        """Open the gate of one blocked desk program: a write to its FIFO, which must find a reader.

        A non-blocking open succeeds only when a program is blocked reading the gate, so a gate
        with no blocked program is refused after the timeout instead of hanging the run."""
        fifo = os.path.join(DESK, "gate-" + kind)
        end = now() + timeout
        while True:
            try:
                fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
                break
            except OSError as error:
                if error.errno != errno.ENXIO or now() > end:
                    self.receipt(event="gate-release", kind=kind, rc=1)
                    raise RuntimeError("no program is blocked at the %s gate" % kind)
                time.sleep(0.05)
        try:
            os.write(fd, b"g")
        finally:
            os.close(fd)
        self.receipt(event="gate-release", kind=kind, rc=0)
        return 0

    def release_all_gates(self):
        """Teardown: let any desk program still blocked at a gate exit, so none outlives its run."""
        for kind in ("paste", "copy"):
            fifo = os.path.join(DESK, "gate-" + kind)
            if not os.path.exists(fifo):
                continue
            try:
                fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
            except OSError as error:
                if error.errno == errno.ENXIO:  # no program is blocked on this gate
                    continue
                raise
            try:
                os.write(fd, b"g")
            finally:
                os.close(fd)

    def desk_log(self):
        path = os.path.join(DESK, "desk.jsonl")
        if not os.path.exists(path):
            return []
        return [json.loads(x) for x in open(path).read().splitlines() if x.strip()]

    def notify_log(self):
        path = os.path.join(FX, "notify.jsonl")
        if not os.path.exists(path):
            return []
        return [json.loads(x) for x in open(path).read().splitlines() if x.strip()]

    def wait_file_contains(self, path, needle, timeout):
        end = now() + timeout
        while now() < end:
            if os.path.exists(path) and needle in open(path).read():
                return True
            time.sleep(0.1)
        raise RuntimeError("timeout waiting for %s in %s" % (needle, path))

    # ---------- processes ----------
    def proc(self, name, argv, env, log=None, cwd=None):
        logfile = open(os.path.join(LOGS, "%s.log" % name), "ab") if log is None else log
        p = subprocess.Popen(argv, env=env, stdout=logfile, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, start_new_session=True, cwd=cwd)
        self.procs[name] = p
        self.receipt(event="spawn", name=name, pid=p.pid, argv=argv)
        return p

    def start_program(self, side, sockets, env):
        """Start one program in the place, as its unit does: the sockets it left are removed before."""
        for name in sockets:
            if os.path.lexists(os.path.join(STATE, name)):
                os.unlink(os.path.join(STATE, name))
        p = self.proc(side, [os.path.join(BIN, "listener-" + side)], env, cwd=STATE)
        end = now() + START_SECONDS
        while True:
            missing = [n for n in sockets if not os.path.exists(os.path.join(STATE, n))]
            if not missing:
                return p
            if p.poll() is not None or now() > end:
                raise RuntimeError("the %s did not bind %s; exit %s; log: %s"
                                   % (side, missing, p.returncode, self.log_tail(side)))
            time.sleep(0.05)

    def start_translator(self):
        self.translator = self.start_program("translator", TRANSLATOR_SOCKETS, service_env())

    def start_nexus(self):
        self.nexus = self.start_program("nexus", NEXUS_SOCKETS, dict(clean_env(), **self.nexus_env))

    def end(self, side, sig):
        """End one of the two programs the rig started, by its own process alone."""
        p = getattr(self, side)
        p.send_signal(sig)
        rc = p.wait(timeout=30)
        self.receipt(event="ended", side=side, pid=p.pid, signal=int(sig), rc=rc)

    def kill_nexus(self, sig=signal.SIGKILL):
        self.end("nexus", sig)

    def kill_translator(self, sig=signal.SIGKILL):
        self.end("translator", sig)

    def log_tail(self, name, size=800):
        try:
            return open(os.path.join(LOGS, name + ".log"), "rb").read()[-size:].decode("utf-8", "replace")
        except OSError:
            return ""

    @staticmethod
    def wait_for(holds, timeout=10):
        end = now() + timeout
        while not holds() and now() < end:
            time.sleep(0.05)

    def wait_path(self, path, timeout):
        end = now() + timeout
        while now() < end:
            if os.path.exists(path):
                return True
            time.sleep(0.05)
        raise RuntimeError("timeout waiting for " + path)

    # ---------- clients ----------
    def call(self, lane, datom, timeout=60, label=None):
        """Say one datom on a socket of the Translator, from the place."""
        argv = [os.path.join(BIN, "listener"), lane, datom]
        t0 = now()
        p = subprocess.run(argv, cwd=STATE, env=clean_env(), capture_output=True, text=True, timeout=timeout)
        dt = round(now() - t0, 3)
        self.receipt(event="client", argv=argv, rc=p.returncode, out=p.stdout.strip(),
                     err=p.stderr.strip()[-600:], seconds=dt, label=label)
        return p.returncode, p.stdout.strip(), p.stderr.strip()

    def assert_private_recording(self):
        """Fail closed before a request can ask the Nexus to open a source."""
        import audio_source
        info = audio_source.meta(PA)
        expected_socket = audio_source.paths(PA)["sock"]
        sources_result = audio_source.run_client(PA, "pactl", "list", "short", "sources",
                                                  capture_output=True, text=True, timeout=10)
        sources = [line for line in sources_result.stdout.splitlines() if line.strip()]
        rc, configuration, error = self.meta("Configuration", timeout=10,
                                              label="private-recording-preflight")
        unsafe = []
        if rc != 0:
            unsafe.append("configuration unreadable: " + error[-200:])
        checked = subprocess.run([require("PRIVATE_CAPTURE_CHECK"), "unix:" + expected_socket],
                                 input=configuration, capture_output=True, text=True, timeout=10)
        if checked.returncode != 0:
            unsafe.append(checked.stderr.strip() or "configuration proof failed")
        source_names = [row.split()[1] for row in sources if len(row.split()) >= 2]
        if sources_result.returncode != 0 or source_names != ["fixture.monitor"]:
            unsafe.append("private graph is not exactly fixture.monitor: %r" % sources)
        inventory = audio_source.graph_inventory(PA)
        if inventory["devices"]:
            unsafe.append("private graph contains hardware-capable Device objects: %r" % inventory)
        endpoints = [name for name, role in inventory["nodes"]
                     if role.startswith(("Audio/Source", "Audio/Sink"))]
        if endpoints != ["fixture"]:
            unsafe.append("unexpected private audio endpoints: %r" % endpoints)
        allowed = {"Dummy-Driver", "Freewheel-Driver", "fixture", "listener-test-loopback-playback"}
        if set(info.get("nodes_after", [])) - allowed:
            unsafe.append("unexpected graph nodes: %r" % info.get("nodes_after"))
        for name, pid in audio_source._pids(PA).items():
            if not audio_source._alive(pid):
                unsafe.append("private %s process is not alive" % name)
        if unsafe:
            self.receipt(event="private-recording-refused", reasons=unsafe,
                         configuration=configuration, expected_socket=expected_socket, sources=sources)
            raise RuntimeError("refusing recording outside proven private PipeWire graph: " + "; ".join(unsafe))
        self.receipt(event="private-recording-proved", socket=expected_socket,
                     source="fixture.monitor", sources=sources, nodes=info.get("nodes_after"))

    def listener(self, datom, **kw):
        if datom == "Begin":
            self.assert_private_recording()
        return self.call("translator", datom, **kw)

    def meta(self, datom, **kw):
        return self.call("translator-meta", datom, **kw)

    def stream(self, datom, outfile, lane="translator"):
        """A call left to run (Subscribe, Levels, Retranscribe); its answers append to outfile."""
        f = open(outfile, "ab")
        p = subprocess.Popen([os.path.join(BIN, "listener"), lane, datom], cwd=STATE, env=clean_env(),
                             stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        self.procs["%s-%s" % (datom.lower(), os.path.basename(outfile))] = p
        self.receipt(event="stream-open", datom=datom, pid=p.pid, out=outfile)
        return p

    def subscribe(self, outfile):
        """Long-lived ordinary Subscribe; frames append to outfile."""
        p = self.stream("Subscribe", outfile)
        self.receipt(event="subscribe-open", pid=p.pid, out=outfile)
        return p

    # ---------- teardown ----------
    def kill_grandchildren(self):
        """Teardown: end any grandchild a desk program started that its process group's end did not."""
        for entry in self.desk_log():
            if entry.get("event") != "grandchild":
                continue
            try:
                command = open("/proc/%d/cmdline" % entry["pid"], "rb").read()
            except OSError:
                continue
            if b"time.sleep" in command:
                try:
                    os.kill(entry["pid"], signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def teardown(self):
        self.release_all_gates()
        self.kill_grandchildren()
        for name, p in list(self.procs.items()):
            if p.poll() is None:
                try:
                    p.kill()
                    p.wait(timeout=10)
                except Exception:
                    pass
        if self.pulse_pid:
            subprocess.run([PY, "-I", os.path.join(HERE, "audio_source.py"), "stop", PA], capture_output=True,
                           text=True, env=dict(os.environ, PULSE_BIN_DIR=PULSE_BIN), timeout=60)
        self.receipt(event="teardown")
        shutil.rmtree(SOCKS, ignore_errors=True)


# ---------- the rig's own words ----------
#
# The Translator reads a file of words in the place. The rig's own say, after their prefix, what
# happened and by its name, so a notification found in the notification fixture's log is matched to
# the one sentence that made it.
KEY_CAUSES = ("Untuned", "Unstarted", "Stopped", "NoKey", "FailedTool", "ProcessSignal")
UNOBSERVED = ("Unsubmitted", "Unadmitted", "Undecodable", "Unanswered")
BACKEND_CAUSES = KEY_CAUSES + (
    "AudioUnreadable", "StreamStalled", "DeadlineReached", "AddressRefused", "Network", "Service",
    "ServiceClosed", "ResponseMalformed", "RuntimeUnbuilt", "NothingHeard") + UNOBSERVED
CALL_CAUSES = ("Untuned", "Unstarted", "Stopped", "TextNotTakenWhole", "FailedTool", "ProcessSignal") + UNOBSERVED
INTERRUPTION_CAUSES = ("MicrophoneLost", "Unwritable", "Gap")
NOT_BEGUN_CAUSES = ("NoBackend", "UnknownBackend", "NoMicrophone", "StartDeadline", "Unwritable")


def parts():
    """Whether the Listener under test is 5.3 or later: long sound in parts, and what waits is bounded."""
    return os.environ.get("LISTENER_RIG_PARTS") == "1"


def told_more():
    """Whether it is 5.3.3 or later: a recording that a stop of the Nexus cut is told, and a refused Begin."""
    return os.environ.get("LISTENER_RIG_TOLD") == "1"


DETAILED_CAUSES = ("Unstarted", "Stopped", "FailedTool", "ProcessSignal", "Network", "Service", "ServiceClosed",
                   "RuntimeUnbuilt", "UnknownBackend", "StartDeadline")


def words(prefix="rig:", **sentences):
    """The words file: each title and each sentence begins with the prefix. A sentence given by its
    cause's name stands for the one made here; one given as None is left out."""
    def told(title, causes, subject):
        said = {cause: "%s %s %s%s" % (prefix, subject, cause, " {detail}" if cause in DETAILED_CAUSES else "")
                for cause in causes}
        said.update({cause: text for cause, text in sentences.items() if cause in said})
        return "{ «%s %s» ⦃ %s ⦄ }" % (prefix, title, " ".join(
            "%s.«%s»" % (cause, text) for cause, text in said.items() if text is not None))
    base = "%s { «%s Copied» «%s copied» } %s %s %s" % (
        told("BackendFailed", BACKEND_CAUSES, "{backend}"), prefix, prefix,
        told("NotPasted", CALL_CAUSES, "paste"), told("NotCopied", CALL_CAUSES, "copy"),
        told("RecordingInterrupted", INTERRUPTION_CAUSES + (("DiskSlow",) if parts() else ())
             + (("ListenerStopped",) if told_more() else ()), "recording"))
    if parts():
        base += " { «%s SoundWaiting» «%s sound waiting» }" % (prefix, prefix)
    if os.environ.get("LISTENER_RIG_CONTINUITY") == "1":
        base += (" { «%s RecordingLong» «%s recording long {seconds}» }"
                 " { «%s AlreadyRecording» «%s already recording» }") % ((prefix,) * 4)
    if told_more():
        base += " " + told("NotBegun", NOT_BEGUN_CAUSES, "not begun")
    if os.environ.get("LISTENER_RIG_AUDIT") == "1":
        base += " " + told("Suspect", ("EmptyPiece", "RepeatedPhrase"), "transcript") + " { 6 12 }"
        base += " { «%s Listener did not start» «{store} is truncated. Restore a complete backup.» } 5" % prefix
    return "{ " + base + " }"


def programs(**changed):
    """The programs the translator calls: the rig's own, or for a name given here a path, a list of a path
    and its words, or None."""
    def tuned(name):
        program = changed.get(name.replace("read-key", "key"), os.path.join(HERE, "bin", name))
        if program is None:
            return "None"
        path, *said = [program] if isinstance(program, str) else program
        return "Some.{ %s [ %s ] }" % (path, " ".join("«%s»" % w if " " in w else w for w in said))
    return "{ %s }" % " ".join(tuned(name) for name in ("paste", "copy", "notify", "read-key"))


def config_datom(audio_dir=AUDIO, openai_backend=True, extra_backends=(), order=None,
                 delivery="Pasted", retranscription_delivery="Copied", sequence="AsRecorded",
                 audio_kept="Forever", text_kept="Forever",
                 live=False, stall=5,
                 start_deadline=2, desktop_deadline=5, backend_timeout=20):
    protocol = "OpenAiRealtimeTranscription.{ 24000 100 }" if live else "OpenAiTranscription"
    address = ("ws://127.0.0.1:%d/v1/realtime?intent=transcription" % REALTIME_PORT if live
               else "http://127.0.0.1:%d" % OPENAI_PORT)
    default_backend = ("{ fixture %s %s fixture-model fixture-key en "
                       "«Transcribe all words exactly as heard.» %d }" % (protocol, address, backend_timeout))
    backends = [default_backend] + list(extra_backends)
    order_list = order if order is not None else ["fixture"]
    source = "SourceName.fixture.monitor"
    server = "AudioServerAddress.unix:%s" % os.path.join(PA, "xdg", "pulse", "native")
    return (
        "{ [ %s ] [ %s ] %s %s %s %s %s [ Listener ] 32 %s 50 "
        "%s %d %d %d "
        "{ %s Listener 48000 Mono 3840 15360 8 TwentyMilliseconds Voice Variable 5 Voice Automatic "
        "Disabled Disabled 0 2 SyncEachPage Interrupt 50 } }"
    ) % (" ".join(backends), " ".join(order_list), delivery, retranscription_delivery, sequence,
         audio_kept, text_kept,
         source, audio_dir, stall, start_deadline, desktop_deadline, server)


def make_wav(name, ids):
    """Synthesize the tone utterances for ids (one utterance per id) under the run directory."""
    path = os.path.join(RUN, name)
    subprocess.run([PY, "-I", os.path.join(HERE, "fixture_audio.py"), "gen", path, "--ids",
                    ",".join(map(str, ids))], check=True, capture_output=True, text=True)
    return path
