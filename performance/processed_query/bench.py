# /// script
# requires-python = ">=3.12"
# dependencies = ["cachetools", "clickhouse-connect", "matplotlib", "nats-py", "numpy"]
# ///
"""Compare the old and the new deploy: time of GET /processed, and CPU and memory of each component.

uv run bench.py old     start the old stack, load the data, measure, remove the stack
uv run bench.py new     same for the new stack, with Data-Storage/src as it is in this checkout
                        and one ClickHouse without Keeper, because the old stack has only one
uv run bench.py old training   only time a training read: every slice, one day, all pages
uv run bench.py plot    draw the charts from the CSV files
"""
import asyncio
import csv
import http.client
import importlib
import json
import math
import os
import random
import re
import shutil
import statistics
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

import clickhouse_connect
import nats
import numpy as np

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results.csv"
RESOURCES = HERE / "resources.csv"
TRAINING = HERE / "training.csv"
WORK = Path.home() / ".cache/aion-bench"

COMMITS = {"old": "425ed08", "new": "e9e5c76"}

# shortcut: fixed dates so both stacks get the same data, move END forward if it gets older than 80 days
END = int(datetime(2026, 12, 28, 12, tzinfo=timezone.utc).timestamp())
DAYS = 7
START = END - DAYS * 86400
WINDOW, STEP = 60, 20
SLICES = 10
METRICS = {
    "PERF_DATA": ["thrputUl_mbps", "thrputDl_mbps", "minThrputUl_mbps", "minThrputDl_mbps",
                  "maxThrputUl_mbps", "maxThrputDl_mbps", "pdb_ms", "pdbDl_ms"],
    "UE_MOBILITY": ["latitude", "longitude", "speed"],
}
GROUPS = [(str(1 + i % 3), f"{i:06d}", "internet", event) for i in range(SLICES) for event in METRICS]
TARGET = GROUPS[10]

SIZES = range(10, 1001)
REPS = int(os.getenv("REPS", "7"))
MODES = ("range", "all")
LIVE_SECONDS = int(os.getenv("LIVE_SECONDS", "300"))
LIVE_RECORDS_PER_SECOND = 1000

API_PORT, CH_PORT, NATS_PORT, NATS_HTTP_PORT = 18000, 18123, 14222, 18222
PASSWORD = "bench"
ENV = {
    "CLICKHOUSE_DB": "analytics", "CLICKHOUSE_USER": "bench", "CLICKHOUSE_PASSWORD": PASSWORD,
    "CLICKHOUSE_HOST": "clickhouse", "CLICKHOUSE_HTTP_PORT": "8123", "CLICKHOUSE_TCP_PORT": "9000",
    "INFLUX_PORT": "8086", "INFLUX_INIT_MODE": "setup", "INFLUX_ADMIN_USER": "bench",
    "INFLUX_ADMIN_PASSWORD": "bench-password", "INFLUX_ORG": "bench", "INFLUX_BUCKET": "bench",
    "INFLUX_TOKEN": "bench-token", "NATS_URL": "nats://nats:4222", "SLIDE_INTERVAL": str(STEP), "SLIDE_INTERVAL_60": str(STEP),
    "POLICY_ENABLED": "false", "POLICY_FAILOPEN": "true", "POLICY_SERVICE_URL": "http://policy-service:8788",
    "ENCRYPTION_ENABLED": "false", "DEV_MODE": "true", "RAW_RETENTION_DAYS": "365",
}


def log(text):
    print(f"{time.strftime('%H:%M:%S')} {text}", flush=True)


def sh(*args, **kwargs):
    return subprocess.run(args, check=True, text=True, **kwargs)


# ---- stack

def prepare(deploy):
    """Extract the commit and turn its own compose files into an isolated project."""
    WORK.mkdir(mode=0o700, parents=True, exist_ok=True)
    src = WORK / deploy
    if deploy == "new":
        shutil.rmtree(src, ignore_errors=True)  # Data-Storage may have changed since the last run
    if not src.exists():
        src.mkdir(parents=True)
        repo = sh("git", "rev-parse", "--show-toplevel", cwd=HERE, capture_output=True).stdout.strip()
        tar = subprocess.run(["git", "archive", COMMITS[deploy]], cwd=repo, check=True, capture_output=True).stdout
        subprocess.run(["tar", "-x", "-C", str(src)], input=tar, check=True)
        if deploy == "new":
            diff = sh("git", "diff", COMMITS["new"], "--", "Data-Storage/src", cwd=repo, capture_output=True).stdout
            sh("patch", "-p1", "-d", str(src), input=diff, capture_output=True)
            remove_replication(src / "Data-Storage")

    project = f"aion-bench-{deploy}"
    merged = {"name": project, "services": {}, "volumes": {}}
    files = {"Data-Storage/docker-compose.yml": None, "Infra/middleware.yaml": {"nats", "nats-init"}}
    if deploy == "old":
        files["Data-Processor/docker-compose.yml"] = None
    for file, keep in files.items():
        out = sh("docker", "compose", "-p", project, "-f", str(src / file), "config", "--no-consistency", "--format", "json",
                 env={**os.environ, **ENV}, capture_output=True).stdout
        config = json.loads(out)
        merged["volumes"] |= config.get("volumes", {})
        merged["services"] |= {k: v for k, v in config["services"].items() if keep is None or k in keep}

    if deploy == "new":
        for name in ("clickhouse-keeper", "clickhouse-2"):
            del merged["services"][name]
        del merged["services"]["clickhouse"]["depends_on"]

    ports = {"data-storage": [f"127.0.0.1:{API_PORT}:8000"], "clickhouse": [f"127.0.0.1:{CH_PORT}:8123"],
             "nats": [f"127.0.0.1:{NATS_PORT}:4222", f"127.0.0.1:{NATS_HTTP_PORT}:8222"]}
    for name, service in merged["services"].items():
        service.pop("container_name", None)
        service.pop("ports", None)
        if name in ports:
            service["ports"] = ports[name]
        if name in ("clickhouse", "data-storage", "processor1"):
            service.setdefault("depends_on", {})["nats-init"] = {"condition": "service_completed_successfully"}
    merged["networks"] = {"nwdaf-network": {"name": project}}
    path = WORK / f"{deploy}.json"
    path.write_text(json.dumps(merged))
    return ["docker", "compose", "-f", str(path)]


def remove_replication(storage):
    """Same tables without Replicated engines, which need Keeper."""
    for file in (storage / "sql").iterdir():
        text = re.sub(r"Replicated(\w*MergeTree)\('[^']*', '\{server_uuid\}'(?:, )?", r"\1(", file.read_text())
        assert "Replicated" not in text, file
        file.write_text(text)
    (storage / "sql/04_catch_up.sh").unlink()
    dockerfile = storage / "docker/Dockerfile.clickhouse"
    lines = dockerfile.read_text().splitlines(keepends=True)
    dockerfile.write_text("".join(line for line in lines if "replication.xml" not in line))


def check_nothing_else_runs():
    engines = [[]]
    if Path("/var/run/docker.sock").exists():
        engines.append(["-H", "unix:///var/run/docker.sock"])  # DOCKER_HOST may point to Podman
    names = [n for e in engines for n in sh("docker", *e, "ps", "--format", "{{.Names}}", capture_output=True).stdout.split()]
    others = [n for n in names if not n.startswith("buildx_buildkit")]
    if others:
        sys.exit(f"stop these containers first: {others}")


def client():
    return clickhouse_connect.get_client(host="127.0.0.1", port=CH_PORT, username="bench", password=PASSWORD,
                                         send_receive_timeout=1800, autogenerate_session_id=False)


# ---- data

def samples(group, day):
    """One record per second. The same group and day always give the same values."""
    rng = np.random.default_rng([GROUPS.index(group), day])
    names = METRICS[group[3]]
    base = 50 + 10 * np.arange(len(names))
    return names, np.round(rng.normal(base, 8, size=(86400, len(names))), 3)


def load_raw(group):
    sst, sd, dnn, event = group
    ch = client()
    for day in range(DAYS):
        names, values = samples(group, day)
        times = [START + day * 86400 + s for s in range(86400)]
        n = len(times)
        ch.insert("analytics.raw",
                  [times, times, [uuid.uuid4() for _ in times], [sst] * n, [sd] * n, [dnn] * n, [event] * n,
                   [dict(zip(names, row)) for row in values.tolist()]],
                  column_names=["timestamp", "ingested_at", "record_id", "snssai_sst", "snssai_sd", "dnn", "event", "metrics"],
                  column_type_names=["DateTime('UTC')", "DateTime('UTC')", "UUID", *["LowCardinality(String)"] * 4,
                                     "Map(LowCardinality(String), Float64)"],
                  column_oriented=True)
    return DAYS * 86400


def old_code(service, module):
    """Both services name their package src, so forget the other one first."""
    for name in [m for m in sys.modules if m == "src" or m.startswith("src.")]:
        del sys.modules[name]
    sys.path.insert(0, str(WORK / "old" / service))
    try:
        return importlib.import_module(module)
    finally:
        sys.path.pop(0)


def load_processed(group):
    """Run the old Data-Processor and Data-Storage code over the records, without NATS in between."""
    TimeWindowManager = old_code("Data-Processor", "src.time_window_manager").TimeWindowManager
    transform_processor_output = old_code("Data-Storage", "src.services.clickhouse").transform_processor_output

    sst, sd, dnn, event = group
    tags = {"snssai_sst": sst, "snssai_sd": sd, "dnn": dnn}
    windows = []
    manager = TimeWindowManager(WINDOW, on_window_complete=windows.append, slide_interval=STEP)
    manager.set_initial_watermark(START)
    ch = client()
    for day in range(DAYS):
        names, values = samples(group, day)
        for second, row in enumerate(values.tolist()):
            t = START + day * 86400 + second
            if t > START and t % STEP == 0:
                run(manager.advance_watermark(t))
            manager.ingest({"timestamp": t, "event": event, "tags": tags, "metrics": dict(zip(names, row))})
        if day == DAYS - 1:
            run(manager.advance_watermark(END))
        rows = [transform_processor_output(w) for w in windows if w["window_start"] >= START]
        windows.clear()
        ch.insert("analytics.processed", [list(r.values()) for r in rows], column_names=list(rows[0]))
    return DAYS * 86400


def run(coroutine):
    try:
        coroutine.send(None)
    except StopIteration:
        return
    raise RuntimeError("advance_watermark was not expected to wait")


def load(deploy):
    ch = client()
    if deploy == "new":
        ch.command("SYSTEM STOP VIEW analytics.blocks_10s_mv")
    with ProcessPoolExecutor(10) as pool:
        total = sum(pool.map(load_raw if deploy != "old" else load_processed, GROUPS))
    log(f"{total:,} records loaded")

    if deploy != "old":
        ch.command("SYSTEM START VIEW analytics.blocks_10s_mv")
        ch.command("SYSTEM REFRESH VIEW analytics.blocks_10s_mv")
        ch.command("SYSTEM WAIT VIEW analytics.blocks_10s_mv")

    table = "blocks_10s" if deploy != "old" else "processed"
    quiet = 0
    while quiet < 5:
        busy = ch.query("SELECT count() FROM system.merges").result_rows[0][0]
        quiet = 0 if busy else quiet + 1
        time.sleep(3)
    expected = len(GROUPS) * (DAYS * 8640 if deploy != "old" else (DAYS * 86400 - WINDOW) // STEP + 1)
    rows = ch.query(f"SELECT count() FROM analytics.{table}").result_rows[0][0]
    parts = ch.query(f"SELECT count() FROM system.parts WHERE active AND table = '{table}'").result_rows[0][0]
    log(f"{table}: {rows:,} rows in {parts} parts")
    if rows != expected:
        sys.exit(f"expected {expected:,} rows")


# ---- measure

def url(mode, n):
    start = END - WINDOW - (n - 1) * STEP if mode == "range" else START
    sst, sd, dnn, event = TARGET
    return "/api/v1/processed?" + urlencode({
        "start_time": start, "end_time": END, "limit": n, "window_duration_seconds": WINDOW,
        "snssai_sst": sst, "snssai_sd": sd, "dnn": dnn, "event": event})


def check_same_answer(deploy):
    """Both deploys must return the same windows, or the times cannot be compared."""
    conn = http.client.HTTPConnection("127.0.0.1", API_PORT, timeout=120)
    for mode in MODES:
        conn.request("GET", url(mode, 1000))
        rows = json.loads(conn.getresponse().read())
        assert len(rows) == 1000
        path = WORK / f"answer-{mode}.json"
        if deploy == "old":
            path.write_text(json.dumps(rows))
            continue
        for a, b in zip(json.loads(path.read_text()), rows, strict=True):
            for key in ("window_start_time", "window_end_time"):
                assert a[key][:19] == b[key][:19], (key, a[key], b[key])
            assert a["sample_count"] == b["sample_count"] == WINDOW
            for metric in METRICS[TARGET[3]]:
                for stat in ("mean", "min", "max", "std", "count"):
                    k = f"{metric}_{stat}"
                    assert math.isclose(a[k], b[k], rel_tol=1e-6), (k, a[k], b[k])
        log(f"{mode}: same 1000 windows as the old deploy")


def read_rows(path, without):
    if not path.exists():
        return []
    with path.open() as f:
        return [r for r in list(csv.reader(f))[1:] if r[0] != without]


def time_requests(deploy, jobs):
    warm_up = [(-1, *job[1:]) for job in jobs[:100]]
    lines = sh("docker", "run", "--rm", "-i", "--network", f"aion-bench-{deploy}",
               "-v", f"{HERE / 'client.py'}:/client.py:ro", "python:3.11-slim", "python", "/client.py",
               input=json.dumps(warm_up + jobs), capture_output=True).stdout.splitlines()
    return [[deploy, *line.split(",")] for line in lines]


def measure(deploy):
    check_same_answer(deploy)
    kept = read_rows(RESULTS, deploy)
    with RESULTS.open("w", newline="") as f:
        out = csv.writer(f)
        out.writerow(["deploy", "mode", "windows", "rep", "ms", "bytes"])
        out.writerows(kept)
        for rep in range(REPS):
            jobs = [(rep, mode, n, url(mode, n)) for mode in MODES for n in SIZES]
            random.Random(rep).shuffle(jobs)
            began = time.time()
            out.writerows(time_requests(deploy, jobs))
            f.flush()
            log(f"repetition {rep + 1}/{REPS} took {time.time() - began:.0f}s")


def measure_training(deploy):
    """Page through one day of every slice, 1000 windows at a time, like training a model does."""
    total = SLICES * ((86400 - WINDOW) // STEP + 1)
    jobs = [(rep, "training", min(1000, total - offset), "/api/v1/processed?" + urlencode({
        "start_time": END - 86400, "end_time": END, "limit": 1000, "offset": offset,
        "window_duration_seconds": WINDOW, "event": "PERF_DATA"}))
        for rep in range(3) for offset in range(0, total, 1000)]
    kept = read_rows(TRAINING, deploy)
    rows = time_requests(deploy, jobs)
    with TRAINING.open("w", newline="") as f:
        out = csv.writer(f)
        out.writerow(["deploy", "mode", "windows", "rep", "ms", "bytes"])
        out.writerows(kept + rows)
    seconds = [sum(float(r[4]) for r in rows if r[3] == str(rep)) / 1000 for rep in range(3)]
    log(f"training read of {total:,} windows: {statistics.median(seconds):.1f}s")


# ---- resources

class Sampler:
    """Read CPU and memory of every container from its cgroup, every 2 seconds."""

    def __init__(self, deploy, compose):
        self.deploy, self.rows, self.phase, self.stop = deploy, [], None, threading.Event()
        ids = sh(*compose, "ps", "--format", "{{.Service}} {{.ID}}", "--no-trunc", capture_output=True).stdout.split()
        names = {"processor1": "data-processor"}
        self.groups = {}
        for service, container in zip(ids[::2], ids[1::2]):
            pid = sh("docker", "inspect", "-f", "{{.State.Pid}}", container, capture_output=True).stdout.strip()
            cgroup = Path(f"/proc/{pid}/cgroup").read_text().strip().split("::")[1]
            self.groups[names.get(service, service)] = Path("/sys/fs/cgroup" + cgroup)
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while not self.stop.wait(2):
            if self.phase:
                self.read()

    def read(self):
        now = time.time()
        for name, path in self.groups.items():
            cpu = int(path.joinpath("cpu.stat").read_text().split()[1]) / 1e6
            stat = dict(line.split() for line in path.joinpath("memory.stat").read_text().splitlines())
            memory = int(path.joinpath("memory.current").read_text()) - int(stat["inactive_file"])
            self.rows.append([self.deploy, self.phase, name, f"{now:.1f}", f"{cpu:.3f}", f"{memory / 2**20:.1f}"])

    def start(self, phase):
        self.phase = phase
        self.read()

    def end(self):
        self.read()
        self.phase = None

    def save(self):
        self.stop.set()
        kept = read_rows(RESOURCES, self.deploy)
        with RESOURCES.open("w", newline="") as f:
            out = csv.writer(f)
            out.writerow(["deploy", "phase", "component", "time", "cpu_seconds", "memory_mb"])
            out.writerows(kept + self.rows)


async def send_live(deploy):
    """Send records through NATS like Ingestion does, a list per message."""
    nc = await nats.connect(f"nats://127.0.0.1:{NATS_PORT}")
    js = nc.jetstream()
    rng = random.Random(1)
    per_second = LIVE_RECORDS_PER_SECOND // len(GROUPS)
    began = time.time()
    for i in range(LIVE_SECONDS * per_second):
        await asyncio.sleep(max(0, began + i / per_second - time.time()))
        records = [{"record_id": str(uuid.UUID(int=rng.getrandbits(128))), "timestamp": int(time.time()), "event": event,
                    "tags": {"snssai_sst": sst, "snssai_sd": sd, "dnn": "live"},
                    "metrics": {m: round(rng.gauss(50, 8), 3) for m in METRICS[event]}} for sst, sd, _, event in GROUPS]
        if deploy == "old":  # the old Ingestion did not send it and InfluxDB rejects it
            for record in records:
                del record["record_id"]
        await js.publish("aion.raw", json.dumps(records).encode())
    log(f"{LIVE_SECONDS * per_second * len(GROUPS):,} live records sent in {time.time() - began:.0f}s")
    await nc.close()


def live(deploy):
    asyncio.run(send_live(deploy))
    time.sleep(60)  # both stacks close their last windows
    conn = http.client.HTTPConnection("127.0.0.1", NATS_HTTP_PORT)
    conn.request("GET", "/jsz?consumers=true")
    for account in json.loads(conn.getresponse().read())["account_details"]:
        for stream in account["stream_detail"]:
            for c in stream.get("consumer_detail") or []:
                log(f"{c['stream_name']}/{c['name']}: {c['num_pending']} waiting, {c['num_ack_pending']} not confirmed")
    table, total = ("blocks_10s", "sum(sample_count)") if deploy != "old" else ("processed", f"sum(sample_count) / {WINDOW // STEP}")
    stored = client().query(f"SELECT {total} FROM analytics.{table} {'FINAL' if deploy != 'old' else ''} WHERE dnn = 'live'")
    log(f"live records in {table}: {stored.result_rows[0][0]:,.0f}")


def bench(deploy, only_training):
    check_nothing_else_runs()
    compose = prepare(deploy)
    began = time.time()
    try:
        sh(*compose, "up", "-d", "--build", "--wait", "--quiet-pull", *stack_services(compose), capture_output=True)
        wait_for_api()
        log("running: " + sh("docker", "ps", "--format", "{{.Names}}", capture_output=True).stdout.replace("\n", " "))
        load(deploy)
        measure_training(deploy)
        if only_training:
            return
        sampler = Sampler(deploy, compose)
        sampler.start("queries")
        measure(deploy)
        sampler.end()
        sampler.start("live")
        live(deploy)
        sampler.end()
        sampler.save()
    except subprocess.CalledProcessError as e:
        sys.exit(e.stderr)
    finally:
        if not os.getenv("KEEP"):
            subprocess.run([*compose, "down", "-v"], capture_output=True)
    log(f"{deploy} done in {(time.time() - began) / 60:.0f} min")


def stack_services(compose):
    services = sh(*compose, "config", "--services", capture_output=True).stdout.split()
    return [s for s in services if s != "nats-init"]


def wait_for_api():
    for _ in range(60):
        try:
            conn = http.client.HTTPConnection("127.0.0.1", API_PORT, timeout=5)
            conn.request("GET", "/api/v1/processed/fields")
            if conn.getresponse().status == 200:
                return
        except OSError:
            pass
        time.sleep(2)
    sys.exit("the API did not start")


# ---- charts

COLORS = {"old": "#257de0", "new": "#f47230"}
INK, MUTED, GRID = "#191919", "#666666", "#e6e6e6"
COMPONENTS = {"Data-Processor": ["data-processor"], "Data-Storage": ["data-storage"],
              "ClickHouse": ["clickhouse"], "InfluxDB": ["influxdb"]}
COMPONENTS["Total"] = [name for names in COMPONENTS.values() for name in names]


def style(ax, title, axis):
    ax.set_title(title, loc="left", color=INK, fontsize=12)
    ax.spines[["top", "right", "left"]].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.tick_params(colors=MUTED, length=0)
    ax.grid(axis=axis, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def plot():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    times = {}
    with RESULTS.open() as f:
        for r in csv.DictReader(f):
            times.setdefault((r["deploy"], r["mode"]), {}).setdefault(int(r["windows"]), []).append(float(r["ms"]))
    lines = {k: {n: statistics.median(v) for n, v in sorted(d.items())} for k, d in times.items()}
    deploys = [d for d in COMMITS if (d, "range") in lines]
    top = max(max(line.values()) for line in lines.values()) * 1.05
    for deploy in deploys:
        fig, ax = plt.subplots(figsize=(8, 4.5), dpi=150)
        for mode, label, width in (("all", "7 days", 1.2), ("range", "exact range", 2)):
            line = lines[deploy, mode]
            ax.plot(line.keys(), line.values(), color=COLORS[deploy], linewidth=width, alpha=1 if mode == "range" else 0.5)
            ax.annotate(label, (1000, statistics.median(list(line.values())[-30:])), xytext=(6, 0),
                        textcoords="offset points", va="center", color=MUTED, fontsize=9)
        style(ax, {"old": "Old deploy", "new": "New deploy"}[deploy], "y")
        ax.set(xlim=(10, 1000), ylim=(0, top))
        ax.set_xlabel("windows", color=MUTED)
        ax.set_ylabel("ms", color=MUTED)
        fig.tight_layout()
        fig.savefig(HERE / f"{deploy}.png")

    usage = {}
    with RESOURCES.open() as f:
        for r in csv.DictReader(f):
            usage.setdefault((r["deploy"], r["phase"], r["component"]), []).append(
                (float(r["time"]), float(r["cpu_seconds"]), float(r["memory_mb"])))
    requests = {d: sum(len(v) for (dep, _), line in times.items() if dep == d for v in line.values()) for d in deploys}

    def used(deploy, phase, names):
        rows = [usage[deploy, phase, n] for n in names if (deploy, phase, n) in usage]
        if not rows:
            return 0, 0
        cpu = sum(r[-1][1] - r[0][1] for r in rows)
        cpu = cpu / requests[deploy] * 1000 if phase == "queries" else cpu / (rows[0][-1][0] - rows[0][0][0]) * 100
        return cpu, sum(statistics.mean(x[2] for x in r) for r in rows)

    for phase, title in (("live", "CPU (% of one core)"), ("queries", "CPU per query (ms)")):
        fig, axes = plt.subplots(1, 2, figsize=(10, 4.5), dpi=150, sharey=True)
        for panel, (ax, name) in enumerate(zip(axes, (title, "Memory (MB)"))):
            for i, deploy in enumerate(deploys):
                values = [used(deploy, phase, c)[panel] for c in COMPONENTS.values()]
                bars = ax.barh([y + (i - (len(deploys) - 1) / 2) * 0.27 for y in range(len(values))], values, height=0.24,
                               color=COLORS[deploy], label=deploy)
                ax.bar_label(bars, [f"{v:.1f}" if 0 < v < 10 else f"{v:.0f}" if v else "" for v in values],
                             padding=3, color=MUTED, fontsize=8)
            style(ax, name, "x")
            ax.margins(x=0.12)
        axes[0].set_yticks(range(len(COMPONENTS)), COMPONENTS)
        axes[0].invert_yaxis()
        axes[1].legend(frameon=False, labelcolor=MUTED)
        fig.tight_layout()
        fig.savefig(HERE / f"resources_{phase}.png")


if __name__ == "__main__":
    if sys.argv[1:] == ["plot"]:
        plot()
    elif sys.argv[1:2] and sys.argv[1] in COMMITS and sys.argv[2:] in ([], ["training"]):
        bench(sys.argv[1], bool(sys.argv[2:]))
    else:
        sys.exit(__doc__)
