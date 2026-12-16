"""Local readiness probe. Precompile generation kernels after model startup."""
import json, time, os
import urllib.request as u
import urllib.error
url="http://127.0.0.1:18081"
http=u.build_opener(u.ProxyHandler({}))
key=os.environ["VLLM_API_KEY"]
for _ in range(180):
    try:
        with http.open(url+"/health",timeout=4) as r:
            if r.status==200: break
    except OSError: pass
    time.sleep(5)
else:
    raise RuntimeError("Local model did not start")
for n in (1, 23):
    data=dict(model="Qwen3.5-4B",temperature=0,max_tokens=32,chat_template_kwargs={"enable_thinking":False},
              messages=[{"role":"system","content":"根据给定材料用一句话回答。"},
                        {"role":"user","content":"新闻资料：北京今天气温12摄氏度，成都18摄氏度。"*n+"今天成都气温多少？"}])
    req=u.Request(url+"/v1/chat/completions",data=json.dumps(data).encode(),headers={"Authorization":"Bearer "+key,"Content-Type":"application/json"})
    t=time.monotonic()
    try:
        with http.open(req,timeout=540) as r: reply=json.load(r)
        msg=reply["choices"][0]["message"]["content"]
        print("warmup",n,round(time.monotonic()-t,2),len(msg), "18" in msg, flush=True)
        if not msg.strip(): raise ValueError("Empty response")
    except urllib.error.HTTPError as e:
        print("warmup response code",e.code,flush=True)
        raise
