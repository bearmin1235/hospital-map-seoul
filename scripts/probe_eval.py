# 병원평가정보서비스 전체 목록 수집 확인용(임시). 인증키는 출력하지 않음.
import os, urllib.request, urllib.parse, re, json, gzip, time
import xml.etree.ElementTree as ET
KEY = os.environ["DATA_GO_KR_KEY"]
URL = "https://apis.data.go.kr/B551182/hospAsmInfoService1/getHospAsmInfo1"
rows, page, total, log = [], 1, None, []
while True:
    q = urllib.parse.urlencode({"serviceKey": KEY, "numOfRows": 1000, "pageNo": page}, safe="%")
    for t in range(4):
        try:
            with urllib.request.urlopen(URL + "?" + q, timeout=150) as r:
                tx = r.read().decode("utf-8", "replace"); break
        except Exception as e:
            log.append("p%d try%d %r" % (page, t, e)); time.sleep(10); tx = ""
    root = ET.fromstring(tx)
    total = int(root.findtext(".//totalCount") or 0)
    its = [{c.tag: (c.text or "") for c in it} for it in root.iter("item")]
    rows += its
    log.append("page %d +%d total %s" % (page, len(its), total))
    if not its or len(rows) >= total: break
    page += 1
json.dump({"total": total, "rows": rows, "log": log}, gzip.open("data/probe_eval.json.gz", "wt", encoding="utf-8"), ensure_ascii=False)
print(log[-3:], len(rows))
