# 임시 확인(2026-12-18): 국립중앙의료원 응급실 실시간 가용병상 API 응답 항목
import os, sys, json, collections
os.environ["UPDATE_PY_IMPORT"] = "1"
sys.path.insert(0, os.path.dirname(__file__))
import update as u
URL = "https://apis.data.go.kr/B552657/ErmctInfoInqireService/getEmrrmRltmUsefulSckbdInfoInqire"
out = {}
for stage in ["부산광역시", "서울특별시"]:
    st, tx = u.get_retry(URL, {"STAGE1": stage, "pageNo": 1, "numOfRows": 100}, "응급 " + stage, tries=4)
    code, tot, its = u.hira_items(tx)
    filled = collections.Counter(); ex = {}
    for it in its:
        for k, v in it.items():
            if v.strip():
                filled[k] += 1; ex.setdefault(k, v)
    out[stage] = {"status": st, "code": code, "total": tot, "n": len(its), "head": u.clean(tx)[:300] if not its else "",
                  "fields": {k: [filled[k], ex.get(k)] for k in sorted(set().union(*[set(i) for i in its]) if its else [])},
                  "sample": its[:2]}
u.save("probe_er.json", out)
print(json.dumps({k: [v["status"], v["code"], v["n"]] for k, v in out.items()}, ensure_ascii=False))
