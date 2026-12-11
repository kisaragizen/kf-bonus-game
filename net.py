# 网络层：从配置文件或 Firefox 中读取配置

import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
from pathlib import Path

import requests
from bs4 import BeautifulSoup

HOST = "bbs.99gal.com"
ME = f"https://{HOST}/game2026_me.php"
INTEL = f"https://{HOST}/game2026_intel.php"
CONFIG = Path(__file__).with_name("config.json")


def load_config():
    return json.loads(CONFIG.read_text(encoding="utf-8"))


def _profiles(profile=None):
    if profile:
        path = Path(profile)
        if path.name == "cookies.sqlite":
            return [(path.parent, path)]
        return [(path, path / "cookies.sqlite")]
    root = Path(os.environ["APPDATA"]) / "Mozilla" / "Firefox" / "Profiles"
    if not root.is_dir():
        return []
    return [(path, path / "cookies.sqlite") for path in root.iterdir() if path.is_dir()]


def _read_cookies(db):
    if not db.exists():
        return []
    with tempfile.TemporaryDirectory() as temp:
        target = Path(temp) / "cookies.sqlite"
        shutil.copy2(db, target)
        for suffix in ("-wal", "-shm"):
            sidecar = db.with_name(db.name + suffix)
            if sidecar.exists():
                shutil.copy2(sidecar, target.with_name(target.name + suffix))
        con = sqlite3.connect(target)
        try:
            return con.execute(
                "SELECT name, value FROM moz_cookies WHERE host IN (?, ?) AND (expiry = 0 OR expiry > ?) ORDER BY name",
                (HOST, "." + HOST, int(time.time())),
            ).fetchall()
        finally:
            con.close()


def _firefox_ua(profile_dir):
    prefs = profile_dir / "prefs.js"
    if prefs.exists():
        text = prefs.read_text(encoding="utf-8", errors="ignore")
        match = re.search(r'user_pref\("general\.useragent\.override",\s*"((?:\\.|[^"\\])*)"\);', text)
        if match:
            value = match.group(1).replace('\\"', '"').replace("\\\\", "\\")
            if value:
                return value

    compat = profile_dir / "compatibility.ini"
    if not compat.exists():
        return ""
    values = {}
    for line in compat.read_text(encoding="utf-8", errors="ignore").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    version = values.get("LastVersion", "").split("_", 1)[0]
    osabi = values.get("LastOSABI", "")
    platform = values.get("LastPlatform", "")
    if not version:
        return ""
    if "WINNT" in osabi or platform == "win":
        arch = "Win64; x64" if "x86_64" in osabi else "Win32; x86"
        return f"Mozilla/5.0 (Windows NT 10.0; {arch}; rv:{version}) Gecko/20100101 Firefox/{version}"
    return ""


def firefox_auth(profile=None):
    """返回与 Firefox cookie 对应的 (cookie, user_agent)"""
    for profile_dir, db in sorted(
        _profiles(profile), key=lambda item: item[1].stat().st_mtime if item[1].exists() else 0, reverse=True
    ):
        rows = _read_cookies(db)
        if rows:
            cookie = "; ".join(f"{name}={value}" for name, value in rows)
            return cookie, _firefox_ua(profile_dir)
    raise RuntimeError("Firefox 中未找到 bbs.99gal.com 的 cookie")


class Client:
    def __init__(self, config):
        self.session = requests.Session()
        cookie = (config.get("cookie") or "").strip()
        user_agent = (config.get("user_agent") or "").strip()
        if not cookie:
            cookie, firefox_ua = firefox_auth(config.get("firefox_profile"))
            user_agent = user_agent or firefox_ua
        elif not user_agent:
            raise RuntimeError("配置了 cookie 时必须填写 user_agent")
        if not user_agent:
            raise RuntimeError("无法从 Firefox 推断 user_agent，请检查 profile 或直接配置 user_agent")
        self.session.headers.update({"Host": HOST, "User-Agent": user_agent})
        for item in cookie.split(";"):
            name, _, value = item.partition("=")
            name, value = name.strip(), value.strip()
            if name:
                self.session.cookies.set(name, value, domain=HOST, path="/")
        proxy = config.get("proxy")
        if proxy:
            self.session.proxies.update({"http": proxy, "https": proxy})

    def get(self, url):
        response = self.session.get(url, timeout=15)
        response.encoding = "utf-8"
        return response

    def post(self, url, **kwargs):
        response = self.session.post(url, timeout=15, **kwargs)
        response.encoding = "utf-8"
        return response


def parse_state(html):
    soup = BeautifulSoup(html, "lxml")
    text = soup.get_text(" ", strip=True)
    stats = {}
    for element in soup.find_all(class_="k_stat"):
        parts = element.get_text(" ", strip=True).split(" ", 1)
        if len(parts) == 2:
            stats[parts[1]] = parts[0]
    match = re.search(r"战绩\s*(\d+)胜\s*(\d+)败", text)
    wins, losses = (int(match.group(1)), int(match.group(2))) if match else (0, 0)
    match = re.search(r"经验\s*(\d+)（升下一级需\s*(\d+)）", text)
    exp, exp_next = (int(match.group(1)), int(match.group(2))) if match else (0, 0)
    match = re.search(r"连胜\s*(\d+)（3", text)
    streak = int(match.group(1)) if match else 0
    match = re.search(r"连败\s*(\d+)（3", text)
    loss_streak = int(match.group(1)) if match else 0
    match = re.search(r"当前楼层\s*(\d+)\s*｜\s*最高楼层\s*(\d+)", text)
    if not match:
        raise ValueError("状态页解析失败：楼层信息缺失")
    floor, max_floor = int(match.group(1)), int(match.group(2))
    if "等级" not in stats or not re.search(r"连胜\s*(\d+)（3", text):
        raise ValueError("状态页解析失败：等级或连胜信息缺失")
    talents = sorted(
        int(box["value"]) for box in soup.find_all("input", attrs={"name": "tianfu[]"}) if box.has_attr("checked")
    )
    return {
        "level": int(stats["等级"]),
        "exp": exp,
        "exp_next": exp_next,
        "wins": wins,
        "losses": losses,
        "streak": streak,
        "loss_streak": loss_streak,
        "floor": floor,
        "max_floor": max_floor,
        "talents": talents,
        "stats": stats,
    }


def fetch_state(client, retries=2):
    for attempt in range(retries):
        try:
            return parse_state(client.get(ME).text)
        except Exception:
            if attempt == retries - 1:
                raise
            time.sleep(1)


def trigger(client):
    text = client.get(f"{INTEL}?r={int(time.time() * 1000)}").text.strip()
    if not text:
        return {"stop": "guest"}
    try:
        data = json.loads(text)
    except ValueError:
        return {"stop": "invalid"}
    return data if isinstance(data, dict) else {"stop": "invalid"}


def set_talents(client, talents):
    data = [("do", "tianfu")] + [("tianfu[]", str(t)) for t in sorted(talents)]
    return client.post(ME, data=data, headers={"Referer": ME})
