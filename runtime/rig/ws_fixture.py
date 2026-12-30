#!/usr/bin/env python3 -I
"""Small loopback-only OpenAI realtime websocket fixture.

Control is a JSON file rewritten atomically by the driver. Every protocol event is
recorded in JSONL, including decoded audio hashes, so scenarios judge what the
real Listener translator sent rather than a fixture-side oracle.
"""
import argparse, base64, hashlib, json, os, socket, struct, sys, threading, time
from http import HTTPStatus

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

def append(path, obj):
    obj = dict(obj, at=round(time.time(), 4))
    with open(path, "a") as f:
        f.write(json.dumps(obj, sort_keys=True) + "\n")

def read_plan(path):
    try:
        return json.load(open(path))
    except Exception:
        return {"mode":"normal", "transcripts":["fixture live transcript"]}

def recv_exact(c, n):
    b = b""
    while len(b) < n:
        x = c.recv(n-len(b))
        if not x: raise EOFError()
        b += x
    return b

def frame(c):
    h = recv_exact(c, 2); op=h[0]&15; n=h[1]&127; masked=h[1]&128
    if n == 126: n=struct.unpack("!H",recv_exact(c,2))[0]
    elif n == 127: n=struct.unpack("!Q",recv_exact(c,8))[0]
    mask=recv_exact(c,4) if masked else b""; p=recv_exact(c,n)
    if masked and n:
        whole=int.from_bytes((mask*(n//4+1))[:n],"big")
        p=(int.from_bytes(p,"big") ^ whole).to_bytes(n,"big")
    return op,p

def send(c,obj,op=1):
    p=json.dumps(obj,separators=(",",":")).encode() if op==1 else obj
    h=bytes([0x80|op]); n=len(p)
    h += bytes([n]) if n<126 else (b"\x7e"+struct.pack("!H",n) if n<65536 else b"\x7f"+struct.pack("!Q",n))
    c.sendall(h+p)

def expire(c, plan, log, conn, why):
    """The session is over. A service that says so sends its error before it closes."""
    append(log, {"event":"expired","connection":conn,"why":why})
    if plan.get("session_expired"):
        send(c, {"type":"error","error":{"type":"invalid_request_error","code":"session_expired",
                                         "message":plan["session_expired"]}})
        send(c, struct.pack("!H", 1001), 8)

def serve_client(c, addr, control, log, shared):
    conn=None
    accepted_at=None
    try:
        data=b""
        while b"\r\n\r\n" not in data:
            part = c.recv(4096)
            if not part:
                return
            data += part
        lines=data.decode("latin1").split("\r\n"); headers={}
        for x in lines[1:]:
            if ":" in x:
                k,v=x.split(":",1); headers[k.lower().strip()]=v.strip()
        key=headers.get("sec-websocket-key"); base_plan=read_plan(control)
        expected_authorization="Bearer "+base_plan.get("key","")
        if not key or headers.get("authorization","") != expected_authorization:
            c.sendall(b"HTTP/1.1 401 Unauthorized\r\nContent-Length:0\r\n\r\n"); return
        if base_plan.get("mode") == "stall_handshake":
            append(log,{"event":"handshake-stalled"})
            # Hold until the client enforces its own open deadline and closes;
            # no server-side sleep or close can mask which timeout fired.
            while True:
                if not c.recv(1):
                    append(log,{"event":"handshake-peer-closed"}); return
            return
        accept=base64.b64encode(hashlib.sha1((key+GUID).encode()).digest()).decode()
        c.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: %s\r\n\r\n"%accept).encode())
        with shared["lock"]:
            shared["connections"] += 1; conn=shared["connections"]
            plan_id=base_plan.get("plan_id", "legacy")
            shared["plan_connections"][plan_id]=shared["plan_connections"].get(plan_id,0)+1
            plan_conn=shared["plan_connections"][plan_id]
        plan=dict(base_plan)
        connection_plans=base_plan.get("connection_plans", [])
        if plan_conn <= len(connection_plans): plan.update(connection_plans[plan_conn-1])
        mode=plan.get("mode","normal")
        accepted_at = time.monotonic()
        ceiling = plan.get("session_ceiling_seconds")
        if ceiling is not None:
            c.settimeout(float(ceiling))
        append(log,{"event":"connected","connection":conn,"plan_connection":plan_conn,
                    "mode":mode,"path":lines[0],"authorization":True})
        audio=bytearray(); commits=[]; session_bytes=0
        while True:
            if ceiling is not None:
                remaining = float(ceiling) - (time.monotonic() - accepted_at)
                if remaining <= 0:
                    raise TimeoutError()
                c.settimeout(remaining)
            op,p=frame(c)
            if op==8: append(log,{"event":"closed","connection":conn,"commits":len(commits)}); return
            if op==9: send(c,p,10); continue
            if op!=1: continue
            ev=json.loads(p); typ=ev.get("type"); append(log,{"event":"received","connection":conn,"type":typ})
            if typ=="session.update":
                append(log,{"event":"session","connection":conn,"session":ev.get("session")})
                # A plan may hold the acknowledgement back for seconds, as a provider still
                # opening the session does. The hold runs on its own timer so this loop keeps
                # reading and records the moment the client closes, whatever the hold.
                hold=float(plan.get("session_updated_hold", 0) or 0)
                if hold > 0:
                    append(log,{"event":"session-updated-held","connection":conn,"seconds":hold})
                    def acknowledge(c=c,conn=conn,hold=hold):
                        try:
                            send(c,{"type":"session.updated","session":{"type":"transcription"}})
                            append(log,{"event":"session-updated-sent","connection":conn,"held":hold})
                        except OSError:
                            append(log,{"event":"session-updated-unsent","connection":conn,"held":hold})
                    t=threading.Timer(hold,acknowledge); t.daemon=True; t.start()
                else:
                    send(c,{"type":"session.updated","session":{"type":"transcription"}})
                    append(log,{"event":"session-updated-sent","connection":conn,"held":0})
            elif typ=="input_audio_buffer.append":
                chunk=base64.b64decode(ev.get("audio","")); audio.extend(chunk)
                session_bytes += len(chunk)
                if session_bytes > plan.get("session_ceiling_bytes", float("inf")):
                    expire(c, plan, log, conn, "sample ceiling")
                    return
                append(log,{"event":"audio","connection":conn,"bytes":len(chunk),"sha256":hashlib.sha256(chunk).hexdigest()})
            elif typ=="input_audio_buffer.commit":
                idx=len(commits); item="item-%d-%d"%(conn,idx); blob=bytes(audio); audio.clear(); commits.append(item)
                commit={"event":"commit","connection":conn,"plan_connection":plan_conn,
                        "index":idx,"item_id":item,"bytes":len(blob),
                        "sha256":hashlib.sha256(blob).hexdigest()}
                if plan.get("log_audio"): commit["audio_base64"]=base64.b64encode(blob).decode()
                append(log,commit)
                send(c,{"type":"input_audio_buffer.committed","item_id":item,"previous_item_id":None})
                if mode=="drop_after_commit" and plan_conn <= int(plan.get("drop_count",1)):
                    append(log,{"event":"forced-drop","connection":conn,"item_id":item}); return
                if mode=="error":
                    send(c, {"type":"error","error":{"message":plan["message"]}})
                    append(log,{"event":"refused","connection":conn,"item_id":item})
                    continue
                if mode=="withhold": continue
                if plan.get("completion_gate"):
                    gate = os.path.join(os.path.dirname(control), plan["completion_gate"])
                    append(log,{"event":"completion-held","connection":conn,"item_id":item})
                    deadline = time.monotonic() + 20
                    while not os.path.exists(gate) and time.monotonic() < deadline:
                        time.sleep(0.025)
                    if not os.path.exists(gate):
                        return
                if plan.get("unrelated_completion"):
                    send(c, {"type":"conversation.item.input_audio_transcription.completed",
                             "item_id":"unrelated-item","transcript":"not these words"})
                texts=plan.get("transcripts",["fixture live transcript"]); text=texts[idx%len(texts)]
                if plan.get("ears"):
                    import word_audio
                    text = " ".join(word_audio.heard(blob, plan["ears"]))
                if plan.get("distinct_replies"):
                    # Timing can change the count of sessions. Never loop the
                    # default words for every connection past the planned ones.
                    text = f"{text} (session {plan_conn}, piece {idx + 1})"
                done={"type":"conversation.item.input_audio_transcription.completed","item_id":item,"content_index":0,"transcript":text}
                send(c,done); append(log,{"event":"completed","connection":conn,"item_id":item,"text":text})
    except TimeoutError:
        expire(c, plan, log, conn, "clock ceiling")
    except (EOFError,ConnectionError,BrokenPipeError,ValueError,json.JSONDecodeError) as e:
        append(log,{"event":"disconnected","connection":conn,"error":type(e).__name__})
    finally:
        try:c.close()
        except Exception:pass

def main():
    a=argparse.ArgumentParser(); a.add_argument("port",type=int); a.add_argument("control"); a.add_argument("log"); x=a.parse_args()
    shared={"lock":threading.Lock(),"connections":0,"plan_connections":{}}; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); s.bind(("127.0.0.1",x.port)); s.listen()
    append(x.log,{"event":"listening","port":x.port})
    while True:
        c,addr=s.accept(); threading.Thread(target=serve_client,args=(c,addr,x.control,x.log,shared),daemon=True).start()
if __name__=="__main__": main()
