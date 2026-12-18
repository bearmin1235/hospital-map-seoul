# 임시 확인(2026-12-18): 건보공단 검진기관 찾기 API 응답 항목
import os, sys, json, collections
os.environ["UPDATE_PY_IMPORT"] = "1"
sys.path.insert(0, os.path.dirname(__file__))
import update as u
u.DOWN_LIMIT = 999
B = "https://apis.data.go.kr/B550928/HmcSearchService/"
out = {}
tries = [("getRegnHmcList", {"siDoCd": "26", "pageNo": 1, "numOfRows": 50}),
         ("getRegnHmcList", {"siDoCd": "26", "siGunGuCd": "260", "pageNo": 1, "numOfRows": 50}),
         ("getRegnHmcList", {"pageNo": 1, "numOfRows": 5})]
for op, p in tries:
    st, tx = u.http_get(B + op, p, timeout=170)
    code, tot, its = u.hira_items(tx)
    f = collections.Counter(); ex = {}
    for it in its:
        for k, v in it.items():
            if v.strip(): f[k] += 1; ex.setdefault(k, v)
    out[op + json.dumps(p)] = {"st": st, "code": code, "total": tot, "n": len(its), "head": u.clean(tx)[:400],
                               "fields": {k: [f[k], ex.get(k)] for k in sorted(ex)}, "sample": its[:3]}
u.save("probe_hmc.json", out)
print(json.dumps({k: [v["st"], v["code"], v["total"], v["n"]] for k, v in out.items()}, ensure_ascii=False))
