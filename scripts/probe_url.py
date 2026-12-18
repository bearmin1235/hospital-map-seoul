# 임시 점검(2026-12-18): 홈페이지 주소 누락·불량 확인. 결과는 data/probe_url.json
import os, sys, json, re, time, socket, ssl, urllib.request, urllib.parse, collections
from concurrent.futures import ThreadPoolExecutor
os.environ["UPDATE_PY_IMPORT"] = "1"
sys.path.insert(0, os.path.dirname(__file__))
import update as u

out = {"name_lookup": [], "raw_sample": {}, "check": {}}
# 1) 이름으로 원본 hospUrl 확인
for nm in ["좋은성모재활의학과의원", "부산대학교병원", "해운대부민병원", "인제대학교부산백병원"]:
    st, tx = u.get_retry(u.HIRA_URL, {"yadmNm": nm, "numOfRows": 10, "pageNo": 1}, "이름 " + nm, tries=4)
    code, tot, its = u.hira_items(tx)
    out["name_lookup"].append({"q": nm, "code": code, "items": [{k: it.get(k) for k in ("yadmNm", "clCd", "addr", "hospUrl")} for it in its]})
# 2) 서울 의원 원본 hospUrl 중 정리 과정에서 버려진 값
rows, err = u.fetch_hira({"sidoCd": "110000", "clCd": "31"}, "서울 의원")
raw = [r.get("hospUrl", "") for r in (rows or [])]
kept = [x for x in raw if u.norm_url(x)]
dropped = [x for x in raw if x.strip() and not u.norm_url(x)]
out["raw_sample"] = {"rows": len(raw), "raw_nonempty": sum(1 for x in raw if x.strip()), "kept": len(kept),
                     "dropped": len(dropped), "dropped_examples": collections.Counter(dropped).most_common(60)}
# 3) 저장된 주소 접속 점검(병원급 이상 + 의원)
hosp = u.load("hospitals.json", {})
targets = {}
for p in hosp.get("parts", {}).values():
    for it in p.get("items", []):
        if it[7]:
            targets.setdefault(it[7], []).append([it[0], it[2]])
ctx = ssl.create_default_context()
def check(url):
    t0 = time.time()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (link check)"})
        with urllib.request.urlopen(req, timeout=12, context=ctx) as r:
            return [r.status, r.geturl(), round(time.time() - t0, 1), ""]
    except urllib.error.HTTPError as e:
        return [e.code, url, round(time.time() - t0, 1), "HTTPError"]
    except Exception as e:
        s = repr(e)
        kind = "dns" if ("Name or service not known" in s or "nodename nor servname" in s or "getaddrinfo" in s or "No address associated" in s) else \
               "ssl" if "SSL" in s or "CERTIFICATE" in s else "timeout" if "timed out" in s.lower() else "conn"
        return [-1, url, round(time.time() - t0, 1), kind + ": " + s[:120]]
urls = list(targets)
with ThreadPoolExecutor(64) as ex:
    res = dict(zip(urls, ex.map(check, urls)))
out["check"] = {k: {"r": v, "who": targets[k][:3]} for k, v in res.items()}
c = collections.Counter()
for v in res.values():
    c["ok" if 200 <= v[0] < 400 else (str(v[0]) if v[0] > 0 else v[3].split(":")[0])] += 1
out["summary"] = dict(c)
u.save("probe_url.json", out)
print(json.dumps(out["summary"]), out["raw_sample"]["rows"], out["raw_sample"]["dropped"])
