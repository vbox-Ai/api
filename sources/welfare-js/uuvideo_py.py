# -*- coding: utf-8 -*-
"""
UU影视（uu-video.com）— vbox 福利专区 Python 蜘蛛

站点：https://uu-video.com （React Router SPA，页面只做展示）
数据：同站公开的苹果CMS v10 JSON 采集接口
      https://caiji.nuue.vip/api.php/provide/vod/
      （首页「JSON 采集接口」明文给出，无需签名/登录/加密）

接口实测（2026-12-30）：
  GET {api}?ac=list&pg=1
      -> {"code":1,"page":"1","limit":"20","pagecount":3096,"total":61902,
          "class":[{"type_id":64,"type_name":"日韩无码"},...22项],
          "list":[{"vod_id":216024,"vod_name":"...","type_id":70,
                   "vod_time":"...","vod_play_from":"uuvideo","type_name":"..."}]}
  GET {api}?ac=videolist&pg=1
      -> 同上结构 + 每项带 vod_pic / vod_play_url / vod_content / vod_year 等
  GET {api}?ac=videolist&t=65&pg=2
      -> 分类列表，每页 20 条（pagecount/total 由接口给出）
  GET {api}?ac=videolist&ids=216020
      -> 详情；vod_play_from="uuvideo"，
         vod_play_url="第1集$https://play.rkdzck.shop/vod/216020/1.m3u8"
  GET {api}?ac=videolist&wd=<urlencode(keyword)>&pg=1
      -> 搜索
  GET https://play.rkdzck.shop/vod/216020/1.m3u8   -> 200 application/vnd.apple.mpegurl（直链）
  GET https://pic.rkdzck.shop/vod/216020/pic-*.jpg -> 206 image/jpeg（封面直出）

要点：
  - 播放地址是 m3u8 直链，playerContent 直接 parse=0 返回，不需要解析器。
  - 域名可能更换（站点 /help/domain 有记录：旧 play.nuue.vip -> play.rkdzck.shop）；
    接口域名失效时从首页 HTML 的「JSON 采集接口」重新提取。
  - 列表接口 ac=list 不带封面，首页/分类统一用 ac=videolist 取带封面的卡片。
  - 分类 22 个（64~88 中的 22 个），接口偶尔不返回 class 时用内置兜底。
"""
import json
import re
import threading
import time
import warnings
from urllib.parse import quote

warnings.filterwarnings("ignore")

try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass

try:
    import requests
except Exception:
    requests = None

try:
    import urllib.request as _urlreq
    import ssl as _ssl
except Exception:
    _urlreq = None
    _ssl = None

try:
    from base.spider import Spider as _BaseSpider
except Exception:
    class _BaseSpider(object):
        def init(self, extend=""):
            return None


class Spider(_BaseSpider):

    WEB_HOST = "https://uu-video.com"
    API_BASE = "https://caiji.nuue.vip/api.php/provide/vod/"
    PAGE_SIZE = 20

    UA = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/138.0.0.0 Safari/537.36"
    )
    UA_MOBILE = (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
    )

    # 接口 class 顺序（2026-12-30 实测 22 项）
    FALLBACK_CLASSES = [
        (64, "日韩无码"),
        (65, "国产传媒"),
        (66, "制服诱惑"),
        (67, "三级伦理"),
        (68, "AI换脸"),
        (69, "国产主播"),
        (70, "日韩女优"),
        (71, "韩国主播"),
        (72, "AI短剧"),
        (74, "自拍偷拍"),
        (75, "熟女人妻"),
        (76, "女同性爱"),
        (77, "萝莉少女"),
        (78, "多人群交"),
        (79, "卡通动漫"),
        (80, "中文字幕"),
        (81, "欧美系列"),
        (84, "网爆黑料"),
        (85, "AV解说"),
        (86, "SM调教"),
        (87, "探花约炮"),
        (88, "国产视频"),
    ]

    def __init__(self):
        self.ext = ""
        self.api_base = self.API_BASE
        self._session = None
        self._cache = {}
        self._lock = threading.RLock()
        self._cards = {}

    # ─────────────── 生命周期 ───────────────

    def init(self, extend=""):
        try:
            super().init(extend)
        except Exception:
            pass
        self.ext = extend if isinstance(extend, str) else ""
        self.api_base = self.API_BASE
        self._cache = {}
        self._cards = {}
        self._session = None
        # extend 支持 {"api": "https://..."} 覆盖接口地址
        try:
            if self.ext and self.ext.strip().startswith("{"):
                cfg = json.loads(self.ext)
                api = str(cfg.get("api") or "").strip()
                if api.startswith("http"):
                    self.api_base = api if api.endswith("/") else api + "/"
        except Exception:
            pass
        return None

    def getName(self):
        return "UU影视"

    def getDependence(self):
        return []

    def destroy(self):
        try:
            if self._session is not None:
                self._session.close()
        except Exception:
            pass

    def isVideoFormat(self, url):
        v = str(url or "").lower().split("?", 1)[0]
        return v.endswith((".m3u8", ".mp4", ".ts", ".flv"))

    def manualVideoCheck(self):
        return False

    # ─────────────── 基础工具 ───────────────

    def _headers(self, mobile=False):
        return {
            "User-Agent": self.UA_MOBILE if mobile else self.UA,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Referer": self.WEB_HOST + "/",
        }

    def _http_get(self, url, timeout=15, mobile=False):
        """GET 文本；requests 优先，失败回退 urllib。返回 str 或 None。"""
        try:
            if requests is not None:
                if self._session is None:
                    self._session = requests.Session()
                r = self._session.get(
                    url, headers=self._headers(mobile), timeout=timeout, verify=False
                )
                if r.status_code == 200:
                    return r.text
                return None
        except Exception as e:
            print("[uuvideo] requests get fail:", str(e)[:120])
        try:
            if _urlreq is not None:
                ctx = None
                if _ssl is not None:
                    try:
                        ctx = _ssl._create_unverified_context()
                    except Exception:
                        ctx = None
                req = _urlreq.Request(url, headers=self._headers(mobile))
                with _urlreq.urlopen(req, timeout=timeout, context=ctx) as resp:
                    raw = resp.read()
                    return raw.decode("utf-8", errors="replace")
        except Exception as e:
            print("[uuvideo] urllib get fail:", str(e)[:120])
        return None

    @staticmethod
    def _loads(text):
        if not text:
            return None
        t = text.lstrip("\ufeff").strip()
        try:
            return json.loads(t)
        except Exception:
            return None

    def _cache_get(self, key):
        with self._lock:
            it = self._cache.get(key)
            if not it:
                return None
            if time.time() - it[0] > it[1]:
                self._cache.pop(key, None)
                return None
            return it[2]

    def _cache_put(self, key, ttl, val):
        with self._lock:
            self._cache[key] = (time.time(), ttl, val)
            if len(self._cache) > 120:
                # 清理过期 + 最旧
                now = time.time()
                for k in [k for k, v in self._cache.items() if now - v[0] > v[1]]:
                    self._cache.pop(k, None)
                if len(self._cache) > 120:
                    oldest = sorted(self._cache.items(), key=lambda kv: kv[1][0])[:40]
                    for k, _ in oldest:
                        self._cache.pop(k, None)

    def _discover_api(self):
        """接口域名失效时，从首页 HTML 的「JSON 采集接口」重新提取。"""
        try:
            html = self._http_get(self.WEB_HOST + "/", timeout=12) or ""
            m = re.search(
                r"https?://[a-zA-Z0-9\.\-]+/api\.php/provide/vod/?", html
            )
            if m:
                api = m.group(0)
                if not api.endswith("/"):
                    api += "/"
                self.api_base = api
                return api
        except Exception as e:
            print("[uuvideo] discover api fail:", str(e)[:100])
        return ""

    def _api(self, params, ttl=120, timeout=15):
        """调用苹果CMS JSON 采集接口。params 如 {"ac":"videolist","t":"65","pg":"1"}。"""
        key = "api|" + "&".join("%s=%s" % (k, params[k]) for k in sorted(params))
        hit = self._cache_get(key)
        if hit is not None:
            return hit
        qs = "&".join(
            "%s=%s" % (k, quote(str(params[k]), safe="")) for k in params
        )
        urls = [self.api_base.rstrip("/") + "/?" + qs]
        if self.API_BASE.rstrip("/") + "/?" + qs not in urls:
            urls.append(self.API_BASE.rstrip("/") + "/?" + qs)
        data = None
        for i, url in enumerate(urls):
            text = self._http_get(url, timeout=timeout)
            data = self._loads(text)
            if isinstance(data, dict) and isinstance(data.get("list"), list):
                break
            if i == 0:
                # 接口域名可能更换，重新从首页发现
                new_api = self._discover_api()
                if new_api and new_api != self.api_base:
                    urls.append(new_api.rstrip("/") + "/?" + qs)
                elif new_api:
                    # 已经重试同一地址，再试一次
                    urls.append(new_api.rstrip("/") + "/?" + qs)
            data = None
        if not isinstance(data, dict):
            return {"list": [], "page": 1, "pagecount": 1, "total": 0}
        self._cache_put(key, ttl, data)
        return data

    @staticmethod
    def _text(v):
        s = "" if v is None else str(v)
        s = re.sub(r"\s+", " ", s).strip()
        return s

    @staticmethod
    def _clean_html(v):
        s = "" if v is None else str(v)
        s = re.sub(r"<script[^>]*>.*?</script>", " ", s, flags=re.S | re.I)
        s = re.sub(r"<style[^>]*>.*?</style>", " ", s, flags=re.S | re.I)
        s = re.sub(r"<[^>]+>", " ", s)
        s = s.replace("&nbsp;", " ").replace("&amp;", "&").replace("&quot;", '"')
        s = re.sub(r"\s+", " ", s).strip()
        return s

    def _int(self, v, default=0):
        try:
            return int(str(v).strip())
        except Exception:
            return default

    # ─────────────── 卡片映射 ───────────────

    def _card(self, it):
        vid = self._text(it.get("vod_id"))
        if not vid:
            return None
        name = self._text(it.get("vod_name")) or ("影片" + vid)
        pic = self._text(it.get("vod_pic") or it.get("vod_pic_thumb"))
        if pic.startswith("//"):
            pic = "https:" + pic
        remarks = self._text(it.get("vod_remarks"))
        year = self._text(it.get("vod_year"))
        area = self._text(it.get("vod_area"))
        type_name = self._text(it.get("type_name"))
        if not remarks:
            remarks = " · ".join([x for x in (type_name, year) if x])
        vod = {
            "vod_id": vid,
            "vod_name": name,
            "vod_pic": pic,
            "vod_remarks": remarks,
            "vod_year": year,
            "vod_area": area,
            "type_name": type_name,
        }
        content = self._clean_html(it.get("vod_content") or it.get("vod_blurb"))
        if content:
            vod["vod_content"] = content
        actor = self._text(it.get("vod_actor"))
        if actor:
            vod["vod_actor"] = actor
        with self._lock:
            self._cards[vid] = dict(vod)
            if len(self._cards) > 600:
                for k in list(self._cards.keys())[:200]:
                    self._cards.pop(k, None)
        return vod

    def _cards_list(self, items):
        out = []
        seen = set()
        for it in items or []:
            if not isinstance(it, dict):
                continue
            vod = self._card(it)
            if not vod:
                continue
            if vod["vod_id"] in seen:
                continue
            seen.add(vod["vod_id"])
            out.append(vod)
        return out

    def _classes(self, data=None):
        classes = []
        seen = set()
        raw = (data or {}).get("class") if isinstance(data, dict) else None
        for c in raw or []:
            if not isinstance(c, dict):
                continue
            tid = self._text(c.get("type_id"))
            tname = self._text(c.get("type_name"))
            if tid and tname and tid not in seen:
                seen.add(tid)
                classes.append({"type_id": tid, "type_name": tname})
        if not classes:
            for tid, tname in self.FALLBACK_CLASSES:
                classes.append({"type_id": str(tid), "type_name": tname})
        return classes

    # ─────────────── 首页 ───────────────

    def homeContent(self, filter=False):
        data = self._api({"ac": "list", "pg": "1"}, ttl=180)
        classes = self._classes(data)
        # ac=list 不带封面，另取 videolist 首屏卡片（带封面）
        vdata = self._api({"ac": "videolist", "pg": "1"}, ttl=180)
        vods = self._cards_list((vdata or {}).get("list"))
        if not vods:
            vods = self._cards_list((data or {}).get("list"))
        return {"class": classes, "filters": {}, "list": vods}

    def getHomeContent(self, filter=False):
        return self.homeContent(filter)

    def homeVideoContent(self):
        vdata = self._api({"ac": "videolist", "pg": "1"}, ttl=180)
        return {"list": self._cards_list((vdata or {}).get("list"))}

    # ─────────────── 分类 ───────────────

    def _tid_num(self, tid):
        s = self._text(tid)
        m = re.search(r"(\d+)", s)
        if m:
            return m.group(1)
        # 按名称兜底
        for t, n in self.FALLBACK_CLASSES:
            if s and s == n:
                return str(t)
        return ""

    def categoryContent(self, tid, pg, filter=False, extend=""):
        page = max(1, self._int(pg, 1))
        t = self._tid_num(tid)
        if not t:
            return {"list": [], "page": page, "pagecount": page, "limit": self.PAGE_SIZE, "total": 0}
        data = self._api({"ac": "videolist", "t": t, "pg": str(page)}, ttl=120)
        items = (data or {}).get("list") or []
        vods = self._cards_list(items)
        total = self._int((data or {}).get("total"), len(vods))
        pagecount = self._int((data or {}).get("pagecount"), 0)
        if pagecount <= 0:
            pagecount = max(page, (total + self.PAGE_SIZE - 1) // self.PAGE_SIZE) if total else page
        return {
            "list": vods,
            "page": page,
            "pagecount": pagecount,
            "limit": self._int((data or {}).get("limit"), self.PAGE_SIZE) or self.PAGE_SIZE,
            "total": total,
        }

    # ─────────────── 搜索 ───────────────

    def searchContent(self, key, quick=None, pg="1"):
        return self.searchContentPage(key, quick, pg)

    def searchContentPage(self, key, quick=None, page="1"):
        page = max(1, self._int(page, 1))
        keyword = self._text(key)
        if not keyword:
            return {"list": [], "page": page, "pagecount": page, "limit": self.PAGE_SIZE, "total": 0}
        data = self._api({"ac": "videolist", "wd": keyword, "pg": str(page)}, ttl=120)
        vods = self._cards_list((data or {}).get("list"))
        total = self._int((data or {}).get("total"), len(vods))
        pagecount = self._int((data or {}).get("pagecount"), 0)
        if pagecount <= 0:
            pagecount = max(page, (total + self.PAGE_SIZE - 1) // self.PAGE_SIZE) if total else page
        return {
            "list": vods,
            "page": page,
            "pagecount": pagecount,
            "limit": self._int((data or {}).get("limit"), self.PAGE_SIZE) or self.PAGE_SIZE,
            "total": total,
        }

    # ─────────────── 详情 ───────────────

    def detailContent(self, ids):
        did = ""
        try:
            if isinstance(ids, (list, tuple)):
                did = ids[0] if ids else ""
            else:
                did = ids if ids is not None else ""
        except Exception:
            did = ""
        did = self._text(did)
        m = re.search(r"(\d+)", did)
        key = m.group(1) if m else did
        if not key:
            return {"list": []}
        data = self._api({"ac": "videolist", "ids": key}, ttl=300)
        items = (data or {}).get("list") or []
        it = None
        for x in items:
            if isinstance(x, dict) and self._text(x.get("vod_id")) == key:
                it = x
                break
        if it is None and items and isinstance(items[0], dict):
            it = items[0]
        if it is None:
            # 回退暂存卡片
            with self._lock:
                card = self._cards.get(key)
            if card:
                return {"list": [dict(card)]}
            return {"list": []}

        name = self._text(it.get("vod_name")) or ("影片" + key)
        pic = self._text(it.get("vod_pic") or it.get("vod_pic_thumb"))
        if pic.startswith("//"):
            pic = "https:" + pic
        remarks = self._text(it.get("vod_remarks"))
        year = self._text(it.get("vod_year"))
        area = self._text(it.get("vod_area"))
        type_name = self._text(it.get("type_name"))
        content = self._clean_html(it.get("vod_content") or it.get("vod_blurb"))
        play_from = self._text(it.get("vod_play_from")) or "uuvideo"
        play_url = self._text(it.get("vod_play_url"))
        if not remarks:
            serial = self._text(it.get("vod_serial"))
            remarks = ("全%s集" % serial) if serial and serial not in ("0", "1") else " · ".join([x for x in (type_name, year) if x])

        vod = {
            "vod_id": key,
            "vod_name": name,
            "vod_pic": pic,
            "vod_remarks": remarks,
            "vod_year": year,
            "vod_area": area,
            "vod_actor": self._text(it.get("vod_actor")),
            "vod_director": self._text(it.get("vod_director")),
            "vod_content": content or name,
            "type_name": type_name,
            "vod_play_from": play_from,
            "vod_play_url": play_url,
        }
        with self._lock:
            self._cards[key] = dict(vod)
        return {"list": [vod]}

    # ─────────────── 播放 ───────────────

    def playerContent(self, flag, id, vipFlags=None):
        url = self._text(id)
        if "$" in url and not url.startswith("http"):
            url = url.split("$", 1)[-1].strip()
        if url.startswith("//"):
            url = "https:" + url
        if not url:
            return {"parse": 0, "url": "", "header": {}}
        return {
            "parse": 0,
            "url": url,
            "header": {
                "User-Agent": self.UA,
                "Referer": self.WEB_HOST + "/",
            },
        }

    def localProxy(self, param):
        return None
