# Kubernetes failures

## CrashLoopBackOff
Evidence: a container repeatedly exits and Kubernetes backs off restarting it. This is a symptom, not a root cause. Check `kubectl logs POD --previous`, exit code and `kubectl describe pod POD`. Validate command, configuration, dependency access and startup time. Correct the underlying failure in a review branch and verify readiness after rollout.

## ImagePullBackOff
Evidence: events show pull failures, unauthorized registry access, unknown tag or missing image. Inspect pod events, exact immutable image reference, registry reachability and imagePullSecrets. Confirm image exists before changing manifests. Never paste registry credentials into logs.

## OOMKilled
Evidence: container lastState termination reason OOMKilled (often exit 137). Compare memory working set and configured limit. Investigate leaks and workload size before changing resources. Review any resource changes separately. Verify memory under load and that restarts stop.

## Pending pods
Evidence: scheduler events show insufficient CPU/memory, unbound PVCs, taints or affinity restrictions. Describe the pod and inspect node allocatable resources. Confirm scheduling constraints before adjusting capacity or resource requests.

## Readiness probe failures
Evidence: probe failed events, zero ready replicas, HTTP response status or connection timeout. Check /health path, named port, startup time and dependencies. Do not disable checks to force a release healthy. A failed new rollout should restore the previous verified release.

## Liveness probe failures
Evidence: repeated liveness probe failures followed by restarts. Compare startup time with initial delay and application logs. Use a startup probe for slow boot where appropriate. Verify the process can serve requests before tuning thresholds.
