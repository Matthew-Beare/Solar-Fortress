import time
from storm_policy import choose
from storm_commands import request
from storm_runtime import manual_valid
n=1000000.0
def check(v,msg):
    if not v:raise RuntimeError(msg)
plan={"mode":"storm_precharge","incident":"a"*32,"recovery_until":n+100000,"charge_start":n}
def run(soc,age,ac=True,manual=None,p=plan,prior=None,now=n,baseline="battery_first"):
    return choose(now,soc,age,ac,baseline,20,manual,p,prior)
a=run(40,10000);check(a[0]=="grid_charging","Storm charge")
a=run(100,10000,prior=a[2],now=n+500);check(a[0]=="grid_charging","SOC alone accepted")
a=run(100,0,prior=a[2],now=n+600);check(a[0]=="pass_through","New full not held")
a=run(99.5,200,prior=a[2],now=n+800);check(a[0]=="pass_through","Small dip flapped")
a=run(80,400,ac=False,prior=a[2],now=n+1000);check(a[0]=="battery_first","Outage ignored normal")
a=run(80,500,prior=a[2],now=n+1100);check(a[0]=="grid_charging","Restoration did not recharge")
check(run(80,500,p=None,prior=a[2])[0]=="battery_first","Expired plan not normal")
check(run(80,None)[0]=="pass_through","Missing shunt age allowed charging")
check(run(20,200,baseline="grid_charging")[0]=="grid_charging","Emergency priority")
m=request("full_charge",n,12,24)
a=run(100,1000,manual=m,now=n+10);check(a[0]=="grid_charging","Old manual full event")
a=run(100,0,manual=m,now=n+100);check(a[0]=="pass_through" and a[3]["expires_at"]==n+100+43200,"Manual full hold")
check(run(80,400,manual=request("normal",n,12,24))[0]=="battery_first","Unlatch")
check(manual_valid(m,{"commissioned_at":n+1},n+2,1,"a") is None,"Shadow request accepted")
check(manual_valid(m,{"commissioned_at":n-1},n+86400,1,"a") is None,"Manual expiry")
m.update(boot="a",deadline_mono=100)
check(manual_valid(m,{"commissioned_at":n-1},n+10,100,"a") is None,"Monotonic expiry")
check(manual_valid(m,{"commissioned_at":n-1},n+10,1,"b")==m,"Valid manual survives reboot")
print("PASS: storm full/hold, restoration, local fallback, manual unlatch, new shunt event, reboot and expiry")

a=run(100,0,manual=m,now=n+100)
held=a[3]
a=run(80,300,manual=held,now=n+400);check(a[0]=="grid_charging" and a[3]["expires_at"]==held["expires_at"],"Manual recharge changed hold expiry")
a=run(100,0,manual=a[3],now=n+500);check(a[0]=="pass_through" and a[3]["expires_at"]==held["expires_at"],"Manual reserve not restored")
a=run(100,0,ac=False,manual=m,now=n+100);check(a[3]["confirmed_full_at"]==n+100,"Full during outage not recorded")
print("PASS: manual reserve restoration, immutable hold deadline, full confirmation during outage")
