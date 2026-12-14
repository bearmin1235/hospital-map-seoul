"""1차 진단: API 응답 구조를 확인하기 위한 스크립트 (키는 환경변수 DATA_GO_KR_KEY로만 읽음)"""
import os, sys, json, datetime, urllib.request, urllib.parse
import xml.etree.ElementTree as ET

KEY = os.environ.get("DATA_GO_KR_KEY", "").strip()
if not KEY:
    sys.exit("DATA_GO_KR_KEY 가 비어 있음")
OUT = "probe"
os.makedirs(OUT, exist_ok=True)

def get(url_base, params):
    q = "serviceKey=" + urllib.parse.quote(KEY, safe="%") + "&" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url_base + "?" + q, timeout=90) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:
        return -1, "요청 실패: %s" % type(e).__name__

def clean(t):
    return t.replace(KEY, "[KEY]")

def save(name, obj):
    with open(os.path.join(OUT, name), "w", encoding="utf-8") as f:
        f.write(obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, indent=1))

def items(text):
    try:
        root = ET.fromstring(text)
    except Exception:
        return None, []
    total = root.findtext(".//totalCount")
    return total, [{c.tag: (c.text or "") for c in it} for it in root.iter("item")]

HIRA = "https://apis.data.go.kr/B551182/hospInfoServicev2/getHospBasisList"

# 1) 이름 검색: 부민
found = []
for page in range(1, 6):
    st, tx = get(HIRA, {"yadmNm": "부민", "pageNo": page, "numOfRows": 100})
    total, rows = items(tx)
    if not rows:
        if page == 1:
            save("hira_find_error.txt", "status=%s\n%s" % (st, clean(tx)[:2000]))
        break
    found += rows
    if total and len(found) >= int(total):
        break
save("hira_find_bumin.json", [{k: r.get(k, "") for k in ("yadmNm", "clCd", "clCdNm", "addr", "XPos", "YPos")} for r in found])

# 2) 반경 조회 동작 확인 (서울 시청 부근 임의 좌표, 병원 아님)
st, tx = get(HIRA, {"xPos": "126.9779", "yPos": "37.5663", "radius": 1000, "pageNo": 1, "numOfRows": 1000})
total, rows = items(tx)
save("hira_radius_sample.json", {"status": st, "totalCount": total, "rows_returned": len(rows),
                                 "first_rows": rows[:3],
                                 "error_text": clean(tx)[:1500] if not rows else ""})

# 3) 인구 API: 서울(법정동 1100000000), 최근 2개월, 읍면동 단위(lv=3)
POP = "https://apis.data.go.kr/1741000/stdgSexdAgePpltn"
today = datetime.date.today()
to = (today.replace(day=1) - datetime.timedelta(days=1))
fr = (to.replace(day=1) - datetime.timedelta(days=1))
for lv in (3, 4):
    st, tx = get(POP, {"stdgCd": "1100000000", "srchFrYm": fr.strftime("%Y%m"),
                       "srchToYm": to.strftime("%Y%m"), "lv": lv,
                       "numOfRows": 100, "pageNo": 1, "type": "JSON"})
    save("pop_lv%d_p1.json" % lv, "status=%s\nfrom=%s to=%s\n%s" % (st, fr.strftime("%Y%m"), to.strftime("%Y%m"), clean(tx)[:300000]))

save("done.txt", "probe finished " + datetime.datetime.now(datetime.timezone.utc).isoformat())
print("probe finished")
