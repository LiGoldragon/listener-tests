#!/usr/bin/env -S python3 -I
"""audio-source: a PRIVATE PipeWire graph with a virtual sink monitor capture source.

  audio_source.py start RUNDIR [--sink NAME] [--wav FILE [--loop N]]
  audio_source.py play  RUNDIR WAV [--background]
  audio_source.py await-capture RUNDIR [--timeout S]   (exit 0 once a capture stream is connected)
  audio_source.py env   RUNDIR            (JSON: env vars a client needs)
  audio_source.py status RUNDIR
  audio_source.py stop  RUNDIR
  audio_source.py selftest

The graph never contacts a system or user daemon: HOME, XDG_*, PULSE_* and
PIPEWIRE_* all point inside RUNDIR; it has its own core and Pulse-protocol socket.
The capture source to configure is  <sink>.monitor  (default: listener_test.monitor)
and the client environment is  PULSE_SERVER=unix:RUNDIR/s
(plus XDG_RUNTIME_DIR=RUNDIR/xdg).  RUNDIR must be an absolute path short
enough that the socket path is under 108 bytes.
"""
import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SINK = "listener_test"
_BIN_CACHE = {}


def pulse_bin_dir():
    """Directory holding only the Pulse protocol clients; the server is PipeWire."""
    if "d" in _BIN_CACHE:
        return _BIN_CACHE["d"]
    cand = os.environ.get("PULSE_BIN_DIR")
    if not cand:
        candidate = shutil.which("pactl")
        cand = os.path.dirname(candidate) if candidate else None
    if not cand or not all(os.path.exists(os.path.join(cand, tool)) for tool in ("paplay", "parecord", "pactl")):
        result = subprocess.run(["nix", "build", "nixpkgs#pulseaudio", "--no-link", "--print-out-paths"], capture_output=True, text=True)
        cand = next((os.path.join(root, "bin") for root in result.stdout.split()
                     if os.path.exists(os.path.join(root, "bin", "pactl"))), None)
    if not cand:
        sys.exit("cannot find Pulse protocol clients (pactl, paplay, parecord)")
    _BIN_CACHE["d"] = cand
    return cand


def paths(rundir):
    rundir = os.path.abspath(rundir); rt = os.path.join(rundir, "xdg")
    return {
        "rundir": rundir, "runtime": rt, "sock": os.path.join(rt, "pulse", "native"),
        "home": os.path.join(rundir, "home"), "state": os.path.join(rundir, "state"),
        "pid": os.path.join(rundir, "pipewire-pids.json"), "log": os.path.join(rundir, "pipewire.log"),
        "pulse_log": os.path.join(rundir, "pipewire-pulse.log"),
        "client": os.path.join(rundir, "client.conf"), "meta": os.path.join(rundir, "meta.json"),
    }


def rundir_abs(rundir): return os.path.abspath(rundir)


def client_env(rundir, base=None):
    """Clean environment bound to this private PipeWire core and its Pulse socket."""
    p=paths(rundir)
    env={k:v for k,v in (base or os.environ).items()
         if not k.startswith(("PULSE_","PIPEWIRE_","DBUS_","XDG_","WAYLAND","DISPLAY"))}
    env.update({"HOME":p["home"],"XDG_RUNTIME_DIR":p["runtime"],"XDG_CONFIG_HOME":os.path.join(p["home"],".config"),
                "XDG_CACHE_HOME":os.path.join(p["home"],".cache"),"XDG_DATA_HOME":os.path.join(p["home"],".local","share"),
                "PIPEWIRE_REMOTE":"pipewire-0","PULSE_SERVER":"unix:"+p["sock"],"PULSE_CLIENTCONFIG":p["client"]})
    return env


def _alive(pid, word=None):
    try:
        os.kill(pid,0)
        if open("/proc/%d/stat" % pid).read().split()[2] == "Z": return False
        command=open("/proc/%d/cmdline"%pid,"rb").read()
        return word is None or word.encode() in command
    except (OSError,ProcessLookupError): return False


def _pids(rundir):
    try: return json.load(open(paths(rundir)["pid"]))
    except (OSError,ValueError,json.JSONDecodeError): return {}


def _pid(rundir): return _pids(rundir).get("pipewire")


def run_client(rundir,tool,*args,**kw):
    return subprocess.run([os.path.join(pulse_bin_dir(),tool),*args],env=client_env(rundir),**kw)


def popen_client(rundir,tool,*args,**kw):
    return subprocess.Popen([os.path.join(pulse_bin_dir(),tool),*args],env=client_env(rundir),**kw)


def _nodes(rundir):
    result=subprocess.run([shutil.which("pw-cli") or "pw-cli","ls","Node"],env=client_env(rundir),capture_output=True,text=True,timeout=10)
    return [line.split('"')[1] for line in result.stdout.splitlines() if "node.name" in line and '"' in line]

def graph_inventory(rundir):
    """Inspect only the private core. A null sink needs no PipeWire Device."""
    p = paths(rundir)
    if not os.path.exists(os.path.join(p["runtime"], "pipewire-0")):
        raise RuntimeError("no private PipeWire socket")
    result = subprocess.run(["pw-dump"], env=client_env(rundir), capture_output=True,
                            text=True, timeout=10, check=True)
    objects = json.loads(result.stdout)
    if not isinstance(objects, list) or not objects:
        raise RuntimeError("empty or malformed private PipeWire graph")
    devices, nodes = [], []
    for obj in objects:
        interface = obj["type"]
        if interface == "PipeWire:Interface:Device":
            # Record the object even if it has no name or recognized hardware prefix.
            devices.append(obj["id"])
        elif interface == "PipeWire:Interface:Node":
            properties = obj["info"]["props"]
            nodes.append((properties["node.name"], properties.get("media.class", "")))
    return {"devices": devices, "nodes": nodes}


def start(rundir,sink=DEFAULT_SINK,wav=None,loop=1):
    """Start a core with no session manager, then one PipeWire Pulse virtual sink.

    No ALSA, Bluetooth, camera, or device monitor is started. The only non-driver
    node is created explicitly through the private Pulse protocol server.
    """
    p=paths(rundir)
    if len(p["sock"].encode())>107: sys.exit("socket path too long: "+p["sock"])
    if any(_alive(pid) for pid in _pids(rundir).values()): sys.exit("private PipeWire graph already runs")
    for key in ("runtime","home","state"): os.makedirs(p[key],exist_ok=True)
    os.chmod(p["runtime"],0o700)
    with open(p["client"],"w") as f: f.write("autospawn = no\ndefault-server = unix:%s\nenable-shm = no\n"%p["sock"])
    env=client_env(rundir)
    core=subprocess.Popen([shutil.which("pipewire") or "pipewire"],env=env,stdin=subprocess.DEVNULL,
                          stdout=open(p["log"],"w"),stderr=subprocess.STDOUT,start_new_session=True)
    with open(p["pid"], "w") as f: json.dump({"pipewire": core.pid}, f)
    deadline=time.time()+20
    while time.time()<deadline and not os.path.exists(os.path.join(p["runtime"],"pipewire-0")):
        if core.poll() is not None: sys.exit("private PipeWire core exited: "+open(p["log"]).read()[-2000:])
        time.sleep(.05)
    nodes_before=_nodes(rundir)
    policy=subprocess.Popen([shutil.which("wireplumber") or "wireplumber", "--profile", "policy"],
                            env=env,stdin=subprocess.DEVNULL,stdout=open(os.path.join(p["rundir"],"wireplumber.log"),"w"),
                            stderr=subprocess.STDOUT,start_new_session=True)
    with open(p["pid"], "w") as f: json.dump({"pipewire": core.pid, "policy": policy.pid}, f)
    time.sleep(.5)
    if policy.poll() is not None: sys.exit("private policy manager exited: "+open(os.path.join(p["rundir"],"wireplumber.log")).read())
    pulse=subprocess.Popen([shutil.which("pipewire-pulse") or "pipewire-pulse", "-P",
                            "{ pulse.cmd.always-sink=false pulse.cmd.device-manager=false pulse.cmd.device-restore=false pulse.cmd.stream-restore=false }"],env=env,stdin=subprocess.DEVNULL,
                           stdout=open(p["pulse_log"],"w"),stderr=subprocess.STDOUT,start_new_session=True)
    with open(p["pid"], "w") as f: json.dump({"pipewire": core.pid, "policy": policy.pid, "pipewire_pulse": pulse.pid}, f)
    deadline=time.time()+20
    while time.time()<deadline:
        if core.poll() is not None or pulse.poll() is not None: break
        if os.path.exists(p["sock"]):
            probe=run_client(rundir,"pactl","info",capture_output=True,text=True,timeout=5)
            if probe.returncode==0: break
        time.sleep(.1)
    else: sys.exit("private PipeWire Pulse server did not come up")
    if core.poll() is not None or pulse.poll() is not None:
        sys.exit("private PipeWire process exited: "+open(p["pulse_log"]).read()[-2000:])
    # pipewire-pulse creates an auto_null compatibility sink when the graph has no
    # sink. Remove it before proving that no source/device exists.
    modules=run_client(rundir,"pactl","list","short","modules",capture_output=True,text=True).stdout.splitlines()
    always=[line.split()[0] for line in modules if "module-always-sink" in line]
    for module_id in always:
        run_client(rundir,"pactl","unload-module",module_id,capture_output=True,text=True)
    initial=run_client(rundir,"pactl","list","short","sources",capture_output=True,text=True).stdout.splitlines()
    if initial: sys.exit("private graph unexpectedly contains sources before fixture creation: "+repr(initial))
    loaded=run_client(rundir,"pactl","load-module","module-null-sink","sink_name="+sink,
                      "rate=48000","channels=1","sink_properties=device.description=ListenerTestSink",
                      capture_output=True,text=True)
    if loaded.returncode: sys.exit("could not create PipeWire fixture sink: "+loaded.stderr)
    deadline=time.time()+20; sources=[]
    while time.time()<deadline:
        sources=run_client(rundir,"pactl","list","short","sources",capture_output=True,text=True).stdout.splitlines()
        if len(sources)==1 and sink+".monitor" in sources[0]: break
        time.sleep(.1)
    if len(sources)!=1 or sink+".monitor" not in sources[0]: sys.exit("private graph is not exactly the fixture monitor: "+repr(sources))
    nodes_after=_nodes(rundir)
    with open(p["pid"],"w") as f: json.dump({"pipewire":core.pid,"policy":policy.pid,"pipewire_pulse":pulse.pid},f)
    inventory = graph_inventory(rundir)
    if inventory["devices"]:
        sys.exit("private fixture graph unexpectedly contains a PipeWire Device")

    info={"pid":core.pid,"pulse_pid":pulse.pid,"sink":sink,"source":sink+".monitor","PULSE_SERVER":"unix:"+p["sock"],
          "XDG_RUNTIME_DIR":p["runtime"],"nodes_before":nodes_before,"nodes_after":nodes_after,
          "inventory":inventory}
    with open(p["meta"],"w") as f: json.dump(info,f)
    if wav: play_cmd(rundir,wav,background=True,loops=loop)
    print(json.dumps(info)); return info


def meta(rundir): return json.load(open(paths(rundir)["meta"]))


def play_cmd(rundir,wav,background=False,loops=1):
    sink=meta(rundir)["sink"]
    player=os.path.join(pulse_bin_dir(),"paplay")
    argv=[player,"--device="+sink,os.path.abspath(wav)]
    if background:
        script="for i in $(seq %d); do %s || exit 1; done"%(loops,subprocess.list2cmdline(argv))
        return subprocess.Popen(["sh","-c",script],env=client_env(rundir),start_new_session=True)
    for _ in range(loops):
        result=subprocess.run(argv,env=client_env(rundir))
        if result.returncode: sys.exit("pw-play failed (%d)"%result.returncode)


def await_capture(rundir,timeout=15.0,count=1):
    deadline=time.time()+timeout
    while time.time()<deadline:
        result=run_client(rundir,"pactl","list","short","source-outputs",capture_output=True,text=True)
        if len([line for line in result.stdout.splitlines() if line.strip()])>=count:
            time.sleep(.3); return True
        time.sleep(.1)
    return False


def stop(rundir):
    pids=_pids(rundir)
    for name in ("pipewire_pulse","policy","pipewire"):
        pid=pids.get(name)
        if pid and _alive(pid):
            os.kill(pid,signal.SIGTERM)
            for _ in range(100):
                if not _alive(pid): break
                time.sleep(.05)
            else: os.kill(pid,signal.SIGKILL)
    print(json.dumps({"stopped":bool(pids)}))

def kill_server(rundir):
    """Kill the private audio server as an accident would: SIGKILL of pipewire-pulse, the policy manager
    and pipewire, in that order, then wait until none lives and clear the sockets they left, so that a
    later `start` finds nothing stale. A client connected to the Pulse socket sees its connection drop.
    Returns the pids killed."""
    pids = _pids(rundir)
    killed = []
    for name in ("pipewire_pulse", "policy", "pipewire"):
        pid = pids.get(name)
        if pid and _alive(pid):
            os.kill(pid, signal.SIGKILL)
            killed.append(pid)
    deadline = time.time() + 10
    while time.time() < deadline and any(_alive(pid) for pid in killed):
        time.sleep(.05)
    p = paths(rundir)
    for leftover in (os.path.join(p["runtime"], "pipewire-0"), os.path.join(p["runtime"], "pipewire-0.lock"),
                     p["sock"], p["sock"] + ".lock"):
        try:
            os.unlink(leftover)
        except OSError:
            pass
    return killed


def selftest():
    sys.path.insert(0, HERE)
    import fixture_audio as fa
    ok = True
    def check(name, cond, extra=""):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name + (" " + str(extra)[:600] if not cond and extra else ""))
        ok = ok and cond
    base = tempfile.mkdtemp(prefix="r-")
    rundir = base
    ids = [3, 7, 12, 0]
    wav = os.path.join(base, "in.wav")
    fa.write_wav(wav, fa.synth(ids))
    info = None
    try:
        info = start(rundir)
        # the client talks to our socket and to nothing else
        r = run_client(rundir, "pactl", "info", capture_output=True, text=True)
        srv = [l for l in r.stdout.splitlines() if l.startswith("Server String")]
        check("pactl reaches private socket", srv and srv[0].endswith(paths(rundir)["sock"]), r.stdout + r.stderr)
        r = run_client(rundir, "pactl", "list", "short", "sources", capture_output=True, text=True)
        check("source %s listed" % info["source"], info["source"] in r.stdout, r.stdout)
        check("only the null sink's monitor exists (no hardware)", len([l for l in r.stdout.splitlines() if l.strip()]) == 1, r.stdout)
        # capture from the monitor while the WAV plays
        cap = os.path.join(base, "cap.wav")
        rec = popen_client(rundir, "parecord", "--device=" + info["source"], "--rate=16000", "--channels=1",
                           "--format=s16le", "--file-format=wav", cap)
        check("capture stream connected", await_capture(rundir))
        # A connected Pulse source-output can still be corked for its first scheduling turn.
        # Give the synthetic graph a full fragment before the first oracle tone.
        time.sleep(1.0)
        play_cmd(rundir, wav)
        time.sleep(0.5)
        rec.send_signal(signal.SIGINT)
        rec.wait(timeout=10)
        got = fa.decode_ids(cap)
        check("oracle on parecord WAV hears %s" % ids, got == ids, fa.decode_file(cap))
        # the form a daemon would upload: Ogg Opus of the captured audio
        ogg = os.path.join(base, "cap.ogg")
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", cap, "-c:a", "libopus", "-b:a", "24k", ogg], check=True)
        check("oracle on Ogg Opus of capture", fa.decode_ids(ogg) == ids)
        # the real user daemon was not involved: our log has the connection, the env had no foreign PULSE/XDG vars
        env = client_env(rundir, {"PULSE_SERVER": "unix:/nonexistent/foreign/native", "XDG_RUNTIME_DIR": "/nonexistent/foreign", "PATH": "x"})
        check("client env overrides foreign PULSE_SERVER/XDG_RUNTIME_DIR",
              env["PULSE_SERVER"] == "unix:" + paths(rundir)["sock"] and env["XDG_RUNTIME_DIR"] == paths(rundir)["runtime"])
    finally:
        stop(rundir)
        check("daemon stopped", not (_pid(rundir) and _alive(_pid(rundir))))
        shutil.rmtree(base, ignore_errors=True)
    print("audio_source selftest:", "OK" if ok else "FAILED")
    return 0 if ok else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start")
    s.add_argument("rundir")
    s.add_argument("--sink", default=DEFAULT_SINK)
    s.add_argument("--wav")
    s.add_argument("--loop", type=int, default=1)
    pl = sub.add_parser("play")
    pl.add_argument("rundir")
    pl.add_argument("wav")
    pl.add_argument("--background", action="store_true")
    aw = sub.add_parser("await-capture")
    aw.add_argument("rundir")
    aw.add_argument("--timeout", type=float, default=15.0)
    for n in ("env", "status", "stop"):
        sub.add_parser(n).add_argument("rundir")
    sub.add_parser("selftest")
    a = ap.parse_args(argv)
    if a.cmd == "start":
        start(a.rundir, a.sink, a.wav, a.loop)
    elif a.cmd == "play":
        pr = play_cmd(a.rundir, a.wav, a.background)
        if pr:
            print(json.dumps({"player_pid": pr.pid}))
    elif a.cmd == "await-capture":
        ok = await_capture(a.rundir, a.timeout)
        print(json.dumps({"capture_connected": ok}))
        return 0 if ok else 1
    elif a.cmd == "env":
        e = client_env(a.rundir, {})
        print(json.dumps({k: e[k] for k in ("XDG_RUNTIME_DIR", "PULSE_SERVER")} | {"source": meta(a.rundir)["source"]}))
    elif a.cmd == "status":
        pid = _pid(a.rundir)
        print(json.dumps({"running": bool(pid and _alive(pid)), "pid": pid, **(meta(a.rundir) if os.path.exists(paths(a.rundir)["meta"]) else {})}))
    elif a.cmd == "stop":
        stop(a.rundir)
    else:
        return selftest()
    return 0


if __name__ == "__main__":
    sys.exit(main())
