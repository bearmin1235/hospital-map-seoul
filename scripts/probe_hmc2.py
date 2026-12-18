# 임시 확인(2026-12-18): 검진종류별·공휴일 검진기관 오퍼레이션 이름 찾기
import os, sys, json
os.environ["UPDATE_PY_IMPORT"] = "1"
sys.path.insert(0, os.path.dirname(__file__))
import update as u
u.DOWN_LIMIT = 999
out = {}
S = "https://apis.data.go.kr/B550928/HmcSearchService/"
D = "https://apis.data.go.kr/B550928/HmcSpecificInfoService/"
names = ["getHchTypeHmcList", "getHchTypHmcList", "getHchKndHmcList", "getHmcHchTypeList", "getTypeHmcList", "getChkTypeHmcList",
         "getHldyHmcList", "getHolidayHmcList", "getHldHmcList", "getHlydHmcList", "getRestdeHmcList",
         "getIntgCndSrchHmcList", "getIntgHmcList", "getHmcList", "getIntegCondHmcList"]
for n in names:
    st, tx = u.http_get(S + n, {"hchType": "2", "pageNo": 1, "numOfRows": 3, "hmcNm": "병원"}, timeout=60)
    out["S:" + n] = [st, u.clean(tx)[:600]]
for n in ["getHmcSpecificInfo", "getHmcBasisInfo", "getHmcDtlInfo", "getHmcInfo", "getHmcChkItemInfo", "getHmcFcltInfo", "getHmcRsvtInfo",
          "getHmcSpclInfo", "getHmcTrnsprtInfo", "getHmcOprtInfo"]:
    st, tx = u.http_get(D + n, {"hmcNo": "21100080", "pageNo": 1, "numOfRows": 3}, timeout=60)
    out["D:" + n] = [st, u.clean(tx)[:600]]
u.save("probe_hmc2.json", out)
print(json.dumps({k: v[0] for k, v in out.items()}))
