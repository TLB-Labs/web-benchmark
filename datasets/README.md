# Dataset revisions

Each revision directory holds the exact generator manifest as `manifest.json.gz` and the benchmark-host evidence as `record.json`. The record contains dataset inputs, row counts, attachment size bands, the logical manifest SHA-256, the physical snapshot ID and archive hashes, and per-attempt restore stage timings and free bytes.

The HTTP runtime fixture used the core-scaling allocation, PostgreSQL and RustFS on the Ryzen 9 9900X benchmark host with ext4 NVMe on 3 December 2026. Preparation independently generated each revision twice, streamed the load, verified all rows and objects, and ran `VACUUM (ANALYZE)` before archiving. Each scale had three durable restores with the host page cache retained.

| Dataset revision | Generation 1 / 2 (s) | PostgreSQL tables and indexes (bytes) | Offline archives (bytes) | Restore to ready, median (min–max) (s) |
| --- | ---: | ---: | ---: | ---: |
| [Small 1](small/v1/record.json) | 4.79 / 5.02 | 128,581,632 | 415,774,720 | 2.66 (2.64–2.68) |
| [Growth 1](growth/v1/record.json) | 43.13 / 43.98 | 1,336,664,064 | 3,829,309,440 | 6.25 (6.20–7.18) |
| [Enterprise 1](enterprise/v1/record.json) | 332.16 / 328.67 | 10,266,697,728 | 18,816,512,000 | 19.77 (19.68–25.95) |

Enterprise tables and indexes occupied 10,266,697,728 bytes (9.56 GiB) after analysis, 2.39 times the 4,294,967,296-byte PostgreSQL shared buffer setting. The largest organisation produced 62,000 completion commands and 1,922,000 completion notifications.

To check a logical manifest, compare the SHA-256 of the decompressed bytes with `manifestSha256` in its record.

```sh
gzip -dc datasets/enterprise/v1/manifest.json.gz | sha256sum
```
