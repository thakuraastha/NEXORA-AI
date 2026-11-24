# Generated application

Create a task management API

## Run locally

Python 3.13 required.

```sh
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000/docs for the API. Run `pytest -q` for the generated tests.

## Approved API scope

- Unmodified trusted starter only: fastapi-tasks

## Limitations

- Starter mode does not customize the code to arbitrary prompt requirements.
- CRUD starters use process memory; persistence and authentication require a custom scope.

Tests do not prove every requested behavior. Review before deploying.
