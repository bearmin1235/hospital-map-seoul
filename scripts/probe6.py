"""6차 진단(인구 조건 확인, 마곡의원 찾기, 서울부민 3km 검증): 이름 검색 없이 반경 조회로 병원 위치 찾기 + 인구 API 주소 후보 확인 (키는 환경변수로만 읽음)"""
import os, sys, json, time, datetime, urllib.request, urllib.parse, urllib.error
import xml.etree.ElementTree as ET
import threading
from collections import Counter

KEY = os.environ.get("DATA_GO_KR_KEY", "").strip()
if not KEY:
    sys.exit("DATA_GO_KR_KEY 가 비어 있음")
OUT = "probe6"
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

HIRA = "https://apis.data.go.kr/B551182/hospInfoServicev2/getHospBasisList"
FIELDS = ("yadmNm", "clCd", "clCdNm", "addr", "XPos", "YPos", "distance")
TYPES = ("01", "11", "21", "28", "31")
SEOUL_BUMIN = ("126.8509273", "37.5568660")

def fetch(label, x, y, radius, cl):
    rows_all, page, total, err = [], 1, None, ""
    while True:
        st, tx = get_retry(HIRA, {"xPos": x, "yPos": y, "radius": radius, "clCd": cl, "pageNo": page, "numOfRows": 500})
        total, rows = items(tx)
        if not rows:
            if total not in (None, "0") or st != 200:
                err = "status=%s %s" % (st, clean(tx)[:300])
            break
        rows_all += rows
        log("[%s clCd=%s] page %d: 이번 %d건, 누적 %d / 총 %s" % (label, cl, page, len(rows), len(rows_all), total))
        if total and len(rows_all) >= int(total):
            break
        page += 1
    return total, rows_all, err

def part_pop():
    base = "https://apis.data.go.kr/1741000/stdgSexdAgePpltn/selectStdgSexdAgePpltn"
    tests = [
        ("문서 예시값", {"stdgCd": "1111014000", "srchFrYm": "202210", "srchToYm": "202210", "lv": 4}),
        ("서울 lv1 202611", {"stdgCd": "1100000000", "srchFrYm": "202611", "srchToYm": "202611", "lv": 1}),
        ("서울 lv2 202611", {"stdgCd": "1100000000", "srchFrYm": "202611", "srchToYm": "202611", "lv": 2}),
        ("서울 lv3 202611", {"stdgCd": "1100000000", "srchFrYm": "202611", "srchToYm": "202611", "lv": 3}),
        ("서울 lv3 202610", {"stdgCd": "1100000000", "srchFrYm": "202610", "srchToYm": "202610", "lv": 3}),
        ("서울 lv3 202609", {"stdgCd": "1100000000", "srchFrYm": "202609", "srchToYm": "202609", "lv": 3}),
        ("종로구 lv3 202611", {"stdgCd": "1111000000", "srchFrYm": "202611", "srchToYm": "202611", "lv": 3}),
        ("청운동 lv7 202611", {"stdgCd": "1111010100", "srchFrYm": "202611", "srchToYm": "202611", "lv": 7}),
        ("청운동 lv3 202611", {"stdgCd": "1111010100", "srchFrYm": "202611", "srchToYm": "202611", "lv": 3}),
    ]
    res = []
    for name, p in tests:
        q = dict(p); q.update({"numOfRows": 100, "pageNo": 1, "type": "JSON", "regSeCd": 1})
        st, tx = get_retry(base, q, tries=2)
        res.append({"test": name, "params": p, "status": st, "head": clean(tx)[:1500]})
        log("[인구] %s status=%s 앞부분=%s" % (name, st, clean(tx)[:120].replace(chr(10), " ")))
        save("pop_tests.json", res)

def part_magok():
    total, rows, err = fetch("마곡찾기", SEOUL_BUMIN[0], SEOUL_BUMIN[1], 5000, "31")
    hits = [{k: r.get(k, "") for k in FIELDS} for r in rows if "부민" in r.get("yadmNm", "") or "마곡" in r.get("yadmNm", "")]
    save("magok_hits.json", {"totalCount": total, "returned": len(rows), "error": err, "hits": hits})

def part_verify():
    out = {}
    for cl in TYPES:
        total, rows, err = fetch("서울부민3km", SEOUL_BUMIN[0], SEOUL_BUMIN[1], 3000, cl)
        out[cl] = {"totalCount": total, "returned": len(rows), "error": err,
                   "names": [r.get("yadmNm", "") for r in rows] if cl in ("01", "11", "21", "28") else []}
        save("verify_seoulbumin_3km.json", out)

log("6차 진단 시작")
run("pop", part_pop)
log("인구 확인 끝, 서울부민 3km 검증 시작")
run("verify", part_verify)
log("검증 끝, 마곡의원 찾기 시작")
run("magok", part_magok)
save("done.txt", "probe6 finished " + datetime.datetime.now(datetime.timezone.utc).isoformat())
log("probe6 finished")
