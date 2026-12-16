# 병원평가정보서비스 응답 구조 확인용(1회성). 인증키는 출력에서 지움.
import os, urllib.request, urllib.parse, re
KEY = os.environ["DATA_GO_KR_KEY"]
out = []
def get(url, params):
    q = urllib.parse.urlencode(dict(params, serviceKey=KEY), safe="%")
    try:
        with urllib.request.urlopen(url + "?" + q, timeout=60) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except Exception as e:
        return getattr(e, "code", 0), (e.read().decode("utf-8", "replace") if hasattr(e, "read") else repr(e))
st, tx = get("https://apis.data.go.kr/B551182/hospInfoServicev2/getHospBasisList", {"yadmNm": "부민병원", "numOfRows": 10, "pageNo": 1})
out.append("BASIS %s %s" % (st, tx[:3000]))
yk = re.findall(r"<ykiho>([^<]+)</ykiho>", tx)
for op in ["getHospAsmInfo", "getHospAsmInfo1", "getHospAsmInfoList", "getHospAsmList", "getHospAsmInfo2"]:
    for y in yk[:1]:
        st, tx = get("https://apis.data.go.kr/B551182/hospAsmInfoService/" + op, {"ykiho": y, "numOfRows": 10, "pageNo": 1})
        out.append("OP %s %s %s" % (op, st, tx[:2500]))
st, tx = get("https://apis.data.go.kr/B551182/hospAsmInfoService/getHospAsmInfo", {"numOfRows": 3, "pageNo": 1})
out.append("NOYK %s %s" % (st, tx[:2500]))
s = "\n\n".join(out).replace(KEY, "[KEY]").replace(urllib.parse.quote(KEY, safe=""), "[KEY]")
open("data/probe_eval.txt", "w", encoding="utf-8").write(s)
print(s[:500])
