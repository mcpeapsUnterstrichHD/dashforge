import httpx,json
tok=open("secrets/github_tokens.txt").read().splitlines()[1]
h={"Authorization":f"token {tok}","Accept":"application/vnd.github+json"}
for repo in ["GuinnessShep/dashforge","GuinnessShep/dashforge-vault"]:
    r=httpx.get(f"https://api.github.com/repos/{repo}/actions/runs",headers=h,params={"per_page":5},timeout=30)
    print(repo,r.status_code)
    if r.status_code==200:
        for run in r.json().get("workflow_runs",[]):
            print(" ",run["id"],run["name"],run["event"],run["status"],run["conclusion"],run["html_url"])
    else: print(r.text[:200])
