import multiprocessing
import os
import signal
import sys
import tempfile
import time
import traceback
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import psycopg

DATABASE_URL = os.environ["DATABASE_URL"]
POLL_SECONDS = float(os.environ.get("POLL_SECONDS") or 60)
# Measured peak ~840 MB per worker on a 7-minute track, plus headroom; hour-long mixes need more.
WORKER_MEM_MB = int(os.environ.get("WORKER_MEM_MB") or 1024)
MODEL_NAME = "discogs-effnet-bs64-1"
MIN_PLAYLIST = 5
TOP_K = 3
ARTIST_BONUS = 0.1
# Share of other playlists' tracks allowed to clear a playlist's threshold.
FALSE_POSITIVE_RATE = 0.05

_conn = _model = None


def _read(path):
    try:
        with open(path) as f:
            return f.read().split()
    except OSError:
        return None


def cpu_count():
    # Affinity covers --cpuset-cpus; --cpus is a CFS quota that only the cgroup files show.
    n = len(os.sched_getaffinity(0))
    quota, period = _read("/sys/fs/cgroup/cpu.max") or (
        (_read("/sys/fs/cgroup/cpu/cpu.cfs_quota_us") or ["-1"])[0],
        (_read("/sys/fs/cgroup/cpu/cpu.cfs_period_us") or ["1"])[0],
    )
    if quota in ("max", "-1"):
        return n
    # Rounded down: a worker on a fractional core would only be throttled.
    return min(n, max(1, int(quota) // int(period)))


def mem_available_mb():
    with open("/proc/meminfo") as f:
        avail = next(int(l.split()[1]) * 1024 for l in f if l.startswith("MemAvailable:"))
    # /proc/meminfo shows the host's memory, not the container's limit.
    v2 = os.path.exists("/sys/fs/cgroup/cgroup.controllers")
    d = "/sys/fs/cgroup/" if v2 else "/sys/fs/cgroup/memory/"
    limit = _read(d + ("memory.max" if v2 else "memory.limit_in_bytes"))
    used = _read(d + ("memory.current" if v2 else "memory.usage_in_bytes"))
    # "max" (v2) or ~2^63 (v1) means no limit.
    if limit and used and limit[0] != "max" and int(limit[0]) < avail:
        # Inactive page cache is reclaimable, so it is not counted as used, as in docker stats.
        stat, key = _read(d + "memory.stat") or [], "inactive_file" if v2 else "total_inactive_file"
        cached = int(stat[stat.index(key) + 1]) if key in stat else 0
        avail = int(limit[0]) - (int(used[0]) - cached)
    return avail // 2**20


def worker_count():
    if os.environ.get("WORKERS"):
        return int(os.environ["WORKERS"])
    return max(1, min(cpu_count(), mem_available_mb() // WORKER_MEM_MB))


def _init_worker():
    global _conn, _model
    # Imported here so the long-running main process never loads TensorFlow.
    import essentia
    from essentia.standard import TensorflowPredictEffnetDiscogs

    essentia.log.warningActive = essentia.log.infoActive = False
    _conn = psycopg.connect(DATABASE_URL, autocommit=True)
    # PartitionedCall:1 is the 1280-d embedding layer, per the Essentia model docs.
    _model = TensorflowPredictEffnetDiscogs(graphFilename=f"/models/{MODEL_NAME}.pb", output="PartitionedCall:1")


def embed(track_id):
    from essentia.standard import MonoLoader

    row = _conn.execute("select data from track where id = %s", (track_id,)).fetchone()
    if row is None:  # deleted since it was listed
        return False
    try:
        with tempfile.NamedTemporaryFile(suffix=".mp3") as f:
            f.write(row[0])
            f.flush()
            # The model was trained on 16 kHz mono.
            audio = MonoLoader(filename=f.name, sampleRate=16000, resampleQuality=4)()
        v = _model(audio).mean(axis=0)
    except Exception as e:
        print(f"track {track_id}: {e}", flush=True)
        return False
    _conn.execute(
        "update track set embedding = %s::real[], embedding_model = %s where id = %s",
        ((v / np.linalg.norm(v)).tolist(), MODEL_NAME, track_id),
    )
    return True


def embed_new():
    with psycopg.connect(DATABASE_URL) as conn:
        todo = [r[0] for r in conn.execute("select id from track where embedding_model is distinct from %s", (MODEL_NAME,))]
    if not todo:
        return
    workers = min(worker_count(), len(todo))
    print(f"embedding {len(todo)} tracks: {workers} workers ({cpu_count()} cpus, {mem_available_mb()} MB available)", flush=True)
    # TensorFlow sizes its thread pools from the host's cores when the worker imports it,
    # ignoring Docker's --cpus; these variables are read at that import.
    threads = str(max(1, cpu_count() // workers))
    os.environ |= {"TF_NUM_INTRAOP_THREADS": threads, "TF_NUM_INTEROP_THREADS": "1", "OMP_NUM_THREADS": threads}
    with ProcessPoolExecutor(
        # TensorFlow deadlocks in a forked child once loaded in the parent.
        workers, mp_context=multiprocessing.get_context("spawn"), initializer=_init_worker
    ) as pool:
        for i, _ in enumerate(pool.map(embed, todo), 1):
            print(f"{i}/{len(todo)} embedded", flush=True)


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
        # Negatives are tracks placed in other playlists (any user's): approximate, some may still fit.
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
        # Only the best match may be suggested: a track that fits one playlist best but
        # not well enough must not fall through to a weaker one that it barely clears.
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
        if fp != last_fingerprint:
            suggestions = suggest(conn)
            write(conn, suggestions)
            print(f"{len(suggestions)} open suggestions", flush=True)
    return fp


def main():
    # As PID 1 in a container, Python would otherwise ignore docker stop's SIGTERM.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    if sys.argv[1:] == ["once"]:
        poll(None)
        return
    fp = None
    while True:
        try:
            fp = poll(fp)
        except Exception:
            traceback.print_exc()
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
