"""Fetch latest Taiwan Railway (TRA) and Eastbus (興東客運) fares from TDX.

Outputs:
  - fares.json     : 6 eastern TRA hubs <-> all 244 TRA stations + 21 major pairs
                     + core bus/ferry/flight fares
  - stations.json  : all 244 TRA stations grouped by county/city for dropdowns
  - bus_fares.json : all 興東客運 stops <-> 成功 adult full fares (from TDX)

Only uses Python standard library so no pip install is needed in GitHub Actions.
"""

from __future__ import annotations

import datetime
import gzip
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

TOKEN_URL = (
    "https://tdx.transportdata.tw/auth/realms/TDXConnect/"
    "protocol/openid-connect/token"
)
TRA_STATION_URL = "https://tdx.transportdata.tw/api/basic/v3/Rail/TRA/Station?$format=JSON"
TRA_ODFARE_URL = "https://tdx.transportdata.tw/api/basic/v3/Rail/TRA/ODFare?$format=JSON"
BUS_ROUTEFARE_URL = "https://tdx.transportdata.tw/api/basic/v2/Bus/RouteFare/InterCity/{route}?$format=JSON"
BUS_SCHEDULE_URL = "https://tdx.transportdata.tw/api/basic/v2/Bus/Schedule/InterCity/{route}?$format=JSON"
SCHEDULE_TAITUNG_ROUTES = ["8103", "8101", "8102", "8105", "8107", "8119", "8120", "8125"]
SCHEDULE_YULI_ROUTES = ["8181"]

EASTERN_HUBS = ["臺東", "玉里", "花蓮", "池上", "關山", "知本"]

MAJOR_STATIONS = [
    "臺東", "關山", "池上", "玉里", "花蓮", "宜蘭", "基隆", "臺北",
    "桃園", "新竹", "苗栗", "臺中", "彰化", "斗六", "嘉義", "臺南",
    "新左營", "高雄", "屏東", "枋寮", "知本",
]

# 排除易與「臺東成功鎮」混淆的臺鐵車站（臺中烏日「成功」站）
EXCLUDE_TRA_STATIONS = {"成功"}

ALIASES = {
    "斗六": ["雲林站"],
}

# 興東客運（原鼎東客運海線）行經成功鎮之主要公路客運路線
EASTBUS_ROUTES = [
    "8101", "8102", "8103", "8105", "8106", "8107",
    "8119", "8120", "8122", "8125", "8127", "8128", "8181",
]

# 核心公路客運票價同步目標（對應 fares.json 內 key）
BUS_TARGETS = [
    {
        "fare_key": "成功鎮_台東站",
        "route": "8103",
        "from_kw": ["成功"],
        "to_kw": ["台東轉運站", "臺東轉運站", "台東"],
    },
    {
        "fare_key": "成功鎮_富岡漁港",
        "route": "8103",
        "from_kw": ["成功"],
        "to_kw": ["富岡"],
    },
    {
        "fare_key": "成功鎮_玉里站",
        "route": "8181",
        "from_kw": ["成功"],
        "to_kw": ["玉里火車站", "玉里"],
    },
    {
        "fare_key": "台中站_南投",
        "route": "6333",
        "from_kw": ["台中車站", "臺中車站", "台中火車站", "臺中火車站", "干城"],
        "to_kw": ["省府", "光明", "中興", "南投"],
    },
]


def norm_tdx(name: str) -> str:
    return (name or "").strip().replace("台", "臺")


def to_app_label(name: str) -> str:
    return (name or "").strip().replace("臺", "台")


def to_app_key(name: str) -> str:
    lbl = to_app_label(name)
    return lbl if lbl.endswith("站") else lbl + "站"


def is_chenggong_stop(stop_name: str) -> bool:
    s = to_app_label(stop_name)
    return s in ("成功", "成功站", "成功鎮")


def is_taichung_6333_stop(stop_name: str) -> bool:
    s = to_app_label(stop_name)
    return s in ("干城", "干城站", "台中", "台中站", "台中車站", "台中火車站", "台中轉運中心") or ("干城" in s) or ("台中火車站" in s) or ("台中車站" in s)


def get_token(client_id: str, client_secret: str) -> str:
    data = urllib.parse.urlencode(
        {
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        TOKEN_URL,
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    token = payload.get("access_token")
    if not token:
        raise RuntimeError("TDX did not return an access_token")
    return token


def fetch_json(url: str, token: str):
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "cg-land-tools-fare-sync/1.0",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        raw = resp.read()
        encoding = (resp.headers.get("Content-Encoding") or "").lower()
        if "gzip" in encoding or raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        return json.loads(raw.decode("utf-8"))


def pick_tzechiang_adult_fare(od_entry: dict) -> int | None:
    fares = od_entry.get("Fares") or []
    candidates: list[int] = []
    for f in fares:
        ticket_type = f.get("TicketType")
        fare_class = f.get("FareClass")
        cabin_class = f.get("CabinClass")
        price = f.get("Price")
        if price is None:
            continue
        if ticket_type != 1 or fare_class != 1 or cabin_class != 1:
            continue
        try:
            p_int = int(round(float(price)))
        except (TypeError, ValueError):
            continue
        if p_int > 0:
            candidates.append(p_int)
    return min(candidates) if candidates else None


def extract_adult_bus_fare(fares_list: list) -> int | None:
    cands: list[int] = []
    for f in fares_list or []:
        t_type = f.get("TicketType")
        f_class = f.get("FareClass")
        price = f.get("Price")
        if price is None:
            continue
        if t_type not in (1, None) or f_class not in (1, None):
            continue
        try:
            p_int = int(round(float(price)))
        except (TypeError, ValueError):
            continue
        if p_int > 0:
            cands.append(p_int)
    return min(cands) if cands else None


def get_stop_name(obj: dict) -> str:
    raw = (obj or {}).get("StopName")
    if isinstance(raw, dict):
        return str(raw.get("Zh_tw", "")).strip()
    return str(raw or "").strip()


def match_kw(stop_name: str, keywords: list[str]) -> bool:
    n = norm_tdx(stop_name)
    for kw in keywords:
        if norm_tdx(kw) in n:
            return True
    return False


def main() -> int:
    client_id = os.environ.get("TDX_CLIENT_ID", "").strip()
    client_secret = os.environ.get("TDX_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        print("ERROR: Missing TDX_CLIENT_ID or TDX_CLIENT_SECRET", file=sys.stderr)
        return 1

    fares_path = "fares.json"
    with open(fares_path, "r", encoding="utf-8") as fh:
        fares_doc = json.load(fh)

    old_fares = fares_doc.get("fares", {})
    new_fares: dict[str, dict] = {
        k: v for k, v in old_fares.items() if v.get("type") != "火車"
    }
    preserved_non_tra = len(new_fares)

    print("Authenticating with TDX...")
    token = get_token(client_id, client_secret)

    # ------------------------------------------------------------------
    # 1) 臺鐵車站與票價同步
    # ------------------------------------------------------------------
    print("Fetching TRA stations...")
    st_data = fetch_json(TRA_STATION_URL, token)
    name_to_id: dict[str, str] = {}
    city_to_stations: dict[str, list[str]] = {}
    for st in st_data.get("Stations", []):
        st_id = st.get("StationID")
        zh = (st.get("StationName") or {}).get("Zh_tw") or ""
        city_raw = (st.get("LocationCity") or "").strip()
        if not city_raw:
            addr = (st.get("StationAddress") or "").strip()
            m = re.search(r"([\u4e00-\u9fff]{2}[縣市])", addr)
            if m:
                city_raw = m.group(1)
        if st_id and zh:
            n_zh = norm_tdx(zh)
            name_to_id[n_zh] = st_id
            if n_zh not in EXCLUDE_TRA_STATIONS:
                lbl_zh = to_app_label(n_zh)
                lbl_city = to_app_label(city_raw) or "其他"
                city_list = city_to_stations.setdefault(lbl_city, [])
                if lbl_zh not in city_list:
                    city_list.append(lbl_zh)

    print(f"Loaded {len(name_to_id)} TRA stations across {len(city_to_stations)} counties.")

    print("Fetching TRA ODFares (bulk)...")
    od_data = fetch_json(TRA_ODFARE_URL, token)
    od_list = od_data.get("ODFares", []) if isinstance(od_data, dict) else od_data
    print(f"Loaded {len(od_list)} ODFare entries.")

    od_index: dict[tuple[str, str], tuple[float, int]] = {}
    for item in od_list:
        o_id = item.get("OriginStationID")
        d_id = item.get("DestinationStationID")
        t_type = item.get("TrainType")
        if not o_id or not d_id or t_type != 3:
            continue
        price = pick_tzechiang_adult_fare(item)
        if price is None:
            continue
        try:
            dist = float(item.get("TravelDistance") or 999999)
        except (TypeError, ValueError):
            dist = 999999
        key = (o_id, d_id)
        if key not in od_index or (dist, price) < od_index[key]:
            od_index[key] = (dist, price)

    all_names = sorted(n for n in name_to_id.keys() if n not in EXCLUDE_TRA_STATIONS)

    def get_shortest_price(n_a: str, n_b: str) -> int | None:
        id_a = name_to_id.get(n_a)
        id_b = name_to_id.get(n_b)
        if not id_a or not id_b or id_a == id_b:
            return None
        cands = []
        if (id_a, id_b) in od_index:
            cands.append(od_index[(id_a, id_b)])
        if (id_b, id_a) in od_index:
            cands.append(od_index[(id_b, id_a)])
        if not cands:
            return None
        _, p = min(cands)
        return p

    seen_pairs: set[tuple[str, str]] = set()
    tra_count = 0

    def add_pair(n_a: str, n_b: str) -> None:
        nonlocal tra_count
        if n_a == n_b:
            return
        canon = tuple(sorted((n_a, n_b)))
        if canon in seen_pairs:
            return
        price = get_shortest_price(n_a, n_b)
        if price is None:
            return
        seen_pairs.add(canon)

        lbl_a = to_app_label(n_a)
        lbl_b = to_app_label(n_b)
        key_a = to_app_key(n_a)
        key_b = to_app_key(n_b)
        new_fares[f"{key_a}_{key_b}"] = {
            "name": f"{lbl_a} ➔ {lbl_b}",
            "price": price,
            "type": "火車",
        }
        tra_count += 1

        for alias_b in ALIASES.get(n_b, []):
            alias_lbl = alias_b.replace("站", "")
            new_fares[f"{key_a}_{alias_b}"] = {
                "name": f"{lbl_a} ➔ {lbl_b}({alias_lbl})",
                "price": price,
                "type": "火車",
            }
            tra_count += 1
        for alias_a in ALIASES.get(n_a, []):
            alias_lbl = alias_a.replace("站", "")
            new_fares[f"{alias_a}_{key_b}"] = {
                "name": f"{lbl_a}({alias_lbl}) ➔ {lbl_b}",
                "price": price,
                "type": "火車",
            }
            tra_count += 1

    for hub in EASTERN_HUBS:
        n_hub = norm_tdx(hub)
        if n_hub not in name_to_id:
            continue
        for dest in all_names:
            add_pair(n_hub, dest)

    major_list = [m for m in MAJOR_STATIONS if norm_tdx(m) in name_to_id]
    for i, st_a in enumerate(major_list):
        for st_b in major_list[i + 1 :]:
            add_pair(norm_tdx(st_a), norm_tdx(st_b))

    # ------------------------------------------------------------------
    # 2) 興東客運「成功 ⇄ 各站」完整票價同步 + 核心公路客運 (8103/8181/6333)
    # ------------------------------------------------------------------
    bus_cache: dict[str, list] = {}
    all_bus_routes = list(dict.fromkeys(EASTBUS_ROUTES + [t["route"] for t in BUS_TARGETS]))

    for idx, route in enumerate(all_bus_routes):
        if idx > 0:
            time.sleep(1.6)
        data = None
        for attempt in range(3):
            try:
                url = BUS_ROUTEFARE_URL.format(route=urllib.parse.quote(route))
                data = fetch_json(url, token)
                break
            except urllib.error.HTTPError as exc:
                if exc.code == 429 and attempt < 2:
                    wait_s = 3.5 * (attempt + 1)
                    print(f"RATE LIMIT on bus {route}; retrying in {wait_s:.1f}s...")
                    time.sleep(wait_s)
                    continue
                print(f"WARN: Failed to fetch bus {route} fares: {exc}")
                break
            except Exception as exc:
                print(f"WARN: Failed to fetch bus {route} fares: {exc}")
                break
        bus_cache[route] = data if isinstance(data, list) else []
        print(f"Loaded {len(bus_cache[route])} RouteFare records for bus {route}.")

    # 彙整所有興東客運路線「成功 ⇄ 各站」全票票價
    eastbus_from_cg: dict[str, int] = {}
    eastbus_by_route: dict[str, dict[str, int]] = {}
    taichung_6333: dict[str, int] = {}

    for rec in bus_cache.get("6333", []):
        rn_raw = rec.get("RouteName")
        rn_str = rn_raw.get("Zh_tw", "") if isinstance(rn_raw, dict) else str(rn_raw or "")
        if rn_str != "6333":
            continue
        for od in (rec.get("StageFares") or rec.get("ODFares") or []):
            o_obj = od.get("OriginStage") or od.get("OriginStop") or {}
            d_obj = od.get("DestinationStage") or od.get("DestinationStop") or {}
            o_name = get_stop_name(o_obj)
            d_name = get_stop_name(d_obj)
            if not o_name or not d_name:
                continue
            if is_taichung_6333_stop(o_name) and not is_taichung_6333_stop(d_name):
                other = to_app_label(d_name)
            elif is_taichung_6333_stop(d_name) and not is_taichung_6333_stop(o_name):
                other = to_app_label(o_name)
            else:
                continue
            p = extract_adult_bus_fare(od.get("Fares", []))
            if p is None:
                continue
            if other not in taichung_6333 or p < taichung_6333[other]:
                taichung_6333[other] = p

    if taichung_6333:
        print(f"BUS 6333: collected {len(taichung_6333)} stops <-> 台中/干城")

    for route in EASTBUS_ROUTES:
        route_map: dict[str, int] = {}
        for rec in bus_cache.get(route, []):
            rn_raw = rec.get("RouteName")
            rn_str = rn_raw.get("Zh_tw", "") if isinstance(rn_raw, dict) else str(rn_raw or "")
            if rn_str != route:
                continue
            for od in (rec.get("StageFares") or rec.get("ODFares") or []):
                o_obj = od.get("OriginStage") or od.get("OriginStop") or {}
                d_obj = od.get("DestinationStage") or od.get("DestinationStop") or {}
                o_name = get_stop_name(o_obj)
                d_name = get_stop_name(d_obj)
                if not o_name or not d_name:
                    continue

                if is_chenggong_stop(o_name) and not is_chenggong_stop(d_name):
                    other = to_app_label(d_name)
                elif is_chenggong_stop(d_name) and not is_chenggong_stop(o_name):
                    other = to_app_label(o_name)
                else:
                    continue

                p = extract_adult_bus_fare(od.get("Fares", []))
                if p is None:
                    continue
                if other not in route_map or p < route_map[other]:
                    route_map[other] = p
                if other not in eastbus_from_cg or p < eastbus_from_cg[other]:
                    eastbus_from_cg[other] = p

        if route_map:
            eastbus_by_route[route] = dict(sorted(route_map.items(), key=lambda x: (x[1], x[0])))
            print(f"EASTBUS {route}: collected {len(route_map)} stops <-> 成功")

    # 更新核心 fares.json 條目
    for tgt in BUS_TARGETS:
        f_key = tgt["fare_key"]
        route = tgt["route"]
        if f_key not in new_fares:
            continue
        found_price = None
        found_label = ""
        for rec in bus_cache.get(route, []):
            rn_raw = rec.get("RouteName")
            rn_str = rn_raw.get("Zh_tw", "") if isinstance(rn_raw, dict) else str(rn_raw or "")
            if rn_str != route:
                continue
            for od in (rec.get("StageFares") or rec.get("ODFares") or []):
                o_obj = od.get("OriginStage") or od.get("OriginStop") or {}
                d_obj = od.get("DestinationStage") or od.get("DestinationStop") or {}
                o_name = get_stop_name(o_obj)
                d_name = get_stop_name(d_obj)
                hit_fwd = match_kw(o_name, tgt["from_kw"]) and match_kw(d_name, tgt["to_kw"])
                hit_rev = match_kw(o_name, tgt["to_kw"]) and match_kw(d_name, tgt["from_kw"])
                if not (hit_fwd or hit_rev):
                    continue
                p = extract_adult_bus_fare(od.get("Fares", []))
                if p is not None and (found_price is None or p < found_price):
                    found_price = p
                    found_label = f"{o_name} -> {d_name}"
        if found_price is not None:
            old_p = new_fares[f_key].get("price")
            print(f"BUS {route} {f_key}: {old_p} -> {found_price} ({found_label})")
            new_fares[f_key]["price"] = found_price
        else:
            print(f"BUS {route} {f_key}: kept existing ${new_fares[f_key].get('price')} (no exact TDX match)")

    # 若興東客運完整清單有抓到台東／富岡／玉里，也可在缺失時補齊
    tz_tw = datetime.timezone(datetime.timedelta(hours=8))
    today_tw = datetime.datetime.now(tz_tw).strftime("%Y-%m-%d")

    # 寫出 fares.json
    fares_doc["updatedAt"] = today_tw
    fares_doc["tdxLastChecked"] = today_tw
    fares_doc["note"] = (
        "含 TDX 官方每日自動更新之臺鐵自強號全票（6 大東部樞紐 ⇄ 全台 244 站＋21 大站兩兩互查）、"
        "興東客運成功出發各站（詳見 bus_fares.json）、總達客運 6333（干城⇄省府前）、德安航空與離島船班。"
    )
    fares_doc["fares"] = new_fares
    with open(fares_path, "w", encoding="utf-8") as fh:
        json.dump(fares_doc, fh, ensure_ascii=False, separators=(",", ":"))
        fh.write("\n")

    # 寫出 stations.json
    city_order = [
        "台東縣", "花蓮縣", "宜蘭縣", "基隆市", "台北市", "新北市",
        "桃園市", "新竹市", "新竹縣", "苗栗縣", "台中市", "彰化縣",
        "南投縣", "雲林縣", "嘉義市", "嘉義縣", "台南市", "高雄市", "屏東縣",
    ]
    ordered_tra: dict[str, list[str]] = {}
    for c in city_order:
        if c in city_to_stations:
            ordered_tra[c] = sorted(city_to_stations[c])
    for c in sorted(city_to_stations.keys()):
        if c not in ordered_tra:
            ordered_tra[c] = sorted(city_to_stations[c])
    with open("stations.json", "w", encoding="utf-8") as fh:
        json.dump({"updatedAt": today_tw, "tra": ordered_tra}, fh, ensure_ascii=False, separators=(",", ":"))
        fh.write("\n")

    # 寫出 bus_fares.json（僅在成功抓到至少 1 站時覆蓋，避免 TDX 暫時異常清空資料）
    prev_bus_doc = {}
    if os.path.exists("bus_fares.json"):
        try:
            with open("bus_fares.json", "r", encoding="utf-8") as fh:
                prev_bus_doc = json.load(fh)
        except Exception:
            prev_bus_doc = {}

    final_eastbus = dict(sorted(eastbus_from_cg.items(), key=lambda x: (x[1], x[0]))) if eastbus_from_cg else prev_bus_doc.get("fromChenggong", {})
    final_tc6333 = dict(sorted(taichung_6333.items(), key=lambda x: (x[1], x[0]))) if taichung_6333 else prev_bus_doc.get("fromTaichung6333", {})

    if final_eastbus or final_tc6333:
        bus_doc = {
            "updatedAt": today_tw,
            "operator": "興東客運 / 總達客運 6333",
            "origin": "成功",
            "fromChenggong": final_eastbus,
            "fromTaichung6333": final_tc6333,
            "byRoute": eastbus_by_route or prev_bus_doc.get("byRoute", {}),
        }
        with open("bus_fares.json", "w", encoding="utf-8") as fh:
            json.dump(bus_doc, fh, ensure_ascii=False, separators=(",", ":"))
            fh.write("\n")
        bus_kb = os.path.getsize("bus_fares.json") / 1024.0
        print(f"Wrote bus_fares.json: {len(final_eastbus)} Eastbus stops, {len(final_tc6333)} Taichung 6333 stops ({bus_kb:.1f} KB).")
    else:
        print("WARN: No bus stops matched; kept existing bus_fares.json if present.")

    # ------------------------------------------------------------------
    # 3) 興東客運時刻表同步：成功 ⇄ 台東（8103/8101等）、成功 ⇄ 玉里（8181）
    # ------------------------------------------------------------------
    def format_service_day(sd: dict | None) -> str:
        if not isinstance(sd, dict) or not sd:
            return "每日"
        day_keys = [
            ("Monday", "一"), ("Tuesday", "二"), ("Wednesday", "三"),
            ("Thursday", "四"), ("Friday", "五"), ("Saturday", "六"), ("Sunday", "日"),
        ]
        active = [lbl for k, lbl in day_keys if sd.get(k) == 1]
        if not active or len(active) == 7:
            return "每日"
        if active == ["一", "二", "三", "四", "五"]:
            return "平日"
        if active == ["六", "日"]:
            return "假日"
        return "週" + "".join(active)

    def is_taitung_terminal(name: str) -> bool:
        s = to_app_label(name)
        return ("台東轉運站" in s) or (s in ("台東", "台東站", "台東總站"))

    def is_yuli_terminal(name: str) -> bool:
        s = to_app_label(name)
        return ("玉里火車站" in s) or ("玉里站" in s) or (s == "玉里")

    sched_out: dict[str, list[dict]] = {
        "cg_to_td": [],
        "td_to_cg": [],
        "cg_to_yl": [],
        "yl_to_cg": [],
    }
    seen_sched: dict[str, set[tuple[str, str, str]]] = {k: set() for k in sched_out}

    all_sched_routes = list(dict.fromkeys(SCHEDULE_YULI_ROUTES + SCHEDULE_TAITUNG_ROUTES))
    print("Cooling down 8s before fetching bus schedules (to avoid TDX 429)...")
    time.sleep(8.0)
    for route in all_sched_routes:
        time.sleep(3.0)
        data = None
        for attempt in range(5):
            try:
                url = BUS_SCHEDULE_URL.format(route=urllib.parse.quote(route))
                data = fetch_json(url, token)
                break
            except urllib.error.HTTPError as exc:
                if exc.code == 429 and attempt < 4:
                    wait_s = 5.0 * (attempt + 1)
                    print(f"RATE LIMIT on schedule {route}; retrying in {wait_s:.1f}s...")
                    time.sleep(wait_s)
                    continue
                print(f"WARN: Failed to fetch schedule {route}: {exc}")
                break
            except Exception as exc:
                print(f"WARN: Failed to fetch schedule {route}: {exc}")
                break
        if not isinstance(data, list):
            continue
        is_yuli = route in SCHEDULE_YULI_ROUTES
        for rec in data:
            rn_raw = rec.get("RouteName")
            rn_str = rn_raw.get("Zh_tw", "") if isinstance(rn_raw, dict) else str(rn_raw or "")
            if rn_str != route:
                continue
            for tt in (rec.get("Timetables") or []):
                st_list = tt.get("StopTimes") or []
                if not st_list:
                    continue
                days_lbl = format_service_day(tt.get("ServiceDay"))
                idx_cg = idx_other = None
                for i, st in enumerate(st_list):
                    sn = get_stop_name(st)
                    if idx_cg is None and is_chenggong_stop(sn):
                        idx_cg = i
                    elif idx_other is None:
                        if is_yuli and is_yuli_terminal(sn):
                            idx_other = i
                        elif (not is_yuli) and is_taitung_terminal(sn):
                            idx_other = i
                if idx_cg is None or idx_other is None or idx_cg == idx_other:
                    continue
                dep_obj = st_list[idx_cg] if idx_cg < idx_other else st_list[idx_other]
                arr_obj = st_list[idx_other] if idx_cg < idx_other else st_list[idx_cg]
                dep = str(dep_obj.get("DepartureTime") or dep_obj.get("ArrivalTime") or "").strip()[:5]
                arr = str(arr_obj.get("ArrivalTime") or arr_obj.get("DepartureTime") or "").strip()[:5]
                if not dep:
                    continue
                if is_yuli:
                    bucket = "cg_to_yl" if idx_cg < idx_other else "yl_to_cg"
                else:
                    bucket = "cg_to_td" if idx_cg < idx_other else "td_to_cg"
                sig = (route, dep, days_lbl)
                if sig in seen_sched[bucket]:
                    continue
                seen_sched[bucket].add(sig)
                sched_out[bucket].append({
                    "route": route,
                    "dep": dep,
                    "arr": arr or "",
                    "days": days_lbl,
                })

    for k in sched_out:
        sched_out[k].sort(key=lambda x: (x["dep"], x["route"]))

    prev_sched_doc: dict = {}
    if os.path.exists("bus_schedules.json"):
        try:
            with open("bus_schedules.json", "r", encoding="utf-8") as fh:
                prev_sched_doc = json.load(fh)
        except Exception:
            prev_sched_doc = {}

    final_sched: dict[str, list[dict]] = {}
    for k in sched_out:
        if sched_out[k]:
            final_sched[k] = sched_out[k]
        else:
            final_sched[k] = prev_sched_doc.get(k, [])

    if any(final_sched.values()):
        sched_doc = {
            "updatedAt": today_tw,
            "cg_to_td": final_sched["cg_to_td"],
            "td_to_cg": final_sched["td_to_cg"],
            "cg_to_yl": final_sched["cg_to_yl"],
            "yl_to_cg": final_sched["yl_to_cg"],
        }
        with open("bus_schedules.json", "w", encoding="utf-8") as fh:
            json.dump(sched_doc, fh, ensure_ascii=False, separators=(",", ":"))
            fh.write("\n")
        sc_kb = os.path.getsize("bus_schedules.json") / 1024.0
        print(
            f"Wrote bus_schedules.json: cg->td {len(final_sched['cg_to_td'])}, "
            f"td->cg {len(final_sched['td_to_cg'])}, "
            f"cg->yl {len(final_sched['cg_to_yl'])}, "
            f"yl->cg {len(final_sched['yl_to_cg'])} ({sc_kb:.1f} KB)."
        )
    else:
        print("WARN: No bus schedules collected; kept existing bus_schedules.json if present.")

    size_kb = os.path.getsize(fares_path) / 1024.0
    st_kb = os.path.getsize("stations.json") / 1024.0
    print(
        f"Done. Preserved {preserved_non_tra} non-TRA fares, "
        f"wrote {tra_count} TRA fares (total {len(new_fares)} entries, {size_kb:.1f} KB), "
        f"stations.json ({sum(len(v) for v in ordered_tra.values())} stations, {st_kb:.1f} KB)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
