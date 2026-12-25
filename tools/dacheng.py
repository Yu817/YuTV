"""Build a small, token-free, Taipei-time forecast for Changhua's Dacheng Township."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import time
import urllib.request as http

TZ = timezone(timedelta(hours=8))
SHORT, WEEK = "F-D0047-017", "F-D0047-019"
OBS = "O-A0001-001"
STATIONS = {"C0G740": "大城", "C0G970": "三豐"}
BACKUP = ("https://api.open-meteo.com/v1/forecast?latitude=23.8573&longitude=120.3211"
          "&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,"
          "sunrise,sunset&timezone=Asia%2FTaipei&forecast_days=9")


class NoRedirect(http.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def download(dataset):
    if dataset:
        query = "?StationId=" + "%2C".join(STATIONS) if dataset == OBS else "?LocationName=%E5%A4%A7%E5%9F%8E%E9%84%89"
        url = "https://opendata.cwa.gov.tw/api/v1/rest/datastore/" + dataset + query
        headers = {"Authorization": os.environ["CWA_TOKEN"].strip()}
    else:
        url, headers = BACKUP, {}
    for attempt in range(3):
        try:
            request = http.Request(url, headers=headers)
            with http.build_opener(NoRedirect).open(request, timeout=15) as res:
                return json.loads(res.read(500000))
        except Exception:
            if attempt == 2:
                raise RuntimeError("Unavailable dataset " + (dataset or "Open-Meteo")) from None
            time.sleep(3 ** attempt)


def rows(data, dataset):
    for area in data["records"]["Locations"]:
        if area["LocationsName"] != "彰化縣" or area["Dataid"] != dataset[2:]:
            continue
        for town in area["Location"]:
            if town["LocationName"] == "大城鄉" and str(town["Geocode"]) == "10007240":
                for element in town["WeatherElement"]:
                    for item in element["Time"]:
                        start = datetime.fromisoformat(item.get("DataTime") or item["StartTime"]).astimezone(TZ)
                        end = datetime.fromisoformat(item["EndTime"]).astimezone(TZ) if "EndTime" in item else None
                        yield start, end, item["ElementValue"][0]
                return
    raise ValueError("Township mismatch")


def icon(desc):
    if "雷" in desc: return 95
    if "雪" in desc: return 71
    if "雨" in desc: return 80 if "陣" in desc else 61
    if "霧" in desc: return 45
    if "陰" in desc: return 3
    if "雲" in desc: return 1 if desc.startswith("晴") else 2
    return 0 if "晴" in desc else 3


def number(value, low, high):
    if not re.fullmatch(r"-?\d+(\.\d+)?", str(value).strip()):
        return None
    n = float(value)
    return n if low <= n <= high else None


def observations(data, now):
    """Keep CWA wind and peak gust in m/s. Never mix stations or forecast bounds."""
    result = {}
    for s in data["records"]["Station"]:
        try:
            key, geo = s["StationId"], s["GeoInfo"]
            if (STATIONS[key] != s["StationName"] or geo["CountyName"] != "彰化縣"
                    or geo["TownName"] != "大城鄉" or str(geo["TownCode"]) != "10007240"):
                continue
            t = datetime.fromisoformat(s["ObsTime"]["DateTime"])
            if not -300 <= (now - t).total_seconds() <= 7200:
                continue
            row = {"time": int(t.timestamp())}
            e = s["WeatherElement"]
            for field, name, lo, hi in [("WindSpeed", "wind", 0, 120), ("AirTemperature", "temp", -40, 60),
                                        ("RelativeHumidity", "hum", 0, 100), ("WindDirection", "direction", 0, 360)]:
                value = number(e.get(field), lo, hi)
                if value is not None:
                    row[name] = value
            gust = number((e.get("GustInfo") or {}).get("PeakGustSpeed"), 0, 150)
            if gust is not None:
                row["gust"] = gust
            desc = str(e.get("Weather", ""))
            if any(c in desc for c in "晴雲陰雨霧雷雪"):
                row["code"] = icon(desc)
            if ("temp" in row or "wind" in row) and row["time"] > result.get(key, {}).get("time", 0):
                result[key] = row
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return result


def build(short, week, backup, now):
    fields = {"Temperature": ("temp", -40, 60), "ApparentTemperature": ("feels", -70, 90),
              "RelativeHumidity": ("hum", 0, 100)}
    hours = {}
    for start, end, values in rows(short, SHORT):
        for hour in range(3 if end or "WindSpeed" in values else 1):
            stamp = start + timedelta(hours=hour)
            if end and stamp >= end: break
            h = hours.setdefault(stamp.isoformat()[:13], {})
            for name, (key, low, high) in fields.items():
                n = number(values.get(name), low, high)
                if n is not None: h[key] = n
            if "Weather" in values: h["code"] = icon(values["Weather"])
            if "WindSpeed" in values:
                speed = str(values["WindSpeed"]).strip()
                n = number(speed.lstrip(">=< "), 0, 130)
                if n is not None:
                    prefix = "≥" if speed.startswith(">") else "≤" if speed.startswith("<") else ""
                    h["wind"] = prefix + str(round(n * 3.6)) + " km/h"
    days = {}
    for start, end, values in rows(week, WEEK):
        item = days.setdefault(start.date().isoformat(), {})
        for field, key, fn in [("MinTemperature", "lo", min), ("MaxTemperature", "hi", max),
                               ("ProbabilityOfPrecipitation", "rain", max)]:
            n = number(values.get(field), 0, 100) if key == "rain" else number(values.get(field), -40, 60)
            if n is not None: item[key] = fn(n, item.get(key, n))
        if "Weather" in values and ("code" not in item or 6 <= start.hour < 18):
            item["code"] = icon(values["Weather"])
    # Supplement only missing days, missing probabilities and astronomical times.
    if backup:
        d = backup["daily"]
        for i, day in enumerate(d["time"]):
            item = days.setdefault(day, {})
            for key, k in [("lo", "temperature_2m_min"), ("hi", "temperature_2m_max"),
                           ("code", "weather_code"), ("rain", "precipitation_probability_max"),
                           ("rise", "sunrise"), ("set", "sunset")]:
                if key in item: continue
                v = d[k][i]
                if key in ("rise", "set"):
                    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d", str(v)): continue
                elif not isinstance(v, (float, int)): continue
                item[key] = v
                if key in ("lo", "hi", "code"): item["meteo"] = True
                if key == "rain": item["meteoRain"] = True
    if not {"temp", "code"} <= hours.get(now.isoformat()[:13], {}).keys():
        raise ValueError("Missing current forecast hour")
    if sum({"lo", "hi", "code"} <= v.keys() and not v.get("meteo") for v in days.values()) < 5:
        raise ValueError("Incomplete weekly forecast")
    return {"town": "彰化縣大城鄉", "generated": int(now.timestamp()), "hours": hours, "days": days}


if __name__ == "__main__":
    first, second = download(SHORT), download(WEEK)
    try:
        extra = download(None)
    except RuntimeError:
        extra = None
    result = build(first, second, extra, datetime.now(TZ))
    try:
        result["stations"] = observations(download(OBS), datetime.now(TZ))
    except (RuntimeError, KeyError, TypeError, ValueError):
        result["stations"] = {}
    print("Local weather stations:", len(result["stations"]))
    contents = json.dumps(result, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if os.environ["CWA_TOKEN"].strip() in contents or len(contents.encode()) > 60000:
        raise ValueError("Invalid public forecast")
    Path("dacheng.json").write_text(contents + "\n", encoding="utf-8")
    print("Validated Dacheng forecast", len(result["hours"]), "hours,", len(result["days"]), "days")
