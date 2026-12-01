import re
src=open("ext/alibabacloud_modelstudio20260210/client.py",encoding="utf-8").read()
i=src.find("def create_api_key_with_options(")
j=src.find("async def create_api_key_with_options_async",i)
print(src[i:j][:4000])
