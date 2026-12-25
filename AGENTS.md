# Super-Cortex agent instructions

Follow the binding feature-development standard in `/home/xibalba/.hermes/WORKFLOW.md`.
Do feature work in an `xb-wt` worktree; never develop in the read-only base
checkout under `~/Projects/super-cortex`.

## Validation target: deployed first

When validating anything associated with the Integrity Protocol, validate the
deployed/cloud version first. A localhost result does not prove deployed
behavior. For Super-Cortex, the current deployed target is
<https://cortex-managed-pilot.onrender.com>; discover the current URL from the
service/deployment configuration rather than assuming a host.

Package tests and other non-live checks may run locally. Use localhost for
live-stack validation only when Super-Cortex or the component under test has
no deployed/cloud version, the deployed host is unavailable, or the work is
explicitly validating an undeployed local change. State which target was used
and why any localhost fallback was necessary. Verify hostname and service
identity, not merely a port or process name.
