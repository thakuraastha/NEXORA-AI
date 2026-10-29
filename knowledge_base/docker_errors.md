# Docker errors

## Docker build failure
Evidence must include the failed Dockerfile instruction and exit status. Missing COPY paths suggest a build context or .dockerignore issue; package install failures suggest dependency/version/network problems. Reproduce in an isolated build runner. Never grant a generated app the host Docker socket. Verify a rebuilt image with tests, security scan and /health before deployment.

## Cannot connect to the Docker daemon
The Docker CLI cannot reach the engine. Start Docker Desktop on macOS or the docker service on Linux. Verify `docker info`. This says nothing about application correctness.
