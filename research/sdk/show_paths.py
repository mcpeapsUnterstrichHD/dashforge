import re
for f in ["_list_api_keys_request.py","_create_api_key_request.py","_create_api_key_response_body.py","_get_billing_overview_request.py"]:
    print("===",f,"===")
    print(open("ext/alibabacloud_modelstudio20260210/models/"+f,encoding="utf-8").read()[:2200])
c=open("ext/alibabacloud_modelstudio20260210/client.py",encoding="utf-8").read()
for fn in ["def list_api_keys_with_options(","def get_billing_overview_with_options("]:
    i=c.find(fn)
    if i>=0:
        seg=c[i:i+1600]
        m=re.search(r"pathname\s*=\s*f?'([^']+)'",seg)
        print(fn,"pathname",m.group(1) if m else "?")
