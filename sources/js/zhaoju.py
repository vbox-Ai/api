# -*- coding: utf-8 -*-
# 找剧AI（zhaoju5.ai）远程资源脚本 — vbox 福利专区 Python 蜘蛛
# 适配要点：
#   1) 站点是 SPA，数据接口在 https://zhaoju5.ai/v1/*，请求需要 x-ai-movie-signature 签名；
#      签名算法来自站点 /assets/route-transport-*.js：HMAC-SHA256(key, "METHOD\nPATH?QUERY\n时间戳\n随机数")，hex 小写。
#   2) 首页/分类/搜索/详情全部走 JSON：/v1/feed/home、/v1/browse/catalog、/v1/catalog/{id}、/v1/suggest。
#   3) 详情页的每一集拿到 token 后，点播放时调 /v1/playback/resolve/{token} 得到线路列表：
#      优先取 url_kind=m3u8 的直链（高清/资源站，无须二次解析），
#      没有再逐条 POST /v1/playback/resolve-line 换 mp4 直链（官方线路 movie/综艺需登录会 401，自动跳过）。
#   4) 海报把 fmt=webp 换 fmt=jpeg，两端 iOS / Flutter 都能直载，不依赖本地代理。
#   5) 只使用远程资源仓库脚本，不改 iOS / Flutter 客户端源码。
import json
import re
import sys
import time
try:
    import hmac
except Exception:
    hmac = None
try:
    import hashlib
except Exception:
    hashlib = None
try:
    from urllib.parse import quote
except Exception:
    def quote(s):
        return str(s)
sys.path.append("..")
try:
    from base.spider import Spider as BaseSpider
except Exception:
    class BaseSpider(object):
        def fetch(self, url, headers=None, **kw):
            import urllib.request
            req = urllib.request.Request(url, headers=headers or {})
            with urllib.request.urlopen(req, timeout=4) as r:
                class R(object):
                    pass
                o = R()
                o.text = r.read().decode("utf-8", "ignore")
                o.content = o.text.encode()
                o.url = url
                o.status_code = 200
                return o
        def log(self, *a):
            print(*a)

KINDS = ("series", "movie", "short_drama", "anime", "variety", "documentary", "sports", "adult")
KIND_NAMES = {
    "series": "剧集", "movie": "电影", "short_drama": "短剧", "anime": "动漫",
    "variety": "综艺", "documentary": "纪录片", "sports": "体育", "adult": "18+",
}
KIND_TABS = [
    ("series", "剧集"), ("movie", "电影"), ("short_drama", "短剧"), ("anime", "动漫"),
    ("variety", "综艺"), ("documentary", "纪录片"), ("sports", "体育"),
]
SECTION_FALLBACK = {
    "feed_sec_everyone_watching": {"sort": "trending", "window": "day"},
    "feed_sec_hot_tv_korean": {"hot_list_key": "tv_korean"},
    "feed_sec_hot_tv_japanese": {"hot_list_key": "tv_japanese"},
    "feed_sec_hot_tv_american": {"hot_list_key": "tv_american"},
    "feed_sec_hot_tv_domestic": {"hot_list_key": "tv_domestic"},
    "feed_sec_hot_movie_high_score": {"hot_list_key": "movie_high_score"},
    "feed_sec_hot_movie_hot": {"hot_list_key": "movie_hot"},
    "feed_sec_hot_movie_nowplaying": {"hot_list_key": "movie_nowplaying", "include_unavailable": "true"},
}


class Spider(BaseSpider):
    HOST = "https://zhaoju5.ai"
    API_BASE = "https://zhaoju5.ai"
    UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
          "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")
    DUA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
    SIGN_KEY = "8f18c8e472a9fefbab7108f5c447f69b48a4b5d34f662ed83163167fc10fb3b8"
    BUILD_VERSION = "zhaoju-ai-v2026.12.28.3-library-sync-7d1ac6dbc690-web"
    PROTOCOL_VERSION = "2026-07-05.library-v2.playback-v1"
    CLIENT_NAME = "movie-search-frontend"
    CLIENT_VERSION = "1.0.0"
    _zc = {}
    _zcards = {}
    _zfeeds = {}
    _zsec = {}
    _zplaylocks = {}
    _zsess = None
    _z_inited = False
    _zanonymous = False

    # ─────────────── 基础缓存 ───────────────

    def _ch(self, key):
        h = Spider._zc.get(key)
        if h and time.time() - h[0] < h[1]:
            return h[2]
        return None

    def _cp(self, key, ttl, val):
        Spider._zc[key] = (time.time(), ttl, val)
        if len(Spider._zc) > 360:
            for k in list(Spider._zc)[:120]:
                Spider._zc.pop(k, None)

    def _cl(self, key):
        Spider._zc.pop(key, None)

    # ─────────────── API 签名 ───────────────

    def _hmac_hex(self, key_bytes, msg_bytes):
        if hmac is not None:
            try:
                return hmac.new(key_bytes, msg_bytes, "sha256").hexdigest()
            except Exception:
                pass
        if hashlib is None:
            return ""
        key = key_bytes
        bs = 64
        if len(key) > bs:
            key = hashlib.sha256(key).digest()
        key = key + b"\x00" * (bs - len(key))
        ipad = bytes([k ^ 0x36 for k in key])
        opad = bytes([k ^ 0x5C for k in key])
        inner = hashlib.sha256(ipad + msg_bytes).digest()
        return hashlib.sha256(opad + inner).hexdigest()

    def _sign_head(self, method, path):
        try:
            d = os.urandom(16).hex()
        except Exception:
            d = "%032x" % (int(time.time() * 1000000) & 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF)
        c = str(int(time.time() * 1000))
        msg = method + "\n" + path + "\n" + c + "\n" + d
        sig = self._hmac_hex(Spider.SIGN_KEY.encode(), msg.encode())
        return {
            "x-ai-movie-client-name": Spider.CLIENT_NAME,
            "x-ai-movie-client-version": Spider.CLIENT_VERSION,
            "x-ai-movie-build-version": Spider.BUILD_VERSION,
            "x-ai-movie-protocol-version": Spider.PROTOCOL_VERSION,
            "X-AI-Movie-Site-Host": "zhaoju5.ai",
            "x-ai-movie-timestamp": c,
            "x-ai-movie-nonce": d,
            "x-ai-movie-signature": sig,
            "Accept": "application/json",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Referer": Spider.HOST + "/",
            "User-Agent": Spider.UA,
        }

    def _refresh_sign_config(self):
        """站点更新构建号/签名密钥时，从当前 JS 使动重新提取。失败保留内置值。"""
        try:
            import requests
            s = requests.Session()
            h = {"User-Agent": Spider.UA, "Accept": "text/html,*/*"}
            r = s.get(Spider.HOST + "/", headers=h, timeout=10, verify=False)
            html = r.text or ""
            m = re.search(r'/assets/(main-[a-zA-Z0-9_-]+\.js)', html)
            if not m:
                return False
            main = m.group(1)
            r = s.get(Spider.HOST + "/assets/" + main, headers=h, timeout=10, verify=False)
            txt = r.text or ""
            m = re.search(r'\./(route-transport-[a-zA-Z0-9_-]+\.js)', txt)
            if not m:
                return False
            chunk = m.group(1)
            r = s.get(Spider.HOST + "/assets/" + chunk, headers=h, timeout=10, verify=False)
            js = r.text or ""
            mk = re.search(r'l\s*=\s*"([0-9a-f]{64})"', js)
            mb = re.search(r'p\s*=\s*"(zhaoju-ai-v[^"]+)"', js)
            ok = False
            if mk:
                Spider.SIGN_KEY = mk.group(1)
                ok = True
            if mb:
                Spider.BUILD_VERSION = mb.group(1)
                ok = True
            return ok
        except Exception:
            return False

    def _ensure_session(self):
        try:
            import requests
        except Exception as e:
            raise e
        sess = Spider._zsess
        if sess is None:
            sess = requests.Session()
            Spider._zsess = sess
        if not Spider._zanonymous:
            Spider._zanonymous = True
            try:
                try:
                    aid = "anon_" + os.urandom(16).hex()
                except Exception:
                    aid = "anon_%032x" % (int(time.time() * 1000000) & 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF)
                path = "/v1/users/anonymous"
                h = self._sign_head("POST", path)
                h["Content-Type"] = "application/json"
                r = sess.request("POST", Spider.API_BASE + path, headers=h,
                                 data=json.dumps({"anonymous_id": aid}),
                                 timeout=(3, 12), verify=False)
                code = getattr(r, "status_code", 0) or 0
                if code not in (200, 201):
                    Spider._zanonymous = False
            except Exception:
                Spider._zanonymous = False
        return sess

    def _api(self, method, path, body=None, timeo=14):
        sess = self._ensure_session()
        h = self._sign_head(method, path)
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False)
            h["Content-Type"] = "application/json"
        try:
            r = sess.request(method, Spider.API_BASE + path, headers=h, data=data,
                             timeout=(3, timeo), verify=False)
        except Exception as e:
            return 0, None, str(e)
        code = getattr(r, "status_code", 0) or getattr(r, "status", 0) or 0
        txt = r.text or ""
        try:
            d = json.loads(txt) if txt else None
        except Exception:
            d = None
        return code, d, txt

    def _get_json(self, path, ttl=120, timeo=14):
        ck = "api|" + path
        hit = self._ch(ck)
        if hit is not None:
            return hit
        code, d, txt = self._api("GET", path, None, timeo)
        if code in (401, 403) and isinstance(d, dict) and "signature" in (d.get("error", {}).get("code", "") or ""):
            if self._refresh_sign_config():
                code, d, txt = self._api("GET", path, None, timeo)
        if code == 200 and isinstance(d, dict):
            self._cp(ck, ttl, d)
            return d
        return None

    def _post_json(self, path, body, ttl=0, timeo=14, cache_ok=False):
        ck = "api|POST|" + path + "|" + json.dumps(body, ensure_ascii=False)
        if ttl > 0:
            hit = self._ch(ck)
            if hit is not None:
                return hit
        code, d, txt = self._api("POST", path, body, timeo)
        if code in (401, 403) and isinstance(d, dict) and "signature" in (d.get("error", {}).get("code", "") or ""):
            if self._refresh_sign_config():
                code, d, txt = self._api("POST", path, body, timeo)
        if code in (200, 201) and isinstance(d, dict):
            if ttl > 0:
                self._cp(ck, ttl, d)
            return d
        return None

    # ─────────────── 域名兼容 ───────────────

    def init(self, extend=""):
        self.host = Spider.HOST
        if not Spider._z_inited:
            Spider._z_inited = True

    def getName(self):
        return "找剧AI"

    def isVideoFormat(self, url):
        u = (url or "").lower()
        return u.endswith((".mp4", ".m3u8", ".ts")) or ".mp4?" in u or ".m3u8?" in u

    def manualVideoCheck(self):
        return False

    def destroy(self):
        pass

    # ─────────────── URL 组装 ───────────────

    def _query(self, params):
        out = []
        for k, v in params.items():
            if v is None or v == "":
                continue
            out.append("%s=%s" % (k, quote(str(v))))
        return "&".join(out)

    def _image_url(self, u):
        u = (u or "").replace("&amp;", "&")
        if "fmt=webp" in u:
            u = u.replace("fmt=webp", "fmt=jpeg")
        return u

    def _media_header(self):
        return {"User-Agent": Spider.UA, "Referer": Spider.HOST + "/", "Origin": Spider.HOST}

    # ─────────────── 卡片映射 ───────────────

    def _kind_name(self, k):
        return KIND_NAMES.get(k or "", k or "")

    def _card_to_vod(self, c):
        if not isinstance(c, dict):
            return None
        title = str(c.get("title") or c.get("normalized_title") or "").strip()
        vid = str(c.get("detail_url") or "")
        if not vid:
            cid = c.get("id") or ""
            vid = "/v1/catalog/" + str(cid)
        if vid.startswith(Spider.HOST):
            try:
                m = re.search(r'^https?://[^/]+(/.*)$', vid)
                if m:
                    vid = m.group(1)
            except Exception:
                pass
        if not vid.startswith("/"):
            vid = "/v1/catalog/" + vid
        pic = self._image_url(c.get("poster_url") or c.get("carousel_url") or "")
        kind = c.get("content_kind") or ""
        kn = self._kind_name(kind)
        year = str(c.get("year") or "")
        area = str(c.get("area") or "")
        remarks = str(c.get("remarks") or "").strip()
        tags = []
        for t in (kn, year, area, remarks):
            if t and t not in tags:
                tags.append(t)
        rem = " · ".join(tags)
        actors = c.get("actors") or []
        direct = c.get("directors") or []
        desc = str(c.get("description") or "").strip()
        if not desc:
            desc = "类型：" + " / ".join((c.get("genres") or [])[:5]) if c.get("genres") else ""
        v = {
            "vod_id": vid,
            "vod_name": title[:120],
            "vod_pic": pic,
            "vod_remarks": rem[:80],
            "vod_year": year,
            "vod_area": area,
            "vod_actor": " / ".join([str(x) for x in actors[:10]])[:140],
            "vod_director": " / ".join([str(x) for x in direct[:4]])[:80],
            "vod_content": desc[:500],
        }
        if title:
            Spider._zcards[vid] = v
            cid = str(c.get("id") or "")
            if cid:
                Spider._zcards[cid] = v
        return v

    def _cards_to_vods(self, cards):
        out = []
        seen = set()
        for c in cards or []:
            v = self._card_to_vod(c)
            if not v or not v.get("vod_id") or v.get("vod_name") == "":
                continue
            if v["vod_id"] in seen:
                continue
            seen.add(v["vod_id"])
            out.append(v)
        return out

    # ─────────────── 首页 feed ───────────────

    def _feed_path(self, sections=8, cards=10):
        return "/v1/feed/home?" + self._query({"scope": "public", "mode": "preview",
                                              "sections": str(sections), "cards": str(cards)})

    def _feed(self, force=False):
        ck = "feed|home"
        if not force:
            hit = self._ch(ck)
            if hit is not None:
                return hit
        d = self._get_json(self._feed_path(), 180, 16)
        if d is not None:
            self._cp(ck, 180, d)
            try:
                for sec in d.get("sections") or []:
                    sid = sec.get("id") or ""
                    if not sid:
                        continue
                    par = {}
                    br = sec.get("browse") or {}
                    if isinstance(br, dict) and isinstance(br.get("params"), dict):
                        par = dict(br.get("params"))
                    if not par:
                        par = dict(SECTION_FALLBACK.get(sid) or {})
                    Spider._zsec[sid] = par
            except Exception:
                pass
            return d
        old = self._ch(ck)
        if old is not None:
            return old
        return {"sections": []}

    def _classes_from_feed(self, feed):
        classes = []
        seen = set()
        for sec in (feed.get("sections") or []) if isinstance(feed, dict) else []:
            sid = sec.get("id") or ""
            if not sid:
                continue
            n = sec.get("title") or ""
            if not n:
                continue
            if sid not in Spider._zsec:
                br = sec.get("browse") or {}
                par = dict(br.get("params") or {}) if isinstance(br, dict) else {}
                Spider._zsec[sid] = par or dict(SECTION_FALLBACK.get(sid) or {})
            tid = "feed|" + sid
            if tid in seen:
                continue
            seen.add(tid)
            classes.append({"type_id": tid, "type_name": n})
        for kind, name in KIND_TABS:
            tid = "kind|" + kind + "|updated_desc"
            classes.append({
                "type_id": tid, "type_name": name,
                "sub_categories": [
                    {"type_id": "kind|" + kind + "|updated_desc", "type_name": "最新"},
                    {"type_id": "kind|" + kind + "|heat_desc", "type_name": "最热"},
                ],
            })
        return classes

    def homeContent(self, filter=None):
        feed = self._feed()
        classes = self._classes_from_feed(feed)
        if not classes:
            classes = self._classes_from_feed({"sections": []})
        vids = []
        seen = set()
        secs = (feed.get("sections") or []) if isinstance(feed, dict) else []
        for sec in secs[:3]:
            for v in self._cards_to_vods(sec.get("cards") or []):
                if v["vod_id"] in seen:
                    continue
                seen.add(v["vod_id"])
                vids.append(v)
                if len(vids) >= 12:
                    break
            if len(vids) >= 12:
                break
        return {"class": classes, "filters": {}, "list": vids}

    def homeVideoContent(self):
        feed = self._feed()
        vids = []
        for sec in ((feed.get("sections") or [])[:2] if isinstance(feed, dict) else []):
            vids.extend(self._cards_to_vods(sec.get("cards") or []))
        return {"list": vids[:20]}

    # ─────────────── 分类 ───────────────

    def _browse(self, params, page, ttl=120):
        p = dict(params or {})
        p.pop("page", None)
        p.pop("offset", None)
        p["page"] = str(page)
        try:
            lim = int(p.get("limit") or 20)
        except Exception:
            lim = 20
        if lim <= 0 or lim > 30:
            lim = 20
        p["limit"] = str(lim)
        p["offset"] = str((page - 1) * lim)
        path = "/v1/browse/catalog?" + self._query(p)
        return self._get_json(path, ttl, 16)

    def _browse_result(self, d, page):
        if not isinstance(d, dict):
            return {"list": [], "page": page, "pagecount": page, "limit": 20, "total": 0}
        cards = d.get("cards") or []
        vids = self._cards_to_vods(cards)
        pag = d.get("pagination") or {}
        has_more = bool(pag.get("has_more"))
        total = pag.get("total")
        try:
            total = int(total)
        except Exception:
            total = len(vids) * (page + 1 if has_more else page)
        return {
            "list": vids,
            "page": page,
            "pagecount": page + 1 if has_more else page,
            "limit": int(pag.get("limit") or 20),
            "total": total,
        }

    def _cat_kind(self, kind, sort, page):
        if kind not in KINDS:
            return {"list": [], "page": page, "pagecount": page, "limit": 20, "total": 0}
        if sort not in ("updated_desc", "heat_desc"):
            sort = "updated_desc"
        ck = "browse|kind|%s|%s|%d" % (kind, sort, page)
        hit = self._ch(ck)
        if hit is not None:
            return hit
        params = {"kind": kind, "sort": sort}
        d = self._browse(params, page, 120)
        res = self._browse_result(d, page)
        if res.get("list"):
            self._cp(ck, 120, res)
        return res

    def _cat_feed(self, sid, page):
        ck = "browse|feed|%s|%d" % (sid, page)
        hit = self._ch(ck)
        if hit is not None:
            return hit
        params = Spider._zsec.get(sid)
        if params is None:
            feed = self._feed()
            params = Spider._zsec.get(sid)
        if params is None:
            params = dict(SECTION_FALLBACK.get(sid) or {})
        if not params:
            feed = self._feed(force=True)
            for sec in (feed.get("sections") or []):
                if sec.get("id") == sid:
                    self._cards_to_vods(sec.get("cards") or [])
                    return {"list": self._cards_to_vods(sec.get("cards") or []),
                            "page": 1, "pagecount": 1, "limit": 20, "total": 10}
            return {"list": [], "page": page, "pagecount": page, "limit": 20, "total": 0}
        d = self._browse(params, page, 120)
        res = self._browse_result(d, page)
        if not res.get("list") and page == 1:
            feed = self._feed()
            for sec in (feed.get("sections") or []):
                if sec.get("id") == sid:
                    vids = self._cards_to_vods(sec.get("cards") or [])
                    if vids:
                        res = {"list": vids, "page": 1, "pagecount": 2, "limit": 20, "total": len(vids)}
                        break
        if res.get("list"):
            self._cp(ck, 120, res)
        return res

    def categoryContent(self, tid, pg, filter=None, extend=None):
        tid = str(tid or "").strip()
        try:
            page = max(1, int(pg if pg is not None else 1))
        except Exception:
            page = 1
        try:
            if tid.startswith("feed|"):
                return self._cat_feed(tid[5:], page)
            if tid.startswith("kind|"):
                parts = tid.split("|")
                kind = parts[1] if len(parts) > 1 else ""
                sort = parts[2] if len(parts) > 2 else "updated_desc"
                return self._cat_kind(kind, sort, page)
            if tid in KINDS:
                return self._cat_kind(tid, "updated_desc", page)
            if tid.startswith("search|"):
                return self.searchContent(tid[7:], "", page)
        except Exception as e:
            print("[zhaoju] categoryContent error:", str(e)[:120])
        return {"list": [], "page": page, "pagecount": page, "limit": 20, "total": 0}

    # ─────────────── 搜索 ───────────────

    def searchContent(self, key, quick=None, pg="1"):
        key = str(key or "").strip()
        try:
            page = max(1, int(pg if pg is not None else 1))
        except Exception:
            page = 1
        if not key:
            return {"list": [], "page": page, "pagecount": page, "limit": 20, "total": 0}
        ck = "search|%s|%d" % (key.lower(), page)
        hit = self._ch(ck)
        if hit is not None:
            return hit
        params = {"q": key}
        d = self._browse(params, page, 120)
        res = self._browse_result(d, page)
        if res.get("list"):
            self._cp(ck, 120, res)
        return res

    def searchContentPage(self, key, quick, page):
        return self.searchContent(key, quick, page)

    # ─────────────── 详情 ───────────────

    def _normalize_did(self, did):
        did = str(did or "").strip()
        if did.startswith("http://") or did.startswith("https://"):
            try:
                m = re.search(r'^https?://[^/]+(/v1/catalog/.*)$', did)
                if m:
                    return m.group(1).split("?")[0]
            except Exception:
                pass
            # 其他 zhaoju 链接取 path
            try:
                m = re.search(r'^https?://[^/]+(/[^?#]*)', did)
                if m and "zhaoju" in did:
                    return m.group(1)
            except Exception:
                pass
        if did.startswith("/v1/catalog/"):
            return did.split("?")[0]
        if did.startswith("catalog/"):
            return "/v1/" + did
        if did.startswith("av_") or did.startswith("aw_"):
            return "/v1/catalog/" + did
        if did.startswith("/v1/"):
            return did.split("?")[0]
        return "/v1/catalog/" + did

    def detailContent(self, ids):
        did = ""
        try:
            if isinstance(ids, (list, tuple)):
                did = ids[0] if ids else ""
            else:
                did = ids if ids is not None else ""
        except Exception:
            did = ""
        path = self._normalize_did(did)
        ck = "detail|" + path
        hit = self._ch(ck)
        if hit is not None:
            return hit
        d = self._get_json(path, 300, 16)
        if d is None:
            # 回退暂存卡片
            fall = Spider._zcards.get(str(did)) or Spider._zcards.get(path)  or None
            if fall:
                return {"list": [dict(fall)]}
            return {"list": []}
        title = str(d.get("title") or d.get("normalized_title") or "").strip()
        pic = self._image_url(d.get("poster_url") or d.get("carousel_url") or "")
        kind = d.get("content_kind") or ""
        kn = self._kind_name(kind)
        year = str(d.get("year") or "")
        area = str(d.get("area") or "")
        remarks = str(d.get("remarks") or "").strip()
        eps = d.get("episodes") or []
        ep_segs = []
        ep_pairs = []
        for i, ep in enumerate(eps):
            tok = str((ep or {}).get("token") or "").strip()
            if not tok:
                continue
            nm = str((ep or {}).get("title") or "").strip()
            nm = re.sub(r"[#$]", " ", nm).strip() or ("第%d集" % (i + 1))
            ep_segs.append("%s$%s" % (nm, tok))
            ep_pairs.append((nm, tok))
        lines = self._line_catalog(ep_pairs[0][1], ep_pairs) if ep_pairs else []
        if lines:
            froms = [x["name"] for x in lines]
            blocks = []
            for ln in lines:
                key = ln["key"]
                segs = ["%s$zhaoju://%s/%s" % (nm, key, tok) for nm, tok in ep_pairs]
                blocks.append("#".join(segs))
            play_from = "$$$".join(froms)
            play_url = "$$$".join(blocks)
        else:
            play_from = "找剧AI"
            play_url = "#".join(ep_segs)
        tags = []
        for t in (kn, year, area, remarks):
            if t and t not in tags:
                tags.append(t)
        rem = " · ".join(tags)
        if not rem:
            rem = "在线"
        desc = str(d.get("description") or "").strip()
        if not desc:
            gen = d.get("genres") or []
            desc = "类型：" + " / ".join([str(x) for x in gen[:6]]) if gen else ""
        v = {
            "vod_id": path,
            "vod_name": title[:120],
            "vod_pic": pic,
            "vod_remarks": rem[:80],
            "vod_year": year,
            "vod_area": area,
            "vod_actor": " / ".join([str(x) for x in (d.get("actors") or [])[:12]])[:160],
            "vod_director": " / ".join([str(x) for x in (d.get("directors") or [])[:4]])[:80],
            "vod_content": desc[:500],
            "vod_play_from": play_from,
            "vod_play_url": play_url,
        }
        res = {"list": [v]}
        self._cp(ck, 300, res)
        Spider._zcards[path] = v
        Spider._zcards[str(did)] = v
        return res

    # ─────────────── 播放 ───────────────

    def _probe_url(self, url, timeo=7):
        try:
            sess = self._ensure_session()
            h = {"User-Agent": Spider.UA, "Referer": Spider.HOST + "/", "Range": "bytes=0-256"}
            r = sess.get(url, headers=h, timeout=(2, timeo), verify=False)
            code = getattr(r, "status_code", 0) or 0
            txt = (r.text or "")[:260]
            if code in (200, 206) and ("EXTM3U" in txt or "mpeg" in (r.headers.get("content-type") or "").lower() or "mpeg" in txt):
                return True
            return code in (200, 206) and len(txt) > 0 and ("#EXT" in txt)
        except Exception:
            return False

    def _resolve_line(self, ticket):
        ticket = (ticket or "").strip()
        if ticket.startswith("resolve://"):
            ticket = ticket[10:].strip()
        if not ticket:
            return None
        d = self._post_json("/v1/playback/resolve-line?view=compact", {"ticket": ticket}, ttl=0, timeo=16)
        if isinstance(d, dict):
            ln = d.get("line") or {}
            u = ln.get("url") or ""
            if u and u.startswith("http"):
                return {"url": u, "kind": ln.get("url_kind") or "", "label": ln.get("label") or ""}
        return None

    # ─────────────── 线路识别 ───────────────

    def _line_key(self, pid):
        t = str(pid or "").strip()
        t = re.sub(r"[^a-zA-Z0-9_\-]", "_", t)
        return t or "line"

    def _get_resolve_doc(self, token):
        token = (token or "").strip()
        if not token:
            return None
        return self._get_json("/v1/playback/resolve/" + quote(token), 120, 16)

    def _line_catalog(self, token, eps):
        """用第一集线路列表构建多线路表；按占位预算截断，防超大剧集响应撑爆。"""
        r = self._get_resolve_doc(token)
        if not isinstance(r, dict):
            return []
        opts = r.get("line_options") or []
        lines = []
        seen = set()
        for o in opts:
            if not isinstance(o, dict):
                continue
            pid = str(o.get("provider_id") or "").strip()
            if not pid:
                continue
            key = self._line_key(pid)
            if key in seen:
                continue
            k = str(o.get("url_kind") or "")
            u = str(o.get("url") or "")
            if k == "m3u8":
                if not u.startswith("http"):
                    continue
            elif k == "resolve_ticket" or u.startswith("resolve://"):
                pass
            elif u.startswith("http"):
                pass
            else:
                continue
            label = str(o.get("label") or o.get("display_label") or o.get("provider_name") or pid).strip()
            label = re.sub(r"[#$]", " ", label).strip() or pid
            disp = ("m3u8·" + label) if k == "m3u8" else label
            try:
                wt = int(o.get("preference_weight") or 0)
            except Exception:
                wt = 0
            seen.add(key)
            lines.append({
                "key": key, "pid": pid, "kind": k, "url": u, "label": label,
                "name": disp, "weight": wt, "selected": bool(o.get("selected")),
            })
        m3 = [x for x in lines if x["kind"] == "m3u8"]
        tk = [x for x in lines if x["kind"] != "m3u8"]
        m3.sort(key=lambda x: -x["weight"])
        tk.sort(key=lambda x: (0 if x["selected"] else 1, -x["weight"]))
        ordered = m3 + tk
        if not ordered or not eps:
            return []
        used = set()
        for x in ordered:
            nm = x["name"]
            if nm in used:
                j = 2
                while ("%s·%d" % (nm, j)) in used:
                    j += 1
                nm = "%s·%d" % (nm, j)
            used.add(nm)
            x["name"] = nm[:28]
        per = 0
        for nm, tok in eps:
            per += len(nm) + 1 + 9 + 16 + 1 + len(tok) + 1
        per = max(1, per)
        budget = 400000
        maxn = max(1, min(len(ordered), budget // per))
        return ordered[:maxn]

    def _bad_media_url(self, u):
        t = str(u or "").lower()
        if not (t.startswith("http://") or t.startswith("https://")):
            return True
        for ext in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".svg", "image.image"):
            if ext in t:
                return True
        return False

    def _try_option(self, o):
        if not isinstance(o, dict):
            return None
        u = str(o.get("url") or "")
        k = str(o.get("url_kind") or "")
        if k == "m3u8" and u.startswith("http"):
            if self._bad_media_url(u):
                return None
            return {"url": u, "kind": "m3u8", "label": str(o.get("label") or "")}
        if k == "resolve_ticket" or u.startswith("resolve://"):
            rr = self._resolve_line(u)
            if rr and rr.get("url") and not self._bad_media_url(rr.get("url")):
                return rr
            return None
        if u.startswith("http"):
            if self._bad_media_url(u):
                return None
            return {"url": u, "kind": k, "label": str(o.get("label") or "")}
        return None

    def _resolve_token(self, token, prefer=None):
        """token → 最终直链。prefer=用户所选线路 key：先解析该线；失败才回退其他线。"""
        token = (token or "").strip()
        prefer = (prefer or "").strip()
        r = self._get_resolve_doc(token)
        if not isinstance(r, dict):
            return None
        line = r.get("line") or {}
        if not prefer and line.get("url") and str(line.get("url")).startswith("http"):
            return {"url": line.get("url"), "kind": line.get("url_kind") or "", "label": line.get("label") or ""}
        opts = r.get("line_options") or []
        if prefer:
            for o in opts:
                if not isinstance(o, dict):
                    continue
                if self._line_key(o.get("provider_id") or "") != prefer:
                    continue
                rr = self._try_option(o)
                if rr and rr.get("url"):
                    return rr
                break
        direct = []
        tickets = []
        for o in opts:
            if not isinstance(o, dict):
                continue
            u = str(o.get("url") or "")
            k = str(o.get("url_kind") or "")
            if k == "m3u8" and u.startswith("http"):
                direct.append(o)
            elif k == "resolve_ticket" or u.startswith("resolve://"):
                tickets.append(o)
        def _wt(o):
            try:
                return int(o.get("preference_weight") or 0)
            except Exception:
                return 0
        direct.sort(key=_wt, reverse=True)
        tickets.sort(key=_wt, reverse=True)
        for o in direct[:5]:
            u = str(o.get("url") or "")
            if not self._bad_media_url(u) and self._probe_url(u):
                return {"url": u, "kind": "m3u8", "label": str(o.get("label") or "")}
        for o in tickets[:6]:
            rr = self._try_option(o)
            if rr and rr.get("url"):
                return rr
        if direct:
            o = direct[0]
            u = str(o.get("url") or "")
            if not self._bad_media_url(u):
                return {"url": u, "kind": "m3u8", "label": str(o.get("label") or "")}
        return None

    def playerContent(self, flag, id, vipFlags=None):
        raw = str(id or "").strip()
        if raw.startswith("http://") or raw.startswith("https://"):
            return {"parse": 0, "playUrl": "", "url": raw, "header": self._media_header()}
        prefer = ""
        token = raw
        if raw.startswith("zhaoju://"):
            rest = raw[9:]
            if "/" in rest:
                prefer, token = rest.split("/", 1)
                prefer = prefer.strip()
                token = token.strip()
            else:
                token = rest.strip()
        else:
            if "|" in token:
                bits = token.split("|")
                token = bits[0].strip()
                if len(bits) > 1 and not prefer:
                    prefer = bits[1].strip()
        if not token:
            return {"parse": 0, "playUrl": "", "url": "", "header": {}}
        ck = "play|%s|%s" % (prefer, token)
        hit = self._ch(ck)
        if hit is not None:
            return hit
        import threading
        ev = Spider._zplaylocks.get(ck)
        if ev is not None:
            try:
                ev.wait(6)
            except Exception:
                pass
            hit = self._ch(ck)
            if hit is not None:
                return hit
        ev = threading.Event()
        Spider._zplaylocks[ck] = ev
        res = {"parse": 0, "playUrl": "", "url": "", "header": {}}
        try:
            rr = self._resolve_token(token, prefer)
            if rr and rr.get("url"):
                res = {"parse": 0, "playUrl": "", "url": rr["url"],
                       "header": self._media_header()}
                self._cp(ck, 300, res)
            else:
                print("[zhaoju] resolve empty for token", token[:24])
        except Exception as e:
            print("[zhaoju] playerContent error:", str(e)[:120])
        finally:
            Spider._zplaylocks.pop(ck, None)
            try:
                ev.set()
            except Exception:
                pass
        return res

    # ─────────────── 本地代理（本脚本不用，保留接口） ───────────────

    def localProxy(self, param):
        return None
