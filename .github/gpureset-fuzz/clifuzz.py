#!/usr/bin/env python3
"""clifuzz.py <item> --cap CAP.EXE [--bench RECORDING-BENCHMARK.EXE] --out DIR --seed S --iterations N [--stim STIM.PY]

Seeded fuzz of the recorder's stop paths, driven from outside the process. Every iteration prints its seed and has a
hard time limit, so a hang is a row and not a stuck job. One JSON row per iteration in DIR/rows.jsonl.

items
  retire   foreground `cap record start --duration`, the encoder posing as a failed hardware encoder at a random
           frame with a hold of random length or forever; Stop lands before, inside or after the switch.
  quit     the same with the hold forever, ended by the normal stop or by terminating the process, then validate
           and export of what is left.
  stops    a detached recording stopped by two or three `cap record stop` at once.
  pause    the engine example in pause mode: device removed around the pause or the resume, a second engine stop,
           a second Stop to the capture source, a slow stop-time device question."""
import argparse
import glob
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone

import psutil

ANSI = re.compile(r"\x1b\[[0-9;]*m")
STAMP = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d+)Z")


def clean(text):
    return ANSI.sub("", text)


def stamp(line):
    m = STAMP.match(line)
    if not m:
        return None
    return datetime.strptime(m.group(1)[:26], "%Y-%m-%dT%H:%M:%S.%f").replace(tzinfo=timezone.utc).timestamp()


def first_time(text, needle):
    for line in text.splitlines():
        if needle in line:
            return stamp(line)
    return None


def kill_tree(pid):
    try:
        parent = psutil.Process(pid)
    except psutil.Error:
        return
    for child in parent.children(recursive=True):
        try:
            child.kill()
        except psutil.Error:
            pass
    try:
        parent.kill()
    except psutil.Error:
        pass


def run(args, env, timeout):
    t0 = time.time()
    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, env=env,
                         text=True, encoding="utf-8", errors="replace")
    try:
        out, err = p.communicate(timeout=timeout)
        return {"rc": p.returncode, "out": out, "err": err, "s": round(time.time() - t0, 2), "hang": False}
    except subprocess.TimeoutExpired:
        kill_tree(p.pid)
        out, err = p.communicate()
        return {"rc": None, "out": out or "", "err": err or "", "s": round(time.time() - t0, 2), "hang": True}


def home_env(home, extra=None):
    os.makedirs(home, exist_ok=True)
    env = dict(os.environ, APPDATA=os.path.join(home, "Roaming"), LOCALAPPDATA=os.path.join(home, "Local"))
    env.update(extra or {})
    return env


def screen_id(cap, env):
    out = run([cap, "targets", "screens", "--format", "json"], env, 60)["out"]
    try:
        arr = json.loads(out)
    except ValueError:
        arr = json.loads(out[out.index("["):])
    primary = [s for s in arr if s.get("primary")] or arr
    return str(primary[0]["id"])


def track_length(track_dir_or_file, scratch):
    """(seconds, packets) of a fragmented display directory (init.mp4 + segment_*.m4s) or of one mp4."""
    if os.path.isdir(track_dir_or_file):
        init = os.path.join(track_dir_or_file, "init.mp4")
        parts = sorted(glob.glob(os.path.join(track_dir_or_file, "segment_*.m4s")))
        if not os.path.exists(init) or not parts:
            return None, 0
        joined = os.path.join(scratch, "joined-%d.mp4" % (abs(hash(track_dir_or_file)) % 10 ** 8))
        with open(joined, "wb") as out:
            for part in [init] + parts:
                with open(part, "rb") as f:
                    out.write(f.read())
    else:
        joined = track_dir_or_file
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "packet=pts_time,duration_time", "-of", "csv=p=0", joined], capture_output=True, text=True)
    pts, last = [], 0.0
    for line in r.stdout.splitlines():
        cols = line.split(",")
        try:
            pts.append(float(cols[0]))
            last = float(cols[1]) if len(cols) > 1 and cols[1] not in ("", "N/A") else last
        except ValueError:
            pass
    if not pts:
        return None, 0
    return round(max(pts) - min(pts) + last, 3), len(pts)


def display_tracks(project):
    """The display tracks of a project in order: fragmented directories or mp4 files, studio segments or instant."""
    found = []
    segments = sorted(glob.glob(os.path.join(project, "content", "segments", "segment-*")))
    for seg in segments:
        for cand in (os.path.join(seg, "display"), os.path.join(seg, "display.mp4")):
            if os.path.exists(cand):
                found.append(cand)
                break
    if not segments:
        for cand in (os.path.join(project, "content", "output.mp4"), os.path.join(project, "content", "display"),
                     os.path.join(project, "content", "display.mp4")):
            if os.path.exists(cand):
                found.append(cand)
                break
    return found


def project_facts(project, scratch):
    facts = {"exists": os.path.isdir(project), "tracks": [], "length_s": None, "packets": 0, "statuses": [],
             "meta": os.path.exists(os.path.join(project, "recording-meta.json")), "lock_files": []}
    if not facts["exists"]:
        return facts
    lengths = []
    for track in display_tracks(project):
        length, packets = track_length(track, scratch)
        lengths.append(length)
        facts["packets"] += packets
        facts["tracks"].append({"track": os.path.relpath(track, project), "length_s": length, "packets": packets})
    if lengths and all(v is not None for v in lengths):
        facts["length_s"] = round(sum(lengths), 3)
    try:
        meta = json.load(open(os.path.join(project, "recording-meta.json"), encoding="utf-8"))
        statuses = set()

        def walk(node):
            if isinstance(node, dict):
                for key, value in node.items():
                    if key.lower() == "status":
                        statuses.add(json.dumps(value)[:80])
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)
        walk(meta)
        facts["statuses"] = sorted(statuses)
    except (OSError, ValueError):
        pass
    for base, _dirs, files in os.walk(project):
        for name in files:
            if "lock" in name.lower() or name.endswith(".stop"):
                facts["lock_files"].append(os.path.relpath(os.path.join(base, name), project))
    return facts


def validate(cap, project, env):
    r = run([cap, "project", "validate", project, "--format", "json"], env, 300)
    return {"rc": r["rc"], "hang": r["hang"], "out": (r["out"] or r["err"])[-400:]}


def export(cap, project, env, scratch):
    out = os.path.join(scratch, "export.mp4")
    r = run([cap, "export", project, "--output", out, "--json"], env, 900)
    length = None
    if os.path.exists(out):
        length, _ = track_length(out, scratch)
        os.remove(out)
    return {"rc": r["rc"], "hang": r["hang"], "s": r["s"], "length_s": length, "out": (r["out"] + r["err"])[-300:]}


def export_keep(cap, project, env, run_dir, keep_dir, name):
    """`cap export` with its whole output kept, and, if it is still running at the limit, its CPU time sampled twice
    five seconds apart before it is ended, so a stuck export says whether it was busy or idle."""
    os.makedirs(keep_dir, exist_ok=True)
    out = os.path.join(run_dir, "export.mp4")
    log_path = os.path.join(keep_dir, name + ".export.log")
    t0 = time.time()
    with open(log_path, "w", encoding="utf-8", errors="replace") as log:
        p = subprocess.Popen([cap, "export", project, "--output", out, "--json"], stdout=log, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, env=env)
        cpu = None
        try:
            p.wait(timeout=900)
            hang = False
        except subprocess.TimeoutExpired:
            hang = True
            try:
                proc = psutil.Process(p.pid)
                first = proc.cpu_times()
                threads = proc.num_threads()
                time.sleep(5)
                second = proc.cpu_times()
                cpu = {"cpu_s_in_5_s": round((second.user + second.system) - (first.user + first.system), 3),
                       "cpu_s_total": round(second.user + second.system, 2), "threads": threads}
            except psutil.Error as error:
                cpu = {"error": str(error)[:120]}
            kill_tree(p.pid)
            p.wait()
    length = None
    if os.path.exists(out):
        length, _ = track_length(out, run_dir)
        os.remove(out)
    tail = open(log_path, encoding="utf-8", errors="replace").read()[-400:]
    if not hang and p.returncode == 0:
        os.remove(log_path)
    return {"rc": None if hang else p.returncode, "hang": hang, "s": round(time.time() - t0, 2), "length_s": length,
            "cpu_at_limit": cpu, "tail": tail}


def log_flags(text):
    flags = []
    for needle, name in [("panicked", "panic"), ("still finishing at the stop limit", "stop limit line"),
                         ("STATUS_ACCESS_VIOLATION", "access violation"), ("stack overflow", "stack overflow")]:
        if needle in text:
            flags.append(name)
    return flags


def start_foreground(cap, sid, mode, duration, project, env, errlog):
    args = [cap, "--log-level", "debug", "record", "start", "--screen", sid, "--mode", mode]
    if mode == "studio":
        args += ["--fps", "30"]
    args += ["--duration", str(duration), "--path", project, "--format", "json"]
    errf = open(errlog, "w", encoding="utf-8", errors="replace")
    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=errf, stdin=subprocess.DEVNULL, env=env, text=True,
                         encoding="utf-8", errors="replace")
    return p, errf


def read_events(p, limit, on_started=None):
    """Reads the recorder's JSON lines until it exits or the limit passes. Returns (events, started_at, hang)."""
    import threading
    events, state = [], {"started": None}

    def pump():
        for line in p.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                events.append({"raw": line[:200]})
                continue
            events.append(ev)
            if ev.get("type") == "started" and state["started"] is None:
                state["started"] = time.time()
                if on_started:
                    on_started()
    t = threading.Thread(target=pump, daemon=True)
    t.start()
    try:
        p.wait(timeout=limit)
        hang = False
    except subprocess.TimeoutExpired:
        kill_tree(p.pid)
        p.wait()
        hang = True
    t.join(timeout=5)
    return events, state["started"], hang


STEP_PATTERNS = [
    ("pipeline shutting down", "studio: pipeline shutting down"),
    ("Studio capture pipelines stopped", "studio: capture pipelines stopped"),
    ("pipeline shutdown", "studio: pipeline shutdown"),
    ("cursor recorder done", "cursor recorder done"),
    ("encoder timing summary", "encoder thread's last line"),
    ("mux-video cancelled", "mux-video cancelled"),
    ("mux-video finished after cancellation", "mux-video finished"),
    ("fragmented segments in", "finalisation: found fragmented segments"),
    ("Concatenating", "finalisation: concatenating"),
    ("Freeing the failed hardware video encoder", "release: freeing the failed encoder"),
    ("Failed hardware video encoder freed", "release: failed encoder freed"),
    ("Recording continues on the software video encoder", "encoder: software took over"),
    ("DIAG encoder frame failed", "switch: encoder frame failed"),
    ("Screen capture device is present at stop", "question: device present (debug line)"),
    ("Screen capture device was removed before", "question: device removed (warn line)"),
    ("Capture device removal watch ended", "watch: ended (debug line)"),
]


def steps_from_log(text):
    """[[label, ms after the first stop line]] for every step line of a recorder log, in log order."""
    found = []
    for line in text.splitlines():
        t = stamp(line)
        if t is None:
            continue
        label = None
        if "STEPLOG" in line:
            label = re.sub(r"\s+\w+=\S+", "", line.split("STEPLOG", 1)[1]).strip()
        elif "Task finished" in line:
            task = re.search(r'task="([^"]+)"', line)
            label = "task finished: " + (task.group(1) if task else "?")
        else:
            for needle, name in STEP_PATTERNS:
                if needle in line:
                    label = name
                    break
        if label:
            found.append((label, t))
    t0 = next((t for label, t in found if label in ("studio: pipeline shutting down", "mux-video cancelled")
               or label.startswith("capture: Stop received")), None)
    if t0 is None:
        return None, []
    return t0, [[label, round((t - t0) * 1000, 3)] for label, t in found if t >= t0 - 0.2]


def step_facts(text):
    t0, steps = steps_from_log(text)
    last_encoder = max((ms for label, ms in steps if label == "encoder thread's last line"), default=None)
    first_final = next((ms for label, ms in steps if label.startswith("finalisation:")), None)
    stopped = re.search(r"Studio capture pipelines stopped elapsed_ms=([0-9.]+)", text)
    last_frame = [int(v) for v in re.findall(r"STEPLOG encoder: thread ends.*?last_frame_us_ago=(\d+)", text)]
    frames = [int(v) for v in re.findall(r"STEPLOG encoder: thread ends.*?total_frames=(\d+)", text)]
    syncs, reclaim = [], None
    for line in text.splitlines():
        if "STEPLOG sync:" in line:
            t = stamp(line)
            m = re.search(r"sync_us=(\d+)", line)
            on = re.search(r'on="?([^" ]+)', line)
            what = "segment" if "segment synced" in line and "renamed" not in line else "renamed tmp" if "renamed" in line else "manifest"
            if t is not None and m:
                syncs.append([what, round(int(m.group(1)) / 1000, 2), on.group(1) if on else "?",
                              round((t - t0) * 1000, 1) if t0 is not None else None])
        elif "STEPLOG finish: bookkeeping thread stopped" in line:
            m = re.search(r"waited_us=(\d+).*?call_in_flight=(\w+).*?request_pending=(\w+)", line)
            if m:
                reclaim = {"waited_ms": round(int(m.group(1)) / 1000, 2), "call_in_flight": m.group(2) == "true",
                           "request_pending": m.group(3) == "true"}
    at_finish = [v for v in syncs if v[3] is not None and v[3] >= 0]
    during = [v for v in syncs if v[3] is not None and v[3] < 0]
    return {"stop_line_epoch": t0, "steps": steps, "last_frame_ms_before_encoder_thread_end": [round(v / 1000, 1) for v in last_frame],
            "encoder_frames": frames, "reclaim": reclaim, "syncs_at_finish": at_finish,
            "segment_syncs_at_finish": sum(1 for v in at_finish if v[0] == "segment"),
            "syncs_while_recording": len(during),
            "worst_sync_while_recording_ms": max((v[1] for v in during), default=None),
            "helper_thread_ended": "STEPLOG question: helper thread ended" in text,
            "helper_thread_started": "STEPLOG question: helper thread started" in text,
            "gap_ms": round(first_final - last_encoder, 3) if (last_encoder is not None and first_final is not None) else None,
            "studio_stopped_ms": round(float(stopped.group(1)), 3) if stopped else None}


def healthy_iteration(a, rng, seed, run_dir, sid, mode):
    """A recording with no switch at all, stopped by its own duration."""
    duration = round(rng.uniform(5.0, 9.0), 2)
    env = home_env(os.path.join(run_dir, "home"))
    project = os.path.join(run_dir, "rec.cap")
    errlog = os.path.join(run_dir, "cap.stderr.log")
    p, errf = start_foreground(a.cap, sid, mode, duration, project, env, errlog)
    events, started, hang = read_events(p, duration + 75)
    ended = time.time()
    errf.close()
    text = clean(open(errlog, encoding="utf-8", errors="replace").read())
    stop_req = (started + duration) if started else None
    stopped = [e for e in events if e.get("type") == "stopped"]
    facts = project_facts(project, run_dir)
    row = {"kind": "healthy " + mode, "seed": seed, "mode": mode, "asked_s": duration, "rc": p.returncode, "hang": hang,
           "started": started is not None, "stopped_events": len(stopped),
           "exit_after_stop_s": round(ended - stop_req, 3) if stop_req else None,
           "length_minus_asked_s": round(facts["length_s"] - duration, 3) if facts.get("length_s") is not None else None,
           "packets": facts.get("packets"), "notice": "the picture stops changing" in text, "log_flags": log_flags(text)}
    row.update(step_facts(text))
    row["validate"] = (validate(a.cap, project, home_env(os.path.join(run_dir, "home"))) or {}).get("rc") if facts["exists"] else None
    if mode == "studio" and facts["exists"] and rng.random() < 0.15:
        row["export"] = export_keep(a.cap, project, home_env(os.path.join(run_dir, "home")), run_dir,
                                    os.path.join(a.out, "exports"), os.path.basename(run_dir))
    return row


def pause_plain_iteration(a, rng, seed, run_dir, bench):
    """The engine example in pause mode with no switch at all: record, pause, resume, record, stop."""
    segment_ms = rng.randrange(3000, 5001, 100)
    pause_ms = rng.randrange(300, 1501, 100)
    tmp = os.path.join(run_dir, "tmp")
    os.makedirs(tmp, exist_ok=True)
    env = dict(os.environ, TMP=tmp, TEMP=tmp, FUZZ_SEGMENT_MS=str(segment_ms), FUZZ_PAUSE_MS=str(pause_ms))
    r = run([bench, "--mode", "pause", "--duration", "16"], env, (2 * segment_ms + pause_ms) / 1000 + 90)
    text = clean(r["out"] + "\n" + r["err"])
    open(os.path.join(run_dir, "output.log"), "w", encoding="utf-8").write(text)
    projects = [os.path.join(tmp, d) for d in os.listdir(tmp) if os.path.isdir(os.path.join(tmp, d, "content"))]
    facts = project_facts(projects[0], run_dir) if projects else {"tracks": []}
    first, _, second = text.partition("Resuming...")
    lengths = [t["length_s"] for t in facts.get("tracks", [])]
    row = {"kind": "pause arm", "seed": seed, "segment_ms": segment_ms, "pause_ms": pause_ms, "rc": r["rc"], "hang": r["hang"],
           "pause_ms_took": took(text, "Pause"), "resume_ms_took": took(text, "Resume"), "stop_ms_took": took(text, "Stop"),
           "segments": len(lengths), "segment_lengths_s": lengths,
           "segment_minus_asked_s": [round(v - segment_ms / 1000, 3) if v is not None else None for v in lengths],
           "packets": [t["packets"] for t in facts.get("tracks", [])],
           "pause_stop": step_facts(first), "final_stop": step_facts(second), "log_flags": log_flags(text)}
    return row


def retire_iteration(a, rng, seed, run_dir, sid, quit_item):
    mode = rng.choice(["studio", "instant"])
    duration = round(rng.uniform(5.0, 9.0), 2)
    if quit_item:
        plan = rng.choice(["hold-stop", "hold-stop", "terminate", "terminate", "terminate-in-streak"])
    else:
        plan = rng.choice(["before", "streak", "hold", "hold", "hold-forever", "after", "after"])
    slow_ms, hold, terminate_after = 0, None, None
    if plan == "before":
        fail_s = duration + 4.0
    elif plan in ("streak", "terminate-in-streak"):
        fail_s = round(duration - rng.uniform(0.3, 1.2), 2)
        slow_ms = rng.choice([400, 700, 1000])
    elif plan in ("hold", "hold-forever", "hold-stop", "terminate"):
        fail_s = round(rng.uniform(1.0, duration - 1.5), 2)
        remaining = duration - fail_s
        hold = "forever" if plan != "hold" or rng.random() < 0.3 else str(int((remaining + rng.uniform(2, 20)) * 1000))
    else:
        fail_s = round(rng.uniform(1.0, duration - 3.0), 2)
        hold = str(rng.choice([0, 50, 300, 1200]))
    if plan == "terminate":
        terminate_after = round(fail_s + rng.uniform(0.4, 1.5), 2)
    if plan == "terminate-in-streak":
        hold = "forever"
        terminate_after = round(fail_s + rng.uniform(0.2, slow_ms * 2.5 / 1000), 2)
    extra = {"CAP_DIAG_ENCODER_FAIL_AT": str(int(fail_s * 30))}
    if slow_ms:
        extra["CAP_DIAG_ENCODER_FAIL_SLOW_MS"] = str(slow_ms)
    if hold is not None:
        extra["CAP_DIAG_RETIRE_HOLD_MS"] = hold
    env = home_env(os.path.join(run_dir, "home"), extra)
    project = os.path.join(run_dir, "rec.cap")
    errlog = os.path.join(run_dir, "cap.stderr.log")
    p, errf = start_foreground(a.cap, sid, mode, duration, project, env, errlog)
    killed = {}

    def arm_terminate():
        import threading

        def later():
            time.sleep(terminate_after)
            killed["at"] = time.time()
            try:
                p.terminate()
            except OSError:
                pass
        threading.Thread(target=later, daemon=True).start()
    events, started, hang = read_events(p, duration + 75, arm_terminate if terminate_after else None)
    ended = time.time()
    errf.close()
    text = clean(open(errlog, encoding="utf-8", errors="replace").read())
    stop_req = (started + duration) if started else None
    t_fail = first_time(text, "DIAG encoder frame failed")
    t_replaced = first_time(text, "Recording continues on the software video encoder")
    t_freed = first_time(text, "Failed hardware video encoder freed")
    if "Freeing the failed hardware video encoder" not in text and t_replaced is not None:
        t_freed = t_replaced  # a tree without the release thread frees inline at the switch
    at_stop = killed.get("at") or stop_req
    if t_fail is None or (at_stop and t_fail > at_stop):
        phase = "before the failure"
    elif t_replaced is None or (at_stop and t_replaced > at_stop):
        phase = "inside the failing frames"
    elif t_freed is None or (at_stop and t_freed > at_stop):
        phase = "retired encoder still held"
    else:
        phase = "after the free"
    stopped = [e for e in events if e.get("type") == "stopped"]
    facts = project_facts(project, run_dir)
    row = {"item": "quit" if quit_item else "retire", "seed": seed, "mode": mode, "asked_s": duration, "plan": plan,
           "fail_at_s": fail_s, "slow_ms": slow_ms, "hold": hold, "terminate_after_s": terminate_after,
           "phase_at_stop": phase, "rc": p.returncode, "hang": hang, "started": started is not None,
           "stopped_events": len(stopped), "errors": [e for e in events if e.get("type") == "error"][:2],
           "exit_after_stop_s": round(ended - at_stop, 2) if at_stop else None,
           "failed_frames": text.count("DIAG encoder frame failed"), "replaced": t_replaced is not None,
           "freed": t_freed is not None, "tail_lost": "frames the encoder held at stop were lost" in text,
           "notice": "the picture stops changing" in text, "log_flags": log_flags(text), "project": facts}
    row["validate"] = validate(a.cap, project, home_env(os.path.join(run_dir, "home"))) if facts["exists"] else None
    sample_export = rng.random() < 0.15
    if mode == "studio" and (quit_item or sample_export):
        row["export"] = export(a.cap, project, home_env(os.path.join(run_dir, "home")), run_dir) if facts["exists"] else None
        if row["export"] and facts["exists"]:
            row["project_after_export"] = project_facts(project, run_dir)
            row["validate_after_export"] = validate(a.cap, project, home_env(os.path.join(run_dir, "home")))
    row.update(step_facts(text))
    row["length_minus_asked_s"] = round(facts["length_s"] - duration, 3) if facts.get("length_s") is not None else None
    problems = []
    if hang:
        problems.append("HANG: recorder still running at its limit")
    if not started:
        problems.append("never started")
    if terminate_after is None:
        if p.returncode != 0:
            problems.append(f"exit code {p.returncode}")
        if len(stopped) != 1:
            problems.append(f"{len(stopped)} stopped events")
        if row["exit_after_stop_s"] is not None and row["exit_after_stop_s"] > 20:
            problems.append(f"exit {row['exit_after_stop_s']} s after the stop")
        if not row["validate"] or row["validate"]["rc"] != 0:
            problems.append("project does not validate")
        length = facts["length_s"]
        if length is None or length < duration - 3.5 or length > duration + 1.5:
            problems.append(f"length {length} s for {duration} s asked")
    elif mode == "studio":
        final = row.get("validate_after_export") or row["validate"]
        if row.get("export") is None or row["export"]["rc"] != 0:
            problems.append("export after the terminate failed")
        if not final or final["rc"] != 0:
            problems.append("project does not validate after recovery")
    if row.get("export") and row["export"]["hang"]:
        problems.append("HANG: export did not end in 900 s")
    if row["log_flags"]:
        problems.append("log: " + ", ".join(row["log_flags"]))
    row["problems"] = problems
    return row


def stops_iteration(a, rng, seed, run_dir, sid):
    mode = rng.choice(["studio", "instant"])
    record_s = round(rng.uniform(3.0, 7.0), 2)
    stoppers = rng.choice([2, 2, 3])
    gaps = [0.0] + [round(rng.choice([0.0, 0.0, rng.uniform(0, 0.05), rng.uniform(0.1, 0.6)]), 3) for _ in range(stoppers - 1)]
    late_stop = rng.random() < 0.4
    home = os.path.join(run_dir, "home")
    env = home_env(home)
    project = os.path.join(run_dir, "rec.cap")
    args = [a.cap, "--log-level", "debug", "record", "start", "--detach", "--screen", sid, "--mode", mode]
    if mode == "studio":
        args += ["--fps", "30"]
    args += ["--path", project, "--format", "json"]
    start_out = os.path.join(run_dir, "start.out.log")
    start_err = os.path.join(run_dir, "start.err.log")
    t_start = time.time()
    with open(start_out, "w", encoding="utf-8") as so, open(start_err, "w", encoding="utf-8") as se:
        sp = subprocess.Popen(args, stdout=so, stderr=se, stdin=subprocess.DEVNULL, env=env)
        try:
            sp.wait(timeout=90)
            start_hang = False
        except subprocess.TimeoutExpired:
            kill_tree(sp.pid)
            sp.wait()
            start_hang = True
    start = {"rc": sp.returncode, "hang": start_hang, "s": round(time.time() - t_start, 2),
             "out": open(start_out, encoding="utf-8", errors="replace").read(),
             "err": open(start_err, encoding="utf-8", errors="replace").read()}
    started = None
    for line in start["out"].splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "started":
            started = ev
    row = {"item": "stops", "seed": seed, "mode": mode, "record_s": record_s, "stoppers": stoppers, "gaps_s": gaps,
           "late_stop": late_stop, "start_rc": start["rc"], "start_hang": start["hang"]}
    if not started:
        row["problems"] = ["detached start failed: " + (start["out"] + start["err"])[-300:]]
        return row
    rec_id = started.get("recordingId") or started.get("recording_id")
    pid = started.get("pid")
    t_started = time.time()
    time.sleep(record_s)
    procs = []
    stop_at = time.time()
    for gap in gaps:
        if gap:
            time.sleep(gap)
        n = len(procs)
        so = open(os.path.join(run_dir, f"stop{n}.out.log"), "w", encoding="utf-8")
        se = open(os.path.join(run_dir, f"stop{n}.err.log"), "w", encoding="utf-8")
        procs.append((subprocess.Popen([a.cap, "record", "stop", "--id", rec_id, "--format", "json"],
                                       stdout=so, stderr=se, stdin=subprocess.DEVNULL, env=env), so, se, n))
    results = []
    for p, so, se, n in procs:
        try:
            p.wait(timeout=90)
            hang = False
        except subprocess.TimeoutExpired:
            kill_tree(p.pid)
            p.wait()
            hang = True
        so.close()
        se.close()
        out = open(os.path.join(run_dir, f"stop{n}.out.log"), encoding="utf-8", errors="replace").read()
        err = open(os.path.join(run_dir, f"stop{n}.err.log"), encoding="utf-8", errors="replace").read()
        results.append({"rc": None if hang else p.returncode, "out": out[-300:], "err": err[-300:], "hang": hang})
    stops_done = time.time()
    worker_gone_s = None
    for _ in range(100):
        if not (pid and psutil.pid_exists(pid)):
            worker_gone_s = round(time.time() - stop_at, 2)
            break
        time.sleep(0.1)
    if worker_gone_s is None and pid:
        kill_tree(pid)
    late = None
    if late_stop:
        with open(os.path.join(run_dir, "late.out.log"), "w", encoding="utf-8") as so:
            lp = subprocess.Popen([a.cap, "record", "stop", "--id", rec_id, "--format", "json"], stdout=so,
                                  stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env)
            try:
                lp.wait(timeout=60)
                late_hang = False
            except subprocess.TimeoutExpired:
                kill_tree(lp.pid)
                lp.wait()
                late_hang = True
        late = {"rc": None if late_hang else lp.returncode, "hang": late_hang,
                "out": open(os.path.join(run_dir, "late.out.log"), encoding="utf-8", errors="replace").read()[-300:], "err": ""}
    leftovers = []
    for base, _dirs, files in os.walk(home):
        for name in files:
            if rec_id in name or "lock" in name.lower() or name.endswith(".stop"):
                leftovers.append(os.path.relpath(os.path.join(base, name), home))
    logs = ""
    for path in glob.glob(os.path.join(project, "**", "*.log"), recursive=True) + glob.glob(os.path.join(home, "**", "*.log"), recursive=True):
        logs += clean(open(path, encoding="utf-8", errors="replace").read())
    with open(os.path.join(run_dir, "worker.log"), "w", encoding="utf-8") as wf:
        wf.write(logs)
    facts = project_facts(project, run_dir)
    row.update({"recording_id": rec_id, "stop_results": results, "stops_took_s": round(stops_done - stop_at, 2),
                "worker_gone_after_s": worker_gone_s, "late_stop_result": late, "session_leftovers": leftovers,
                "stopped_events": sum(len(re.findall(r'"type"\s*:\s*"stopped"', r["out"])) for r in results),
                "pipelines_stopped_lines": logs.count("capture pipelines stopped"),
                "log_flags": log_flags(logs), "project": facts,
                "validate": validate(a.cap, project, env) if facts["exists"] else None,
                "recorded_for_s": round(stop_at - t_started, 2)})
    problems = []
    ok = [r for r in results if r["rc"] == 0]
    if any(r["hang"] for r in results):
        problems.append("HANG: a stop did not return in 90 s")
    if not ok:
        problems.append("no stop succeeded")
    if worker_gone_s is None:
        problems.append("worker still alive 10 s after the stops")
    if leftovers:
        problems.append("session or lock files left: " + ", ".join(leftovers[:4]))
    if facts["lock_files"]:
        problems.append("lock files in the project: " + ", ".join(facts["lock_files"][:4]))
    if not row["validate"] or row["validate"]["rc"] != 0:
        problems.append("project does not validate")
    if row["pipelines_stopped_lines"] > 1:
        problems.append(f"{row['pipelines_stopped_lines']} pipeline stop lines")
    length = facts["length_s"]
    if length is None or length < record_s - 2.5 or length > record_s + 4.0:
        problems.append(f"length {length} s for about {record_s} s recorded")
    if row["log_flags"]:
        problems.append("log: " + ", ".join(row["log_flags"]))
    row["problems"] = problems
    return row


def clistart_iteration(a, rng, seed, run_dir, sid):
    """Foreground CLI recording whose capture device is removed 0 to 120 ms after its first capture thread starts."""
    mode = rng.choice(["studio", "instant"])
    loss_ms = rng.randrange(0, 121)
    duration = 4.0
    env = home_env(os.path.join(run_dir, "home"), {"CAP_DIAG_REMOVE_DEVICE_SEGMENT": "1",
                                                    "CAP_DIAG_REMOVE_DEVICE_AT_MS": str(loss_ms)})
    project = os.path.join(run_dir, "rec.cap")
    errlog = os.path.join(run_dir, "cap.stderr.log")
    p, errf = start_foreground(a.cap, sid, mode, duration, project, env, errlog)
    t0 = time.time()
    events, started, hang = read_events(p, duration + 60)
    errf.close()
    text = clean(open(errlog, encoding="utf-8", errors="replace").read())
    removal = re.search(r"DIAG capture device removal attempted.*?removed=(true|false)", text)
    facts = project_facts(project, run_dir)
    rc = p.returncode
    errors = [e for e in events if str(e.get("type", "")).lower() == "error"]
    if hang:
        outcome = "HANG"
    elif rc is not None and (rc & 0xFFFFFFFF) >= 0xC0000000:
        outcome = "process ended " + hex(rc & 0xFFFFFFFF)
    elif rc == 0:
        outcome = "recorded, exit 0"
    else:
        outcome = f"ended with an error, exit {rc}"
    row = {"item": "clistart", "seed": seed, "mode": mode, "loss_ms": loss_ms, "rc": rc, "hang": hang,
           "outcome": outcome, "started": started is not None, "removed": removal.group(1) if removal else None,
           "wall_s": round(time.time() - t0, 2), "error_events": [str(e.get("error"))[:200] for e in errors][:2],
           "last_error_line": ([l for l in text.splitlines() if "error" in l.lower()] or [""])[-1][-260:],
           "notice": "the picture stops changing" in text, "log_flags": log_flags(text), "project": facts}
    row["validate"] = validate(a.cap, project, home_env(os.path.join(run_dir, "home"))) if facts["exists"] else None
    problems = []
    if hang:
        problems.append("HANG: recorder still running at its limit")
    if outcome.startswith("process ended"):
        problems.append(outcome)
    if rc == 0 and (not row["validate"] or row["validate"]["rc"] != 0):
        problems.append("exit 0 but the project does not validate")
    if row["log_flags"]:
        problems.append("log: " + ", ".join(row["log_flags"]))
    row["problems"] = problems
    return row


UNITS = {"ns": 1e-6, "µs": 1e-3, "us": 1e-3, "ms": 1.0, "s": 1000.0}


def took(text, what):
    m = re.search(what + r" took: ([0-9.]+)(ns|µs|us|ms|s)\b", text)
    return round(float(m.group(1)) * UNITS[m.group(2)], 1) if m else None


def pause_iteration(a, rng, seed, run_dir, race=False):
    segment_ms = rng.randrange(3000, 5001, 100)
    pause_ms = rng.randrange(300, 1501, 100)
    where = rng.choice(["none", "before pause", "before pause", "at pause", "in pause", "after resume", "after resume",
                        "late in segment 2"])
    extra = {"FUZZ_SEGMENT_MS": str(segment_ms), "FUZZ_PAUSE_MS": str(pause_ms)}
    loss_segment, loss_ms = None, None
    if race:
        where = "at start" if race == "start" else "at resume"
        segment_ms = rng.randrange(2000, 3001, 100)
        extra["FUZZ_SEGMENT_MS"] = str(segment_ms)
        loss_segment, loss_ms = (1 if race == "start" else 2), rng.randrange(0, 121)
    elif where == "before pause":
        loss_segment, loss_ms = 1, max(200, segment_ms - rng.randrange(300, 2500))
    elif where == "at pause":
        loss_segment, loss_ms = 1, segment_ms + rng.randrange(-250, 251)
    elif where == "in pause":
        loss_segment, loss_ms = 1, segment_ms + rng.randrange(250, pause_ms + 400)
    elif where == "after resume":
        loss_segment, loss_ms = 2, rng.randrange(0, 1500)
    elif where == "late in segment 2":
        loss_segment, loss_ms = 2, max(0, segment_ms - rng.randrange(0, 600))
    if loss_segment:
        extra["CAP_DIAG_REMOVE_DEVICE_SEGMENT"] = str(loss_segment)
        extra["CAP_DIAG_REMOVE_DEVICE_AT_MS"] = str(loss_ms)
    double = rng.choice(["", "", "seq", "join"])
    source_twice = rng.random() < 0.35
    slow_question = rng.choice([0, 0, 0, 200, 1500, 4000])
    if race:
        double, source_twice, slow_question = "", False, 0
    if double:
        extra["FUZZ_DOUBLE_STOP"] = double
    if source_twice:
        extra["CAP_DIAG_DOUBLE_SOURCE_STOP"] = "1"
    if slow_question:
        extra["CAP_DIAG_SLOW_DEVICE_STATE_MS"] = str(slow_question)
    tmp = os.path.join(run_dir, "tmp")
    os.makedirs(tmp, exist_ok=True)
    env = dict(os.environ, TMP=tmp, TEMP=tmp)
    env.update(extra)
    limit = (2 * segment_ms + pause_ms) / 1000 + 90
    r = run([a.bench, "--mode", "pause", "--duration", "16"], env, limit)
    text = clean(r["out"] + "\n" + r["err"])
    open(os.path.join(run_dir, "output.log"), "w", encoding="utf-8").write(text)
    projects = [os.path.join(tmp, d) for d in os.listdir(tmp) if os.path.isdir(os.path.join(tmp, d, "content"))]
    facts = project_facts(projects[0], run_dir) if projects else {"exists": False, "tracks": [], "length_s": None}
    resume_error = re.search(r"FUZZ resume: err (.*)", text)
    removal = re.search(r"DIAG capture device removal attempted.*?removed=(true|false)", text)
    first_stop = re.search(r"FUZZ first stop: (ok|err)(.*)", text)
    notice = re.search(r"screen stopped updating at (Some\(([^)]*)\)|None)", text)
    second = re.search(r"FUZZ second stop: (ok|err)(.*)", text)
    source_second = re.search(r"DIAG second source stop.*?sent=(true|false).*?outcome=\"?([a-z0-9 ]+)", text)
    summaries = re.findall(r"timing summary.*?total_frames=(\d+) duplicated_frames=(\d+)", text)
    recreated = text.count("Recreated D3D device") + text.count("Recreating D3D device")
    row = {"item": "pause", "seed": seed, "segment_ms": segment_ms, "pause_ms": pause_ms, "loss": where,
           "loss_segment": loss_segment, "loss_ms": loss_ms, "double_stop": double or "no",
           "source_stop_twice": source_twice, "slow_question_ms": slow_question, "rc": r["rc"], "hang": r["hang"],
           "wall_s": r["s"], "pause_ms_took": took(text, "Pause"), "resume_ms_took": took(text, "Resume"),
           "stop_ms_took": took(text, "Stop"), "second_stop_ms_took": took(text, "FUZZ second stop"),
           "removed": removal.group(1) if removal else None,
           "resume_error": resume_error.group(1)[:200] if resume_error else None,
           "first_stop": (first_stop.group(1) + first_stop.group(2)[:120]) if first_stop else None,
           "notice": notice.group(1) if notice else None,
           "second_stop": (second.group(1) + second.group(2)[:160]) if second else None,
           "source_second_stop": (source_second.group(1) + ", " + source_second.group(2)) if source_second else None,
           "encoder_frames_repeats": [f"{t}/{d}" for t, d in summaries], "device_recreated_lines": recreated,
           "removed_at_stop_line": "Screen capture device was removed before the recording stopped" in text,
           "log_flags": log_flags(text), "project": facts}
    row["validate"] = validate(a.cap, projects[0], dict(os.environ)) if (projects and a.cap) else None
    if row["validate"]:
        listed = re.search(r'"problems": \[(.*?)\]', row["validate"]["out"].replace("\n", " "))
        row["validate_problems"] = listed.group(1).strip() if listed else None
        row["only_needs_remux"] = row["validate_problems"] == '"studio recording still needs remux"'
    problems = []
    if race and projects and a.cap and (r["rc"] != 0 or resume_error):
        row["export"] = export(a.cap, projects[0], dict(os.environ), run_dir)
        row["project_after_export"] = project_facts(projects[0], run_dir)
        after = validate(a.cap, projects[0], dict(os.environ))
        listed = re.search(r'"problems": \[(.*?)\]', after["out"].replace("\n", " "))
        row["validate_after_export"] = {"rc": after["rc"], "problems": listed.group(1).strip()[:300] if listed else None}
    if resume_error:
        problems.append("resume returned an error: " + resume_error.group(1)[:120])
    if r["hang"]:
        problems.append("HANG: the example did not end inside its limit")
    elif r["rc"] != 0:
        problems.append(f"exit code {r['rc']}")
    if len(facts.get("tracks", [])) != 2:
        problems.append(f"{len(facts.get('tracks', []))} segments")
    for track in facts.get("tracks", []):
        if track["length_s"] is None or abs(track["length_s"] - segment_ms / 1000) > 1.2:
            problems.append(f"segment {track['track']} is {track['length_s']} s for {segment_ms / 1000} s")
    if row["validate"] and row["validate"]["rc"] != 0 and not row.get("only_needs_remux"):
        problems.append("project does not validate: " + str(row.get("validate_problems"))[:160])
    for key in ("pause_ms_took", "resume_ms_took", "stop_ms_took"):
        if row[key] is not None and row[key] > 5000:
            problems.append(f"{key} {row[key]} ms")
    if double and second and second.group(1) == "ok" and first_stop and first_stop.group(1) == "ok":
        row["both_stops_ok"] = True
    if row["log_flags"]:
        problems.append("log: " + ", ".join(row["log_flags"]))
    row["problems"] = problems
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("item", choices=["retire", "quit", "stops", "pause", "resume", "start", "clistart", "pairs", "chase"])
    ap.add_argument("--cap")
    ap.add_argument("--bench")
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--iterations", type=int, default=20)
    ap.add_argument("--stim")
    ap.add_argument("--budget-s", type=float, default=0, help="stop starting iterations after this many seconds")
    ap.add_argument("--repeat-seed", type=int, default=0, help="run this one iteration seed every time")
    ap.add_argument("--seed-list", default="", help="pairs: these iteration seeds, comma separated")
    ap.add_argument("--reps", type=int, default=1, help="pairs: how many times each seed runs per tree")
    ap.add_argument("--cap-main", default="")
    ap.add_argument("--cap-head", default="")
    ap.add_argument("--cap-s2", default="")
    ap.add_argument("--bench-main", default="")
    ap.add_argument("--bench-head", default="")
    ap.add_argument("--bench-s2", default="")
    ap.add_argument("--pause", type=int, default=0, help="chase: pause-arm recordings per tree in this job")
    ap.add_argument("--healthy", type=int, default=0, help="chase: healthy recordings per tree in this job")
    ap.add_argument("--streak", type=int, default=0, help="chase: streak-seed recordings per tree in this job")
    ap.add_argument("--offset", type=int, default=0, help="chase: where this job starts in the streak seed cycle")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    rows_path = os.path.join(a.out, "rows.jsonl")
    stim = None
    if a.stim and a.item in ("pause", "resume", "start"):
        stim_dir = os.path.join(a.out, "stim")
        os.makedirs(stim_dir, exist_ok=True)
        stim = subprocess.Popen([sys.executable, a.stim, "--scene", "scroll", "--out", stim_dir, "--stop-file",
                                 os.path.join(stim_dir, "STOP")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(4)
    if a.item == "chase":
        caps = {"main": a.cap_main, "head": a.cap_head, "s2": a.cap_s2}
        sid = screen_id(a.cap_head, home_env(os.path.join(a.out, "home0"))) if a.cap_head else None
        seeds = [int(v) for v in a.seed_list.split(",") if v.strip()]
        order = 0

        def one(kind, arm, seed, slot, runner):
            nonlocal order
            order += 1
            a.cap = caps[arm]
            run_dir = os.path.join(a.out, "runs", f"chase-{kind}-{slot}-{arm}")
            os.makedirs(run_dir, exist_ok=True)
            started_at = time.time()
            try:
                row = runner(run_dir)
            except Exception as error:
                row = {"problems": [f"harness error: {type(error).__name__}: {error}"[:400]]}
            row.update({"item": "chase", "arm": arm, "slot": slot, "slot_kind": kind, "order": order, "job": a.seed,
                        "seed": seed, "wall_start_epoch": round(started_at, 3)})
            row.pop("project", None)
            with open(rows_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
            print(time.strftime("%H:%M:%S"), "order", order, kind, slot, arm, "seed", seed, json.dumps(
                {k: row.get(k) for k in ("kind", "mode", "rc", "exit_after_stop_s", "gap_ms", "studio_stopped_ms",
                                         "length_minus_asked_s", "problems")})[:300], flush=True)
            slow = (row.get("gap_ms") or 0) > 600 or (row.get("exit_after_stop_s") or 0) > 3.5 or row.get("hang") \
                or (row.get("stop_ms_took") or 0) > 600 or (row.get("pause_ms_took") or 0) > 600 \
                or any(v is None or v < -0.3 for v in row.get("segment_minus_asked_s") or [])
            for path in glob.glob(os.path.join(run_dir, "**", "*.cap"), recursive=True) + glob.glob(os.path.join(run_dir, "joined-*.mp4")):
                if os.path.isdir(path):
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    os.remove(path)
            if not slow and order > 6:
                shutil.rmtree(run_dir, ignore_errors=True)

        benches = {"main": a.bench_main, "head": a.bench_head, "s2": a.bench_s2}
        for slot in range(max(a.healthy, a.streak, a.pause)):
            if slot < a.pause:
                seed = a.seed * 1000003 + 500000 + slot
                trees = [t for t in ("main", "head", "s2") if benches[t]]
                trees = trees[slot % len(trees):] + trees[:slot % len(trees)]
                for arm in trees:
                    one("pause", arm, seed, slot, lambda run_dir, seed=seed, arm=arm: pause_plain_iteration(
                        a, random.Random(seed), seed, run_dir, benches[arm]))
            if slot < a.healthy:
                seed = a.seed * 1000003 + slot
                mode = "studio" if slot % 2 == 0 else "instant"
                trees = [t for t in ("main", "head", "s2") if caps[t]]
                trees = trees[slot % len(trees):] + trees[:slot % len(trees)]
                for arm in trees:
                    one("healthy", arm, seed, slot, lambda run_dir, seed=seed, mode=mode: healthy_iteration(
                        a, random.Random(seed), seed, run_dir, sid, mode))
            if slot < a.streak:
                seed = seeds[(a.offset + slot) % len(seeds)]
                trees = ["main", "head"] if slot % 2 == 0 else ["head", "main"]
                for arm in trees:
                    def streak(run_dir, seed=seed):
                        row = retire_iteration(a, random.Random(seed), seed, run_dir, sid, False)
                        row["kind"] = "streak " + str(seed)
                        return row
                    one("streak", arm, seed, slot, streak)
        return
    if a.item == "pairs":
        caps = {"main": a.cap_main, "head": a.cap_head}
        sid = screen_id(a.cap_head, home_env(os.path.join(a.out, "home0")))
        order = 0
        for rep_index in range(a.reps):
            for position, seed in enumerate(int(v) for v in a.seed_list.split(",") if v.strip()):
                arms = ["main", "head"] if (position + rep_index) % 2 == 0 else ["head", "main"]
                for arm in arms:
                    order += 1
                    a.cap = caps[arm]
                    run_dir = os.path.join(a.out, "runs", f"pairs-{seed}-{rep_index}-{arm}")
                    os.makedirs(run_dir, exist_ok=True)
                    try:
                        row = retire_iteration(a, random.Random(seed), seed, run_dir, sid, False)
                    except Exception as error:
                        row = {"item": "pairs", "seed": seed, "problems": [f"harness error: {type(error).__name__}: {error}"[:400]]}
                    row.update({"item": "pairs", "arm": arm, "rep": rep_index, "order": order})
                    with open(rows_path, "a", encoding="utf-8") as f:
                        f.write(json.dumps(row) + "\n")
                    print(time.strftime("%H:%M:%S"), "order", order, "seed", seed, "rep", rep_index, arm, json.dumps(
                        {k: row.get(k) for k in ("mode", "phase_at_stop", "rc", "exit_after_stop_s", "failed_frames", "replaced", "problems")})[:300],
                        "length", (row.get("project") or {}).get("length_s"), "asked", row.get("asked_s"), flush=True)
                    for path in glob.glob(os.path.join(run_dir, "**", "*.cap"), recursive=True) + glob.glob(os.path.join(run_dir, "joined-*.mp4")):
                        if os.path.isdir(path):
                            shutil.rmtree(path, ignore_errors=True)
                        else:
                            os.remove(path)
        return
    sid = screen_id(a.cap, home_env(os.path.join(a.out, "home0"))) if a.item not in ("pause", "resume", "start") else None
    t0 = time.time()
    kept = 0
    for index in range(a.iterations):
        if a.budget_s and time.time() - t0 > a.budget_s:
            print("budget used, stopping at iteration", index, flush=True)
            break
        seed = a.repeat_seed or (a.seed * 1000003 + index)
        rng = random.Random(seed)
        run_dir = os.path.join(a.out, "runs", f"{a.item}-{seed}-{index}" if a.repeat_seed else f"{a.item}-{seed}")
        os.makedirs(run_dir, exist_ok=True)
        started = time.time()
        try:
            if a.item in ("retire", "quit"):
                row = retire_iteration(a, rng, seed, run_dir, sid, a.item == "quit")
            elif a.item == "stops":
                row = stops_iteration(a, rng, seed, run_dir, sid)
            elif a.item == "clistart":
                row = clistart_iteration(a, rng, seed, run_dir, sid)
            else:
                row = pause_iteration(a, rng, seed, run_dir, race=a.item if a.item in ("resume", "start") else False)
        except Exception as error:  # the harness failing is a row too, never a stuck job
            row = {"item": a.item, "seed": seed, "problems": [f"harness error: {type(error).__name__}: {error}"[:400]]}
        row["index"] = index
        row["iteration_s"] = round(time.time() - started, 1)
        with open(rows_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
        print(time.strftime("%H:%M:%S"), "seed", seed, "problems", row.get("problems"), json.dumps(
            {k: row.get(k) for k in ("mode", "plan", "phase_at_stop", "rc", "exit_after_stop_s", "loss", "notice", "outcome", "loss_ms",
                                     "double_stop", "stoppers", "worker_gone_after_s")})[:300], flush=True)
        keep = bool(row.get("problems")) or index < 2
        for path in glob.glob(os.path.join(run_dir, "**", "*.cap"), recursive=True) + [os.path.join(run_dir, "tmp")]:
            if os.path.isdir(path) and not (row.get("problems") and kept < 4):
                shutil.rmtree(path, ignore_errors=True)
        for path in glob.glob(os.path.join(run_dir, "joined-*.mp4")):
            os.remove(path)
        if keep:
            kept += 1
        else:
            shutil.rmtree(run_dir, ignore_errors=True)
    if stim:
        open(os.path.join(a.out, "stim", "STOP"), "w").close()
        try:
            stim.wait(timeout=15)
        except subprocess.TimeoutExpired:
            stim.kill()


if __name__ == "__main__":
    main()
