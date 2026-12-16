"""Offline smoke test on an extracted release, or read a running service with --url."""
import argparse
import json
from urllib.parse import urlencode
import urllib.request

def verify(get):
    status=get("status")
    count=status["total_articles"]
    assert count>=30000 and status["active_site_count"]>=4
    assert sum(i["count"] for i in status["site_counts"])==count
    print("articles",count,status["active_index_version"],flush=True)
    hot=get("hot-social")["items"]
    assert len(hot)>0 and hot[0]["rank"]==1
    print("hot",len(hot),hot[0]["title"],hot[0]["published_at"],flush=True)
    suggestions=get("suggest?q="+urllib.parse.quote("人工智"))["suggestions"]
    assert suggestions
    print("suggest",len(suggestions),suggestions[0]["text"])
    for mode,q in (("keyword","人工智能 AND 医疗"),("wildcard","人工＊智能"),("semantic","高校毕业生找工作有哪些支持政策")):
        result=get("search?"+urlencode(dict(mode=mode,q=q)))
        items=result["items"]
        assert items and result["mode"]==mode and result["related_queries"]
        assert all(i["title"] and i["snippet"] for i in items)
        print(mode,result["total"],len(result["related_queries"]),items[0]["title"],result["elapsed_ms"],flush=True)
        if mode!='keyword': continue
        doc=items[0]["doc_id"]
        related=get(f"articles/{doc}/similar?limit=5")["items"]
        assert related and all(i["doc_id"]!=doc for i in related)
        print("similar",len(related))
        for sort,field in (("time","published_at"),("hotness","hotness_score")):
            sorted_result=get("search?"+urlencode(dict(q=q,mode=mode,sort=sort)))
            values=[i[field] for i in sorted_result["items"]]
            assert values==sorted(values,reverse=True) and result["total"]==sorted_result["total"]
            print(sort,values[0])
    print("PASS")

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--url",help="Root URL of a running server")
    args=parser.parse_args()
    if args.url:
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        def get(path):
            with opener.open(args.url.rstrip("/")+"/api/v1/"+path,timeout=90) as r:
                return json.load(r)
        verify(get)
    else:
        import os, tempfile, shutil
        from pathlib import Path
        from ir.config import Settings
        from fastapi.testclient import TestClient
        from ir.web.app import create_app
        os.environ["HF_HUB_OFFLINE"]="1"
        original=Settings()
        with tempfile.TemporaryDirectory() as temp:
            work=Path(temp)
            shutil.copyfile(original.db_path, work/"news.db")
            for sub in ("index","models"):
                shutil.copytree(original.data_dir/sub,work/sub)
            os.environ["HF_HUB_CACHE"]=str(work/"models/fastembed")
            settings=Settings(ir_data_dir=work, llm_api_key="",watch_index=False)
            with TestClient(create_app(settings)) as client:
                def get(path):
                    r=client.get("/api/v1/"+path)
                    r.raise_for_status()
                    return r.json()
                verify(get)
