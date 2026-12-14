"""7차 진단(행정동 인구 API 확인): 이름 검색 없이 반경 조회로 병원 위치 찾기 + 인구 API 주소 후보 확인 (키는 환경변수로만 읽음)"""
import os, sys, json, time, datetime, urllib.request, urllib.parse, urllib.error
import xml.etree.ElementTree as ET
import threading
from collections import Counter

KEY = os.environ.get("DATA_GO_KR_KEY", "").strip()
if not KEY:
    sys.exit("DATA_GO_KR_KEY 가 비어 있음")
OUT = "probe7"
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
        with urllib.request.urlopen(url_base + "?" + q, timeout=150) as r:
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

def part_pop():
    stdg = "https://apis.data.go.kr/1741000/stdgSexdAgePpltn/selectStdgSexdAgePpltn"
    admm_bases = ["https://apis.data.go.kr/1741000/admmSexdAgePpltn/selectAdmmSexdAgePpltn",
                  "https://apis.data.go.kr/1741000/admmSexdAgePpltn"]
    tests = [("법정동API 종로구 lv4 건수", stdg, {"stdgCd": "1111000000", "srchFrYm": "202611", "srchToYm": "202611", "lv": 4})]
    for b in admm_bases:
        tests += [
            ("행정동API 서울 lv3 " + b[-28:], b, {"admmCd": "1100000000", "srchFrYm": "202611", "srchToYm": "202611", "lv": 3}),
            ("행정동API 종로구 lv3 " + b[-28:], b, {"admmCd": "1111000000", "srchFrYm": "202611", "srchToYm": "202611", "lv": 3}),
            ("행정동API 청운효자동 lv3 " + b[-28:], b, {"admmCd": "1111051500", "srchFrYm": "202611", "srchToYm": "202611", "lv": 3}),
        ]
    res = []
    for name, base, p in tests:
        q = dict(p); q.update({"numOfRows": 100, "pageNo": 1, "type": "JSON", "regSeCd": 1})
        st, tx = get_retry(base, q, tries=3)
        res.append({"test": name, "params": p, "status": st, "head": clean(tx)[:3000]})
        log("[인구] %s status=%s 앞부분=%s" % (name, st, clean(tx)[:160].replace(chr(10), " ")))
        save("pop_tests.json", res)

log("7차 진단 시작")
run("pop", part_pop)
save("done.txt", "probe7 finished " + datetime.datetime.now(datetime.timezone.utc).isoformat())
log("probe7 finished")
