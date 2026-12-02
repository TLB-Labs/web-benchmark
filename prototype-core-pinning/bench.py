#!/usr/bin/env python3
# PROTOTYPE, throwaway. Measures repeatability of pinned runs on this host.
import json,os,random,resource,subprocess as sp,sys,time,glob,threading
H=os.path.dirname(os.path.abspath(__file__)); R=H+"/results"; os.makedirs(R,exist_ok=True)
PORT=8099; WORK=os.environ.get("WORK","400")
G0="0-5,12-17"; G1="6-11,18-23"
CONDS={ # app, pg, gen, network
 "A":   (G0,"6-8,18-20","9-10,21-22","host"),
 "A2":  (G0,"6-8,18-20","9-10,21-22","host"),          # A/A twin
 "swap":(G1,"0-2,12-14","3-4,15-16","host"),
 "1smt":("0-5","6-8,18-20","9-10,21-22","host"),       # app gets cores without siblings
 "nopin":(None,None,None,"host"),
 "nosmt": ("0-5","6-8","9-10","host"),                    # SMT off machine-wide
 "bridge":(G0,"6-8,18-20","9-10,21-22","bridge"),
}
def sh(c,**k): return sp.run(c,shell=True,check=True,capture_output=True,text=True,**k).stdout.strip()
def down(): sp.run("docker rm -fv proto-app proto-pg; docker volume rm proto-pgdata",shell=True,capture_output=True)
def cpus(s):
    o=[]
    for p in s.split(","):
        a,_,b=p.partition("-"); o+=range(int(a),int(b or a)+1)
    return o
def cg(name): 
    i=sh(f"docker inspect -f '{{{{.Id}}}}' {name}")
    return sp.check_output(f"ls -d /sys/fs/cgroup/*/docker-{i}.scope /sys/fs/cgroup/docker-{i}.scope 2>/dev/null|head -1",shell=True,text=True).strip()
def usage(p): return int(open(p+"/cpu.stat").read().split()[1])/1e6
def up(cond):
    app,pg,gen,net=CONDS[cond]; down()
    cp=lambda c:f"--cpuset-cpus {c}" if c else ""
    if net=="host":
        n,host,addr,listen="--network host","127.0.0.1","127.0.0.1:%d"%PORT,"127.0.0.1"
    else:
        sp.run("docker network create proto-net",shell=True,capture_output=True)
        n,host,addr,listen="--network proto-net","proto-pg",":%d"%PORT,"*"
    sh(f"docker run -d --name proto-pg {n} {cp(pg)} -v proto-pgdata:/pgdata --shm-size 1g proto-pg -c listen_addresses='{listen}' -c shared_buffers=1GB")
    time.sleep(3)
    pub=f"-p 127.0.0.1:{PORT}:{PORT}" if net=="bridge" else ""
    par="--cgroup-parent proto.slice" if os.environ.get("PART") else ""
    sh(f"docker run -d --name proto-app {par} {n} {pub} {cp(app)} -e ADDR={addr} -e WORK={WORK} -e DSN='postgres://postgres@{host}/postgres' proto-app")
    time.sleep(2)
    want=set(cpus(app)) if app else set(range(24))
    eff=set(cpus(open(cg("proto-app")+"/cpuset.cpus.effective").read().strip()))
    if eff!=want: raise SystemExit(f"effective cpuset {eff} != {want}")
    sh(f"curl -sf http://127.0.0.1:{PORT}/light")
def pin(gen): return f"taskset -c {gen} " if gen else ""
def k6(cond,path,rate,dur,vus=50,check="1",extra=""):
    gen=CONDS[cond][2]; out="/tmp/proto-k6.json" if False else H+"/.k6.json"
    env=dict(os.environ,URL=f"http://127.0.0.1:{PORT}{path}",RATE=str(rate),DUR=f"{dur}s",OUT=out,VUS=str(vus),CHECK=check)
    a,p=usage(cg("proto-app")),usage(cg("proto-pg")); r0=resource.getrusage(resource.RUSAGE_CHILDREN)
    sp.run(pin(gen)+f"k6 run -q --no-usage-report {extra} {H}/k6.js",shell=True,env=env,capture_output=True)
    r1=resource.getrusage(resource.RUSAGE_CHILDREN); m=json.load(open(out))["metrics"]
    d=m["http_req_duration"]["values"]; n=m["http_reqs"]["values"]["count"]
    return dict(n=n,drops=m.get("dropped_iterations",{"values":{"count":0}})["values"]["count"],
      fails=m.get("checks",{"values":{"fails":None}})["values"]["fails"],med=d["med"],p95=d["p(95)"],p99=d["p(99)"],
      app_us=(usage(cg("proto-app"))-a)*1e6/n,pg_us=(usage(cg("proto-pg"))-p)*1e6/n,
      gen_us=(r1.ru_utime+r1.ru_stime-r0.ru_utime-r0.ru_stime)*1e6/n)
def oha(cond,path,dur,conc=64,q=None):
    gen=CONDS[cond][2]; qa=f"-q {q} --latency-correction" if q else ""
    r0=resource.getrusage(resource.RUSAGE_CHILDREN); a,p=usage(cg("proto-app")),usage(cg("proto-pg"))
    j=json.loads(sh(pin(gen)+f"oha -z {dur}s -c {conc} {qa} --no-tui --output-format json http://127.0.0.1:{PORT}{path}"))
    r1=resource.getrusage(resource.RUSAGE_CHILDREN); s=j["summary"]; n=s["requestsPerSec"]*s["total"]
    return dict(rps=s["requestsPerSec"],ok=s["successRate"],p50=j["latencyPercentiles"]["p50"]*1e3,p99=j["latencyPercentiles"]["p99"]*1e3,
      app_cores=(usage(cg("proto-app"))-a)/s["total"],pg_cores=(usage(cg("proto-pg"))-p)/s["total"],
      gen_us=(r1.ru_utime+r1.ru_stime-r0.ru_utime-r0.ru_stime)*1e6/n)
def env():
    f=lambda i:int(open(f"/sys/devices/system/cpu/cpu{i}/cpufreq/scaling_cur_freq").read())/1e6
    t={}
    for h in glob.glob("/sys/class/hwmon/hwmon*"):
        if open(h+"/name").read().strip()=="k10temp":
            for l in glob.glob(h+"/temp*_label"): t[open(l).read().strip()]=int(open(l.replace("label","input")).read())/1e3
    return dict(g0=sum(f(i) for i in range(6))/6,g1=sum(f(i) for i in range(6,12))/6,**t)
class Samp(threading.Thread):
    def __init__(s): super().__init__(daemon=True); s.v=[]; s.go=True
    def run(s):
        while s.go: s.v.append(env()); time.sleep(1)
    def mean(s): s.go=False; return {k:round(sum(x[k] for x in s.v)/len(s.v),2) for k in s.v[0]}
def one(cond,rates,tag):
    up(cond); oha(cond,"/heavy",5); oha(cond,"/light",5)
    rec=dict(cond=cond,tag=tag,t=time.time(),load=os.getloadavg()[0])
    for path in ("/heavy","/light"):
        s=Samp(); s.start()
        rec["k6"+path]=k6(cond,path,rates[path],15)
        rec["max"+path]=oha(cond,path,10)
        rec["env"+path]=s.mean()
    rec["boost"]=open("/sys/devices/system/cpu/cpufreq/boost").read().strip()
    rec["epp"]=open("/sys/devices/system/cpu/cpu0/cpufreq/energy_performance_preference").read().strip()
    down(); return rec
if __name__=="__main__":
    c=sys.argv[1]
    if c=="build":
        sh(f"docker build -q -t proto-app {H}/app"); sh(f"docker build -q -t proto-pg {H}/pg")
    elif c=="ceiling":
        up("A"); f=open(R+"/ceiling.jsonl","a")
        def w(**k): print(json.dumps(k),flush=True); f.write(json.dumps(k)+"\n"); f.flush()
        oha("A","/heavy",5)
        for path in ("/plain","/light","/heavy"): w(tool="oha",path=path,**oha("A",path,10))
        for path in ("/plain","/light","/heavy"):
            for rate in (2000,5000,10000,15000,20000,30000,40000):
                r=k6("A",path,rate,8); w(tool="k6",path=path,rate=rate,**r)
                if r["drops"]>rate*0.5: break
        for q in (5000,10000): w(tool="oha-rate",path="/light",q=q,**oha("A","/light",8,q=q))
        down()
    elif c=="calib":
        up("A"); f=open(R+"/calib.jsonl","a")
        def w(**k): print(json.dumps(k),flush=True); f.write(json.dumps(k)+"\n"); f.flush()
        oha("A","/light",5)
        for vus in (50,200,1000):
            for rate in (10000,20000,40000,60000): w(vus=vus,rate=rate,**k6("A","/light",rate,10,vus=vus))
        for name,chk,ex in (("plain","0",""),("checks","1",""),("csv","1","--out csv=/tmp/proto.csv.gz"),("json","1","--out json=/tmp/proto.json.gz")):
            w(mode=name,**k6("A","/light",10000,10,vus=200,check=chk,extra=ex))
        os.system("rm -f /tmp/proto.csv.gz /tmp/proto.json.gz")
        for i in range(3): w(pgss=False,**oha("A","/light",10))
        sh("docker exec proto-pg psql -U postgres -c \"alter system set shared_preload_libraries='pg_stat_statements'\"")
        sh("docker restart proto-pg"); time.sleep(4); sh("docker exec proto-pg psql -U postgres -h 127.0.0.1 -c 'create extension pg_stat_statements'"); oha("A","/light",5)
        for i in range(3): w(pgss=True,**oha("A","/light",10))
        down()
    elif c=="ceil2":
        up("A"); f=open(R+"/ceil2.jsonl","a"); oha("A","/light",5); random.seed(2)
        g=[(v,r,p) for v in (25,50,100) for r in (10000,20000,25000,30000,35000,40000) for p in ("/light",)]+[(v,20000,"/heavy") for v in (25,50,100)]
        for rep in range(3):
            random.shuffle(g)
            for v,r,p in g: f.write(json.dumps(dict(rep=rep,vus=v,rate=r,path=p,**k6("A",p,r,15,vus=v)))+"\n"); f.flush()
        down()
    elif c=="blocks":
        n=int(sys.argv[2]); rates={"/heavy":int(sys.argv[3]),"/light":int(sys.argv[4])}
        conds=sys.argv[5].split(","); tag=sys.argv[6]; random.seed(tag)
        f=open(f"{R}/{tag}.jsonl","a")
        for b in range(n):
            o=conds[:]; random.shuffle(o)
            for cond in o:
                rec=one(cond,rates,tag); rec["block"]=b; f.write(json.dumps(rec)+"\n"); f.flush()
                print(b,cond,round(rec["max/heavy"]["rps"]),round(rec["k6/heavy"]["p99"],3),flush=True)
