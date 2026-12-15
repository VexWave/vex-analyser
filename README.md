# VexWave Analyser

Playlist suggestions for [VexWave](https://github.com/VexWave/vex-app).

<p>
  <a href="https://github.com/VexWave/vex-analyser/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/VexWave/vex-analyser/ci.yml?branch=main&label=build"></a>
  &nbsp;
  <a href="https://github.com/VexWave/vex-analyser/tags"><img alt="Latest version" src="https://img.shields.io/github/v/tag/VexWave/vex-analyser?label=version&color=blue"></a>
</p>

Suggests adding a track that is in no playlist yet to the playlist of the same
user it fits best, judged by how the track sounds and who made it. The app shows
the suggestion as a chip on the track's library row, to add or dismiss.

Every minute it embeds tracks that have no embedding yet (Essentia's
Discogs-EffNet, stored on the `track` row) and, when anything changed,
recomputes the suggestions in `playlist_suggestion`. Both are in
[vex-backend](https://github.com/VexWave/vex-backend)'s schema.

## Docker

Deployed with the server: [vex-backend's compose file](https://github.com/VexWave/vex-backend#docker)
runs both, and starts the analyser once the server has applied the schema.

It sizes itself to the machine: half the cores the container may use, at the
lowest CPU priority so the server always comes first, and about 1 GB of RAM per
worker while tracks are being embedded, none in between. `MAX_CPUS` changes the
share.

## Configuration

| Variable        | Default          | What it does                                                                             |
| --------------- | ---------------- | ---------------------------------------------------------------------------------------- |
| `DATABASE_URL`  | _required_       | The backend's Postgres connection string.                                                |
| `POLL_SECONDS`  | `60`             | How often to look for new tracks and changes.                                            |
| `MAX_CPUS`      | _half the cores_ | Cores it may use while embedding, across all workers.                                    |
| `WORKERS`       | _cores and RAM_  | Fixed number of embedding workers.                                                       |
| `WORKER_MEM_MB` | `1024`           | RAM reserved per worker when sizing the pool.                                            |
| `LOG_DIR`       | `/logs`          | Folder for `analyser.log`, rotated at 10 MB with 5 kept. Empty logs to the console only. |
| `LOG_LEVEL`     | `INFO`           | `DEBUG` also logs polls where nothing changed.                                           |

## Development

Needs Docker: Essentia ships no Windows build.

```sh
cp .env.example .env                                         # configuration
docker compose run --rm analyser                             # the service
docker compose run --rm analyser python analyser.py once     # one pass, then exit
```

From a container, `localhost` is the container itself: `.env` points at
`host.docker.internal` for a database on the host. `docker-compose.yml` mounts
this folder, so edits need no rebuild, and writes the log to `logs/`.

| Command              | What it does                             |
| -------------------- | ---------------------------------------- |
| `scripts/release.sh` | Tag a version, which publishes the image |
