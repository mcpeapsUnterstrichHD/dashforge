import httpx,json
tok=open("secrets/github_tokens.txt").read().splitlines()[1]
h={"Authorization":f"token {tok}","Accept":"application/vnd.github+json"}
for rid in [46648903252,46648809899]:
    r=httpx.get(f"https://api.github.com/repos/GuinnessShep/dashforge/actions/runs/{rid}/jobs",headers=h,timeout=30)
    print("\nRUN",rid,r.status_code)
    if r.status_code==200:
        for j in r.json().get("jobs",[]):
            print(" job",j["name"],j["status"],j["conclusion"])
            for s in j.get("steps",[]):
                print("   ",s["number"],s["name"],s["status"],s["conclusion"])
    else: print(r.text[:300])
