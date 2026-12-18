# 임시 확인(2026-12-18): 통합조건검색(getHmcList) 항목·코드값
import os, sys, json, collections
os.environ["UPDATE_PY_IMPORT"] = "1"
sys.path.insert(0, os.path.dirname(__file__))
import update as u
u.DOWN_LIMIT = 999
S = "https://apis.data.go.kr/B550928/HmcSearchService/getHmcList"
out = {}
for p in [{"siDoCd": "26", "pageNo": 1, "numOfRows": 500}, {"hmcNm": "의", "siDoCd": "26", "pageNo": 1, "numOfRows": 500},
          {"hmcNm": " ", "siDoCd": "26", "siGunGuCd": "260", "pageNo": 1, "numOfRows": 500}, {"hmcNm": "부민", "pageNo": 1, "numOfRows": 20}]:
    st, tx = u.http_get(S, p, timeout=170)
    code, tot, its = u.hira_items(tx)
    vals = collections.defaultdict(collections.Counter)
    for it in its:
        for k, v in it.items():
            if k.endswith("Cd") or k.endswith("Yn") or k == "ykindnm": vals[k][v] += 1
    out[json.dumps(p, ensure_ascii=False)] = {"st": st, "code": code, "total": tot, "n": len(its), "head": u.clean(tx)[:300] if not its else "",
        "keys": sorted(its[0].keys()) if its else [], "vals": {k: dict(c) for k, c in vals.items()}, "sample": its[:2]}
u.save("probe_hmc3.json", out)
print(json.dumps({k: [v["st"], v["code"], v["total"], v["n"]] for k, v in out.items()}, ensure_ascii=False))
