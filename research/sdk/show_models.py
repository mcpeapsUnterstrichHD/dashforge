import re
src=open("ext/alibabacloud_modelstudio20260210/main_models.py",encoding="utf-8").read()
for name in ["CreateApiKeyRequest","CreateApiKeyResponse"]:
    i=src.find(f"class {name}(")
    print("===",name,"===")
    print(src[i:i+1800])
# get_api_key pathname
c=open("ext/alibabacloud_modelstudio20260210/client.py",encoding="utf-8").read()
for fn in ["def get_api_key_with_options(","def get_billing_overview_with_options(","def list"]:
    i=c.find(fn)
    if i>=0: print(c[i:i+1200])
