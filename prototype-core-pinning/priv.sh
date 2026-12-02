#!/bin/bash
# PROTOTYPE, throwaway. Run as root. priv.sh <blocks>: boost / EPP / SMT / cpuset-partition conditions in random order,
# always restored on exit. priv.sh <blocks> desktop: stops the graphical session first, starts it again at the end.
cd "$(dirname "$0")"; N=$1; B=/sys/devices/system/cpu/cpufreq/boost; SMT=/sys/devices/system/cpu/smt/control
epp(){ for f in /sys/devices/system/cpu/cpu*/cpufreq/energy_performance_preference; do echo $1 > $f; done; }
partoff(){ echo member > /sys/fs/cgroup/proto.slice/cpuset.cpus.partition 2>/dev/null; systemctl stop proto.slice 2>/dev/null; rm -f /run/systemd/system/proto.slice; systemctl daemon-reload; }
restore(){ echo on > $SMT; echo 1 > $B; epp performance; partoff; [ "$D" ] && systemctl start gdm; }
trap restore EXIT
D=$2; [ "$D" ] && { systemctl stop gdm; sleep 20; }
go(){ sudo -u carl env PART=$3 HOME=/home/carl PATH=/home/carl/.local/bin:$PATH python3 bench.py blocks 1 20000 10000 $1 $2; }
for b in $(seq $N); do
 for c in $( [ "$D" ] && echo deskoff deskoff2 || echo "base boost0 epp nosmt part" | tr ' ' '\n' | shuf ); do
  case $c in
   base) go A priv-base;;
   deskoff|deskoff2) go A priv-$c;;
   boost0) echo 0 > $B; sleep 5; go A priv-boost0; echo 1 > $B;;
   epp) epp balance_performance; if [ "$(sort -u /sys/devices/system/cpu/cpu*/cpufreq/energy_performance_preference)" = balance_performance ]; then sleep 2; go A priv-epp; else echo "epp refused, skipped"; fi; epp performance;;
   nosmt) echo off > $SMT; sleep 2; go nosmt priv-nosmt; echo on > $SMT; sleep 2; epp performance;;
   part) printf '[Slice]\nAllowedCPUs=0-5,12-17\n' > /run/systemd/system/proto.slice; systemctl daemon-reload; systemctl start proto.slice
     echo root > /sys/fs/cgroup/proto.slice/cpuset.cpus.partition; cat /sys/fs/cgroup/proto.slice/cpuset.cpus.partition
     go A priv-part 1; partoff;;
  esac
 done
done
