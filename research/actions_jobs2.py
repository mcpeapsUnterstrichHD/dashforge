import httpx,json
tok=open("secrets/github_tokens.txt").read().splitlines()[1]
h={"Authorization":f"token {tok}","Accept":"application/vnd.github+json"}
for jid in [142647441060,142647107436]:
    r=httpx.get(f"https://api.github.com/repos/GuinnessShep/dashforge/actions/jobs/{jid}",headers=h,timeout=30)
    d=r.json()
    print("\n",json.dumps({k:d.get(k) for k in ["name","status","conclusion","started_at","completed_at","runner_name","labels","steps","html_url"]},indent=1)[:3000])
