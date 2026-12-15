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
[vex-backend](https://github.com/VexWave/vex-backend)'s schema, which the
backend applies when it starts: start the backend first.

## Docker

Runs next to the backend, against the same database:

```sh
curl -o docker-compose.yml https://raw.githubusercontent.com/VexWave/vex-analyser/main/docker-compose.prod.yml
nano docker-compose.yml                 # configuration
docker compose up -d
```

| Command                                       | What it does               |
| --------------------------------------------- | -------------------------- |
| `docker compose logs -f analyser`             | Follow what it embeds      |
| `docker compose pull && docker compose up -d` | Update to the latest image |

It sizes itself to the machine: one worker per core the container may use,
each needing about 1 GB of RAM while tracks are being embedded, and none in
between.

## Configuration

| Variable        | Default        | What it does                                  |
| --------------- | -------------- | --------------------------------------------- |
| `DATABASE_URL`  | _required_     | The backend's Postgres connection string.     |
| `POLL_SECONDS`  | `60`           | How often to look for new tracks and changes. |
| `WORKERS`       | _cores and RAM_ | Fixed number of embedding workers.           |
| `WORKER_MEM_MB` | `1024`         | RAM reserved per worker when sizing the pool. |

## Development

Needs Docker: Essentia ships no Windows build.

```sh
cp .env.example .env                                         # configuration
docker compose run --rm analyser                             # the service
docker compose run --rm analyser python analyser.py once     # one pass, then exit
```

From a container, `localhost` is the container itself: `.env` points at
`host.docker.internal` for a database on the host. `docker-compose.yml` mounts
this folder, so edits need no rebuild.

| Command                  | What it does                            |
| ------------------------ | --------------------------------------- |
| `scripts/release.sh`     | Tag a version, which publishes the image |
