# Contract

The shared OpenAPI contract and behavioural rules.

## Changelog

- **1.2.0** allows rejection or documented last-wins parsing of duplicate JSON
  member names, 400 or 422 validation before 403 for visible targets and
  collections, and 404 or 400 for encoded slashes in path IDs. Invisible
  path targets and collections still return 404. [Issue #221](https://github.com/TLB-Labs/web-benchmark/issues/221)
- **1.1.0** adopted framework-standard multipart parsing and upload handling.
  [PR #124](https://github.com/TLB-Labs/web-benchmark/pull/124)
- **1.0.0** was the initial business API contract.
