# Security Policy

## Supported versions

Security fixes land on `main` and ship in the next release. Please reproduce
issues against `main` (or the latest release tag) before reporting.

## Reporting a vulnerability

Please do **not** open a public GitHub issue for security vulnerabilities.

Email **jacob@xibalbasolutions.com** with:

- a description of the issue and its impact,
- reproduction steps or a proof of concept,
- affected versions/commits, if known.

We aim to acknowledge reports within a few business days and to coordinate a
fix and disclosure timeline with you. Please do not test against deployments
you do not own, and do not access or modify other people's data.

## Scope notes

- Never commit credentials, private keys, real connection strings, or personal
  data. Demo/example keys and identities in fixtures are fictional.
- Authentication, tenant isolation, redaction (PII/PHI), and the provenance
  chain are security-sensitive: expect maintainer review on changes there.
