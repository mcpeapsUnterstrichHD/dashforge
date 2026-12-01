import httpx
tok=open("secrets/github_tokens.txt").read().splitlines()[1]
h={"Authorization":f"token {tok}","Accept":"application/vnd.github+json"}
runs={"forge":46648903252,"ci":46648809899}
for name,rid in runs.items():
    r=httpx.get(f"https://api.github.com/repos/GuinnessShep/dashforge/actions/runs/{rid}/jobs",headers=h,timeout=30)
    jid=r.json()["jobs"][0]["id"]
    print("\n===",name,jid,"===")
    lr=httpx.get(f"https://api.github.com/repos/GuinnessShep/dashforge/actions/jobs/{jid}/logs",headers=h,timeout=60,follow_redirects=True)
    print(lr.status_code, lr.text[-4000:])
