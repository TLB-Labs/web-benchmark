# Dataset revisions

Each revision directory holds the exact generator manifest as `manifest.json.gz` and the benchmark-host evidence as `record.json`. The record contains dataset inputs, row counts, attachment size bands, the logical manifest SHA-256, the physical snapshot ID and archive hashes, and per-attempt restore stage timings and free bytes.

The HTTP runtime fixture used the core-scaling allocation, PostgreSQL and RustFS on the Ryzen 9 9900X benchmark host with ext4 NVMe on 3 December 2026. Preparation independently generated each revision twice, streamed the load, verified all rows and objects, and ran `VACUUM (ANALYZE)` before archiving. Each scale had three durable restores with the host page cache retained.

| Dataset revision | Generation 1 / 2 (s) | PostgreSQL tables and indexes (bytes) | Offline archives (bytes) | Restore to ready, median (min–max) (s) |
| --- | ---: | ---: | ---: | ---: |
| [Small 1](small/v1/record.json) | 4.79 / 5.02 | 128,581,632 | 415,774,720 | 2.66 (2.64–2.68) |
| [Growth 1](growth/v1/record.json) | 43.13 / 43.98 | 1,336,664,064 | 3,829,309,440 | 6.25 (6.20–7.18) |
| [Enterprise 1](enterprise/v1/record.json) | 332.16 / 328.67 | 10,266,697,728 | 18,816,512,000 | 19.77 (19.68–25.95) |
| [Small 2](small/v2/record.json) | 4.84 / 4.80 | 128,516,096 | 415,713,280 | 2.72 (2.70–2.73) |
| [Growth 2](growth/v2/record.json) | 44.32 / 44.48 | 1,334,099,968 | 3,824,885,760 | 7.48 (6.34–7.55) |
| [Enterprise 2](enterprise/v2/record.json) | 357.24 / 343.15 | 10,242,097,152 | 18,819,031,040 | 26.20 (25.56–27.56) |

Enterprise revision 1 tables and indexes occupied 10,266,697,728 bytes (9.56 GiB) after analysis, 2.39 times the 4,294,967,296-byte PostgreSQL shared buffer setting. The largest organisation produced 62,000 completion commands and 1,922,000 completion notifications in each revision.

Revision 2 uses the published counts, organisation sizes, work order state shares and attachment size bands. A seeded 20% of in-progress work orders have only done or cancelled tasks, including at least one done task. A separate 20% have a blocked task. Both shares use largest remainder per organisation. Selected active projects have enough headroom to approve either of their two highest-value drafts. Viewer memberships retain unread assignment notifications from closed work they completed as Technicians.

To check a logical manifest, compare the SHA-256 of the decompressed bytes with `manifestSha256` in its record.

```sh
gzip -dc datasets/enterprise/v1/manifest.json.gz | sha256sum
```
