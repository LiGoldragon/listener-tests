"""Isolated rig for the Listener runtime: each scenario starts a private stack and tears it down.

Everything the rig starts, it starts with an explicit environment: loopback transcription fixtures, a private PipeWire graph with
one synthetic monitor source, and the Nexus and the Translator, started together by the pair
launcher listener-pair (`start_pair`) and ended together: when either ends the launcher stops the
other, so the rig kills one side, waits for the pair to end and starts the pair again. Every client call carries its own
XDG_RUNTIME_DIR, XDG_CONFIG_HOME and HOME, so no live Listener socket and no host audio graph is
addressed.

The driver (runtime/run.sh) sets, and this module requires:

  LISTENER_BIN_DIR    directory holding listener, listener-meta, listener-pair, listener-nexus,
                      listener-nexus-engine, listener-translator, listener-compile
  PULSE_BIN_DIR       directory holding paplay, parecord and pactl
  LISTENER_RIG_WORK   directory for run logs and receipts, one subdirectory per scenario
  LISTENER_RIG_SOCK   a fresh, short directory for sockets (a Unix socket path must stay under 108
                      bytes), one subdirectory per scenario
  LISTENER_RIG_SCENARIO  the scenario name (set by scenarios.py for each scenario process)
"""
import errno
import json
import os
import shlex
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

PLACE = "rig"

# The pair launcher's five integers: the rig's own test data, the values the Nexus's own pairing
# tests use. They are named here and nowhere else.
FRAME_DEADLINE_MILLISECONDS = 70000
FRAME_CAPACITY_BYTES = 8388608
RETRY_DELAY_MILLISECONDS = 25
TEXT_NODE_LIMIT = 1048576
TEXT_DEPTH_LIMIT = 64
# The five integers in the order the launcher reads them.
LAUNCH_INTEGERS = (FRAME_DEADLINE_MILLISECONDS, FRAME_CAPACITY_BYTES, RETRY_DELAY_MILLISECONDS,
                   TEXT_NODE_LIMIT, TEXT_DEPTH_LIMIT)
# How long a started pair may take to bind its four sockets, in seconds. The Nexus creates or opens
# its store (fsync) first, so a loaded disk stretches it; every start's duration is in the receipts.
PAIR_START_SECONDS = 90
# The four sockets of a running pair: the Nexus's two, then the Translator's two lanes.
SOCKET_NAMES = ("listener.sock", "listener-meta.sock",
                "listener-translator.sock", "listener-meta-translator.sock")
# How long the delayed translator executable sleeps before it execs the real Translator, in seconds:
# the scenario that proves a recovered Nexus holds its emissions until the Translator has bound.
TRANSLATOR_DELAY_SECONDS = 2
# The configuration file the clients read, `$XDG_CONFIG_HOME/nexus/<nexus-name>.datom`.
CLIENT_CONFIGURATION = "listener.datom"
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
SOCKS = os.path.join(SOCK, SCENARIO)  # this scenario's sockets
RT_ROOT = os.path.join(SOCKS, "xdg")  # the clients' XDG_RUNTIME_DIR
RUNTIME = os.path.join(RT_ROOT, "nexus", PLACE)  # the place runtime the clients route to
STATE = os.path.join(RUN, "state")
AUDIO = os.path.join(STATE, "audio")
PA = os.path.join(SOCKS, "pa")  # the private PipeWire runtime and Pulse compatibility socket
DESK = os.path.join(RUN, "desk")
FX = os.path.join(RUN, "fx")
KEY_FILE = os.path.join(FX, "expected-key")
WORDS = os.path.join(RUN, "words.datom")  # the words the Translator is started with
LOGS = os.path.join(RUN, "logs")
RECEIPTS = os.path.join(RUN, "receipts.jsonl")  # this scenario's own receipts
WS_CONTROL = os.path.join(FX, "ws-control.json")
WS_LOG = os.path.join(FX, "ws.jsonl")


def clean_env():
    return {
        "PATH": os.environ["PATH"],
        "HOME": os.path.join(RUN, "home"),
        "LANG": "C.UTF-8",
        "XDG_CONFIG_HOME": os.path.join(RUN, "config"),
        "XDG_RUNTIME_DIR": RT_ROOT,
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
    for name in ("listener", "listener-meta", "listener-pair", "listener-nexus", "listener-nexus-engine",
                 "listener-translator", "listener-compile"):
        if not os.path.exists(os.path.join(BIN, name)):
            missing.append("%s in LISTENER_BIN_DIR" % name)
    if missing:
        raise SystemExit("missing: " + "; ".join(missing))
    if len(os.path.join(SOCKS, "xdg", "nexus", PLACE, "listener-meta-translator.sock").encode()) > 107:
        raise SystemExit("LISTENER_RIG_SOCK is too long for Unix socket paths: " + SOCK)


def now():
    return time.time()


class Rig:
    def __init__(self, label):
        self.label = label
        self.procs = {}
        self.pair = None
        self.pair_starts = 0
        self.capacity = 64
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
        for d in (RUN, LOGS, DESK, FX, STATE, AUDIO, os.path.join(RUN, "home"),
                  os.path.join(RUN, "config", "nexus")):
            os.makedirs(d, exist_ok=True)
        os.makedirs(RT_ROOT, mode=0o700, exist_ok=True)
        os.chmod(RT_ROOT, 0o700)
        with open(os.path.join(RUN, "config", "nexus", CLIENT_CONFIGURATION), "w") as f:
            f.write("{ %s }\n" % PLACE)
        with open(KEY_FILE, "w") as f:
            f.write(KEY + "\n")
        self.set_words(words())
        with open(os.path.join(STATE, "programs.datom"), "w", encoding="utf-8") as f:
            f.write(programs())
        subprocess.run([os.path.join(BIN, "listener-compile")], cwd=STATE, env=clean_env(), check=True)
        with open(os.path.join(DESK, "desk-control.json"), "w") as f:
            json.dump({"paste": "ok", "copy": "ok"}, f)
        with open(os.path.join(FX, "notify-mode"), "w") as f:
            f.write("accept\n")
        with open(WS_CONTROL, "w") as f:
            json.dump({"mode": "normal", "transcripts": ["fixture live transcript"], "key": KEY}, f)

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
        with open(WORDS + ".new", "w", encoding="utf-8") as f:
            f.write(text + "\n")
        os.replace(WORDS + ".new", WORDS)

    def tune(self, **changed):
        """Set the translator's programs, whole, on its tuning socket; what it answers it holds."""
        place = os.open(STATE, os.O_DIRECTORY)
        try:
            with socket.socket(socket.AF_UNIX) as s:
                s.connect("/proc/self/fd/%d/tuning" % place)
                s.sendall(programs(**changed).encode())
                s.shutdown(socket.SHUT_WR)
                held = s.makefile(encoding="utf-8").read()
        finally:
            os.close(place)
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

    # The pair: one launcher, the Nexus and the Translator its children.
    def nexus_executable(self, verb, capacity, config):
        """Write the Nexus executable the launcher is given: a one-line wrapper, since the launcher
        passes it no argument and the Startup is its argument. Its environment is the Nexus's own
        (the clean environment and the interposer variables of nexus_env), so the Translator and
        the launcher never receive them."""
        if verb == "Create":
            startup = "Create.{ %d %s }" % (capacity, config)
        else:
            startup = "Open.%d" % capacity
        directory = os.path.join(RUN, "pair")
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, "nexus-%d.sh" % self.pair_starts)
        environment = dict(clean_env())
        environment.update(self.nexus_env)
        assignments = " ".join(shlex.quote("%s=%s" % item) for item in sorted(environment.items()))
        with open(path, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nexec %s -i %s %s %s\n" % (
                shlex.quote(shutil.which("env")), assignments,
                shlex.quote(os.path.join(BIN, "listener-nexus")), shlex.quote(startup)))
        os.chmod(path, 0o755)
        return path, startup

    def translator_executable(self, delay_seconds):
        """Write the Translator executable the launcher is given: a wrapper too, since the launcher
        passes it no argument and the file of its words is its argument. With a delay it sleeps first:
        the Translator binds its sockets that much later than the Nexus, and the process is named
        listener-transl* only after the exec."""
        path = os.path.join(RUN, "pair", "translator-%d.sh" % self.pair_starts)
        with open(path, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nsleep %s\nexec %s %s\n" % (
                delay_seconds or 0, shlex.quote(os.path.join(BIN, "listener-translator")), shlex.quote(WORDS)))
        os.chmod(path, 0o755)
        return path

    def pair_argv(self, nexus_executable, translator_executable):
        place = "{ %s %s %s }" % (PLACE, RUNTIME, STATE)
        return [os.path.join(BIN, "listener-pair"), place, nexus_executable,
                translator_executable] + [str(n) for n in LAUNCH_INTEGERS]

    @staticmethod
    def socket_identities():
        """Each socket file now in the runtime directory, by name: its device, inode and change time."""
        found = {}
        for name in SOCKET_NAMES:
            try:
                st = os.lstat(os.path.join(RUNTIME, name))
            except FileNotFoundError:
                continue
            found[name] = (st.st_dev, st.st_ino, st.st_ctime_ns)
        return found

    def start_pair(self, verb, capacity=64, config=None, translator_delay=None, wait=True):
        """Start the Nexus (Create or Open) and the Translator together, and wait for the four sockets.
        A socket a stopped pair left behind is not one of them: each must be bound anew by this start.
        With translator_delay (seconds) the Translator is started late, through a sleeping wrapper; the
        wait for the four sockets is the same, and the Translator is looked up only once they are bound.
        With wait=False the launcher is started and returned at once, its sockets not waited for: the
        caller watches the pair come up, or stops it first (`socket_identities` shows what is bound)."""
        left = self.socket_identities()
        self.pair_starts += 1
        self.capacity = capacity
        executable, startup = self.nexus_executable(verb, capacity, config)
        argv = self.pair_argv(executable, self.translator_executable(translator_delay))
        self.receipt(event="pair-argv", argv=argv, startup=startup)
        # As its unit does: a tuning socket a stopped translator left is removed, and a pair runs in its
        # state directory.
        if os.path.exists(os.path.join(STATE, "tuning")):
            os.unlink(os.path.join(STATE, "tuning"))
        p = self.proc("pair-%d" % self.pair_starts, argv, service_env(), cwd=STATE)
        self.pair = p
        if not wait:
            return p
        end = now() + PAIR_START_SECONDS
        while True:
            bound = self.socket_identities()
            missing = [n for n in SOCKET_NAMES if n not in bound or bound[n] == left.get(n)]
            if not missing:
                break
            if p.poll() is not None:
                raise RuntimeError("the pair ended (%s) before its sockets %s appeared; log: %s"
                                   % (p.returncode, missing, self.log_tail("pair-%d" % self.pair_starts)))
            if now() > end:
                raise RuntimeError("timeout waiting %ds for sockets %s; log: %s"
                                   % (PAIR_START_SECONDS, missing, self.log_tail("pair-%d" % self.pair_starts)))
            time.sleep(0.05)
        self.receipt(event="pair-up", pid=p.pid, verb=verb, capacity=capacity,
                     nexus=self.nexus_pid(), translator=self.translator_pid())
        return p

    def log_tail(self, name, size=800):
        try:
            return open(os.path.join(LOGS, name + ".log"), "rb").read()[-size:].decode("utf-8", "replace")
        except OSError:
            return ""

    def pair_children(self):
        """The launcher's children, by pid: {pid: comm}. A process name the kernel truncates to 15 bytes."""
        found = {}
        if self.pair is None:
            return found
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            try:
                stat = open("/proc/%s/stat" % entry).read()
                comm = stat[stat.index("(") + 1:stat.rindex(")")]
                parent = int(stat[stat.rindex(")") + 2:].split()[1])
            except (OSError, ValueError):
                continue
            if parent == self.pair.pid:
                found[int(entry)] = comm
        return found

    def child_pid(self, prefix):
        """The pid of the one pair child whose process name starts with prefix."""
        matching = [pid for pid, comm in self.pair_children().items() if comm.startswith(prefix)]
        if len(matching) != 1:
            raise RuntimeError("expected one pair child named %s*, found %r" % (prefix, self.pair_children()))
        return matching[0]

    def nexus_pid(self):
        # The wrapper execs listener-nexus, which execs listener-nexus-engine: one process, whose name
        # the kernel truncates to "listener-nexus-". Only that process is ever signalled as the Nexus.
        return self.child_pid("listener-nexus")

    def translator_pid(self):
        return self.child_pid("listener-transl")

    def wait_pair_ended(self, timeout=30):
        """Wait for the launcher to end after one of its children did; the launcher stops the other
        child before it ends, so no child outlives it. Returns its exit status."""
        p = self.pair
        try:
            rc = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.receipt(event="pair-did-not-end", children=self.pair_children())
            raise RuntimeError("the pair did not end within %ds of one side's death; children %r; log: %s"
                               % (timeout, self.pair_children(), self.log_tail("pair-%d" % self.pair_starts)))
        # The sockets the pair leaves are kept: the next start must replace them itself.
        self.receipt(event="pair-ended", rc=rc, log=self.log_tail("pair-%d" % self.pair_starts, 300))
        return rc

    def kill_side(self, side, pid, sig):
        os.kill(pid, sig)
        self.receipt(event="%s-killed" % side, pid=pid, signal=int(sig))
        return self.wait_pair_ended()

    def kill_nexus(self, sig=signal.SIGKILL):
        """Kill the Nexus, then wait for the launcher to stop the Translator and end."""
        return self.kill_side("nexus", self.nexus_pid(), sig)

    def kill_translator(self, sig=signal.SIGKILL):
        """Kill the Translator, then wait for the launcher to stop the Nexus and end."""
        return self.kill_side("translator", self.translator_pid(), sig)

    def stop_pair(self, sig=signal.SIGTERM):
        """Tell the launcher to end, which stops both children."""
        if self.pair is not None and self.pair.poll() is None:
            os.kill(self.pair.pid, sig)
            self.receipt(event="pair-told", signal=int(sig))
            return self.wait_pair_ended()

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
    def call(self, binary, datom, timeout=60, label=None):
        argv = [os.path.join(BIN, binary), datom]
        t0 = now()
        p = subprocess.run(argv, env=clean_env(), capture_output=True, text=True, timeout=timeout)
        dt = round(now() - t0, 3)
        self.receipt(event="client", binary=binary, argv=argv, rc=p.returncode, out=p.stdout.strip(),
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
        rc, configuration, error = self.call("listener-meta", "Configuration", timeout=10,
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
        if datom == "Begin" or datom.startswith("BeginCustom"):
            self.assert_private_recording()
        return self.call("listener", datom, **kw)

    def meta(self, datom, **kw):
        return self.call("listener-meta", datom, **kw)

    def stream(self, datom, outfile):
        """Long-lived ordinary stream (Subscribe, Levels); frames append to outfile."""
        f = open(outfile, "ab")
        p = subprocess.Popen([os.path.join(BIN, "listener"), datom], env=clean_env(), stdout=f,
                             stderr=subprocess.STDOUT, stdin=subprocess.PIPE)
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
        try:
            self.stop_pair()
        except Exception as error:
            self.receipt(event="pair-stop-failed", error=str(error))
            for pid in self.pair_children():
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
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
# The Translator is started with a file of words. The rig's own say, after their prefix, what
# happened and by its name, so a notification found in the notification fixture's log is matched to
# the one sentence that made it.
KEY_CAUSES = ("Untuned", "Unstarted", "Stopped", "NoKey", "FailedTool", "ProcessSignal")
UNOBSERVED = ("Unsubmitted", "Unadmitted", "Undecodable", "Unanswered")
BACKEND_CAUSES = KEY_CAUSES + (
    "AudioUnreadable", "StreamStalled", "DeadlineReached", "AddressRefused", "Network", "Service",
    "ServiceClosed", "ResponseMalformed", "RuntimeUnbuilt", "NothingHeard") + UNOBSERVED
COPY_CAUSES = ("Untuned", "Unstarted", "Stopped", "TextNotTakenWhole", "FailedTool", "ProcessSignal") + UNOBSERVED
PASTE_CAUSES = COPY_CAUSES + ("WrongArguments", "NoFocusedWindow", "FocusUnknown", "FocusMoved")
INTERRUPTION_CAUSES = ("MicrophoneLost", "Unwritable", "Gap")
DETAILED_CAUSES = ("Unstarted", "Stopped", "FailedTool", "ProcessSignal", "Network", "Service", "ServiceClosed",
                   "RuntimeUnbuilt")


def words(prefix="rig:", **sentences):
    """The words file: each title and each sentence begins with the prefix. A sentence given by its
    cause's name stands for the one made here; one given as None is left out."""
    def told(title, causes, subject):
        said = {cause: "%s %s %s%s" % (prefix, subject, cause, " {detail}" if cause in DETAILED_CAUSES else "")
                for cause in causes}
        said.update({cause: text for cause, text in sentences.items() if cause in said})
        return "{ «%s %s» ⦃ %s ⦄ }" % (prefix, title, " ".join(
            "%s.«%s»" % (cause, text) for cause, text in said.items() if text is not None))
    return "{ %s { «%s Exhausted» «%s nothing heard» } { «%s Copied» «%s copied» } %s %s %s }" % (
        told("BackendFailed", BACKEND_CAUSES, "{backend}"), prefix, prefix, prefix, prefix,
        told("NotPasted", PASTE_CAUSES, "paste"), told("NotCopied", COPY_CAUSES, "copy"),
        told("RecordingInterrupted", INTERRUPTION_CAUSES, "recording"))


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
                 start_deadline=2, desktop_deadline=5, live_shortest=0,
                 live_chunk=100, backend_timeout=20):
    protocol = ("OpenAiRealtimeTranscription.{ 24000 %d %d }" % (live_chunk, live_shortest) if live
                else "OpenAiTranscription")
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
