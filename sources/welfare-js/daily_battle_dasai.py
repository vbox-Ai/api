# -*- coding: utf-8 -*-
"""每日大赛（www.mrds66.com）— vbox 福利区 Python 蜘蛛

站点：Typecho + Mirages 主题，纯 HTML，无签名无 token。
  列表  /category/{key}/[page]/   首页 /
  详情  /archives/{id}/
  搜索  /search/{kw}/[page]/
要点：
  1) 封面图在 pic.utukdp.cn，AES-128-CBC 加密（key 与每日大乱斗同款），必须解密后经 localProxy 输出。
  2) 视频在详情页 .dplayer 的 data-config JSON 里：video.url 为 m3u8（带 auth_key 签名，会过期，
     每次播放走 playerContent 现取的地址）。
  3) 该 CDN 的 HTTP/2 响应会被截断（curl 报 INTERNAL_ERROR），requests（HTTP/1.1）+ Connection: close 正常，
     所以 m3u8 和切片统一走 localProxy 转发，并重写 #EXT-X-KEY 的 URI。
"""
import sys, re, json, hashlib, base64, html as html_lib
from collections import OrderedDict
from urllib.parse import quote, unquote

sys.path.append('..')
try:
    from base.spider import Spider as _B
except ImportError:
    class _B(object):
        def getCache(self, key):
            return None

        def setCache(self, key, value):
            return "fail"

        def delCache(self, key):
            return "fail"

try:
    import requests
except ImportError:
    requests = None

UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
      "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")
DEFAULT_HOST = "https://www.mrds66.com"

# 首页导航实测的 20 个分类（homeContent 零网络返回）
CATEGORIES = [
    ("mrds", "每日大赛"), ("ztds", "主题大赛"), ("rstt", "热搜吃瓜"), ("xazd", "校园学生"),
    ("blyp", "必撸大赛"), ("fctg", "反差泄密"), ("mhds", "网红黑料"), ("lqdp", "猎奇重口"),
    ("jdsj", "AV看片"), ("mxwh", "明星大赛"), ("smdh", "动漫之家"), ("dypd", "影视国漫"),
    ("mtds", "cos写真"), ("ysds", "声控ASMR"), ("czds", "寸止挑战"), ("hjds", "混剪PMV"),
    ("tgds", "原创投稿"), ("omjp", "欧美精品"), ("qwcs", "全网参赛"), ("aijc", "AI剧场"),
]

# ============================================================
# 纯 Python AES-128-CBC/ECB（封面图解密，与每日大乱斗同 key）
# ============================================================
_sbox = [
    99,124,119,123,242,107,111,197,48,1,103,43,254,215,171,118,202,130,201,125,250,89,71,240,173,212,162,175,156,164,114,192,
    183,253,147,38,54,63,247,204,52,165,229,241,113,216,49,21,4,199,35,195,24,150,5,154,7,18,128,226,235,39,178,117,
    9,131,44,26,27,110,90,160,82,59,214,179,41,227,47,132,83,209,0,237,32,252,177,91,106,203,190,57,74,76,88,207,
    208,239,170,251,67,77,51,133,69,249,2,127,80,60,159,168,81,163,64,143,146,157,56,245,188,182,218,33,16,255,243,210,
    205,12,19,236,95,151,68,23,196,167,126,61,100,93,25,115,96,129,79,220,34,42,144,136,70,238,184,20,222,94,11,219,
    224,50,58,10,73,6,36,92,194,211,172,98,145,149,228,121,231,200,55,109,141,213,78,169,108,86,244,234,101,122,174,8,
    186,120,37,46,28,166,180,198,232,221,116,31,75,189,139,138,112,62,181,102,72,3,246,14,97,53,87,185,134,193,29,158,
    225,248,152,17,105,217,142,148,155,30,135,233,206,85,40,223,140,161,137,13,191,230,66,104,65,153,45,15,176,84,187,22]
_inv_sbox = [
    82,9,106,213,48,54,165,56,191,64,163,158,129,243,215,251,124,227,57,130,155,47,255,135,52,142,67,68,196,222,233,203,
    84,123,148,50,166,194,35,61,238,76,149,11,66,250,195,78,8,46,161,102,40,217,36,178,118,91,162,73,109,139,209,37,
    114,248,246,100,134,104,152,22,212,164,92,204,93,101,182,146,108,112,72,80,253,237,185,218,94,21,70,87,167,141,157,132,
    144,216,171,0,140,188,211,10,247,228,88,5,184,179,69,6,208,44,30,143,202,63,15,2,193,175,189,3,1,19,138,107,
    58,145,17,65,79,103,220,234,151,242,207,206,240,180,230,115,150,172,116,34,231,173,53,133,226,249,55,232,28,117,223,110,
    71,241,26,113,29,41,197,137,111,183,98,14,170,24,190,27,252,86,62,75,198,210,121,32,154,219,192,254,120,205,90,244,
    31,221,168,51,136,7,199,49,177,18,16,89,39,128,236,95,96,81,127,169,25,181,74,13,45,229,122,159,147,201,156,239,
    160,224,59,77,174,42,245,176,200,235,187,60,131,83,153,97,23,43,4,126,186,119,214,38,225,105,20,99,85,33,12,125]
_rcon = [0,1,2,4,8,16,32,64,128,27,54,108,212,137,51]

def _gmul(a, b):
    p = 0
    for _ in range(8):
        if b & 1: p ^= a
        hi = a & 0x80; a = ((a << 1) & 0xff) ^ (0x1b if hi else 0); b //= 2
    return p

def _subw(w): return [_sbox[x] for x in w]
def _rotw(w): return w[1:] + w[:1]

def _expand_key(k):
    Nk = len(k) // 4; Nr = Nk + 6
    w = [list(k[i:i+4]) for i in range(0, len(k), 4)]
    for i in range(Nk, 4 * (Nr + 1)):
        t = w[i - 1][:]
        if i % Nk == 0:
            t = _subw(_rotw(t)); t[0] ^= _rcon[i // Nk]
        elif Nk > 6 and i % Nk == 4:
            t = _subw(t)
        w.append([w[i - Nk][j] ^ t[j] for j in range(4)])
    return [sum(w[4*r:4*r+4], []) for r in range(Nr + 1)], Nr

def _add_round_key(s, rk):
    for c in range(4):
        for r in range(4): s[r][c] ^= rk[4 * c + r]

def _inv_shift_rows(s):
    s[1] = s[1][-1:] + s[1][:-1]; s[2] = s[2][-2:] + s[2][:-2]; s[3] = s[3][-3:] + s[3][:-3]

def _inv_sub_bytes(s):
    for r in range(4):
        for c in range(4): s[r][c] = _inv_sbox[s[r][c]]

def _inv_mix_columns(s):
    for c in range(4):
        a = [s[r][c] for r in range(4)]
        s[0][c] = _gmul(a[0], 14) ^ _gmul(a[1], 11) ^ _gmul(a[2], 13) ^ _gmul(a[3], 9)
        s[1][c] = _gmul(a[0], 9) ^ _gmul(a[1], 14) ^ _gmul(a[2], 11) ^ _gmul(a[3], 13)
        s[2][c] = _gmul(a[0], 13) ^ _gmul(a[1], 9) ^ _gmul(a[2], 14) ^ _gmul(a[3], 11)
        s[3][c] = _gmul(a[0], 11) ^ _gmul(a[1], 13) ^ _gmul(a[2], 9) ^ _gmul(a[3], 14)

def _aes_block_decrypt(block, key):
    rks, Nr = _expand_key(key)
    s = [[block[4 * c + r] for c in range(4)] for r in range(4)]
    _add_round_key(s, rks[Nr])
    for rnd in range(Nr - 1, 0, -1):
        _inv_shift_rows(s); _inv_sub_bytes(s); _add_round_key(s, rks[rnd]); _inv_mix_columns(s)
    _inv_shift_rows(s); _inv_sub_bytes(s); _add_round_key(s, rks[0])
    return bytes(s[r][c] for c in range(4) for r in range(4))

def _aes_ecb_decrypt_block(ct_block, key):
    """AES-128-ECB 单块解密"""
    return _aes_block_decrypt(ct_block, key)

def _aes_cbc_decrypt(ct, key, iv):
    """AES-128-CBC 解密 + PKCS7 unpad"""
    out = b''; prev = iv
    for i in range(0, len(ct), 16):
        block = ct[i:i+16]
        if len(block) < 16:
            break
        dec = _aes_block_decrypt(block, key)
        out += bytes(a ^ b for a, b in zip(dec, prev))
        prev = block
    # PKCS7 unpad
    if out:
        pad = out[-1]
        if 1 <= pad <= 16 and out.endswith(bytes([pad]) * pad):
            out = out[:-pad]
    return out

def _aes_ecb_decrypt(ct, key):
    """AES-128-ECB 解密 + PKCS7 unpad"""
    out = b''
    for i in range(0, len(ct), 16):
        block = ct[i:i+16]
        if len(block) < 16:
            break
        out += _aes_ecb_decrypt_block(block, key)
    if out:
        pad = out[-1]
        if 1 <= pad <= 16 and out.endswith(bytes([pad]) * pad):
            out = out[:-pad]
    return out


_IMG_KEYS = [
    (b'f5d965df75336270', b'97b60394abc2fbe1'),
    (b'75336270f5d965df', b'abc2fbe197b60394'),
]


def _aes_decrypt_image(data):
    if len(data) < 16:
        return data
    for k, v in _IMG_KEYS:
        try:
            dec = _aes_cbc_decrypt(data, k, v)
            if dec.startswith(b'\xff\xd8') or dec.startswith(b'\x89PNG'):
                return dec
        except Exception:
            pass
        try:
            dec = _aes_ecb_decrypt(data, k)
            if dec.startswith(b'\xff\xd8'):
                return dec
        except Exception:
            pass
    return data


class _LRUCache(object):
    def __init__(self, maxsize=200):
        self._maxsize = maxsize
        self._od = OrderedDict()

    def get(self, key, default=None):
        if key not in self._od:
            return default
        self._od.move_to_end(key)
        return self._od[key]

    def __setitem__(self, key, value):
        if key in self._od:
            self._od.move_to_end(key)
        self._od[key] = value
        if len(self._od) > self._maxsize:
            self._od.popitem(last=False)

    def clear(self):
        self._od.clear()


RE_ART = re.compile(r'<article\b[\s\S]*?</article>', re.I)


class Spider(_B):
    NAME = "每日大赛"

    def __init__(self):
        try:
            super(Spider, self).__init__()
        except Exception:
            pass
        self.host = DEFAULT_HOST
        self.headers = {}
        self._sess = None
        self._img_cache = _LRUCache(200)

    def getName(self):
        return self.NAME

    def getDependence(self):
        return []

    def isVideoFormat(self, url):
        low = (url or "").lower()
        return any(k in low for k in (".m3u8", ".mp4", ".flv", ".ts"))

    def manualVideoCheck(self):
        return False

    def destroy(self):
        self._img_cache.clear()

    def init(self, extend=""):
        self._img_cache = _LRUCache(200)
        self.headers = {
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Connection": "close",
        }
        self.host = DEFAULT_HOST
        # 客户端注入的域名（defaultHosts）优先，但必须是 http(s)
        try:
            hs = getattr(self, "_vbox_effective_hosts", None)
            if isinstance(hs, (list, tuple)) and hs and str(hs[0]).startswith("http"):
                self.host = str(hs[0]).rstrip("/")
        except Exception:
            pass
        try:
            self._sess = requests.Session()
            self._sess.headers.update(self.headers)
        except Exception:
            self._sess = None
        print("[DASAI] host=%s" % self.host)

    # ---------------- HTTP ----------------
    def _get(self, url, timeout=8):
        if not url.startswith("http"):
            url = self.host + (url if url.startswith("/") else "/" + url)
        try:
            if self._sess is not None:
                return self._sess.get(url, timeout=timeout)
            return requests.get(url, headers=self.headers, timeout=timeout)
        except Exception as e:
            print("[DASAI] GET 失败 %s: %s" % (url[:80], e))
            return None

    def _fetch(self, url, timeout=8):
        r = self._get(url, timeout)
        if r is not None and r.status_code == 200 and len(r.content or b"") > 500:
            return r
        # 回退默认域名
        if self.host != DEFAULT_HOST and url.startswith(self.host):
            alt = DEFAULT_HOST + url[len(self.host):]
            r2 = self._get(alt, timeout)
            if r2 is not None and r2.status_code == 200 and len(r2.content or b"") > 500:
                self.host = DEFAULT_HOST
                return r2
        return None

    # ---------------- 工具 ----------------
    def _e64(self, text):
        return base64.b64encode(str(text).encode("utf-8")).decode()

    def _d64(self, text):
        return base64.b64decode(str(text).encode("utf-8")).decode("utf-8", "replace")

    def _build_proxy_url(self, ptype, url):
        try:
            if hasattr(self, "getProxyUrl"):
                base = self.getProxyUrl()
                if "?" not in base:
                    base += "?do=py"
                if ptype == "cache":
                    return base + "&type=cache&key=" + quote(url, safe="")
                return base + "&type=" + ptype + "&url=" + quote(self._e64(url), safe="")
        except Exception:
            pass
        return url

    def _img_proxy(self, url):
        url = (url or "").strip()
        if not url:
            return ""
        if url.startswith("//"):
            url = "https:" + url
        if not url.startswith("http"):
            url = self.host + (url if url.startswith("/") else "/" + url)
        return self._build_proxy_url("img", url)

    @staticmethod
    def _clean(s):
        s = re.sub(r"<[^>]+>", "", s or "")
        return html_lib.unescape(s).strip()

    # ---------------- 列表 ----------------
    def _parse_list(self, html):
        out = []
        seen = set()
        for block in RE_ART.findall(html or ""):
            m = re.search(r"/archives/(\d+)/", block)
            if not m:
                continue
            vid = m.group(1)
            if vid in seen:
                continue
            seen.add(vid)
            tm = re.search(r'<h2[^>]*post-card-title[^>]*>([\s\S]*?)</h2>', block)
            title = self._clean(tm.group(1)) if tm else ""
            if not title:
                tm = re.search(r"<h1[^>]*>([\s\S]*?)</h1>", block)
                title = self._clean(tm.group(1)) if tm else ""
            if not title:
                continue
            pm = (re.search(r'z-bg-loader-url="([^"]+)"', block)
                  or re.search(r'itemprop="image"[^>]*content="([^"]+)"', block)
                  or re.search(r'content="([^"]+)"[^>]*itemprop="image"', block))
            pic = self._img_proxy(pm.group(1)) if pm else ""
            dm = re.search(r'itemprop="date(?:Modified|Published)"[^>]*content="([^"]+)"', block)
            remarks = dm.group(1)[5:10] if dm else ""
            out.append({
                "vod_id": vid,
                "vod_name": title,
                "vod_pic": pic,
                "vod_remarks": remarks,
                "style": {"type": "rect", "ratio": 0.75},
            })
        return out

    @staticmethod
    def _pagecount(html, page):
        m = re.search(r'class="page-navigator"[\s\S]{0,4000}?</ul>', html or "")
        if not m:
            return page
        nums = [int(x) for x in re.findall(r">(\d+)</a>", m.group(0))]
        return max(nums) if nums else page

    # ---------------- 详情 ----------------
    def _detail(self, vid):
        r = self._fetch("/archives/%s/" % vid)
        if not r:
            return {}
        html = r.text
        tm = re.search(r"<h1[^>]*>([\s\S]*?)</h1>", html)
        title = self._clean(tm.group(1)) if tm else ""
        pm = (re.search(r'<meta[^>]*itemprop="image"[^>]*content="([^"]+)"', html)
              or re.search(r'<meta[^>]*content="([^"]+)"[^>]*itemprop="image"', html))
        pic = self._img_proxy(pm.group(1)) if pm else ""

        eps = []
        used = set()
        for m in re.finditer(r"data-config='([^']+)'", html):
            try:
                cfg = json.loads(html_lib.unescape(m.group(1)))
            except Exception:
                continue
            vurl = str(((cfg.get("video") or {}).get("url") or "")).strip()
            if not vurl or not vurl.startswith("http"):
                continue
            if vurl in used:
                continue
            used.add(vurl)
            back = html[max(0, m.start() - 600):m.start()]
            nm = re.findall(r'data-video_title="([^"]*)"', back)
            name = html_lib.unescape(nm[-1]).strip() if nm else ""
            if len(name) > 40:
                name = name[:40]
            eps.append((name or ("第%d弹" % (len(eps) + 1)), vurl))

        tags = [self._clean(t) for t in re.findall(r'rel="tag"[^>]*>([^<]+)<', html)]
        tags = [t for t in tags if t]
        desc = " / ".join(tags)
        return {
            "vod_id": str(vid),
            "vod_name": title or ("每日大赛 #%s" % vid),
            "vod_pic": pic,
            "vod_content": desc,
            "vod_play_url": "#".join("%s$%s" % (n, u) for n, u in eps),
        }

    # ---------------- TVBox 接口 ----------------
    def homeContent(self, filter=False):
        return {"class": [{"type_id": k, "type_name": n} for k, n in CATEGORIES], "list": []}

    def homeVideoContent(self):
        try:
            r = self._fetch(self.host + "/")
            if not r:
                return {"list": []}
            return {"list": self._parse_list(r.text)}
        except Exception as e:
            print("[DASAI] homeVideoContent 异常: %s" % e)
            return {"list": []}

    def categoryContent(self, tid, pg=1, filter=False, extend=None):
        try:
            page = int(pg or 1)
        except Exception:
            page = 1
        tid = str(tid or "").strip()
        if tid.startswith("http"):
            base = tid.rstrip("/")
        elif tid.startswith("/"):
            base = (self.host + tid).rstrip("/")
        else:
            base = self.host + "/category/%s" % tid
        url = base + "/" if page == 1 else base + "/%d/" % page
        try:
            r = self._fetch(url)
            if not r:
                return {"list": [], "page": page, "pagecount": page, "limit": 0, "total": 0}
            html = r.text
            items = self._parse_list(html)
            return {"list": items, "page": page, "pagecount": self._pagecount(html, page),
                    "limit": len(items), "total": 999999}
        except Exception as e:
            print("[DASAI] categoryContent 异常: %s" % e)
            return {"list": [], "page": page, "pagecount": page, "limit": 0, "total": 0}

    def detailContent(self, ids):
        vid = ""
        try:
            vid = str(ids[0]) if ids else ""
        except Exception:
            vid = str(ids or "")
        vid = re.sub(r"[^0-9]", "", vid)
        if not vid:
            return {"list": []}
        try:
            d = self._detail(vid)
        except Exception as e:
            print("[DASAI] detailContent 异常: %s" % e)
            d = {}
        if not d:
            return {"list": []}
        return {"list": [{
            "vod_id": vid,
            "vod_name": d.get("vod_name") or vid,
            "vod_pic": d.get("vod_pic", ""),
            "vod_content": d.get("vod_content", ""),
            "vod_play_from": self.NAME,
            "vod_play_url": d.get("vod_play_url", ""),
        }]}

    def playerContent(self, flag, id, vipFlags=None):
        url = (id or "").strip()
        if not url:
            return {"parse": 0, "url": ""}
        if ".m3u8" in url.lower():
            return {
                "parse": 0,
                "url": self._build_proxy_url("m3u8", url),
                "header": {"User-Agent": UA, "Referer": self.host + "/"},
            }
        return {
            "parse": 0,
            "url": url,
            "header": {"User-Agent": UA, "Referer": self.host + "/"},
        }

    def searchContent(self, key, quick=False, pg="1"):
        try:
            page = int(pg or 1)
        except Exception:
            page = 1
        kw = quote(str(key or "").strip(), safe="")
        url = self.host + "/search/%s/" % kw if page == 1 else self.host + "/search/%s/%d/" % (kw, page)
        try:
            r = self._fetch(url)
            if not r:
                return {"list": [], "page": page, "pagecount": page}
            html = r.text
            return {"list": self._parse_list(html), "page": page,
                    "pagecount": self._pagecount(html, page)}
        except Exception as e:
            print("[DASAI] searchContent 异常: %s" % e)
            return {"list": [], "page": page, "pagecount": page}

    # ---------------- localProxy ----------------
    def _parse_proxy_params(self, param):
        if isinstance(param, dict):
            return param
        if isinstance(param, str):
            try:
                d = json.loads(param)
                if isinstance(d, dict):
                    return d
            except Exception:
                pass
            result = {}
            qs = param.split("?", 1)[1] if "?" in param else param
            for pair in qs.split("&"):
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    result[k] = unquote(v)
            return result
        return {}

    def localProxy(self, param):
        try:
            p = self._parse_proxy_params(param)
            type_ = p.get("type", "")
            raw = p.get("url", "")
            if type_ == "cache":
                c = self._img_cache.get(p.get("key", ""))
                if c:
                    return [200, "image/jpeg", c]
                return [404, "text/plain", b""]
            real = self._d64(raw) if raw and not raw.startswith("http") else raw
            if not real or not real.startswith("http"):
                return [404, "text/plain", b""]
            if type_ == "img":
                r = self._get(real, 12)
                if r is None or r.status_code != 200:
                    return [404, "text/plain", b""]
                data = _aes_decrypt_image(r.content)
                try:
                    self._img_cache[hashlib.md5(data).hexdigest()] = data
                except Exception:
                    pass
                return [200, "image/jpeg", data]
            if type_ == "m3u8":
                return self._proxy_m3u8(real)
            if type_ == "ts":
                r = self._get(real, 15)
                if r is None or r.status_code != 200:
                    return [404, "text/plain", b""]
                return [200, "video/mp2t", r.content]
            if type_ == "key":
                r = self._get(real, 10)
                if r is None or r.status_code != 200:
                    return [404, "text/plain", b""]
                return [200, "application/octet-stream", r.content]
            return [404, "text/plain", b""]
        except Exception as e:
            print("[DASAI] localProxy 异常: %s" % e)
            return [404, "text/plain", b""]

    def _proxy_m3u8(self, url):
        try:
            r = self._get(url, 12)
            if r is None or r.status_code != 200:
                return [404, "text/plain", b""]
            text = r.text
            base = url.rsplit("/", 1)[0] + "/"
            out = []
            for line in text.split("\n"):
                s = line.strip()
                if not s:
                    continue
                if s.startswith("#EXT-X-KEY"):
                    def _rep(m):
                        u = m.group(1)
                        if not u.startswith("http"):
                            u = base + u.lstrip("/")
                        return 'URI="%s"' % self._build_proxy_url("key", u)
                    s = re.sub(r'URI="([^"]+)"', _rep, s)
                    out.append(s)
                elif s.startswith("#"):
                    out.append(s)
                else:
                    if not s.startswith("http"):
                        s = base + s.lstrip("/")
                    out.append(self._build_proxy_url("ts", s))
            content = "\n".join(out) + "\n"
            return [200, "application/vnd.apple.mpegurl", content.encode("utf-8")]
        except Exception as e:
            print("[DASAI] _proxy_m3u8 异常: %s" % e)
            return [404, "text/plain", b""]
