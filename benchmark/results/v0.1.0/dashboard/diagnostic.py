"""Paired final build and stock. No client-level cache or query rewrites."""

import contextlib
import resource
import os
from collections import Counter
def counters():
    out={}
    for metric in ('cpu.stat','memory.events'):
        try:
            for line in Pth('/sys/fs/cgroup/'+metric).read_text().splitlines():
                k,v=line.split()
                out[metric+'.'+k]=int(v)
        except OSError:
            pass
    for metric in ('cpu','memory','io'):
        try:
            for line in Pth('/sys/fs/cgroup/'+metric+'.pressure').read_text().splitlines():
                out[metric+'.'+line.split()[0]]=int(line.split('total=')[-1])
        except OSError:
            pass
    r=resource.getrusage(resource.RUSAGE_SELF)
    out.update(major_faults=r.ru_majflt,blocks_in=r.ru_inblock,blocks_out=r.ru_oublock)
    return out
from pathlib import Path as Pth
offset=int(os.environ.get('OFFSET',0))

import hashlib
import json
import os
import platform
import random
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb
from fixture import digest, insert, orders, setup, ships

if not __debug__:
    raise RuntimeError("Run without Python optimization to enable parity checks")

here = Path(__file__).resolve().parent
binary = Path(os.environ.get("BINARY", here / "stacktakt_optimizer.duckdb_extension")).resolve()
sha = hashlib.sha256(binary.read_bytes()).hexdigest()
old = Path(os.environ.get("PREVIOUS",here/"previous/stacktakt_optimizer.duckdb_extension")).resolve()
old_sha=hashlib.sha256(old.read_bytes()).hexdigest()
assert old_sha=="5257329e5ae115246eb19141a89e7918b8dd63f98159aef2382e59b96d1216ef"
remote = "CODEBUILD_BUILD_ID" in os.environ
if remote or "EXPECTED_SHA256" in os.environ:
    assert sha == os.environ["EXPECTED_SHA256"], "Wrong candidate"
assert duckdb.__version__ == "2.0.1"
inputs = {
    fn: hashlib.sha256((here / fn).read_bytes()).hexdigest()
    for fn in ("verify.py", "dashboard.sql", "pages.json", "fixture.py")
}
queries = [
    q.strip() for q in (here / "dashboard.sql").read_text().split(";") if q.strip()
]
pages = json.loads((here / "pages.json").read_text())
unique = {}
seen = set()
for page_name, ids in pages.items():
    unique[page_name] = [i for i in ids if i not in seen]
    seen.update(ids)
assert len(seen) == len(queries) == 20
assert sum(map(len, pages.values())) == 26
modes = ["stock","expanded","shared"]
settings = {"shared":"shared","expanded":"expanded"}
events = ["rollup_hit","range_hit","hit", "fill", "skip", "exact_hit", "exact_fill", "exact_skip"]
tag = os.environ.get("CASE", "all")
assert tag in ("main", "contrast", "writes", "all")
assert os.environ.get("CACHE", "1") == "1" and os.environ.get("WIDTHS", "4") == "4"
n = int(os.environ.get("LINES", "60000"))
reps = int(os.environ.get("REPS", "1"))
assert n in (60000, 10000000, 100000000, 250000000)
assert 1 <= reps <= 4 and (tag != "writes" or n == 10000000)
if remote:
    import boto3

    bucket = os.environ["FIXTURES"]
    assert (
        bucket == os.environ["APPROVED_BUCKET"]
        and os.environ["AWS_REGION"] == "us-west-2"
    )
    uid = os.environ["CODEBUILD_BUILD_ID"].split(":")[-1]
    s3 = boto3.client("s3")
    prefix = f"s3://{bucket}/runs/data/{uid}/{n}/"
else:
    prefix = "files/"

with duckdb.connect() as d:
    for ext in (("httpfs", "aws", "ducklake") if remote else ("ducklake",)):
        if remote:
            d.execute("INSTALL " + ext)
        d.execute("LOAD " + ext)
    versions = dict(d.execute(
        "select extension_name,extension_version from duckdb_extensions() where loaded"
    ).fetchall())
print("VERSIONS", duckdb.__version__, platform.libc_ver(), versions)
print("BINARY", sha, tag, n, reps)


def net(c):
    rows = c.execute("""select request.type,response.status,
        try_cast(coalesce(response.headers['Content-Length'],response.headers['content-length']) AS BIGINT)
        from duckdb_logs_parsed('HTTP')""").fetchall()
    sizes = [n for k, s, n in rows if k == "GET" and s and s.endswith(("_200", "_206"))]
    assert None not in sizes
    http_counts = c.execute("""select floor(epoch(timestamp)-epoch(min(timestamp) over ()))::int as second, response.status from duckdb_logs_parsed('HTTP')""").fetchall()
    return dict(
        duration_us=c.execute("""select count(request.duration_us),max(request.duration_us),sum(request.duration_us),quantile_cont(request.duration_us,0.99),max(request.duration_ms) from duckdb_logs_parsed('HTTP')""").fetchone(),
        http_counts=sorted((second,code,count) for (second,code),count in Counter(http_counts).items()),
        gets=len(sizes),
        heads=sum(k == "HEAD" for k, s, n in rows),
        bytes=sum(sizes),
        responses=len(rows),
    )


@contextlib.contextmanager
def connect(mode):
    with duckdb.connect(
        "control.db",
        config={
            "threads": 2,
            "memory_limit": "4GB",
            "allow_unsigned_extensions": mode in settings,
        },
    ) as c:
        c.execute("LOAD ducklake")
        if remote:
            c.execute("LOAD httpfs; LOAD aws")
            c.execute(
                f"CREATE TEMPORARY SECRET bench_key (TYPE s3, PROVIDER credential_chain, REGION 'us-west-2', SCOPE '{prefix}')"
            )
        c.execute("SET enable_external_file_cache=true")
        if mode in settings:
            c.execute("LOAD '" + str(old if mode=="expanded" else binary).replace("'", "''") + "'")
        else:
            assert not c.execute(
                "from duckdb_extensions() where loaded and extension_name='stacktakt_optimizer'"
            ).fetchall()
        c.execute(f"ATTACH 'ducklake:meta.db' AS lake (DATA_PATH '{prefix}')")
        if mode != "setup":
            c.execute("USE lake;CALL enable_logging('HTTP')")
        yield c


def config(r, m):
    r.execute("USE lake")
    if m in settings:
        r.execute("SET stacktakt_optimizer_scope='trusted_instance'")
        r.execute(
            "SET stacktakt_optimizer_tables='lake.gold.fact_order_lines,lake.gold.fact_shipments'"
        )
        r.execute(f"SET stacktakt_optimizer_mode='{settings[m]}'")
        r.execute("SET stacktakt_optimizer_trace=true")


results = []
requests = 0
refs = {}


def record(c, row):
    global requests
    row.update(net(c), lines=n, filecache=True)
    requests += row["responses"]
    assert requests < 450000, "request guard"
    if remote and row["phase"] == "fresh" and row["mode"] == "stock":
        assert row["bytes"] > 0
    for items in row["outputs"].values():
        for index, d in items:
            k = (row["version"], index)
            if row["mode"] == "stock":
                refs.setdefault(k, d)
            if k in refs:
                assert refs[k] == d, (k, row["mode"])
    results.append(row)
    print(
        "ROW", len(results), row["mode"], row["shape"], row["phase"],
        round(row["wall"], 4), requests, row["hit"], row["exact_hit"],
    )


def run(c, pool, m, rep, width, shape, phase, spec, writer=False):
    order = list(spec)
    random.Random(333 + rep).shuffle(order)
    gate = threading.Barrier(len(order) + 1, timeout=75) if writer else None

    timings={}
    samples=[]
    stop=threading.Event()
    def sample():
        while not stop.wait(0.25):
            samples.append([round(time.perf_counter()-t0,4),round(time.process_time()-cpu,4)])
    def page(p):
        with c.cursor() as r:
            config(r, m)
            r.execute("BEGIN")
            v = r.execute(
                "select max(snapshot_id) from ducklake_snapshots('lake')"
            ).fetchone()[0]
            r.execute("select 1 from lake.gold.fact_order_lines limit 1").fetchone()
            if gate:
                gate.wait()
            # Every configuration submits each original statement to DuckDB.
            timings[p]=[[-1,time.perf_counter()-t0]]
            a=[]
            for i in spec[p]:
                a.append((i,digest(r,queries[i])))
                timings[p].append([i,time.perf_counter()-t0])
            end = time.perf_counter()
            if writer:
                assert (
                    r.execute("from ducklake_current_snapshot('lake')").fetchone()[0]
                    == v
                )
            r.execute("commit")
            return v, p, a, end

    def write():
        with c.cursor() as w:
            gate.wait()
            first = time.perf_counter()
            w.execute("begin")
            for table, f in [(orders, 1), (ships, 4)]:
                w.execute(insert(table, n // f, 100000 // f))
            w.execute("commit")
            return first, time.perf_counter()

    c.execute("CALL truncate_duckdb_logs()")
    with tempfile.TemporaryFile() as log:
        saved = os.dup(2)
        os.dup2(log.fileno(), 2)
        start_counts=counters()
        sampler=threading.Thread(target=sample,daemon=True)
        t0 = time.perf_counter()
        cpu = time.process_time()
        sampler.start()
        try:
            if writer:
                w = pool.submit(write)
            rows = list(pool.map(page, order))
        finally:
            os.dup2(saved, 2)
            os.close(saved)
        wall = time.perf_counter() - t0
        stop.set()
        cpu = time.process_time() - cpu
        sampler.join()
        totals={k:v-start_counts[k] for k,v in counters().items() if k in start_counts}
        log.seek(0)
        trace = log.read().decode(errors="replace").splitlines()
    assert len(set(r[0] for r in rows)) == 1
    row = dict(
        mode=m,
        counters=totals, samples=samples, timings=timings,
        rep=rep,
        readers=width,
        shape=shape,
        phase=phase,
        wall=wall,
        cpu=cpu,
        version=rows[0][0],
        outputs={p: a for _, p, a, _ in rows},
    )
    if writer:
        first, last = w.result()
        row.update(
            write_s=last - first,
            overlap_s=min(max(x[3] for x in rows), last) - first,
            after=sum(end > last for *_, end in rows),
        )
        assert row["overlap_s"] > 0
    row.update({k: trace.count("STACKTAKT " + k) for k in events})
    record(c, row)
    return row


def compare(width, shape, parts):
    with ThreadPoolExecutor(max_workers=width) as pool:
        for rep in range(reps):
            first=(rep+offset)%3
            for m in modes[first:] + modes[:first]:
                with connect(m) as c:
                    for phase, spec in parts:
                        run(c, pool, m, rep, width, shape, phase, spec)


def writes():
    with ThreadPoolExecutor(max_workers=5) as pool:

        def take(c, m, phase):
            return run(c, pool, m, 0, 4, "write", phase, pages, phase == "during")

        with connect("stock") as c:
            a = take(c, "stock", "before")
        with connect("shared") as c:
            b = take(c, "shared", "during")
            c1 = take(c, "shared", "after")
        with connect("stock") as c:
            d = take(c, "stock", "after")
        assert a["version"] == b["version"] < c1["version"] == d["version"]
        assert a["outputs"] == b["outputs"] != c1["outputs"] == d["outputs"]


with tempfile.TemporaryDirectory() as td, contextlib.chdir(td):
    with connect("setup") as c:
        setup(c, n)
    if tag in ("main", "all"):
        compare(4, "full", [("fresh", pages), ("repeat", pages)])
    if tag in ("contrast", "all"):
        compare(4, "unique", [("fresh", unique)])
        compare(
            1, "different",
            [
                ("fresh", {"seed": [11, 16]}),
                ("changed", {"next": [12, 14, 17, 19]}),
            ],
        )
        compare(
            4, "mixed",
            [
                ("fresh", {p: ids[: max(1, len(ids) // 2)] for p, ids in pages.items()}),
                ("mixed", pages),
            ],
        )
    if n == 10000000 and tag in ("contrast", "all", "writes"):
        writes()

for row in results:
    for lst in row["outputs"].values():
        for i, d in lst:
            assert refs[row["version"], i] == d
payload = json.dumps(
    dict(
        case=tag, offset=offset, machine=platform.machine(), libc=platform.libc_ver(), cpu_model=next((x.split(':')[-1].strip() for x in Path('/proc/cpuinfo').read_text().splitlines() if x.startswith('model name')),None), previous=old_sha, engine=duckdb.__version__, binary=sha, versions=versions,
        inputs=inputs, lines=n, reps=reps, remote=remote, rows=results,
    )
)
if remote:
    s3.put_object(
        Bucket=bucket, Key="runs/data/" + uid + "/results.json", Body=payload.encode()
    )
else:
    Path(os.environ.get("LOCAL_RESULT", "local.json")).write_text(payload)
print("SUCCESS", len(results), requests)
