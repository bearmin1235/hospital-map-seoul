"""
병원 주변 지도 데이터 갱신 스크립트

실행: python3 -u scripts/update.py [boundary] [population] [hospitals] [build]
      인자를 주지 않으면 전부 실행함 (boundary -> population -> hospitals -> build)

필요한 환경변수: DATA_GO_KR_KEY (공공데이터포털 서비스키, GitHub Secret으로 전달)
외부 라이브러리 없이 파이썬 표준 라이브러리만 사용함.

데이터 출처
  병원: 건강보험심사평가원 병원정보서비스 (getHospBasisList)
  인구: 행정안전부 행정동별(통반단위) 성/연령별 주민등록 인구수 (selectAdmmSexdAgePpltn)
  경계: 통계청 SGIS 행정동 경계 (vuski/admdongkor, CC BY 4.0)
"""
import os, sys, json, time, math, hashlib, datetime, subprocess, glob, shutil, tempfile, threading, re
import urllib.request, urllib.parse, urllib.error
import xml.etree.ElementTree as ET

KEY = os.environ.get("DATA_GO_KR_KEY", "").strip()
HIRA_URL = os.environ.get("HIRA_URL", "https://apis.data.go.kr/B551182/hospInfoServicev2/getHospBasisList")
POP_URL = os.environ.get("POP_URL", "https://apis.data.go.kr/1741000/admmSexdAgePpltn/selectAdmmSexdAgePpltn")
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

def http_get(url, params, timeout=150):
    q = urllib.parse.urlencode(params)
    if KEY:
        q = "serviceKey=" + urllib.parse.quote(KEY, safe="%") + "&" + q
    try:
        with urllib.request.urlopen(url + "?" + q, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:
        return -1, "요청 실패: " + repr(e)[:200]


def get_retry(url, params, what, tries=5):
    st, tx = -1, ""
    for i in range(tries):
        STATE["what"] = "%s (시도 %d)" % (what, i + 1)
        STATE["since"] = time.time()
        st, tx = http_get(url, params)
        sec = int(time.time() - STATE["since"])
        if st == 200 and "ResourceLimitException" not in tx and "<resultCode>99<" not in tx:
            return st, tx
        log("  재시도 필요: %s status=%s (%d초) %s" % (what, st, sec, clean(tx)[:120].replace("\n", " ")))
        time.sleep(5 + 5 * i)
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
        proj = projector((x0 + x1) / 2, (y0 + y1) / 2)
        a = 0.0
        geom = []
        for poly in polys_of(f["geometry"]):
            rings = []
            for k, ring in enumerate(poly):
                a += (1 if k == 0 else -1) * area(proj(ring))
                s = simplify([(round(p[0], 6), round(p[1], 6)) for p in ring], 0.00006)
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
                            "fractions": fractions, "areas": areas})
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
    missing_before = [c for c in codes if c not in pop["dongs"]]
    if pop.get("statsYm") == latest and not missing_before and pop.get("source") == "api":
        log("[인구] 최신(%s) 그대로이므로 생략" % latest)
        return False
    log("[인구] %s 기준, 시군구 %d곳 조회" % (latest, len(sggs)))
    dongs = dict(pop["dongs"])
    failed = []
    for sgg in sggs:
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
    missing = [c for c in codes if c not in dongs]
    save("population.json", {"statsYm": latest, "source": "api", "updated": now_kst(), "dongs": dongs})
    status["population"] = {"statsYm": latest, "updated": now_kst(), "failed": failed, "missing": missing,
                            "ok": not failed}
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


def fetch_hira(h, cl, radius):
    rows, page = [], 1
    while True:
        st, tx = get_retry(HIRA_URL, {"xPos": h["lon"], "yPos": h["lat"], "radius": radius, "clCd": cl,
                                      "pageNo": page, "numOfRows": 500},
                           "병원 %s clCd=%s p%d" % (h["label"], cl, page))
        code, total, it = hira_items(tx)
        if code is None or (code not in ("00", "0")):
            return None, "status=%s code=%s %s" % (st, code, clean(tx)[:200])
        rows += it
        log("  [%s clCd=%s] page %d: 이번 %d건, 누적 %d / 총 %s" % (h["label"], cl, page, len(it), len(rows), total))
        if total is None or len(rows) >= total or not it:
            if total is not None and len(rows) < total:
                return None, "건수 부족 %d / %d" % (len(rows), total)
            return rows, ""
        page += 1


def norm_url(u):
    """심평원 홈페이지 주소 정리: http(s) 주소만 남김"""
    u = (u or "").strip()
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


def hospitals_step(cfg, status):
    data = load("hospitals.json", {})
    st_h = status.setdefault("hospitals", {})
    for idx, h in enumerate(cfg["hospitals"]):
        log("[병원] (%d/%d) %s 반경 %dm 조회" % (idx + 1, len(cfg["hospitals"]), h["label"], cfg["max_radius"]))
        items, err = [], ""
        for cl in cfg["hira_cl_codes"]:
            rows, err = fetch_hira(h, cl, cfg["max_radius"])
            if rows is None:
                break
            for r in rows:
                try:
                    lon, lat = float(r.get("XPos")), float(r.get("YPos"))
                except (TypeError, ValueError):
                    continue
                d = haversine(h["lon"], h["lat"], lon, lat)
                if d > cfg["max_radius"]:
                    continue
                name = r.get("yadmNm", "")
                t = classify(cl, name)
                if not t:
                    continue
                it = {"n": name, "t": t, "c": cl, "a": r.get("addr", ""), "lo": round(lon, 6), "la": round(lat, 6),
                      "d": int(round(d))}
                url = norm_url(r.get("hospUrl", ""))
                if url:
                    it["u"] = url
                if name == h["hira_name"] and d < 300:
                    it["self"] = 1
                items.append(it)
        if err:
            log("[병원] %s 실패, 이전 자료 유지: %s" % (h["label"], err))
            st_h[h["id"]] = dict(st_h.get(h["id"], {}), ok=False, error=err, tried=now_kst())
            continue
        items.sort(key=lambda x: x["d"])
        data[h["id"]] = {"fetched": now_kst(), "items": items}
        save("hospitals.json", data)
        st_h[h["id"]] = {"ok": True, "fetched": now_kst(), "count": len(items)}
        log("[병원] %s 완료: %d곳" % (h["label"], len(items)))
    return True


# ---------------------------------------------------------------- 4) 화면용 파일

def build_step(cfg, status):
    boundary = load("boundary.json", {"features": []})
    fr = load("fractions.json", {})
    pop = load("population.json", {"statsYm": None, "dongs": {}})
    hosp = load("hospitals.json", {})
    codes = {f["properties"]["code"] for f in boundary["features"]}
    site = {"config": cfg, "status": status, "built": now_kst(),
            "boundaryVersion": boundary.get("version"),
            "fractions": fr.get("fractions", {}), "areas": fr.get("areas", {}),
            "population": {"statsYm": pop.get("statsYm"), "source": pop.get("source"),
                           "dongs": {c: v for c, v in pop.get("dongs", {}).items() if c in codes}},
            "hospitals": hosp}
    with open(path("site-data.js"), "w", encoding="utf-8") as f:
        f.write("window.SITE_DATA=")
        json.dump(site, f, ensure_ascii=False, separators=(",", ":"))
        f.write(";\n")
    with open(path("boundary.js"), "w", encoding="utf-8") as f:
        f.write("window.BOUNDARY=")
        json.dump(boundary, f, ensure_ascii=False, separators=(",", ":"))
        f.write(";\n")
    log("[화면] site-data.js, boundary.js 생성")


# ---------------------------------------------------------------- 실행

def main():
    steps = [a for a in sys.argv[1:] if not a.startswith("-")] or ["boundary", "population", "hospitals", "build"]
    if "all" in steps:
        steps = ["boundary", "population", "hospitals", "build"]
    force = "--force" in sys.argv
    with open(path("config.json"), encoding="utf-8") as f:
        cfg = json.load(f)
    status = load("status.json", {})
    status["last_run"] = now_kst()
    threading.Thread(target=heartbeat, daemon=True).start()
    log("갱신 시작: " + ", ".join(steps))
    failed = []
    for i, step in enumerate(steps):
        log("===== 단계 %d/%d: %s =====" % (i + 1, len(steps), step))
        try:
            if step == "boundary":
                boundary_step(cfg, status, force)
            elif step == "population":
                if not KEY and "POP_URL" not in os.environ:
                    raise RuntimeError("DATA_GO_KR_KEY 없음")
                population_step(cfg, status)
            elif step == "hospitals":
                if not KEY and "HIRA_URL" not in os.environ:
                    raise RuntimeError("DATA_GO_KR_KEY 없음")
                hospitals_step(cfg, status)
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


main()
