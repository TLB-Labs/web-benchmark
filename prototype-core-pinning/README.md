# PROTOTYPE, throwaway: core pinning repeatability

Answers the ticket "Does core pinning give repeatable measurements on this machine?". Not production code.
Run `python3 bench.py build`, then `bench.py ceiling`, then `bench.py blocks <n>`. Raw results: `results/*.jsonl`.

`results/`: `ceiling` and `calib` (single 8-10 s runs), `user` (10 randomised blocks x 6 conditions, 100 VUs), `ceil2` (3 repetitions).
`user` ran k6 with 100 VUs and dropped iterations in every run. `bench.py` now defaults to 50.
`priv.sh` (boost, energy preference, SMT, cpuset partition, desktop off) needs root and has NOT been run. `analyse.py results/user.jsonl` prints the tables.
