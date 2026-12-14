"""5차 진단(실시간 로그 + 중간 저장): 이름 검색 없이 반경 조회로 병원 위치 찾기 + 인구 API 주소 후보 확인 (키는 환경변수로만 읽음)"""
import os, sys, json, time, datetime, urllib.request, urllib.parse, urllib.error
import xml.etree.ElementTree as ET
import threading
from collections import Counter

KEY = os.environ.get("DATA_GO_KR_KEY", "").strip()
if not KEY:
    sys.exit("DATA_GO_KR_KEY 가 비어 있음")
OUT = "probe5"
os.makedirs(OUT, exist_ok=True)

STATE = {"what": "시작 전", "since": time.time()}

def log(msg):
    print(time.strftime("%H:%M:%S", time.gmtime(time.time() + 32400)) + " " + msg, flush=True)

def heartbeat():
    while True:
        time.sleep(30)
        log("진행 중: %s (%d초 경과)" % (STATE["what"], int(time.time() - STATE["since"])))

threading.Thread(target=heartbeat, daemon=True).start()

def get(url_base, params):
    q = "serviceKey=" + urllib.parse.quote(KEY, safe="%") + "&" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url_base + "?" + q, timeout=60) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:
        return -1, "요청 실패: " + repr(e)[:200]

def clean(t):
    return t.replace(KEY, "[KEY]")

def get_retry(url_base, params, tries=4):
    st, tx = -1, ""
    for i in range(tries):
        STATE["what"] = "요청 대기 page=%s 시도 %d" % (params.get("pageNo"), i + 1)
        STATE["since"] = time.time()
        st, tx = get(url_base, params)
        log("응답 status=%s 크기=%d자 (%d초)" % (st, len(tx), int(time.time() - STATE["since"])))
        if st == 200 and "ResourceLimitException" not in tx and "<resultCode>99<" not in tx:
            return st, tx
        time.sleep(4 + i)
    return st, tx

def save(name, obj):
    with open(os.path.join(OUT, name), "w", encoding="utf-8") as f:
        f.write(obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, indent=1))

def items(text):
    try:
        root = ET.fromstring(text)
    except Exception:
        return None, []
    return root.findtext(".//totalCount"), [{c.tag: (c.text or "") for c in it} for it in root.iter("item")]

def run(label, fn):
    try:
        fn()
    except Exception as e:
        save("error_" + label + ".txt", repr(e)[:1000])
        log("[%s] 오류: %s" % (label, repr(e)[:300]))

HIRA = "https://apis.data.go.kr/B551182/hospInfoServicev2/getHospBasisList"
FIELDS = ("yadmNm", "clCd", "clCdNm", "addr", "XPos", "YPos")

def part_pop():
    base = "https://apis.data.go.kr/1741000/stdgSexdAgePpltn"
    cands = ["", "/selectStdgSexdAgePpltn", "/selectStdgSexdAgePpltnList", "/getStdgSexdAgePpltn",
             "/getStdgSexdAgePpltnList", "/stdgSexdAgePpltnList", "/selectStdgSexdAgePpltnInfo"]
    today = datetime.date.today()
    to = today.replace(day=1) - datetime.timedelta(days=1)
    fr = to.replace(day=1) - datetime.timedelta(days=1)
    res = []
    for c in cands:
        st, tx = get(base + c, {"stdgCd": "1100000000", "srchFrYm": fr.strftime("%Y%m"),
                                "srchToYm": to.strftime("%Y%m"), "lv": 3, "numOfRows": 100, "pageNo": 1, "type": "JSON"})
        res.append({"path": c, "status": st, "head": clean(tx)[:400]})
        log("[인구] 경로 '%s' status=%s" % (c, st))
        if st == 200 and "NO_OPENAPI_SERVICE_ERROR" not in tx:
            save("pop_ok_lv3.json", clean(tx)[:300000])
        save("pop_candidates.json", res)

def dump(label, x, y, radius, total, rows_all, err):
    hits = [{k: r.get(k, "") for k in FIELDS} for r in rows_all if "부민" in r.get("yadmNm", "") or "마곡" in r.get("yadmNm", "")]
    save("hits_" + label + ".json", {"center": [x, y], "radius": radius, "totalCount": total, "returned": len(rows_all),
                                     "error": err, "by_clCdNm": dict(Counter("%s(%s)" % (r.get("clCdNm"), r.get("clCd")) for r in rows_all)),
                                     "hits": hits})

def scan(label, x, y, radius):
    rows_all, page, total, err = [], 1, None, ""
    while True:
        st, tx = get_retry(HIRA, {"xPos": x, "yPos": y, "radius": radius, "pageNo": page, "numOfRows": 1000})
        total, rows = items(tx)
        if not rows:
            err = "status=%s %s" % (st, clean(tx)[:300])
            break
        rows_all += rows
        log("[%s] page %d 완료: 이번 %d건, 누적 %d / 총 %s" % (label, page, len(rows), len(rows_all), total))
        save("progress_" + label + ".txt", "page %d : %d / %s, 이번 페이지 %d건" % (page, len(rows_all), total, len(rows)))
        dump(label, x, y, radius, total, rows_all, err)
        if total and len(rows_all) >= int(total):
            break
        page += 1
    dump(label, x, y, radius, total, rows_all, err)

log("5차 진단 시작")
run("pop", part_pop)
log("인구 주소 확인 끝, 서울 조회 시작")
run("seoul", lambda: scan("seoul", "126.9779", "37.5663", 15000))
log("서울 조회 끝, 부산 조회 시작")
run("busan", lambda: scan("busan", "129.0756", "35.1796", 20000))
save("done.txt", "probe5 finished " + datetime.datetime.now(datetime.timezone.utc).isoformat())
print("probe5 finished")
