# NEXORA generation benchmark

Measures how often NEXORA turns a written requirement into a working application, end to end through its real HTTP
API: scope, generation, static checks, approval, runtime and (for web apps) the browser. Everything that decides
success is written by hand and fixed before any generation; the generating model never sees the tests.

No run has happened yet. Results go to `docs/research/generation-benchmark/` (see its README).

## Contents

| Path | What |
|---|---|
| `specs/*.json` | 22 specs, one per application. Schema: `spec.schema.json`; checked by `tests/test_generation_benchmark.py` |
| `acceptance/test_<spec>.py` | Hand-written acceptance tests, one file per spec, with shared `conftest.py` and `support.py` |
| `reference/<spec>/` | A hand-written reference implementation of every spec, plus deliberately broken variants |
| `reference/manifest.json` | What each reference or variant must score per stage |
| `selfcheck.py` | Runs the tests against the references in the validation image, to prove the tests themselves |
| `../../scripts/run_generation_benchmark.py` | The runner (drives NEXORA's API, appends attempts) |
| `../../scripts/summarize_generation_benchmark.py` | Rates with Wilson 95% intervals over the full denominator |

## Specs

A spec fixes, before generation: `id`, `profile`, the `requirement` (sent to NEXORA verbatim as the prompt), the
approved `scope` (sent to `POST /api/generation-plans/manual`, so no model writes the scope), the `api_contract`
(method, path, request and response shape, success and error status codes, including 404 for unknown ids and 422 for
invalid input), `ui_actions` for web specs (what the user does by visible label, role or text, and the backend call the
action must send), the narrow `viewport`, `allowed_dependencies`, `timeout_seconds` (generation polling and the
sandbox Job's deadline) and `repair_budget` (the most NEXORA repair rounds a counted success may use).

The scope's `acceptance_checks` are a few concrete HTTP examples from the contract. They are visible to the model, as
any approved contract is, and NEXORA's runtime check replays them. The acceptance test files are not sent to NEXORA.

### Distribution

| Profile | Specs | Why |
|---|---|---|
| `fastapi-web` | 12 | The full-stack profile NEXORA advertises (`/api/generation-capabilities`): browser UI plus API, tested in a browser |
| `fastapi-hello` | 6 | The advertised API profile |
| `fastapi-tasks` | 2 | Supported by the generator (`TEMPLATES`) but not advertised: CRUD starter adaptation |
| `fastapi-notes` | 2 | As above, with a different starter |

Web specs are weighted most because they exercise every stage. All four profiles are real generator templates; no spec
asks for a stack NEXORA does not support. Categories covered (each in several specs): CRUD, validation,
search/filter, empty states, unknown ids, form submit, navigation, API integration, persistence, error handling and
responsive layout. Persistence means in-process: data survives requests and page reloads while the app runs. Durable
storage is not tested because no profile supports it (the sandbox workspace is read-only and the app is restarted
between stages).

## How the tests are written

- From the spec only. API tests use `httpx` against `NEXORA_BASE_URL`; they know methods, paths, fields and status
  codes, never an implementation's internals.
- Browser tests use Playwright with the labels, button names and texts the requirement states (matched
  case-insensitively), never ids or classes. Each UI action runs inside `expect_call`, which fails unless the action
  sends the spec's request to the backend (network interception). A page that only changes local state, or calls a
  different endpoint, fails even if it looks right. Where it matters, the test also reads the API to confirm the change
  was stored.
- Each web spec has a narrow-viewport test at the spec's `viewport` (375x740): no horizontal scrolling and the required
  controls inside the screen width.
- Requests to any other origin are aborted and recorded; uncaught page errors are recorded.
- Tests share one running app per stage, so they create their own uniquely named data. An empty-state test is the first
  test of its stage in the file (pytest keeps file order), and every stage starts a fresh app process.
- Tests may import only `support`, `pytest` and a few standard-library modules (checked by the unit tests).

To add a spec: write `specs/<id>.json`, write `acceptance/test_<id with underscores>.py` with `SPEC_ID = "<id>"`,
write `reference/<id>/` and a manifest entry, run the unit tests and the self-check, and only then run the benchmark.
Changing a spec or its tests after results exist starts a new series: every attempt records the digests of both.

## Where the tests run

Only inside NEXORA's existing validation sandbox; nothing generated runs on the host. The validation image
(`kubernetes/platform/validation.Containerfile`) contains the acceptance files at `/opt/nexora-acceptance`, Playwright
1.64.1 (hash-locked in `validation-requirements.lock`, driven by the image's pinned Node) and Debian's
`chromium-headless-shell` 156 from the same Debian snapshot as the other images.

`POST /api/projects/{id}/acceptance-validation` (`backend/api/acceptance.py`, operator only, approved exact source
only) takes a spec id and starts the usual restricted Job (no service-account token, deny-all NetworkPolicy, non-root,
read-only root and source, bounded CPU and memory) with that spec selected. The harness in
`backend/services/artifact_validation.py` reports three stages, each `passed`, `failed`, `skipped` or `not_run` with a
reason:

| Harness stage | Checks |
|---|---|
| `static` | JavaScript syntax (`node --check`) and the generated project's own tests |
| `runtime` | App startup, `/health`, OpenAPI, local browser assets, the scope's HTTP examples, then the spec's API tests against a fresh app |
| `browser` | The spec's Playwright tests against a fresh app (web specs; `skipped` for API profiles) |

It also prints the SHA-256 of the acceptance files it ran, which the runner compares with the repository's. The result
is stored as an `acceptance` check; it never replaces the `runtime` check that publishing requires.

## Self-check (before trusting the tests)

```sh
docker build --platform linux/amd64 -f kubernetes/platform/validation.Containerfile -t nexora-validation:bench .
python benchmarks/generation/selfcheck.py --image nexora-validation:bench
```

Each reference must pass every stage; each broken variant must fail where the manifest says (for example a page that
keeps tasks in local state must fail `browser` while passing `runtime`). The script also checks that the image's test
digest equals the repository's. `--mount-tests` runs the working copy's tests instead (while editing tests),
`--only id,...` limits the cases.

## Running on the VM

The deployed validation image must contain the same tests as your checkout (deploy first; the runner records a
mismatch per attempt). Copy the specs and scripts to the VM and run there, where the backend Service is reachable:

```sh
P=<gcp-project>
tar czf /tmp/nexora-bench.tgz benchmarks/generation scripts/run_generation_benchmark.py scripts/summarize_generation_benchmark.py
gcloud compute scp --zone asia-south1-b --tunnel-through-iap --project $P /tmp/nexora-bench.tgz nexora-vm:/tmp/
gcloud compute ssh nexora-vm --zone asia-south1-b --tunnel-through-iap --project $P
```

On the VM:

```sh
mkdir -p ~/nexora-bench && cd ~/nexora-bench && tar xzf /tmp/nexora-bench.tgz
export NEXORA_API="http://$(sudo k3s kubectl -n nexora get svc nexora-backend -o jsonpath='{.spec.clusterIP}'):8000"
read -rs NEXORA_TOKEN && export NEXORA_TOKEN   # an operator token; never put it on the command line
python3 scripts/run_generation_benchmark.py --repeats 3                 # all specs, NEXORA's default model
python3 scripts/run_generation_benchmark.py --specs web-task-board,api-polls --repeats 1   # a subset
python3 scripts/run_generation_benchmark.py --resume docs/research/generation-benchmark/<timestamp>   # after an interruption
python3 scripts/summarize_generation_benchmark.py docs/research/generation-benchmark/<timestamp>
```

Add `--model <ollama model>` to pin a model (a resumed run must use the same one). `--attempt-release` additionally
runs NEXORA's own runtime validation and publishes a GitHub pull request for each full pass; it is off by default and
should only be used with a dedicated release target. Generation jobs run one at a time on NEXORA's worker, so a full
run takes roughly (specs x repeats x generation time); plan for hours.

Copy the run directory back and commit it unchanged:

```sh
gcloud compute scp --recurse --zone asia-south1-b --tunnel-through-iap --project $P \
  nexora-vm:~/nexora-bench/docs/research/generation-benchmark/<timestamp> docs/research/generation-benchmark/
```

## What counts as success

An attempt succeeds only if every required stage passed: scope saved, generation job completed, NEXORA's static
results clean, approval accepted (NEXORA's syntax and security gate), runtime passed, and for `fastapi-web` the browser
stage passed; and the job used no more repair rounds than the spec's `repair_budget`.

- A web spec whose API passes but whose browser stage fails is a failure. It is reported separately as an API-only
  pass and never counted as full-stack success.
- First-attempt success: success with zero repair rounds. Success after repair: success with one or more.
- Every attempt is in the denominator: failures, rejections (approval refused), timeouts (generation polling past the
  spec's budget, or the sandbox Job's deadline) and platform errors (NEXORA unreachable or the sandbox unavailable).
  Platform errors are shown separately but not removed.
- Rates are reported with 95% Wilson score intervals, per profile, for web full-stack and for API-only profiles.
- Model calls and tokens are recorded as `null`: NEXORA's generation job API does not expose them. Repair rounds come
  from the job's `timing.admission_attempts`.

Format example of a summary row (no figures; a real run fills them in):

```text
| Group | Success | First attempt | After repair | Timeouts | Rejected |
| Full-stack web (browser stage required) | k/n = p% (95% CI low-high%) | ... | ... | ... | ... |
```

## Limits

- Passing these tests shows the contract and the listed UI actions work; it does not prove arbitrary correctness,
  accessibility or security.
- Tests for the specs were proven against the hand-written references in a local Docker run of the validation image,
  not yet in the cluster.
- Chromium runs without its own sandbox inside the restricted pod (the pod is the sandbox).
