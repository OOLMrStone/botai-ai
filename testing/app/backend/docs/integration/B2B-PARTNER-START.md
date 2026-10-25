# B2B partner runtime

This backend is included under `testing/app/backend` in a checkout of
`botai-ai` on `main`, together with the matching frontend and partner bootstrap.
See the canonical [testing application instructions](../../../prompt.md).
The bootstrap builds the current saved source files and public FIPI fixture package. No existing runtime,
credentials, provider key, database dump or private upload is needed or shared.

Host prerequisites are Python 3, Git, Docker with Compose v2 and a local Unix
Docker socket. The frontend needs the Node version documented beside its source.
Java 21 and Python/Pillow dependencies are built in containers. Windows users
run the shell scripts in WSL with Docker Desktop integration.

The default profile preserves the existing sandbox: project `botai-b2b-local`,
private directory `runtime/b2b-local`, frontend port 13004, API port 18086 and
Mailpit port 18027. For an independent clean-clone check alongside that sandbox,
set `B2B_LOCAL_INSTANCE=partner-check` on **every** command. This selects project
`botai-b2b-local-partner-check`, private directory
`runtime/b2b-local-partner-check` and ports 13014/18096/18037 respectively.
Only these two profiles are accepted; `scripts/b2b-local/common.py` is the
canonical profile definition. Containers, images, networks and volumes are
separate. All published ports bind only to 127.0.0.1.

From the `botai-ai` root, run `python3 run_testing.py` (equivalently,
`python3 testing/app/run.py up`). It initializes credentials once, exports saved
AI files, builds immutable AI/backend/PDF images and frontend, pulls pinned
infrastructure images, starts the selected profile and seeds public fixtures
when needed. No commit, clean checkout, separate AI approval/export or model
request is required. Existing provider mode, accounts and works are preserved.

Then use `python3 testing/app/run.py verify` for the mock HTTP workflow.
`enable-live --accept-paid-requests` explicitly enables real requests after
verification; `disable-live` returns the same build to mock. Add
`--instance partner-check` to each launcher command for the second profile.
The single `build-proof.json` contract binds saved sources and actual immutable
images. Verification and acceptance receipts refer to its `buildId`; old
acceptance never selects images. See [the contract](../../../README.md).

Use `scripts/b2b-local/compose.sh` for all runtime commands; do not merge this
compose file with another environment. For a legacy sibling runtime, prefer
`testing/app/run.py`, which resolves its owner while using current control scripts. Account passwords are in the selected
private directory's `credentials.json`. The student uses
`alexey.smirnov@math.example`; expert and developer views use
`maria.orlova@math.example`, each through its own hostname/session.

The frontend routes are `/school` on `student.localhost`, `/grade` on
`expert.localhost`, and `/grade/dev` on `dev.localhost`, on the selected frontend
port. Set its `BACKEND_URL` to the selected loopback API address.

Mock mode needs no provider key and does not assess mathematical correctness.
Real-provider activation is separate and explicit; existing live runtimes are
never silently switched by this startup command.
