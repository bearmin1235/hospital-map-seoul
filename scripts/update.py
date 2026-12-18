"""
병원 주변 지도 데이터 갱신 스크립트

실행: python3 -u scripts/update.py [boundary] [population] [trend] [hospitals] [build]
      인자를 주지 않으면 전부 실행함 (boundary -> population -> trend -> hospitals -> build)

필요한 환경변수: DATA_GO_KR_KEY (공공데이터포털 서비스키, GitHub Secret으로 전달)
외부 라이브러리 없이 파이썬 표준 라이브러리만 사용함.

데이터 출처
  병원: 건강보험심사평가원 병원정보서비스 (getHospBasisList)
  인구: 행정안전부 행정동별(통반단위) 성/연령별 주민등록 인구수 (selectAdmmSexdAgePpltn)
  시도 인구 추이: 행정안전부 법정동별(행정동 통반단위) 성/연령별 주민등록 인구수 (selectStdgSexdAgePpltn, 광역시도 단위)
  경계: 통계청 SGIS 행정동 경계 (vuski/admdongkor, CC BY 4.0)
"""
import os, sys, json, time, math, hashlib, datetime, subprocess, glob, shutil, tempfile, threading, re
import urllib.request, urllib.parse, urllib.error
import xml.etree.ElementTree as ET

KEY = os.environ.get("DATA_GO_KR_KEY", "").strip()
HIRA_URL = os.environ.get("HIRA_URL", "https://apis.data.go.kr/B551182/hospInfoServicev2/getHospBasisList")
POP_URL = os.environ.get("POP_URL", "https://apis.data.go.kr/1741000/admmSexdAgePpltn/selectAdmmSexdAgePpltn")
EVAL_URL = os.environ.get("EVAL_URL", "https://apis.data.go.kr/B551182/hospAsmInfoService1/getHospAsmInfo1")
STDG_URL = os.environ.get("STDG_URL", "https://apis.data.go.kr/1741000/stdgSexdAgePpltn/selectStdgSexdAgePpltn")
TREND_START = "202210"  # 법정동별 인구 API 조회 가능 시작월 (공공데이터포털 안내 기준)
VUSKI_URL = os.environ.get("VUSKI_URL", "https://github.com/vuski/admdongkor.git")
DATA = os.environ.get("DATA_DIR", "data")
KST = datetime.timezone(datetime.timedelta(hours=9))
DECADES = list(range(0, 101, 10))
TYPE_OF_CL = {"01": "univ", "11": "general", "21": "hospital", "28": "nursing", "31": "clinic"}

STATE = {"what": "시작", "since": time.time()}


def now_kst():
    return datetime.datetime.now(KST).strftime("%Y-%m-%d %H:%M")


def log(msg):
    print(datetime.datetime.now(KST).strftime("%H:%M:%S") + " " + msg, flush=True)


def heartbeat():
    while True:
        time.sleep(60)
        log("진행 중: %s (%d초 경과)" % (STATE["what"], int(time.time() - STATE["since"])))


def path(name):
    return os.path.join(DATA, name)


def load(name, default):
    p = path(name)
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    return default


def save(name, obj):
    p = path(name)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, p)


def clean(text):
    return text.replace(KEY, "[KEY]") if KEY else text


# ---------------------------------------------------------------- HTTP

DOWN_HOSTS = {}        # 주소별 연속 연결 실패 횟수
DOWN_LIMIT = 4         # 연속 4번 연결이 안 되면 이번 실행에서는 그 주소 요청을 건너뜀(이전 자료 유지)


def host_of(url):
    return urllib.parse.urlsplit(url).netloc


def http_get(url, params, timeout=90):
    h = host_of(url)
    if DOWN_HOSTS.get(h, 0) >= DOWN_LIMIT:
        return -1, "요청 실패: %s 연결 불가로 이번 실행에서는 건너뜀" % h
    q = urllib.parse.urlencode(params)
    if KEY:
        q = "serviceKey=" + urllib.parse.quote(KEY, safe="%") + "&" + q
    try:
        with urllib.request.urlopen(url + "?" + q, timeout=timeout) as r:
            DOWN_HOSTS[h] = 0
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        DOWN_HOSTS[h] = 0
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:
        DOWN_HOSTS[h] = DOWN_HOSTS.get(h, 0) + 1
        if DOWN_HOSTS[h] == DOWN_LIMIT:
            log("  [연결] %s 에 %d번 연속 연결 실패, 이번 실행에서는 이 주소 요청을 건너뜀" % (h, DOWN_LIMIT))
        return -1, "요청 실패: " + repr(e)[:200]


def get_retry(url, params, what, tries=5):
    st, tx = -1, ""
    for i in range(tries):
        STATE["what"] = "%s (시도 %d)" % (what, i + 1)
        STATE["since"] = time.time()
        st, tx = http_get(url, params)
        sec = int(time.time() - STATE["since"])
        if "이번 실행에서는 건너뜀" in tx:
            return st, tx
        if st == 200 and "ResourceLimitException" not in tx and "<resultCode>99<" not in tx:
            return st, tx
        log("  재시도 필요: %s status=%s (%d초) %s" % (what, st, sec, clean(tx)[:120].replace("\n", " ")))
        busy = "ResourceLimit" in tx or "<resultCode>99<" in tx   # 심평원 서버 혼잡: 더 오래 쉬었다가 다시
        time.sleep((20 + 20 * i) if busy else (5 + 5 * i))
    return st, tx


# ---------------------------------------------------------------- 기하 계산

R_EARTH = 6371008.8


def projector(lon0, lat0):
    c = math.cos(math.radians(lat0))
    k = math.pi / 180.0 * R_EARTH

    def proj(ring):
        return [((p[0] - lon0) * k * c, (p[1] - lat0) * k) for p in ring]
    return proj


def circle(r, n=720):
    return [(r * math.cos(2 * math.pi * i / n), r * math.sin(2 * math.pi * i / n)) for i in range(n)]


def area(pts):
    n = len(pts)
    if n < 3:
        return 0.0
    s = 0.0
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2.0


def clip(subject, clipper):
    """Sutherland-Hodgman: clipper는 반시계 방향 볼록 다각형"""
    out = list(subject)
    m = len(clipper)
    for i in range(m):
        if not out:
            break
        ax, ay = clipper[i]
        bx, by = clipper[(i + 1) % m]
        ex, ey = bx - ax, by - ay
        inp, out = out, []
        s = inp[-1]
        ss = ex * (s[1] - ay) - ey * (s[0] - ax)
        for e in inp:
            es = ex * (e[1] - ay) - ey * (e[0] - ax)
            if es >= 0:
                if ss < 0:
                    t = ss / (ss - es)
                    out.append((s[0] + t * (e[0] - s[0]), s[1] + t * (e[1] - s[1])))
                out.append(e)
            elif ss >= 0:
                t = ss / (ss - es)
                out.append((s[0] + t * (e[0] - s[0]), s[1] + t * (e[1] - s[1])))
            s, ss = e, es
    return out


def polys_of(geom):
    return [geom["coordinates"]] if geom["type"] == "Polygon" else geom["coordinates"]


def overlap(geom, proj, circ, r):
    """(전체 면적, 원 안 면적) 제곱미터. 구멍은 뺌."""
    tot = ins = 0.0
    rr = r * r
    for poly in polys_of(geom):
        for k, ring in enumerate(poly):
            p = proj(ring)
            sign = 1.0 if k == 0 else -1.0
            a = area(p)
            tot += sign * a
            xs = [q[0] for q in p]
            ys = [q[1] for q in p]
            if min(xs) > r or max(xs) < -r or min(ys) > r or max(ys) < -r:
                continue
            if all(q[0] * q[0] + q[1] * q[1] <= rr for q in p):
                ins += sign * a
                continue
            ins += sign * area(clip(p, circ))
    return tot, ins


def haversine(lon1, lat1, lon2, lat2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R_EARTH * math.asin(math.sqrt(a))


def bbox_of(geom):
    xs, ys = [], []
    for poly in polys_of(geom):
        for p in poly[0]:
            xs.append(p[0])
            ys.append(p[1])
    return min(xs), min(ys), max(xs), max(ys)


def simplify(ring, tol):
    """Douglas-Peucker (화면 표시용)"""
    if len(ring) < 5:
        return ring
    keep = [False] * len(ring)
    keep[0] = keep[-1] = True
    stack = [(0, len(ring) - 1)]
    while stack:
        a, b = stack.pop()
        ax, ay = ring[a]
        bx, by = ring[b]
        dx, dy = bx - ax, by - ay
        norm = math.hypot(dx, dy)
        best, idx = -1.0, -1
        for i in range(a + 1, b):
            px, py = ring[i]
            d = abs(dy * px - dx * py + bx * ay - by * ax) / norm if norm else math.hypot(px - ax, py - ay)
            if d > best:
                best, idx = d, i
        if best > tol and idx > 0:
            keep[idx] = True
            stack.append((a, idx))
            stack.append((idx, b))
    out = [ring[i] for i in range(len(ring)) if keep[i]]
    return out if len(out) >= 4 else ring


def config_hash(cfg):
    key = json.dumps([[h["id"], h["lon"], h["lat"]] for h in cfg["hospitals"]] + [cfg["radii"], cfg["max_radius"]])
    return hashlib.sha1(key.encode()).hexdigest()[:12]


# ---------------------------------------------------------------- 1) 경계

def git(*args, cwd=None):
    return subprocess.run(["git"] + list(args), cwd=cwd, check=True, capture_output=True, text=True).stdout


def boundary_step(cfg, status, force=False):
    tmp = tempfile.mkdtemp(prefix="admdong")
    try:
        log("[경계] vuski/admdongkor 버전 목록 확인")
        git("clone", "--depth", "1", "--filter=blob:none", "--sparse", VUSKI_URL, tmp)
        names = git("ls-tree", "-d", "--name-only", "HEAD", cwd=tmp).split()
        vers = sorted(n for n in names if re.fullmatch(r"ver\d{8}", n))
        if not vers:
            raise RuntimeError("버전 폴더를 찾지 못함")
        latest = vers[-1]
        old = load("fractions.json", {})
        chash = config_hash(cfg)
        if not force and old.get("version") == latest and old.get("config_hash") == chash:
            log("[경계] 최신 버전(%s) 그대로이므로 재계산 생략" % latest)
            return False
        log("[경계] %s 내려받아 계산 (이전: %s)" % (latest, old.get("version")))
        git("sparse-checkout", "set", latest, cwd=tmp)
        files = glob.glob(os.path.join(tmp, latest, "*.geojson"))
        if not files:
            raise RuntimeError("geojson 파일 없음")
        with open(files[0], encoding="utf-8") as f:
            gj = json.load(f)
        compute_boundary(cfg, gj["features"], latest)
        status["boundary"] = {"version": latest, "computed": now_kst(), "ok": True}
        return True
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def compute_boundary(cfg, features, version):
    maxr = cfg["max_radius"]
    radii = cfg["radii"]
    boxes = []
    for h in cfg["hospitals"]:
        dlat = (maxr + 1000) / 111320.0
        dlon = dlat / math.cos(math.radians(h["lat"]))
        boxes.append((h["lon"] - dlon, h["lat"] - dlat, h["lon"] + dlon, h["lat"] + dlat))
    cand = []
    for f in features:
        x0, y0, x1, y1 = bbox_of(f["geometry"])
        if any(x0 <= b[2] and x1 >= b[0] and y0 <= b[3] and y1 >= b[1] for b in boxes):
            cand.append(f)
    log("[경계] 후보 행정동 %d개" % len(cand))
    fractions = {}
    used = set()
    for h in cfg["hospitals"]:
        proj = projector(h["lon"], h["lat"])
        fractions[h["id"]] = {}
        for r in radii:
            circ = circle(r)
            fr = {}
            for f in cand:
                tot, ins = overlap(f["geometry"], proj, circ, r)
                if ins > 0 and tot > 0:
                    fr[f["properties"]["adm_cd2"]] = round(min(1.0, ins / tot), 6)
            fractions[h["id"]][str(r)] = fr
            used.update(fr.keys())
            log("[경계] %s %dm: 행정동 %d개" % (h["label"], r, len(fr)))
    feats = []
    areas = {}
    for f in cand:
        code = f["properties"]["adm_cd2"]
        if code not in used:
            continue
        x0, y0, x1, y1 = bbox_of(f["geometry"])
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        near = min(haversine(h["lon"], h["lat"], cx, cy) for h in cfg["hospitals"])
        tol = 0.00006 if near <= 15000 else 0.0003
        proj = projector(cx, cy)
        a = 0.0
        geom = []
        for poly in polys_of(f["geometry"]):
            rings = []
            for k, ring in enumerate(poly):
                a += (1 if k == 0 else -1) * area(proj(ring))
                s = simplify([(round(p[0], 6), round(p[1], 6)) for p in ring], tol)
                rings.append([[round(p[0], 5), round(p[1], 5)] for p in s])
            geom.append(rings)
        areas[code] = round(a / 1e6, 4)
        p = f["properties"]
        feats.append({"type": "Feature",
                      "properties": {"code": code, "name": p["adm_nm"].split()[-1], "sgg": p.get("sggnm", ""),
                                     "sido": p.get("sidonm", ""), "km2": areas[code]},
                      "geometry": {"type": "MultiPolygon", "coordinates": geom}})
    save("boundary.json", {"type": "FeatureCollection", "version": version, "features": feats})
    save("fractions.json", {"version": version, "config_hash": config_hash(cfg), "computed": now_kst(),
                            "fractions": fractions, "areas": areas,
                            "all_codes": sorted(f["properties"]["adm_cd2"] for f in features)})
    log("[경계] 저장: 표시용 행정동 %d개" % len(feats))


# ---------------------------------------------------------------- 2) 인구

def month_list(n=4):
    d = datetime.datetime.now(KST).date().replace(day=1)
    out = []
    for _ in range(n):
        d = (d - datetime.timedelta(days=1)).replace(day=1)
        out.append(d.strftime("%Y%m"))
    return out


def pop_items(text):
    try:
        obj = json.loads(text)
    except Exception:
        return None, []
    resp = obj.get("Response", {})
    head = resp.get("head", {})
    items = resp.get("items") or {}
    it = items.get("item", []) if isinstance(items, dict) else []
    if isinstance(it, dict):
        it = [it]
    return head, it


def to_int(v):
    try:
        return int(str(v).replace(",", "") or 0)
    except ValueError:
        return 0


def fetch_pop(sgg, ym):
    rows, page = [], 1
    while True:
        st, tx = get_retry(POP_URL, {"admmCd": sgg, "srchFrYm": ym, "srchToYm": ym, "lv": 3, "regSeCd": 1,
                                     "type": "JSON", "numOfRows": 100, "pageNo": page}, "인구 %s %s p%d" % (sgg, ym, page))
        head, it = pop_items(tx)
        if head is None:
            return None, "status=%s %s" % (st, clean(tx)[:200])
        code = str(head.get("resultCode", ""))
        if code == "3":
            return [], ""
        if code not in ("0", "00"):
            return None, "resultCode=%s %s" % (code, head.get("resultMsg"))
        rows += it
        total = to_int(head.get("totalCount"))
        if len(rows) >= total or not it:
            return rows, ""
        page += 1


def population_step(cfg, status):
    boundary = load("boundary.json", None)
    if not boundary:
        raise RuntimeError("boundary.json 없음 (경계 먼저 필요)")
    codes = sorted({f["properties"]["code"] for f in boundary["features"]})
    sggs = sorted({c[:5] + "00000" for c in codes})
    pop = load("population.json", {"statsYm": None, "dongs": {}})
    latest = None
    for ym in month_list():
        rows, err = fetch_pop(sggs[0], ym)
        if rows:
            latest = ym
            break
        log("[인구] %s 자료 없음 %s" % (ym, err))
    if not latest:
        raise RuntimeError("최근 4개월 인구 자료를 받지 못함")
    done = set()
    if pop.get("source") == "api":
        done = {c[:5] + "00000" for c, v in pop["dongs"].items() if v.get("ym") == latest}
    todo = [s for s in sggs if s not in done]
    if not todo:
        log("[인구] 최신(%s) 그대로이므로 생략" % latest)
        return False
    log("[인구] %s 기준, 시군구 %d곳 조회 (전체 %d곳 중 아직 안 받은 곳)" % (latest, len(todo), len(sggs)))
    dongs = dict(pop["dongs"])
    failed = []
    for sgg in todo:
        rows, err = fetch_pop(sgg, latest)
        if rows is None:
            failed.append(sgg)
            log("[인구] %s 실패: %s" % (sgg, err))
            continue
        for r in rows:
            code = str(r.get("admmCd", ""))
            if len(code) != 10:
                continue
            dongs[code] = {"n": r.get("dongNm", ""), "g": r.get("sggNm", ""), "ym": latest,
                           "t": to_int(r.get("totNmprCnt")), "m": to_int(r.get("maleNmprCnt")),
                           "f": to_int(r.get("femlNmprCnt")),
                           "am": [to_int(r.get("male%dAgeNmprCnt" % d)) for d in DECADES],
                           "af": [to_int(r.get("feml%dAgeNmprCnt" % d)) for d in DECADES]}
        log("[인구] %s: %d개 동" % (sgg, len(rows)))
    merged, notes = merge_orphans(dongs, boundary, load("fractions.json", {}).get("all_codes"))
    missing = [c for c in codes if c not in merged]
    save("population.json", {"statsYm": latest, "source": "api", "updated": now_kst(), "dongs": dongs})
    status["population"] = {"statsYm": latest, "updated": now_kst(), "failed": failed, "missing": missing,
                            "merged": notes, "ok": not failed}
    return True


def merge_orphans(dongs, boundary, all_codes=None):
    """경계 파일 전체에 없는 인구 행정동(출장소, 경계보다 늦게 나뉜 동)을 같은 시군구의 경계 행정동에 합침"""
    names = {f["properties"]["code"]: f["properties"]["name"] for f in boundary["features"]}
    known = set(all_codes or []) | set(names)
    out = {c: v for c, v in dongs.items() if c in names}
    copied, notes = set(), []

    def base(n):
        return re.sub(r"제?\d+", "", n or "")

    def stem(n):
        return re.sub(r"(읍|면|동)$", "", n or "")
    for oc in sorted(dongs):
        if oc in known:
            continue
        ov = dongs[oc]
        on = ov.get("n", "")
        same = [c for c in names if c[:5] == oc[:5]]
        if not same:
            continue
        cands = [c for c in same if names[c] and on != names[c] and on.startswith(names[c])]
        if len(cands) != 1 and on.endswith("출장소"):
            st = [c for c in same if len(stem(names[c])) >= 2 and on.startswith(stem(names[c]))]
            st.sort(key=lambda c: -len(stem(names[c])))
            cands = st[:1] if st and (len(st) == 1 or len(stem(names[st[0]])) > len(stem(names[st[1]]))) else []
        if len(cands) != 1:
            cands = [c for c in same if c not in dongs and base(names[c]) == base(on)]
        if len(cands) != 1:
            cands = [c for c in same if c not in dongs]
        if len(cands) != 1:
            continue
        tgt = cands[0]
        if tgt not in copied:
            cur = out.get(tgt)
            cur = dict(cur) if cur else {"n": names[tgt], "g": ov.get("g", ""), "ym": ov.get("ym"), "t": 0, "m": 0,
                                         "f": 0, "am": [0] * 11, "af": [0] * 11}
            cur["am"], cur["af"] = list(cur["am"]), list(cur["af"])
            out[tgt] = cur
            copied.add(tgt)
        cur = out[tgt]
        for k in ("t", "m", "f"):
            cur[k] += ov.get(k, 0)
        cur["am"] = [a + b for a, b in zip(cur["am"], ov.get("am", [0] * 11))]
        cur["af"] = [a + b for a, b in zip(cur["af"], ov.get("af", [0] * 11))]
        cur["merged"] = cur.get("merged", []) + [on]
        notes.append("%s(%s) -> %s(%s)" % (on, oc, names[tgt], tgt))
    return out, notes


# ---------------------------------------------------------------- 2-1) 시도 전체 인구 추이

def ym_add(ym, k):
    y, m = int(ym[:4]), int(ym[4:]) - 1 + k
    return "%04d%02d" % (y + m // 12, m % 12 + 1)


def point_in_geom(lon, lat, geom):
    def inside(ring):
        c = False
        n = len(ring)
        for i in range(n):
            x1, y1 = ring[i]
            x2, y2 = ring[(i + 1) % n]
            if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
                c = not c
        return c
    for poly in polys_of(geom):
        if poly and inside(poly[0]) and not any(inside(h) for h in poly[1:]):
            return True
    return False


def hospital_regions(cfg):
    """병원 좌표가 속한 행정동으로 시도 이름과 코드를 정함 (config의 sido, sido_code가 있으면 그것을 씀)"""
    boundary = load("boundary.json", {"features": []})
    out = {}
    for h in cfg["hospitals"]:
        if h.get("sido") and h.get("sido_code"):
            out[h["id"]] = {"sido": h["sido"], "code": h["sido_code"]}
            continue
        for f in boundary["features"]:
            if point_in_geom(h["lon"], h["lat"], f["geometry"]):
                out[h["id"]] = {"sido": f["properties"]["sido"], "code": f["properties"]["code"][:2] + "00000000"}
                break
    return out


def fetch_trend(code, lv, fr, to):
    rows, page = [], 1
    while True:
        st, tx = get_retry(STDG_URL, {"stdgCd": code, "srchFrYm": fr, "srchToYm": to, "lv": lv, "regSeCd": 1,
                                      "type": "JSON", "numOfRows": 100, "pageNo": page},
                           "시도 인구 추이 %s~%s lv%d p%d" % (fr, to, lv, page))
        head, it = pop_items(tx)
        if head is None:
            return None, "status=%s %s" % (st, clean(tx)[:200])
        rc = str(head.get("resultCode", ""))
        if rc == "3":
            return rows, ""
        if rc not in ("0", "00"):
            return None, "resultCode=%s %s" % (rc, head.get("resultMsg"))
        rows += it
        if len(rows) >= to_int(head.get("totalCount")) or not it:
            return rows, ""
        page += 1


def trend_step(cfg, status):
    regions = hospital_regions(cfg)
    sidos = {}
    for r in regions.values():
        sidos[r["sido"]] = r["code"]
    if not sidos:
        raise RuntimeError("병원이 속한 시도를 찾지 못함")
    tr = load("trend.json", {"series": {}})
    series = tr.setdefault("series", {})
    for s in sidos:
        series.setdefault(s, {})
    last = month_list(1)[0]
    months = []
    m = TREND_START
    while m <= last:
        months.append(m)
        m = ym_add(m, 1)
    missing = [m for m in months if any(m not in series[s] for s in sidos)]
    tr["regions"] = regions
    if not missing:
        log("[추이] 새로 받을 달이 없어 생략 (최근 %s)" % last)
        save("trend.json", tr)
        return False
    windows, cur = [], []
    for m in missing:
        if cur and (ym_add(cur[-1], 1) != m or len(cur) == 3):
            windows.append(cur)
            cur = []
        cur.append(m)
    if cur:
        windows.append(cur)
    log("[추이] %s 시도, 빈 달 %d개를 %d번에 나눠 조회" % (", ".join(sidos), len(missing), len(windows)))
    failed = []

    def take(rows, w, only=None):
        for r in rows:
            ym = str(r.get("statsYm") or (w[0] if len(w) == 1 else ""))
            name = r.get("ctpvNm", "")
            if only:
                name = only
            if name in sidos and ym in w:
                series[name][ym] = {"t": to_int(r.get("totNmprCnt")), "m": to_int(r.get("maleNmprCnt")),
                                    "f": to_int(r.get("femlNmprCnt"))}

    for w in windows:
        rows, err = fetch_trend("1100000000", 1, w[0], w[-1])
        if rows is None:
            failed.append("%s~%s: %s" % (w[0], w[-1], err))
            log("[추이] %s~%s 실패: %s" % (w[0], w[-1], err))
            continue
        if rows and len(w) > 1 and any(not r.get("statsYm") for r in rows):
            for m in w:
                rm, err = fetch_trend("1100000000", 1, m, m)
                if rm is None:
                    failed.append("%s: %s" % (m, err))
                    continue
                take(rm, [m])
        else:
            take(rows, w)
        for s, code in sidos.items():
            lack = [m for m in w if m not in series[s]]
            if lack and rows:
                for m in lack:
                    rm, err = fetch_trend(code, 5, m, m)
                    if rm is None:
                        failed.append("%s %s: %s" % (s, m, err))
                        continue
                    take(rm, [m], only=s)
        log("[추이] %s~%s 완료" % (w[0], w[-1]))
    tr["updated"] = now_kst()
    tr["source"] = "행정안전부 법정동별(행정동 통반단위) 성/연령별 주민등록 인구수, 광역시도 단위"
    save("trend.json", tr)
    got = {s: len(v) for s, v in series.items() if s in sidos}
    status["trend"] = {"updated": now_kst(), "months": got, "failed": failed, "ok": not failed}
    log("[추이] 저장: " + ", ".join("%s %d개월" % kv for kv in got.items()))
    return True


# ---------------------------------------------------------------- 3) 병원

def hira_items(text):
    try:
        root = ET.fromstring(text)
    except Exception:
        return None, None, []
    code = root.findtext(".//resultCode")
    total = root.findtext(".//totalCount")
    return code, (int(total) if total and total.isdigit() else None), [{c.tag: (c.text or "") for c in it} for it in root.iter("item")]


def fetch_hira(params, label):
    rows, page = [], 1
    while True:
        q = dict(params)
        q.update({"pageNo": page, "numOfRows": 500})
        st, tx = get_retry(HIRA_URL, q, "병원 %s p%d" % (label, page), tries=6)
        code, total, it = hira_items(tx)
        if code is None or (code not in ("00", "0")):
            return None, "status=%s code=%s %s" % (st, code, clean(tx)[:200])
        rows += it
        log("  [%s] page %d: 이번 %d건, 누적 %d / 총 %s" % (label, page, len(it), len(rows), total))
        if total is None or len(rows) >= total or not it:
            if total is not None and len(rows) < total:
                return None, "건수 부족 %d / %d" % (len(rows), total)
            return rows, ""
        page += 1


def norm_url(u):
    """심평원 홈페이지 주소 정리: http(s) 주소만 남김"""
    u = (u or "").strip().rstrip(".,;")
    u = re.sub(r"^(https?://)+(https?:?/{1,2})", lambda m: m.group(2).rstrip("/:") + "://", u, flags=re.I)  # http://http//a.kr → http://a.kr
    if not u or " " in u or "." not in u:
        return ""
    if not re.match(r"^https?://", u, re.I):
        if re.match(r"^[a-z][a-z0-9+.-]*:", u, re.I) and not u.lower().startswith("www."):
            return ""
        u = "http://" + u
    return u if re.match(r"^https?://[^\s<>\"']+$", u, re.I) else ""


def classify(cl, name):
    t = TYPE_OF_CL.get(cl)
    if t == "general" and "대학" in name:
        return "univ"
    return t


# ---------------------------------------------------------------- 변동 기록(개원·폐원, 평가등급)

CHANGES_KEEP = 3000  # 최근 기록만 보관


def add_changes(kind, rows):
    """data/changes.json 에 오늘 날짜로 변동 기록 추가(같은 날 같은 내용은 한 번만)"""
    if not rows:
        return 0
    ch = load("changes.json", {"updated": None, "hospital": [], "eval": []})
    lst = ch.setdefault(kind, [])
    seen = set(json.dumps(x, ensure_ascii=False, sort_keys=True) for x in lst)
    day = now_kst()[:10]
    n = 0
    for r in rows:
        r = dict(r, d=day)
        k = json.dumps(r, ensure_ascii=False, sort_keys=True)
        if k not in seen:
            lst.append(r); seen.add(k); n += 1
    ch[kind] = lst[-CHANGES_KEEP:]
    ch["updated"] = now_kst()
    save("changes.json", ch)
    return n


def diff_hospitals(old_items, new_items, sido_name):
    """같은 묶음(시도·종별)의 전날 목록과 비교해 새로 생긴 기관, 목록에서 빠진 기관을 돌려줌"""
    key = lambda it: (it[0], it[4])
    o = {key(it): it for it in old_items}
    n = {key(it): it for it in new_items}
    out = []
    for k in n.keys() - o.keys():
        it = n[k]
        out.append({"ev": "신규", "n": it[0], "t": it[1], "a": it[4], "s": sido_name, "e": it[8] if len(it) > 8 else ""})
    for k in o.keys() - n.keys():
        it = o[k]
        out.append({"ev": "제외", "n": it[0], "t": it[1], "a": it[4], "s": sido_name, "e": it[8] if len(it) > 8 else ""})
    return out


NEAR_MAX_AGE_H = 20        # 병원 4곳 반경(최대 반경) 안에 기관이 있는 시도: 매일 갱신
FAR_MAX_AGE_H = 24 * 7 - 4  # 그 밖의 시도: 약 일주일마다 갱신
DROP_RATIO = 0.5            # 직전 자료의 절반 미만으로 줄면 실패로 보고 이전 자료 유지


def to_item(r, cl):
    try:
        lon, lat = float(r.get("XPos")), float(r.get("YPos"))
    except (TypeError, ValueError):
        return None
    name = r.get("yadmNm", "")
    t = classify(cl, name)
    if not t:
        return None
    return [name, t, cl, r.get("sidoCd", ""), r.get("addr", ""), round(lon, 6), round(lat, 6),
            norm_url(r.get("hospUrl", "")), (r.get("estbDd") or "")[:8], int(r.get("drTotCnt") or 0)]


def age_hours(part):
    try:
        t = datetime.datetime.strptime(part["fetched"], "%Y-%m-%d %H:%M").replace(tzinfo=KST)
        return (datetime.datetime.now(KST) - t).total_seconds() / 3600.0
    except Exception:
        return 1e9


def hospitals_step(cfg, status):
    """전국 의료기관(대학병원, 종합병원, 병원, 요양병원, 의원)을 받아 둠. 지도 어디로 옮겨도 표시하기 위함"""
    old = load("hospitals.json", {})
    data = old if old.get("version") == 3 else {"version": 3, "parts": {}, "sido_names": {}}
    parts, names = data["parts"], data.setdefault("sido_names", {})
    near = set()
    for k, p in parts.items():
        sido = k.split("|")[0]
        if sido in near:
            continue
        for it in p["items"]:
            if any(haversine(h["lon"], h["lat"], it[5], it[6]) <= cfg["max_radius"] for h in cfg["hospitals"]):
                near.add(sido)
                break
    failed = []
    national = [c for c in cfg["hira_cl_codes"] if c in ("01", "11")]
    by_sido = [c for c in cfg["hira_cl_codes"] if c not in national]
    sidos = {k.split("|")[0] for k in parts}
    for cl in national:
        keys = [k for k in parts if k.endswith("|" + cl)]
        if keys and all(age_hours(parts[k]) < NEAR_MAX_AGE_H for k in keys):
            log("[병원] 전국 clCd=%s 최신이라 생략" % cl)
            continue
        log("[병원] 전국 clCd=%s 조회" % cl)
        rows, err = fetch_hira({"clCd": cl}, "전국 clCd=%s" % cl)
        if rows is None:
            failed.append("전국 clCd=%s: %s" % (cl, err))
            log("[병원] 실패, 이전 자료 유지: " + err)
            continue
        prev_total = sum(len(parts[k]["items"]) for k in keys)
        if (prev_total > 0 and not rows) or (prev_total >= 20 and len(rows) < prev_total * DROP_RATIO):
            failed.append("전국 clCd=%s: 건수 급감 %d → %d, 이전 자료 유지" % (cl, prev_total, len(rows)))
            log("[병원] 건수 급감, 이전 자료 유지: %d → %d" % (prev_total, len(rows)))
            continue
        groups = {}
        for r in rows:
            it = to_item(r, cl)
            if it and it[3]:
                groups.setdefault(it[3], []).append(it)
                names[it[3]] = r.get("sidoCdNm", names.get(it[3], ""))
        for k in keys:
            if k.split("|")[0] not in groups:
                del parts[k]
        for sido, its in groups.items():
            parts["%s|%s" % (sido, cl)] = {"fetched": now_kst(), "items": its}
            sidos.add(sido)
        save("hospitals.json", data)
    if not sidos:
        # 전국 조회가 모두 실패하고 이전 자료도 없을 때만 쓰는 심평원 시도코드 예비 목록 (확인 필요한 값)
        sidos = {"110000", "210000", "220000", "230000", "240000", "250000", "260000", "310000", "320000",
                 "330000", "340000", "350000", "360000", "370000", "380000", "390000", "410000"}
    order = sorted(sidos, key=lambda x: (x not in near, x))
    total_jobs = len(order) * len(by_sido)
    n = 0
    for sido in order:
        maxage = NEAR_MAX_AGE_H if (sido in near or not near) else FAR_MAX_AGE_H
        for cl in by_sido:
            n += 1
            k = "%s|%s" % (sido, cl)
            if k in parts and age_hours(parts[k]) < maxage:
                continue
            label = "%s(%s) clCd=%s, %d/%d" % (names.get(sido, ""), sido, cl, n, total_jobs)
            log("[병원] " + label + " 조회")
            rows, err = fetch_hira({"clCd": cl, "sidoCd": sido}, label)
            if rows is None:
                failed.append("%s: %s" % (label, err))
                log("[병원] 실패, 이전 자료 유지: " + err)
                continue
            new_items = [it for it in (to_item(r, cl) for r in rows) if it]
            prev_n = len(parts[k]["items"]) if k in parts else 0
            if (prev_n > 0 and not new_items) or (prev_n >= 20 and len(new_items) < prev_n * DROP_RATIO):
                # 심평원 서버 과부하 때 '정상 코드 + 0건'이 오는 경우가 있어, 급감한 결과는 저장하지 않음
                failed.append("%s: 건수 급감 %d → %d, 이전 자료 유지" % (label, prev_n, len(new_items)))
                log("[병원] 건수 급감, 이전 자료 유지: %d → %d" % (prev_n, len(new_items)))
                continue
            if k in parts and parts[k]["items"]:
                ch = diff_hospitals(parts[k]["items"], new_items, names.get(sido, sido))
                if len(ch) <= max(30, len(new_items) // 10):  # 한 번에 너무 많이 바뀌면 기록하지 않음(자료 이상 의심)
                    n_ch = add_changes("hospital", ch)
                    if n_ch:
                        log("[병원] %s 변동 %d건 기록" % (label, n_ch))
                else:
                    log("[병원] %s 변동 %d건은 비정상으로 보고 기록 생략" % (label, len(ch)))
            parts[k] = {"fetched": now_kst(), "items": new_items}
            save("hospitals.json", data)
    save("hospitals.json", data)
    count = sum(len(p["items"]) for p in parts.values())
    status["hospitals"] = {"updated": now_kst(), "count": count, "parts": len(parts), "near_sidos": sorted(near),
                           "failed": failed[:30], "ok": not failed}
    log("[병원] 전국 %d곳 보관 (실패 %d건)" % (count, len(failed)))
    return True


# ---------------------------------------------------------------- 3-2) 병원평가 등급

# 화면 열 순서: 수술예방항생제, 마취, 급성기뇌졸중, 폐렴, 중환자실, 혈액투석, 만성폐쇄성폐질환
# (2026-12-16 내장 자료 237곳과 대조해 확인한 항목 번호)
EVAL_FIELDS = [("abx", "asmGrd05"), ("anes", "asmGrd21"), ("stroke", "asmGrd01"), ("pneumo", "asmGrd18"),
               ("icu", "asmGrd19"), ("hemo", "asmGrd03"), ("copd", "asmGrd17"),
               # 2026-12-18 추가(공공데이터포털 병원평가정보서비스 출력항목 설명 기준): 순서를 바꾸면 변동 비교가 어긋나므로 뒤에만 덧붙임
               ("cabg", "asmGrd06"),     # 관상동맥우회술
               ("colon", "asmGrd12"),    # 대장암
               ("breast", "asmGrd14"),   # 유방암
               ("lung", "asmGrd15"),     # 폐암
               ("nicu", "asmGrd20"),     # 신생아중환자실
               ("psych", "asmGrd04"),    # 의료급여정신과
               ("lrti", "asmGrd23")]     # 급성하기도감염 항생제 처방률
EVAL_CL = ("01", "11", "21")  # 상급종합, 종합병원, 병원


def eval_step(cfg, status):
    """심평원 병원평가정보서비스 전체 목록을 받아 병원급 이상 평가등급만 data/eval.json에 저장"""
    old = load("eval.json", {})
    rows, page, total = [], 1, None
    while True:
        st, tx = get_retry(EVAL_URL, {"numOfRows": 1000, "pageNo": page}, "병원평가 p%d" % page, tries=9)
        code, tot, its = hira_items(tx)
        if code not in ("00", "0"):
            raise RuntimeError("병원평가 p%d 실패: status=%s code=%s %s" % (page, st, code, clean(tx)[:150]))
        if total is None:
            total = tot
        rows += its
        log("  [병원평가] page %d: 이번 %d건, 누적 %d / 총 %s" % (page, len(its), len(rows), total))
        if not its or (total is not None and len(rows) >= total):
            break
        page += 1
    if not total or len(rows) < total:
        raise RuntimeError("병원평가 건수 부족 %d / %s, 이전 자료 유지" % (len(rows), total))
    items = []
    for r in rows:
        if r.get("clCd") not in EVAL_CL:
            continue
        g = [(r.get(f) or "").strip() for _, f in EVAL_FIELDS]
        if any(g):
            items.append([r.get("yadmNm", ""), r.get("addr", ""), r.get("clCd", ""), g])
    prev = len(old.get("items", []))
    if prev >= 20 and len(items) < prev * DROP_RATIO:
        raise RuntimeError("병원평가 건수 급감 %d → %d, 이전 자료 유지" % (prev, len(items)))
    if old.get("items"):
        names_ = [k for k, _ in EVAL_FIELDS]
        prev_map = {(i[0], i[1]): i[3] for i in old["items"]}
        ev_ch = []
        for i in items:
            pg = prev_map.get((i[0], i[1]))
            if pg is None:
                continue
            for f, a, b in zip(names_, pg, i[3]):
                if a != b:
                    ev_ch.append({"n": i[0], "a": i[1], "f": f, "from": a, "to": b})
        if len(ev_ch) <= 2000:
            log("[병원평가] 등급 변동 %d건 기록" % add_changes("eval", ev_ch))
    save("eval.json", {"updated": now_kst(), "source": "건강보험심사평가원 병원평가정보서비스(공공데이터포털)",
                       "fields": [k for k, _ in EVAL_FIELDS], "total": total, "items": items})
    status["eval"] = {"updated": now_kst(), "count": len(items), "total": total, "fields": len(EVAL_FIELDS), "ok": True}
    log("[병원평가] 병원급 이상 %d곳 저장 (전체 %d곳 중)" % (len(items), total))


# ---------------------------------------------------------------- 4) 화면용 파일


COMPARE_RADIUS_M = 5000                      # 경쟁병원 비교 반경
COMPARE_TYPES = ("univ", "general", "hospital")  # 대학병원·종합병원·병원(의원·요양병원 제외)


def eval_addr_key(a):
    a = str(a or "").split(",")[0]
    a = re.sub(r"\(.*$", "", a)
    a = re.sub(r"([0-9]+)-(0|\1)(?![0-9])", r"\1", a)
    return re.sub(r"\s", "", a)


def build_compare(cfg, hosp):
    """부민병원별 반경 5km 안 병원급 이상 기관 비교표(data/compare.json)"""
    ev = load("eval.json", {})
    fields = ev.get("fields", [])
    by_addr = {eval_addr_key(i[1]): i[3] for i in ev.get("items", [])}
    out = {"updated": now_kst(), "radius_m": COMPARE_RADIUS_M, "eval_fields": fields,
           "eval_updated": ev.get("updated"), "hospitals": []}
    allit = [it for p in hosp.get("parts", {}).values() for it in p["items"] if it[1] in COMPARE_TYPES]
    for h in cfg["hospitals"]:
        rows = []
        for it in allit:
            d = haversine(h["lon"], h["lat"], it[5], it[6])
            if d <= COMPARE_RADIUS_M:
                g = by_addr.get(eval_addr_key(it[4]))
                rows.append([it[0], it[1], round(d / 1000, 2), it[8] if len(it) > 8 else "",
                             it[9] if len(it) > 9 else None, g, it[4]])
        rows.sort(key=lambda r: r[2])
        out["hospitals"].append({"id": h["id"], "label": h["label"], "name": h.get("hira_name", ""), "rows": rows})
    save("compare.json", out)
    log("[비교] 부민병원 %d곳 반경 %dkm 비교표 생성" % (len(out["hospitals"]), COMPARE_RADIUS_M // 1000))


# ---------------------------------------------------------------- 홈페이지 주소 점검(2026-12-18)
# 매일 저장된 홈페이지 주소에 접속해 봄. 도메인이 아예 없는 주소(DNS 실패)가 이틀 연속이면 연결하지 않고,
# 하위 주소가 404·410이면 사이트 첫 화면이 열릴 때 그 주소로 바꿈. 시간 초과·403 등은 해외 서버 차단일 수 있어 그대로 둠.
LINK_DNS_DROP = 2


def check_url(url, timeout=12):
    try:
        sp = urllib.parse.urlsplit(url)
        host = sp.hostname or ""
        try:
            host.encode("ascii")
        except UnicodeEncodeError:   # 한글 도메인은 퓨니코드로 바꿔 접속
            url = urllib.parse.urlunsplit((sp.scheme, host.encode("idna").decode() + (":%d" % sp.port if sp.port else ""), sp.path, sp.query, sp.fragment))
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (link check)"})
        import ssl
        with urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context()) as r:
            return r.status, ""
    except urllib.error.HTTPError as e:
        return e.code, ""
    except Exception as e:
        s_ = repr(e)
        if "Name or service not known" in s_ or "No address associated" in s_:
            return -1, "dns"
        return -1, "other"


def load_overrides():
    """data/homepage_overrides.json: 심평원에 없거나 틀린 홈페이지를 직접 지정 [{name, addr(주소 일부), url}]"""
    return [o for o in load("homepage_overrides.json", {"items": []}).get("items", []) if o.get("name") and o.get("url")]


def final_url(name, addr, url, lc, ov):
    for o in ov:
        if o["name"] == name and (not o.get("addr") or o["addr"] in str(addr)):
            return norm_url(o["url"])
    if not url:
        return ""
    e = lc.get(url) or {}
    if e.get("dns", 0) >= LINK_DNS_DROP:
        return ""
    return e.get("fix") or norm_url(url)


def links_step(cfg, status):
    from concurrent.futures import ThreadPoolExecutor
    hosp = load("hospitals.json", {})
    lc = load("linkcheck.json", {})
    urls = sorted({it[7] for p in (hosp.get("parts") or {}).values() for it in p.get("items", []) if it[7]})
    if not urls:
        raise RuntimeError("점검할 주소 없음")
    with ThreadPoolExecutor(48) as ex:
        res = dict(zip(urls, ex.map(check_url, urls)))
    today, out, c = now_kst()[:10], {}, {"ok": 0, "dns": 0, "fixed": 0, "other": 0}
    for url, (st, kind) in res.items():
        e = dict(lc.get(url) or {})
        e["dns"] = e.get("dns", 0) + 1 if kind == "dns" else 0
        e["st"], e["d"] = st, today
        e.pop("fix", None)
        sp = urllib.parse.urlsplit(url)
        if st in (404, 410) and sp.path not in ("", "/"):
            slash = url.split("?")[0].split("#")[0]
            slash = slash + "/" if not slash.endswith("/") else ""
            root = "%s://%s/" % (sp.scheme, sp.netloc)
            if slash and 200 <= check_url(slash)[0] < 400:      # '/seoul' → '/seoul/' 먼저 시도
                e["fix"] = slash
            elif 200 <= check_url(root)[0] < 400:
                e["fix"] = root
        out[url] = e
        if 200 <= st < 400: c["ok"] += 1
        elif e.get("fix"): c["fixed"] += 1
        elif kind == "dns": c["dns"] += 1
        else: c["other"] += 1
    save("linkcheck.json", out)
    status["links"] = {"updated": now_kst(), "count": len(urls), "result": c, "ok": True}
    log("[홈페이지 점검] %d개: 정상 %d, 첫 화면으로 교체 %d, 도메인 없음 %d, 기타(차단·시간초과 등) %d" % (len(urls), c["ok"], c["fixed"], c["dns"], c["other"]))


# ---------------------------------------------------------------- 국가건강검진기관(2026-12-18)
HMC_URL = os.environ.get("HMC_URL", "https://apis.data.go.kr/B550928/HmcSearchService/getRegnHmcList")
HMC_KINDS = ["상급종합병원", "종합병원", "병원", "의원", "치과병원", "치과의원", "보건기관", "한방병원", "한의원", "요양병원", "기타"]


SIDO_ALIAS = {"전라남도": "전남광주통합특별시", "광주광역시": "전남광주통합특별시", "전라북도": "전북특별자치도", "강원도": "강원특별자치도"}


def split_addr(a):
    """주소 → (시도, 시군구, 읍·면·동). 동은 괄호 안 첫 동 이름, 없으면 주소 속 읍·면"""
    a = re.sub(r"\s+", " ", str(a or "")).strip()
    toks = a.split(" ")
    sido = toks[0] if toks else ""
    sgg = toks[1] if len(toks) > 1 else ""
    if len(toks) > 2 and re.search(r"[시군]$", sgg) and re.search(r"구$", toks[2]):
        sgg = sgg + " " + toks[2]
    sido = SIDO_ALIAS.get(sido, sido)
    dong = ""
    m = re.search(r"\(\s*([^,()\s]+?(?:동|\d+가|리|로))\s*[,)]", a)   # 주소 끝 괄호의 첫 동(예: '(마장동, 현대(아)상가)' → 마장동)
    if m:
        part = m.group(1)
        dong = re.sub(r"\d+가$", "", part) if re.search(r"동\d+가$", part) else part
    if not dong:
        m = re.search(r"\s(\S+[읍면])\s", " " + a + " ")
        if m:
            dong = m.group(1)
    return sido, sgg, dong


def checkup_step(cfg, status):
    old = load("checkup.json", {})
    rows, page, total = [], 1, None
    while True:
        st, tx = get_retry(HMC_URL, {"pageNo": page, "numOfRows": 1000}, "검진기관 p%d" % page, tries=6)
        code, tot, its = hira_items(tx)
        if code not in ("00", "0"):
            raise RuntimeError("검진기관 p%d 실패: status=%s code=%s %s" % (page, st, code, clean(tx)[:150]))
        if total is None:
            total = tot
        rows += its
        if not its or (total is not None and len(rows) >= total):
            break
        page += 1
    if not total or len(rows) < total:
        raise RuntimeError("검진기관 건수 부족 %d / %s, 이전 자료 유지" % (len(rows), total))
    prev = len(old.get("items", []))
    if prev >= 20 and len(rows) < prev * DROP_RATIO:
        raise RuntimeError("검진기관 건수 급감 %d → %d, 이전 자료 유지" % (prev, len(rows)))
    items, seen = [], set()
    for r in rows:
        no = (r.get("hmcNo") or "").strip()
        if not no or no in seen:
            continue
        seen.add(no)
        kind = (r.get("ykindnm") or "기타").strip()
        if kind not in HMC_KINDS:
            HMC_KINDS.append(kind)
        sido, sgg, dong = split_addr(r.get("locAddr"))
        try:
            lon, lat = round(float(r.get("cxVl")), 6), round(float(r.get("cyVl")), 6)
        except (TypeError, ValueError):
            lon = lat = None
        tel = (r.get("hmcTelNo") or "").strip()
        items.append([no, (r.get("hmcNm") or "").strip(), HMC_KINDS.index(kind), sido, sgg, dong,
                      re.sub(r"\s+", " ", (r.get("locAddr") or "")).strip(), tel, lon, lat])
    save("checkup.json", {"updated": now_kst(), "source": "국민건강보험공단 검진기관 찾기 조회(공공데이터포털, 출처표시)",
                          "kinds": HMC_KINDS, "fields": ["no", "name", "kind", "sido", "sgg", "dong", "addr", "tel", "lon", "lat"],
                          "total": total, "items": items})
    status["checkup"] = {"updated": now_kst(), "count": len(items), "ok": True}
    log("[검진기관] %d곳 저장" % len(items))


HOMEPAGE_CL = ("01", "11", "21", "28", "29")   # 홈페이지 연결 대상: 상급종합·종합병원·병원·요양병원·정신병원


def homepage_addr_key(a):
    """'부산광역시 서구 구덕로 179, (아미동)' → '서구|구덕로179' (화면 쪽 주소 찾기와 같은 규칙)"""
    a = re.sub(r"\(.*?\)", " ", str(a or "")).replace(",", " ").strip()
    a = re.sub(r"^\S*(특별시|광역시|특별자치시|특별자치도|통합특별시|도)\s+", "", a)
    m = re.search(r"(\S+[시군구])\s+(?:\S+[구읍면]\s+)?(\S+?(?:로|길)(?:\s*\d+(?:번?길))?)\s*(\d+(?:-\d+)?)", a)
    if not m:
        return ""
    return m.group(1) + "|" + re.sub(r"\s", "", m.group(2)) + m.group(3)


def build_homepages(hosp):
    """대시보드 탭의 기관명 → 심평원 등록 홈페이지(data/homepages.json). 같은 이름은 시군구로 구분"""
    out = {}
    lc, ov = load("linkcheck.json", {}), load_overrides()
    for p in (hosp.get("parts") or {}).values():
        for it in p.get("items", []):
            if it[2] not in HOMEPAGE_CL:
                continue
            it = it[:7] + [final_url(it[0], it[4], it[7], lc, ov)] + it[8:]
            toks = str(it[4]).split()
            row = [it[7], toks[1] if len(toks) > 1 else "", toks[2] if len(toks) > 2 else ""]
            # '의료법인 ○○재단 부민병원'처럼 법인명이 붙은 이름은 법인명을 뺀 이름으로도 찾게 함
            short = re.sub(r"^\(?(의료법인|재단법인|사회복지법인|학교법인|사단법인|의료재단|재단)\)?\s*\S*\s+", "", it[0].strip())
            for k in {re.sub(r"\s", "", it[0]), re.sub(r"\s", "", short)}:
                if k and row not in out.setdefault(k, []):
                    out[k].append(row)
    # 홈페이지가 하나도 없는 이름은 빼고, 같은 이름의 홈페이지 없는 기관은 남겨 잘못 연결되지 않게 함
    out = {k: v for k, v in out.items() if any(r[0] for r in v)}
    # 줄임 이름(예: '부산대')으로 적힌 표를 위해 주소(시군구|도로명+건물번호)로도 찾게 함. 같은 주소에 여러 기관이면 제외
    # 같은 주소에 기관이 여럿이면 [기관명, 주소, 종별]을 모두 남기고 화면에서 이름·종별로 고름
    by_addr = {}
    for p in (hosp.get("parts") or {}).values():
        for it in p.get("items", []):
            if it[2] not in HOMEPAGE_CL:
                continue
            it = it[:7] + [final_url(it[0], it[4], it[7], lc, ov)] + it[8:]
            k = homepage_addr_key(it[4])
            if k:
                by_addr.setdefault(k, []).append([re.sub(r"\s", "", it[0]), it[7], it[2]])
    by_addr = {k: sorted(v, key=lambda r: r[2]) for k, v in by_addr.items() if any(r[1] for r in v)}
    save("homepages.json", {"updated": now_kst(), "source": "건강보험심사평가원 병원정보서비스 홈페이지 주소", "items": out, "addr": by_addr})
    return len(out)


def build_step(cfg, status):
    boundary = load("boundary.json", {"features": []})
    fr = load("fractions.json", {})
    pop = load("population.json", {"statsYm": None, "dongs": {}})
    hosp = load("hospitals.json", {})
    if hosp.get("parts"):
        log("[홈페이지] 기관 %d곳 주소 저장" % build_homepages(hosp))
    trend = load("trend.json", {})
    dongs, notes = merge_orphans(pop.get("dongs", {}), boundary, fr.get("all_codes"))
    inst = {"clusters": {}}
    if hosp.get("version") == 3:
        keys = [t["key"] for t in cfg["types"]]
        fetched = [p["fetched"] for p in hosp["parts"].values()] or [None]
        _lc, _ov = load("linkcheck.json", {}), load_overrides()
        inst = {"version": 3, "types": keys, "fetched_min": min(fetched), "fetched_max": max(fetched),
                "items": [[it[0], keys.index(it[1]), it[4], round(it[5], 5), round(it[6], 5), final_url(it[0], it[4], it[7], _lc, _ov)]
                          for k in sorted(hosp["parts"]) for it in hosp["parts"][k]["items"] if it[1] in keys]}
    elif hosp.get("version") == 2:
        for cid, c in hosp.get("clusters", {}).items():
            inst["clusters"][cid] = {k: c[k] for k in ("fetched", "members", "lon", "lat", "radius", "items") if k in c}
    else:
        for hid, v in hosp.items():
            inst["clusters"][hid] = {"fetched": v.get("fetched"), "members": [hid],
                                     "items": [[i["n"], i["t"], i["c"], i.get("a", ""), i["lo"], i["la"], i.get("u", "")]
                                               for i in v.get("items", [])]}
    site = {"config": cfg, "status": status, "built": now_kst(),
            "boundaryVersion": boundary.get("version"),
            "fractions": fr.get("fractions", {}), "areas": fr.get("areas", {}),
            "population": {"statsYm": pop.get("statsYm"), "source": pop.get("source"), "merged": notes,
                           "dongs": dongs},
            "trend": {"series": trend.get("series", {}), "regions": trend.get("regions", {}),
                      "updated": trend.get("updated"), "source": trend.get("source")}}
    with open(path("site-data.js"), "w", encoding="utf-8") as f:
        f.write("window.SITE_DATA=")
        json.dump(site, f, ensure_ascii=False, separators=(",", ":"))
        f.write(";\n")
    with open(path("boundary.js"), "w", encoding="utf-8") as f:
        f.write("window.BOUNDARY=")
        json.dump(boundary, f, ensure_ascii=False, separators=(",", ":"))
        f.write(";\n")
    with open(path("inst.js"), "w", encoding="utf-8") as f:
        f.write("window.INST=")
        json.dump(inst, f, ensure_ascii=False, separators=(",", ":"))
        f.write(";\n")
    log("[화면] site-data.js, boundary.js, inst.js 생성")
    try:
        build_compare(cfg, hosp)
    except Exception as e:
        log("[비교] 생성 실패: %r" % e)


# ---------------------------------------------------------------- 실행

def main():
    steps = [a for a in sys.argv[1:] if not a.startswith("-")] or ["boundary", "eval", "checkup", "population", "trend", "hospitals", "links", "build"]
    if "all" in steps:
        steps = ["boundary", "eval", "checkup", "population", "trend", "hospitals", "links", "build"]
    force = "--force" in sys.argv
    with open(path("config.json"), encoding="utf-8") as f:
        cfg = json.load(f)
    status = load("status.json", {})
    status["last_run"] = now_kst()
    threading.Thread(target=heartbeat, daemon=True).start()
    log("갱신 시작: " + ", ".join(steps))
    failed = []
    if os.environ.get("CATCHUP") == "1":
        today = now_kst()[:10]
        done = [s_ for s_ in steps if s_ not in ("boundary", "build") and str((status.get(s_) or {}).get("updated", ""))[:10] == today
                and s_ not in (status.get("errors") or {})
                and not (s_ == "eval" and (status.get("eval") or {}).get("fields") != len(EVAL_FIELDS))]  # 평가 항목이 늘면 다시 수집
        steps = [s_ for s_ in steps if s_ not in done]
        log("보충 실행: 오늘 이미 갱신된 단계 건너뜀 " + (", ".join(done) or "없음"))
    for i, step in enumerate(steps):
        log("===== 단계 %d/%d: %s =====" % (i + 1, len(steps), step))
        try:
            if step == "boundary":
                boundary_step(cfg, status, force)
            elif step == "population":
                if not KEY and "POP_URL" not in os.environ:
                    raise RuntimeError("DATA_GO_KR_KEY 없음")
                population_step(cfg, status)
            elif step == "trend":
                if not KEY and "STDG_URL" not in os.environ:
                    raise RuntimeError("DATA_GO_KR_KEY 없음")
                trend_step(cfg, status)
            elif step == "hospitals":
                if not KEY and "HIRA_URL" not in os.environ:
                    raise RuntimeError("DATA_GO_KR_KEY 없음")
                hospitals_step(cfg, status)
            elif step == "checkup":
                checkup_step(cfg, status)
            elif step == "links":
                links_step(cfg, status)
            elif step == "eval":
                if not KEY and "EVAL_URL" not in os.environ:
                    raise RuntimeError("DATA_GO_KR_KEY 없음")
                eval_step(cfg, status)
            elif step == "build":
                pass
        except Exception as e:
            failed.append(step)
            log("[%s] 오류: %s" % (step, clean(repr(e))[:300]))
            status.setdefault("errors", {})[step] = {"at": now_kst(), "error": clean(repr(e))[:300]}
        else:
            status.setdefault("errors", {}).pop(step, None)
        save("status.json", status)
    build_step(cfg, status)
    save("status.json", status)
    log("갱신 끝" + (" (실패 단계: %s)" % ", ".join(failed) if failed else ""))
    if failed:
        sys.exit(1)


if os.environ.get("UPDATE_PY_IMPORT") != "1":
    main()
