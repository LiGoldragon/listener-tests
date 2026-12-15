#!/usr/bin/env python3 -I
"""Small loopback-only OpenAI realtime websocket fixture.

Control is a JSON file rewritten atomically by the driver. Every protocol event is
recorded in JSONL, including decoded audio hashes, so scenarios judge what the
real Listener translator sent rather than a fixture-side oracle.
"""
import argparse, base64, hashlib, json, os, socket, struct, threading, time
from http import HTTPStatus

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
    if masked: p=bytes(v ^ mask[i%4] for i,v in enumerate(p))
    return op,p

def send(c,obj,op=1):
    p=json.dumps(obj,separators=(",",":")).encode() if op==1 else obj
    h=bytes([0x80|op]); n=len(p)
    h += bytes([n]) if n<126 else (b"\x7e"+struct.pack("!H",n) if n<65536 else b"\x7f"+struct.pack("!Q",n))
    c.sendall(h+p)

def serve_client(c, addr, control, log, shared):
    conn=None
    try:
        data=b""
        while b"\r\n\r\n" not in data: data += c.recv(4096)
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
        append(log,{"event":"connected","connection":conn,"plan_connection":plan_conn,
                    "mode":mode,"path":lines[0],"authorization":True})
        audio=bytearray(); commits=[]; first_held=None
        while True:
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
            elif typ=="input_audio_buffer.append":
                chunk=base64.b64decode(ev.get("audio","")); audio.extend(chunk)
                append(log,{"event":"audio","connection":conn,"bytes":len(chunk),"sha256":hashlib.sha256(chunk).hexdigest()})
            elif typ=="input_audio_buffer.commit":
                idx=len(commits); item="item-%d-%d"%(conn,idx); blob=bytes(audio); audio.clear(); commits.append(item)
                commit={"event":"commit","connection":conn,"plan_connection":plan_conn,
                        "index":idx,"item_id":item,"bytes":len(blob),
                        "sha256":hashlib.sha256(blob).hexdigest()}
                if plan.get("log_audio"): commit["audio_base64"]=base64.b64encode(blob).decode()
                append(log,commit)
                # A plan may model a provider's documented minimum request size.
                # This is deliberately a rejecting oracle: production must pad the
                # final span in its provider adapter, never let this event occur.
                minimum = int(plan.get("minimum_bytes", 0) or 0)
                if minimum and len(blob) < minimum:
                    append(log,{"event":"provider_rejected_short","connection":conn,
                                "index":idx,"item_id":item,"bytes":len(blob),
                                "minimum_bytes":minimum})
                    if plan.get("reject_short", True):
                        send(c,{"type":"error","error":{"code":"audio_too_short",
                            "message":"audio span is shorter than provider minimum"}})
                        continue
                # OpenAI may reject a commit with its exact refusal code but no
                # event_id. Keep an earlier acknowledged item outstanding to
                # prove the adapter attributes only the sole unacknowledged
                # commit, then continues collecting the earlier completion.
                if mode=="anonymous_short_after_delayed" and idx==1:
                    append(log,{"event":"anonymous-short-error","connection":conn,
                                "index":idx,"item_id":item,"bytes":len(blob),
                                "sha256":hashlib.sha256(blob).hexdigest()})
                    send(c,{"type":"error","error":{"code":"input_audio_buffer_commit_empty",
                        "message":"buffer too small"}})
                    if first_held:
                        send(c,first_held)
                        append(log,{"event":"completed","connection":conn,
                                    "item_id":first_held["item_id"],
                                    "text":first_held["transcript"]})
                        first_held=None
                    continue
                send(c,{"type":"input_audio_buffer.committed","item_id":item,"previous_item_id":None})
                if int(plan.get("fail_index", -1)) == idx:
                    append(log,{"event":"forced-span-failure","connection":conn,"index":idx,
                                "item_id":item,"bytes":len(blob),"sha256":hashlib.sha256(blob).hexdigest()})
                    send(c,{"type":"conversation.item.input_audio_transcription.failed",
                            "item_id":item,"content_index":0,
                            "error":{"code":"span_failed","message":"configured span failure"}})
                    continue
                if mode=="drop_after_commit" and plan_conn <= int(plan.get("drop_count",1)):
                    append(log,{"event":"forced-drop","connection":conn,"item_id":item}); return
                if mode=="withhold": continue
                texts=plan.get("transcripts",["fixture live transcript"]); text=texts[idx%len(texts)]
                done={"type":"conversation.item.input_audio_transcription.completed","item_id":item,"content_index":0,"transcript":text}
                if mode in ("out_of_order","anonymous_short_after_delayed") and idx==0: first_held=done
                elif mode=="out_of_order" and idx==1:
                    send(c,done); append(log,{"event":"completed","connection":conn,"item_id":item,"text":text})
                    send(c,first_held); append(log,{"event":"completed","connection":conn,"item_id":first_held["item_id"],"text":first_held["transcript"]})
                else:
                    send(c,done); append(log,{"event":"completed","connection":conn,"item_id":item,"text":text})
                    # Close only after one span is wholly acknowledged and
                    # transcribed. With Reopenings=0 this is a session
                    # interruption, not an item rejection: the Listener must
                    # return the completed prefix and the first unconsumed
                    # sample so the next backend can follow the growing file.
                    if mode=="close_after_first_completion" and idx==0:
                        append(log,{"event":"forced-drop-after-completion",
                                    "connection":conn,"item_id":item,
                                    "text":text})
                        return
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
