"""Fetch latest Taiwan Railway (TRA) fares from TDX and update fares.json.

Option B: Full coverage from 6 eastern hubs (台東/玉里/花蓮/池上/關山/知本)
to ALL ~245 TRA stations in Taiwan, plus all pairs among the 21 dropdown stations.
Only uses Python standard library so no pip install is needed in GitHub Actions.
Preserves all non-TRA entries (bus, ferry, flight) in fares.json.
"""

from __future__ import annotations

import datetime
import gzip
import json
import os
import re
import sys
import urllib.parse
import urllib.request

TOKEN_URL = (
    "https://tdx.transportdata.tw/auth/realms/TDXConnect/"
    "protocol/openid-connect/token"
)
TRA_STATION_URL = "https://tdx.transportdata.tw/api/basic/v3/Rail/TRA/Station?$format=JSON"
TRA_ODFARE_URL = "https://tdx.transportdata.tw/api/basic/v3/Rail/TRA/ODFare?$format=JSON"
BUS_ROUTEFARE_URL = "https://tdx.transportdata.tw/api/basic/v2/Bus/RouteFare/InterCity/{route}?$format=JSON"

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
        "to_kw": ["南投", "中興", "省府", "光明"],
    },
]

EASTERN_HUBS = ["臺東", "玉里", "花蓮", "池上", "關山", "知本"]

MAJOR_STATIONS = [
    "臺東", "關山", "池上", "玉里", "花蓮", "宜蘭", "基隆", "臺北",
    "桃園", "新竹", "苗栗", "臺中", "彰化", "斗六", "嘉義", "臺南",
    "新左營", "高雄", "屏東", "枋寮", "知本",
]

EXCLUDE_TRA_STATIONS = {"成功"}

ALIASES = {
    "斗六": ["雲林站"],
}

COUNTY_ORDER = [
    "台東縣", "花蓮縣", "宜蘭縣", "基隆市", "新北市", "台北市",
    "桃園市", "新竹市", "新竹縣", "苗栗縣", "台中市", "彰化縣",
    "南投縣", "雲林縣", "嘉義市", "嘉義縣", "台南市", "高雄市",
    "屏東縣", "澎湖縣", "金門縣", "連江縣",
]


def norm_tdx(name: str) -> str:
    return (name or "").strip().replace("台", "臺")


def to_app_label(name: str) -> str:
    return (name or "").strip().replace("臺", "台")


def to_app_key(name: str) -> str:
    lbl = to_app_label(name)
    return lbl if lbl.endswith("站") else lbl + "站"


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


def fetch_json(url: str, token: str) -> dict:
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

    print("Fetching TRA stations...")
    st_data = fetch_json(TRA_STATION_URL, token)
    name_to_id: dict[str, str] = {}
    city_to_stations: dict[str, list[str]] = {}
    for st in st_data.get("Stations", []):
        st_id = st.get("StationID")
        zh = (st.get("StationName") or {}).get("Zh_tw") or ""
        if st_id and zh:
            n_zh = norm_tdx(zh)
            name_to_id[n_zh] = st_id
            if n_zh in EXCLUDE_TRA_STATIONS:
                continue
            city_raw = (st.get("LocationCity") or "").strip()
            if not city_raw:
                addr = (st.get("StationAddress") or "").strip()
                m = re.search(r"([\u4e00-\u9fff]{2}[縣市])", addr)
                if m:
                    city_raw = m.group(1)
            if city_raw:
                city_lbl = to_app_label(city_raw)
                st_lbl = to_app_label(n_zh)
                lst = city_to_stations.setdefault(city_lbl, [])
                if st_lbl not in lst:
                    lst.append(st_lbl)

    print(f"Loaded {len(name_to_id)} TRA stations.")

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

    bus_cache: dict[str, list] = {}
    bus_updated = 0

    def match_kw(stop_name: str, keywords: list[str]) -> bool:
        n = norm_tdx(stop_name)
        for kw in keywords:
            if norm_tdx(kw) in n:
                return True
        return False

    def extract_adult_bus_fare(fares_list: list) -> int | None:
        cands = []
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

    for tgt in BUS_TARGETS:
        f_key = tgt["fare_key"]
        route = tgt["route"]
        if f_key not in new_fares:
            continue
        if route not in bus_cache:
            try:
                url = BUS_ROUTEFARE_URL.format(route=urllib.parse.quote(route))
                data = fetch_json(url, token)
                bus_cache[route] = data if isinstance(data, list) else []
                print(f"Loaded {len(bus_cache[route])} RouteFare records for bus {route}.")
                if bus_cache[route]:
                    sample = bus_cache[route][0]
                    print(f"DEBUG {route} keys={list(sample.keys())} routeName={sample.get('RouteName')} sampleOD={str((sample.get('ODFares') or sample.get('StageFares') or [])[:1])[:300]}")
            except Exception as exc:
                print(f"WARN: Failed to fetch bus {route} fares: {exc}")
                bus_cache[route] = []

        found_price = None
        found_label = ""
        for rec in bus_cache[route]:
            rn_raw = rec.get("RouteName")
            rn_str = rn_raw.get("Zh_tw", "") if isinstance(rn_raw, dict) else str(rn_raw or "")
            if rn_str != route:
                continue
            for od in rec.get("ODFares", []):
                o_raw = (od.get("OriginStop") or {}).get("StopName")
                d_raw = (od.get("DestinationStop") or {}).get("StopName")
                o_name = o_raw.get("Zh_tw", "") if isinstance(o_raw, dict) else str(o_raw or "")
                d_name = d_raw.get("Zh_tw", "") if isinstance(d_raw, dict) else str(d_raw or "")
                hit_fwd = match_kw(o_name, tgt["from_kw"]) and match_kw(d_name, tgt["to_kw"])
                hit_rev = match_kw(o_name, tgt["to_kw"]) and match_kw(d_name, tgt["from_kw"])
                if not (hit_fwd or hit_rev):
                    continue
                p = extract_adult_bus_fare(od.get("Fares", []))
                if p is not None:
                    if found_price is None or p < found_price:
                        found_price = p
                        found_label = f"{o_name} -> {d_name}"
        if found_price is not None:
            old_p = new_fares[f_key].get("price")
            print(f"BUS {route} {f_key}: {old_p} -> {found_price} ({found_label})")
            new_fares[f_key]["price"] = found_price
            bus_updated += 1
        else:
            print(f"BUS {route} {f_key}: kept existing ${new_fares[f_key].get('price')} (no exact TDX match)")

    tz_tw = datetime.timezone(datetime.timedelta(hours=8))
    today_tw = datetime.datetime.now(tz_tw).strftime("%Y-%m-%d")

    fares_doc["updatedAt"] = today_tw
    fares_doc["tdxLastChecked"] = today_tw
    fares_doc["note"] = (
        "含 TDX 官方每日自動更新之臺鐵自強號全票（6 大東部樞紐 ⇄ 全台 245 站＋21 大站兩兩互查），"
        "以及興東客運、總達客運(台中⇄南投6333)、德安航空與離島船班。"
    )
    fares_doc["fares"] = new_fares

    with open(fares_path, "w", encoding="utf-8") as fh:
        json.dump(fares_doc, fh, ensure_ascii=False, separators=(",", ":"))
        fh.write("\n")

    ordered_tra: dict[str, list[str]] = {}
    for c in COUNTY_ORDER:
        if c in city_to_stations:
            ordered_tra[c] = city_to_stations[c]
    for c in sorted(city_to_stations.keys()):
        if c not in ordered_tra:
            ordered_tra[c] = city_to_stations[c]

    stations_path = "stations.json"
    stations_doc = {
        "updatedAt": today_tw,
        "tra": ordered_tra,
    }
    with open(stations_path, "w", encoding="utf-8") as fh:
        json.dump(stations_doc, fh, ensure_ascii=False, separators=(",", ":"))
        fh.write("\n")

    size_kb = os.path.getsize(fares_path) / 1024.0
    st_count = sum(len(v) for v in ordered_tra.values())
    print(
        f"Done. Preserved {preserved_non_tra} non-TRA fares, "
        f"wrote {tra_count} TRA fares (total {len(new_fares)} entries, {size_kb:.1f} KB) "
        f"and {st_count} stations across {len(ordered_tra)} counties."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
