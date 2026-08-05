# Security policy

## Supported surface

This repository is a hackathon demonstration built around a synthetic corpus. The public site has
two deliberately narrow surfaces:

- an anonymous, GET-only projection of allowlisted synthetic reports; and
- an authenticated launcher for one immutable synthetic scenario.

There is no public arbitrary upload, prompt, database query, or report-write endpoint. Requests that
do not match the pinned scenario and draft hash fail closed.

## Data and secret handling

- Never commit database URLs, passwords, tokens, cloud account or cluster identifiers, presigned
  URLs, private keys, personal email addresses, unpublished drafts, or private corpus excerpts.
- Real TSL/SFH material belongs only in the private ingestion boundary.
- Database credentials are held in AWS Secrets Manager and used by separate least-privilege
  application and report-reader identities.
- S3 buckets block public access; CloudFront reads UI assets through origin access control.
- Audit/report projections redact unsafe model input and configuration rather than exposing raw
  prompts, credentials, or protected source text.

Local tests and `make validate-local` require no credentials and make no AWS, CockroachDB, or model
calls. Do not add secrets to test fixtures or CI variables.

## Reporting a vulnerability

Please use GitHub private vulnerability reporting if it is enabled for the repository. Otherwise,
contact the entrant privately through the hackathon submission page. Do not include real credentials,
private corpus text, or exploit data in a public issue.
