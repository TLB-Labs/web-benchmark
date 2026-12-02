# PROTOTYPE, throwaway
import json,sys,statistics as st
from collections import defaultdict
rows=[json.loads(l) for f in sys.argv[1:] for l in open(f)]
M={"maxH":lambda r:r["max/heavy"]["rps"],"maxL":lambda r:r["max/light"]["rps"],"cpuH":lambda r:r["k6/heavy"]["app_us"],"cpuL":lambda r:r["k6/light"]["app_us"],
"medH":lambda r:r["k6/heavy"]["med"],"p99H":lambda r:r["k6/heavy"]["p99"],"medL":lambda r:r["k6/light"]["med"],"p99L":lambda r:r["k6/light"]["p99"],
"oha99H":lambda r:r["max/heavy"]["p99"],"appcoresH":lambda r:r["max/heavy"]["app_cores"],"drops":lambda r:r["k6/heavy"]["drops"]+r["k6/light"]["drops"],"fails":lambda r:r["k6/heavy"]["fails"]+r["k6/light"]["fails"],
"pgcoresL":lambda r:r["max/light"]["pg_cores"],"g0":lambda r:r["env/heavy"]["g0"],"g1":lambda r:r["env/heavy"]["g1"],"Tctl":lambda r:r["env/heavy"]["Tctl"]}
g=defaultdict(list)
for r in rows: g[r["cond"] if r["tag"]=="user" else r["tag"]].append(r)
for m,f in M.items():
    print(f"\n{m:9}  n   median      min      max     CV%  range%  2nd..9th")
    for c,rs in g.items():
        v=sorted(map(f,rs)); md=st.median(v); cv=100*st.stdev(v)/st.mean(v) if len(v)>1 and st.mean(v) else 0
        print(f"{c:10}{len(v):3}{md:10.3f}{v[0]:10.3f}{v[-1]:10.3f}{cv:8.2f}{100*(v[-1]-v[0])/md if md else 0:8.2f}  {v[min(1,len(v)-1)]:.3f}..{v[-2] if len(v)>1 else v[0]:.3f}")
a={r["block"]:r for r in rows if r["cond"]=="A" and r["tag"]=="user"};b={r["block"]:r for r in rows if r["cond"]=="A2"}
print("\nA/A paired ratios A2/A")
for m in("maxH","maxL","cpuH","cpuL","medH","p99H","medL","p99L"):
    q=sorted(M[m](b[k])/M[m](a[k]) for k in a if k in b)
    print(m,"median %.4f  worst |dev| %.2f%%"%(st.median(q),100*max(abs(x-1) for x in q)))
print("drift: block vs maxH for A",[round(M["maxH"](a[k])) for k in sorted(a)])
