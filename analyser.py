import logging
import multiprocessing
import os
import signal
import sys
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from logging.handlers import RotatingFileHandler

import numpy as np
import psycopg

DATABASE_URL = os.environ["DATABASE_URL"]
POLL_SECONDS = float(os.environ.get("POLL_SECONDS") or 60)
WORKER_MEM_MB = int(os.environ.get("WORKER_MEM_MB") or 1024)
LOG_DIR = os.environ.get("LOG_DIR", "/logs")
LOG_LEVEL = os.environ.get("LOG_LEVEL") or "INFO"
MODEL_NAME = "discogs-effnet-bs64-1"
MIN_PLAYLIST = 5
TOP_K = 3
ARTIST_BONUS = 0.1
FALSE_POSITIVE_RATE = 0.05

_conn = _model = None
_failed = set()
log = logging.getLogger("analyser")


def setup_logging():
    handlers, error = [logging.StreamHandler(sys.stdout)], None
    if LOG_DIR:
        try:
            path = os.path.join(LOG_DIR, "analyser.log")
            handlers.append(RotatingFileHandler(path, maxBytes=10 * 2**20, backupCount=5, encoding="utf-8"))
        except OSError as e:
            error = e
    for h in handlers:
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s"))
        log.addHandler(h)
    log.setLevel(LOG_LEVEL.upper())
    if error:
        log.warning("logging to the console only: %s", error)


def _read(path):
    try:
        with open(path) as f:
            return f.read().split()
    except OSError:
        return None


def cpu_count():
    n = len(os.sched_getaffinity(0))
    quota, period = _read("/sys/fs/cgroup/cpu.max") or (
        (_read("/sys/fs/cgroup/cpu/cpu.cfs_quota_us") or ["-1"])[0],
        (_read("/sys/fs/cgroup/cpu/cpu.cfs_period_us") or ["1"])[0],
    )
    if quota in ("max", "-1"):
        return n
    return min(n, max(1, int(quota) // int(period)))


def mem_available_mb():
    with open("/proc/meminfo") as f:
        avail = next(int(l.split()[1]) * 1024 for l in f if l.startswith("MemAvailable:"))
    v2 = os.path.exists("/sys/fs/cgroup/cgroup.controllers")
    d = "/sys/fs/cgroup/" if v2 else "/sys/fs/cgroup/memory/"
    limit = _read(d + ("memory.max" if v2 else "memory.limit_in_bytes"))
    used = _read(d + ("memory.current" if v2 else "memory.usage_in_bytes"))
    if limit and used and limit[0] != "max" and int(limit[0]) < avail:
        stat, key = _read(d + "memory.stat") or [], "inactive_file" if v2 else "total_inactive_file"
        cached = int(stat[stat.index(key) + 1]) if key in stat else 0
        avail = int(limit[0]) - (int(used[0]) - cached)
    return avail // 2**20


def cpu_budget():
    return int(os.environ.get("MAX_CPUS") or max(1, cpu_count() // 2))


def worker_count():
    if os.environ.get("WORKERS"):
        return int(os.environ["WORKERS"])
    return max(1, min(cpu_budget(), mem_available_mb() // WORKER_MEM_MB))


def _init_worker():
    global _conn, _model
    import essentia
    from essentia.standard import TensorflowPredictEffnetDiscogs

    essentia.log.warningActive = essentia.log.infoActive = False
    _conn = psycopg.connect(DATABASE_URL, autocommit=True)
    _model = TensorflowPredictEffnetDiscogs(graphFilename=f"/models/{MODEL_NAME}.pb", output="PartitionedCall:1")


def embed(track_id):
    from essentia.standard import MonoLoader

    start = time.monotonic()
    row = _conn.execute("select title, data from track where id = %s", (track_id,)).fetchone()
    if row is None:
        return track_id, None, "deleted before it was embedded", 0.0
    title, data = row
    try:
        with tempfile.NamedTemporaryFile(suffix=".mp3") as f:
            f.write(data)
            f.flush()
            audio = MonoLoader(filename=f.name, sampleRate=16000, resampleQuality=4)()
        v = _model(audio).mean(axis=0)
    except Exception as e:
        return track_id, title, str(e).strip() or type(e).__name__, time.monotonic() - start
    _conn.execute(
        "update track set embedding = %s::real[], embedding_model = %s where id = %s",
        ((v / np.linalg.norm(v)).tolist(), MODEL_NAME, track_id),
    )
    return track_id, title, None, time.monotonic() - start


def embed_new():
    with psycopg.connect(DATABASE_URL) as conn:
        rows = conn.execute("select id from track where embedding_model is distinct from %s", (MODEL_NAME,))
        todo = [r[0] for r in rows if r[0] not in _failed]
    if not todo:
        return
    n, workers = len(todo), min(worker_count(), len(todo))
    threads = max(1, cpu_budget() // workers)
    log.info("embedding %d tracks with %d workers x %d threads (%d of %d cpus, %d MB available)",
             n, workers, threads, cpu_budget(), cpu_count(), mem_available_mb())
    start = time.monotonic()
    # TensorFlow sizes its thread pools from the host's cores, not Docker's --cpus.
    os.environ |= {"TF_NUM_INTRAOP_THREADS": str(threads), "TF_NUM_INTEROP_THREADS": "1", "OMP_NUM_THREADS": str(threads)}
    with ProcessPoolExecutor(
        # TensorFlow deadlocks in a forked child once loaded in the parent.
        workers, mp_context=multiprocessing.get_context("spawn"), initializer=_init_worker
    ) as pool:
        for i, (track_id, title, error, seconds) in enumerate(pool.map(embed, todo), 1):
            if error:
                # Retried on the next start, not on every poll.
                _failed.add(track_id)
                log.warning("%d/%d failed %r (%s): %s", i, n, title, track_id, error)
            else:
                log.info("%d/%d embedded %r in %.1fs", i, n, title, seconds)
    log.info("embedded %d of %d tracks in %.0fs", n - len(set(todo) & _failed), n, time.monotonic() - start)


def fingerprint(conn):
    return conn.execute(
        "select md5(coalesce(string_agg(x, ',' order by x), '')) from ("
        " select 'p' || playlist_id || ':' || track_id as x from playlist_track"
        " union all select 'a' || artist_id || ':' || track_id from artist_to_track"
        " union all select 'd' || id from playlist_suggestion where dismissed_at is not null"
        " union all select 't' || id from track where embedding_model = %s) s",
        (MODEL_NAME,),
    ).fetchone()[0]


def score(t, members, emb, artists):
    sims = sorted((float(emb[t] @ emb[m]) for m in members), reverse=True)[:TOP_K]
    pl_artists = set().union(*(artists[m] for m in members))
    overlap = len(artists[t] & pl_artists) / len(artists[t]) if artists[t] else 0.0
    return sum(sims) / len(sims) + ARTIST_BONUS * overlap


def suggest(conn):
    rows = conn.execute("select id, user_id, embedding from track where embedding_model = %s", (MODEL_NAME,)).fetchall()
    emb = {t: np.array(e, dtype=np.float32) for t, _, e in rows}
    owner = {t: u for t, u, _ in rows}
    artists = defaultdict(set)
    for t, a in conn.execute("select track_id, artist_id from artist_to_track"):
        artists[t].add(a)
    playlists = defaultdict(set)
    for pid, t in conn.execute("select playlist_id, track_id from playlist_track"):
        if t in emb:
            playlists[pid].add(t)
    dismissed = set(conn.execute("select track_id, playlist_id from playlist_suggestion where dismissed_at is not null"))

    placed = set().union(*playlists.values())
    thresholds = {}
    for pid, m in playlists.items():
        neg = [score(t, m, emb, artists) for t in placed - m]
        if len(m) >= MIN_PLAYLIST and neg:
            thresholds[pid] = float(np.percentile(neg, 100 * (1 - FALSE_POSITIVE_RATE)))

    suggestions = {}
    for t in emb.keys() - placed:
        ranked = [
            (score(t, playlists[pid], emb, artists), pid)
            for pid in thresholds
            if owner[next(iter(playlists[pid]))] == owner[t] and (t, pid) not in dismissed
        ]
        # Only the best match: never fall through to a weaker playlist it barely clears.
        if ranked and (best := max(ranked))[0] >= thresholds[best[1]]:
            suggestions[(t, best[1])] = best[0]
    return suggestions


def write(conn, suggestions):
    with conn.transaction():
        conn.cursor().executemany(
            "insert into playlist_suggestion (track_id, playlist_id, score) values (%s, %s, %s)"
            " on conflict (track_id, playlist_id) do update set score = excluded.score"
            " where playlist_suggestion.dismissed_at is null",
            [(t, pid, s) for (t, pid), s in suggestions.items()],
        )
        conn.execute(
            "delete from playlist_suggestion where dismissed_at is null"
            " and (track_id, playlist_id) not in (select * from unnest(%s::uuid[], %s::int[]))",
            ([t for t, _ in suggestions], [pid for _, pid in suggestions]),
        )


def poll(last_fingerprint):
    embed_new()
    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        fp = fingerprint(conn)
        if fp == last_fingerprint:
            log.debug("nothing changed")
            return fp
        start = time.monotonic()
        old = set(conn.execute("select track_id, playlist_id from playlist_suggestion where dismissed_at is null"))
        suggestions = suggest(conn)
        write(conn, suggestions)
        new = suggestions.keys() - old
        for title, name, score in conn.execute(
            "select t.title, p.name, s.score from playlist_suggestion s"
            " join track t on t.id = s.track_id join playlist p on p.id = s.playlist_id"
            " where (s.track_id, s.playlist_id) in (select * from unnest(%s::uuid[], %s::int[]))",
            ([t for t, _ in new], [pid for _, pid in new]),
        ):
            log.info("suggesting %r for %r (score %.3f)", title, name, score)
        log.info(
            "%d open suggestions (%d new, %d withdrawn) in %.2fs",
            len(suggestions), len(new), len(old - suggestions.keys()), time.monotonic() - start,
        )
    return fp


def main():
    # As PID 1, Python ignores SIGTERM otherwise.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    # Lowest priority, inherited by the workers: whatever else runs on the machine comes first.
    os.nice(19)
    setup_logging()
    log.info(
        "starting: model %s, polling every %gs, up to %d workers on %d of %d cpus (%d MB available)",
        MODEL_NAME, POLL_SECONDS, worker_count(), cpu_budget(), cpu_count(), mem_available_mb(),
    )
    if sys.argv[1:] == ["once"]:
        poll(None)
        return
    fp = None
    try:
        while True:
            try:
                fp = poll(fp)
            except Exception:
                log.exception("poll failed, retrying in %gs", POLL_SECONDS)
            time.sleep(POLL_SECONDS)
    finally:
        log.info("stopping")


if __name__ == "__main__":
    main()
