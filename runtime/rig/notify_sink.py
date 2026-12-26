"""The notify program of the rig: notify_sink.py DIRECTORY TITLE SENTENCE

It appends what it was given to DIRECTORY/notify.jsonl, then does as DIRECTORY/notify-mode says:
accept ends with 0, refuse ends with 1, hang does not end by itself.
"""
import json
import os
import sys
import time

directory, title, sentence = sys.argv[1:]
mode = open(os.path.join(directory, "notify-mode")).read().strip()
with open(os.path.join(directory, "notify.jsonl"), "a") as log:
    log.write(json.dumps({"event": "notify", "decision": mode, "summary": title, "body": sentence,
                          "time": time.time()}) + "\n")
if mode == "refuse":
    sys.exit("planned refusal")
if mode == "hang":
    time.sleep(60)
