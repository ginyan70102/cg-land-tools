"""Fetch latest Taiwan Railway (TRA) fares from TDX and update fares.json.

Only uses Python standard library so no pip install is needed in GitHub Actions.
Preserves all non-TRA entries (bus, ferry, flight) in fares.json.
"""

from __future__ import annotations

import datetime
import gzip
import json
import os
import sys
import urllib.parse
import urllib.request

TOKEN_URL = (
    "https://tdx.transportdata.tw/auth/realms/TDXConnect/"
    "protocol/openid-connect/token"
)
TRA_STATION_URL = "https://tdx.transportdata.tw/api/basic/v3/Rail/TRA/Station?$format=JSON"
TRA_ODFARE_URL = "https://tdx.transportdata.tw/api/basic/v3/Rail/TRA/ODFare?$format=JSON"

STATION_NAME_MAP = {
    "台東站": "臺東",
    "關山站": "關山",
    "池上站": "池上",
    "玉里站": "玉里",
    "花蓮站": "花蓮",
    "宜蘭站": "宜蘭",
    "基隆站": "基隆",
    "台北站": "臺北",
    "桃園站": "桃園",
    "新竹站": "新竹",
    "苗栗站": "苗栗",
    "台中站": "臺中",
    "彰化站": "彰化",
    "雲林站": "斗六",
    "嘉義站": "嘉義",
    "台南站": "臺南",
    "新左營站": "新左營",
    "高雄站": "高雄",
    "屏東站": "屏東",
    "枋寮站": "枋寮",
    "知本站": "知本",
}


def norm(name: str) -> str:
    return (name or "").strip().replace("台", "臺")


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
    with urllib.request.urlopen(req, timeout=60) as resp:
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

    fares_map = fares_doc.setdefault("fares", {})
    print("Authenticating with TDX...")
    token = get_token(client_id, client_secret)

    print("Fetching TRA stations...")
    st_data = fetch_json(TRA_STATION_URL, token)
    name_to_id: dict[str, str] = {}
    for st in st_data.get("Stations", []):
        st_id = st.get("StationID")
        zh = (st.get("StationName") or {}).get("Zh_tw") or ""
        if st_id and zh:
            name_to_id[norm(zh)] = st_id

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

    updated_count = 0
    for route_key, info in fares_map.items():
        if info.get("type") != "火車":
            continue
        parts = route_key.split("_")
        if len(parts) != 2:
            continue
        k_a, k_b = parts
        name_a = STATION_NAME_MAP.get(k_a)
        name_b = STATION_NAME_MAP.get(k_b)
        if not name_a or not name_b:
            continue
        id_a = name_to_id.get(norm(name_a))
        id_b = name_to_id.get(norm(name_b))
        if not id_a or not id_b:
            continue

        cand_list = []
        if (id_a, id_b) in od_index:
            cand_list.append(od_index[(id_a, id_b)])
        if (id_b, id_a) in od_index:
            cand_list.append(od_index[(id_b, id_a)])
        if not cand_list:
            continue

        _, new_price = min(cand_list)

        old_price = info.get("price")
        if old_price != new_price:
            print(f"UPDATE {route_key}: {old_price} -> {new_price}")
            info["price"] = new_price
            updated_count += 1

    tz_tw = datetime.timezone(datetime.timedelta(hours=8))
    today_tw = datetime.datetime.now(tz_tw).strftime("%Y-%m-%d")
    fares_doc["tdxLastChecked"] = today_tw
    if updated_count > 0:
        fares_doc["updatedAt"] = today_tw

    with open(fares_path, "w", encoding="utf-8") as fh:
        json.dump(fares_doc, fh, ensure_ascii=False, indent=2)
        fh.write("\n")

    print(f"Done. Updated {updated_count} TRA fares. tdxLastChecked={today_tw}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
