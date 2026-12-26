"""Entity names in the user's language.

The miot-spec site publishes per-instance translations as ``{lang: {tag: text}}`` where a tag
names one spec element: ``service:002``, ``service:002:property:001``, ``service:002:action:001``,
``service:002:event:001`` or ``service:002:property:001:valuelist:000`` (value-list *position*).
:func:`pick_language` turns that into short keys for one language, :func:`localize` rewrites the
English names produced by the entity rules. Entity keys (and so unique ids) never change.

Only names are translated. Value-list descriptions inside the spec stay English, because the
entity rules read them (cover status words, alarm modes); translated value labels are attached
as ``options["value_labels"]`` for display only.
"""
from __future__ import annotations

import copy
import re
import sys
from collections.abc import Iterable, Mapping
from functools import lru_cache
from typing import Any

from unihome.core.native import NativeKernelUnavailableError, get_native_core
from unihome.core.spec import DeviceSpec

try:
    _nc_i18n = get_native_core()
    _NATIVE_SHORTEN_I18N_TAG = getattr(_nc_i18n, "shorten_i18n_tag_py", None)
    _NATIVE_CLEAN_I18N_LABEL = getattr(_nc_i18n, "clean_i18n_label_py", None)
except NativeKernelUnavailableError:
    _NATIVE_SHORTEN_I18N_TAG = None
    _NATIVE_CLEAN_I18N_LABEL = None

# HA language code -> keys the miot-spec site uses, best first
_SPECIAL: dict[str, tuple[str, ...]] = {
    "zh-hans": ("zh_cn",),
    "zh": ("zh_cn",),
    "zh-cn": ("zh_cn",),
    "zh-hant": ("zh_hk", "zh_tw"),
    "zh-tw": ("zh_tw", "zh_hk"),
    "zh-hk": ("zh_hk", "zh_tw"),
    "pt-br": ("pt_br", "pt"),
}

# Standard MIoT Chinese fallbacks used when a spec's /i18n document omits standard elements.
_ZH_CN_CACHE: tuple[dict[str, str], dict[str, str]] | None = None
_ZH_HANT_CACHE: tuple[dict[str, str], dict[str, str]] | None = None
_MODE_SEP_RE = re.compile(r"[-_\s]+")

_LIGHT_MODE_ZH_CN: dict[str, str] = {
    "reading": "阅读",
    "lighting": "照明",
    "wake up": "唤醒",
    "wakeup": "唤醒",
    "sleep aid": "助眠",
    "sleepaid": "助眠",
    "sleep": "助眠",
    "night light": "夜灯",
    "nightlight": "夜灯",
    "night": "夜灯",
    "tv": "观影",
    "computer": "电脑",
    "warmth": "温暖",
    "warm": "温暖",
    "hospitality": "会客",
    "guest": "会客",
    "entertainment": "娱乐",
    "day": "日光",
    "daylight": "日光",
    "moon": "月光",
    "moonlight": "月光",
    "candle": "烛光",
    "candlelight": "烛光",
    "sunlight": "阳光",
    "sun": "阳光",
    "relax": "休闲",
    "leisure": "休闲",
    "study": "学习",
    "normal": "普通",
    "default": "普通",
    "flash": "闪烁",
    "color": "彩光",
    "colour": "彩光",
    "colorful": "炫彩",
    "rainbow": "炫彩",
    "movie": "电影",
    "party": "派对",
    "romance": "浪漫",
    "romantic": "浪漫",
    "office": "办公",
    "work": "办公",
    "bedtime": "睡前",
    "bright": "明亮",
    "soft": "柔和",
    "auto": "自动",
    "none": "无",
    "music": "音乐",
    "gaming": "游戏",
    "game": "游戏",
    "dining": "用餐",
    "home": "回家",
    "away": "离家",
    "sunrise": "日出",
    "sunset": "日落",
    "focus": "专注",
    "temperature": "色温",
    "color temp": "色温",
    "color temperature": "色温",
    "breathing": "呼吸",
    "breath": "呼吸",
    "diy": "自定义",
    "custom": "自定义",
    "scene": "场景",
    "favorite": "收藏",
    "favourite": "收藏",
    "morning": "晨间",
    "evening": "晚间",
}

_LIGHT_MODE_ZH_HANT: dict[str, str] = {
    **_LIGHT_MODE_ZH_CN,
    "reading": "閱讀",
    "wake up": "喚醒",
    "wakeup": "喚醒",
    "night light": "夜燈",
    "nightlight": "夜燈",
    "night": "夜燈",
    "tv": "觀影",
    "computer": "電腦",
    "warmth": "溫暖",
    "warm": "溫暖",
    "hospitality": "會客",
    "guest": "會客",
    "entertainment": "娛樂",
    "candle": "燭光",
    "candlelight": "燭光",
    "sunlight": "陽光",
    "sun": "陽光",
    "relax": "休閒",
    "leisure": "休閒",
    "study": "學習",
    "flash": "閃爍",
    "movie": "電影",
    "party": "派對",
    "office": "辦公",
    "work": "辦公",
    "auto": "自動",
    "none": "無",
    "music": "音樂",
    "gaming": "遊戲",
    "game": "遊戲",
    "away": "離家",
    "focus": "專注",
    "temperature": "色溫",
    "color temp": "色溫",
    "color temperature": "色溫",
    "diy": "自訂",
    "custom": "自訂",
    "scene": "場景",
    "morning": "晨間",
    "evening": "晚間",
}


def _build_zh_cn_tables() -> tuple[dict[str, str], dict[str, str]]:
    services: dict[str, str] = {
        "light": "灯",
        "night-light": "夜灯",
        "indicator-light": "指示灯",
        "switch": "开关",
        "outlet": "插座",
        "switch-sensor": "开关传感器",
        "temperature-humidity-sensor": "温湿度传感器",
        "environment": "环境",
        "motion-sensor": "人体传感器",
        "occupancy-sensor": "人体存在传感器",
        "illumination-sensor": "光照度传感器",
        "magnet-sensor": "门窗传感器",
        "submersion-sensor": "水浸传感器",
        "smoke-sensor": "烟雾传感器",
        "battery": "电池",
        "lock": "门锁",
        "door": "门",
        "ceiling-fan": "吊扇",
        "fan": "风扇",
        "air-conditioner": "空调",
        "air-purifier": "空气净化器",
        "humidifier": "加湿器",
        "dehumidifier": "除湿机",
        "curtain": "窗帘",
        "vacuum": "扫地机器人",
        "water-heater": "热水器",
        "dishwasher": "洗碗机",
        "washer": "洗衣机",
        "dryer": "烘干机",
        "oven": "烤箱",
        "refrigerator": "冰箱",
        "coffee-maker": "咖啡机",
        "cooker": "电饭煲",
        "water-purifier": "净水器",
        "fishbowl": "鱼缸",
        "air-fryer": "空气炸锅",
        "physical-controls-locked": "童锁",
        "alarm": "提示音",
        "speaker": "音箱",
    }
    elements: dict[str, str] = {
        "on": "开关",
        "switch-status": "开关",
        "temperature": "温度",
        "relative-humidity": "相对湿度",
        "humidity": "湿度",
        "battery-level": "电量",
        "ble-battery-level": "电量",
        "low-battery": "低电量",
        "illumination": "光照度",
        "illuminance": "光照度",
        "no-motion-duration": "无人移动时长",
        "motion-detected": "检测到移动",
        "motion-state": "移动状态",
        "occupancy-status": "有人无人",
        "no-one-duration": "无人持续时长",
        "has-someone-duration": "有人持续时长",
        "click": "单击",
        "double-click": "双击",
        "long-press": "长按",
        "fan-level": "风速档位",
        "horizontal-swing": "左右摆风",
        "vertical-swing": "上下摆风",
        "brightness": "亮度",
        "color-temperature": "色温",
        "color": "颜色",
        "mode": "模式",
        "lock-opened": "门锁打开",
        "lock-locked": "门锁上锁",
        "back-locking": "反锁",
        "door-knocked": "门被敲响",
        "exception-occurred": "异常事件",
        "contact-state": "开关状态",
        "submersion-state": "浸水状态",
        "smoke-status": "烟雾状态",
        "electric-power": "电功率",
        "power-consumption": "耗电量",
        "fault": "故障",
        "status": "状态",
        "physical-controls-locked": "童锁",
        "child-lock": "童锁",
        "left-time": "剩余时间",
        "progress": "进度",
        "door-state": "门状态",
        "silence": "静音",
        "target-temperature": "目标温度",
        "target-humidity": "目标湿度",
        "intensiv-zone": "强化洗",
        "extra-dry": "超干烘干",
        "hygiene-plus": "高温除菌",
        "start-in-relative": "预约延时",
        "program-finish-time": "预计完成时间",
        "remote-control-active": "远程控制已激活",
        "remote-start-allowed": "允许远程启动",
        "active-program": "当前运行程序",
        "connectivity": "在线状态",
    }
    return services, elements


def _build_zh_hant_tables() -> tuple[dict[str, str], dict[str, str]]:
    services, elements = _build_zh_cn_tables()
    services.update({
        "light": "燈",
        "night-light": "夜燈",
        "indicator-light": "指示燈",
        "switch": "開關",
        "switch-sensor": "開關感應器",
        "temperature-humidity-sensor": "溫濕度感應器",
        "environment": "環境",
        "motion-sensor": "人體感應器",
        "occupancy-sensor": "人體存在感應器",
        "illumination-sensor": "光照度感應器",
        "magnet-sensor": "門窗感應器",
        "submersion-sensor": "水浸感應器",
        "smoke-sensor": "煙霧感應器",
        "battery": "電池",
        "lock": "門鎖",
        "door": "門",
        "fan": "風扇",
        "air-conditioner": "空調",
        "air-purifier": "空氣清淨機",
        "humidifier": "加濕器",
        "dehumidifier": "除濕機",
        "curtain": "窗簾",
        "vacuum": "掃地機器人",
        "water-heater": "熱水器",
        "dishwasher": "洗碗機",
        "washer": "洗衣機",
        "dryer": "烘乾機",
        "oven": "烤箱",
        "refrigerator": "冰箱",
        "coffee-maker": "咖啡機",
        "cooker": "電鍋",
        "water-purifier": "淨水器",
        "fishbowl": "魚缸",
        "air-fryer": "氣炸鍋",
        "physical-controls-locked": "童鎖",
    })
    elements.update({
        "on": "開關",
        "switch-status": "開關",
        "temperature": "溫度",
        "relative-humidity": "相對濕度",
        "humidity": "濕度",
        "battery-level": "電量",
        "ble-battery-level": "電量",
        "low-battery": "低電量",
        "no-motion-duration": "無人移動時長",
        "motion-detected": "偵測到移動",
        "motion-state": "移動狀態",
        "no-one-duration": "無人持續時長",
        "has-someone-duration": "有人持續時長",
        "click": "單擊",
        "double-click": "雙擊",
        "long-press": "長按",
        "fan-level": "風速檔位",
        "horizontal-swing": "左右擺風",
        "vertical-swing": "上下擺風",
        "color-temperature": "色溫",
        "color": "顏色",
        "mode": "模式",
        "lock-opened": "門鎖打開",
        "lock-locked": "門鎖上鎖",
        "back-locking": "反鎖",
        "door-knocked": "門被敲響",
        "exception-occurred": "異常事件",
        "contact-state": "開關狀態",
        "submersion-state": "浸水狀態",
        "smoke-status": "煙霧狀態",
        "electric-power": "電功率",
        "power-consumption": "耗電量",
        "physical-controls-locked": "童鎖",
        "child-lock": "童鎖",
        "left-time": "剩餘時間",
        "progress": "進度",
        "door-state": "門狀態",
        "silence": "靜音",
        "target-temperature": "目標溫度",
        "target-humidity": "目標濕度",
        "intensiv-zone": "強化洗",
        "extra-dry": "超乾烘乾",
        "hygiene-plus": "高溫除菌",
        "start-in-relative": "預約延時",
        "program-finish-time": "預計完成時間",
        "remote-control-active": "遠端控制已啟用",
        "remote-start-allowed": "允許遠端啟動",
        "active-program": "目前執行程序",
        "connectivity": "連線狀態",
    })
    return services, elements

_ZH_TRAILING_NOTE_RE = re.compile(r"[，,]\s*(?:单位|單位|即|上报|上報|格式|范围|範圍|注[:：]|例如).*$")
_ZH_PAREN_RE = re.compile(r"\s*[（(]([^（）()]+)[）)]")
_ZH_NOTE_DELIMS = (":", "：", ";", "；", ",", "，")
_UNSET = object()


@lru_cache(maxsize=32)
def site_keys(lang: str) -> tuple[str, ...]:
    low = lang.strip().lower()
    if low in _SPECIAL:
        return _SPECIAL[low]
    base = low.split("-")[0]
    out = [low.replace("-", "_"), low, base]
    return tuple(dict.fromkeys(out))


@lru_cache(maxsize=1024)
def _short(tag: str) -> str | None:
    if not tag.startswith("service:"):
        return None
    if _NATIVE_SHORTEN_I18N_TAG is not None:
        res = _NATIVE_SHORTEN_I18N_TAG(tag)
        return sys.intern(res) if res is not None else None
    parts = tag.split(":")
    try:
        nums = [int(x) for x in parts[1::2]]
    except ValueError:
        return None
    kinds = parts[0::2]
    if not nums:
        return None
    if len(parts) == 2:
        return sys.intern(f"s:{nums[0]}")
    if len(parts) == 4:
        letter = {"property": "p", "action": "a", "event": "e"}.get(kinds[1])
        return sys.intern(f"{letter}:{nums[0]}:{nums[1]}") if letter else None
    if len(parts) == 6 and kinds[1] == "property" and kinds[2] == "valuelist":
        return sys.intern(f"v:{nums[0]}:{nums[1]}:{nums[2]}")
    return None


def pick_language(raw: Mapping[str, Mapping[str, str]] | None, lang: str) -> dict[str, str]:
    """``{lang: {tag: text}}`` -> ``{short key: text}`` for ``lang`` (empty when absent)."""
    if not raw or not isinstance(raw, Mapping):
        return {}
    keys = site_keys(str(lang))
    body: Mapping[str, str] | None = None
    for k in keys:
        cand = raw.get(k)
        if cand and isinstance(cand, Mapping):
            body = cand
            break
    if body is None:
        lower = {str(k).lower(): v for k, v in raw.items()}
        for k in keys:
            cand = lower.get(k)
            if cand and isinstance(cand, Mapping):
                body = cand
                break
    if not body:
        return {}
    out: dict[str, str] = {}
    for tag, text in body.items():
        if not isinstance(text, str):
            continue
        stripped = text.strip()
        if not stripped:
            continue
        key = _short(tag if type(tag) is str else str(tag))
        if key:
            out[key] = stripped
    return out


def _cjk(text: str) -> bool:
    return any("\u3000" <= ch <= "\u9fff" or "\uac00" <= ch <= "\ud7af" for ch in text)


@lru_cache(maxsize=512)
def _elements(key: str) -> tuple[int | None, str | None]:
    """(siid, short key of the element) from an entity key built by the core rules."""
    parts = key.split("_")
    nums: list[int] = []
    for p in reversed(parts):
        if p.isascii() and p.isdigit():
            nums.append(int(p))
        else:
            break
    if not nums:
        return None, None
    nums.reverse()
    kind = "_".join(parts[: len(parts) - len(nums)])
    if len(nums) == 1:
        return nums[0], None
    if len(nums) == 2:
        letter = {"button": "a", "notify": "a", "event": "e"}.get(kind, "p")
        return nums[0], f"{letter}:{nums[0]}:{nums[1]}"
    return None, None


def _drop_noisy_paren(m: re.Match[str]) -> str:
    inner = m.group(1).strip()
    if len(inner) >= 10 or any(d in inner for d in _ZH_NOTE_DELIMS):
        return ""
    return m.group(0)


def _clean_label(text: str | None) -> str | None:
    if not text:
        return text
    s = text.strip()
    if not s or s.isascii():
        return s
    if _NATIVE_CLEAN_I18N_LABEL is not None:
        return _NATIVE_CLEAN_I18N_LABEL(s)
    if not _cjk(s):
        return s
    if "(" in s or "（" in s:
        cleaned = _ZH_PAREN_RE.sub(_drop_noisy_paren, s).strip()
        if cleaned:
            s = cleaned
    if "," in s or "，" in s:
        cleaned = _ZH_TRAILING_NOTE_RE.sub("", s).strip()
        if cleaned:
            s = cleaned
    return s


def _fallback_tables(lang: str) -> tuple[dict[str, str], dict[str, str]] | None:
    global _ZH_CN_CACHE, _ZH_HANT_CACHE
    if not lang:
        return None
    keys = site_keys(lang)
    if not keys:
        return None
    if keys[0] in ("zh_hk", "zh_tw"):
        if _ZH_HANT_CACHE is None:
            _ZH_HANT_CACHE = _build_zh_hant_tables()
        return _ZH_HANT_CACHE
    if keys[0] == "zh_cn" or keys[0].startswith("zh"):
        if _ZH_CN_CACHE is None:
            _ZH_CN_CACHE = _build_zh_cn_tables()
        return _ZH_CN_CACHE
    return None


def _fallback_mode_labels(lang: str) -> dict[str, str] | None:
    if not lang:
        return None
    keys = site_keys(lang)
    if not keys:
        return None
    if keys[0] in ("zh_hk", "zh_tw"):
        return _LIGHT_MODE_ZH_HANT
    if keys[0] == "zh_cn" or keys[0].startswith("zh"):
        return _LIGHT_MODE_ZH_CN
    return None


def _element_obj(spec: DeviceSpec, short: str) -> Any:
    kind, siid, iid = short.split(":")
    s, i = int(siid), int(iid)
    if kind == "p":
        return spec.prop(s, i)
    if kind == "a":
        return spec.action(s, i)
    return spec.event(s, i)


def _join_localized(tr_svc: str, el_tr: str) -> str:
    if tr_svc in el_tr:
        return el_tr
    if tr_svc.startswith(el_tr):
        return el_tr
    if _cjk(tr_svc) and _cjk(el_tr):
        return tr_svc + el_tr
    return f"{tr_svc} {el_tr}"


def localize(spec: DeviceSpec, descs: Iterable[Any], tr: Mapping[str, str],
             locked: Iterable[str] = (), *, lang: str = "") -> list[Any]:
    """Copies of ``descs`` with names in the translated language.

    The English spec text inside each generated name is swapped for its translation; a name that
    does not contain it (a hand written override, keys in ``locked``) is left as it is. Keys and
    roles are untouched, so unique ids stay the same in every language."""
    fb = _fallback_tables(lang)
    mode_fb = _fallback_mode_labels(lang)
    if not tr and fb is None and mode_fb is None:
        return list(descs)
    locked_set = set(locked)
    out = []
    last_siid: Any = _UNSET
    svc: Any = None
    en_svc = ""
    tr_svc: str | None = None
    for d in descs:
        if d.key in locked_set:
            out.append(d)
            continue
        siid, short = _elements(d.key)
        orig_name = d.name or ""
        name = orig_name
        if siid != last_siid:
            last_siid = siid
            svc = spec.service(siid) if siid is not None else None
            if svc is not None:
                en_svc = svc.description or svc.name
                raw_tr_svc = tr.get(f"s:{siid}")
                if not raw_tr_svc and fb is not None:
                    raw_tr_svc = fb[0].get(svc.name)
                tr_svc = _clean_label(raw_tr_svc)
            else:
                en_svc = ""
                tr_svc = None
        el = _element_obj(spec, short) if short else None
        en_el = (getattr(el, "description", "") or getattr(el, "name", "")) if el is not None else ""

        el_tr = tr.get(short) if short else None
        if not el_tr and fb is not None and el is not None:
            el_tr = fb[1].get(getattr(el, "name", ""))
        el_tr = _clean_label(el_tr)

        if svc is not None and short and en_svc and en_el and name == f"{en_svc} {en_el}":
            if tr_svc and el_tr:
                name = _join_localized(tr_svc, el_tr)
            else:
                name = f"{tr_svc or en_svc} {el_tr or en_el}"
        elif short and en_el and name == en_el:
            if el_tr:
                name = el_tr
        elif svc is not None and not short and en_svc and name == en_svc:
            if tr_svc:
                name = tr_svc
        else:
            # Handle composite names (e.g. numbered duplicate services "Switch 3 Temperature")
            # by matching service prefix from the left and element suffix from the right so a
            # short element name like "Temperature" never collides inside "Temperature Humidity Sensor".
            svc_matched = False
            if svc is not None and tr_svc and en_svc:
                if name == en_svc:
                    name = tr_svc
                    svc_matched = True
                elif name.startswith(en_svc + " "):
                    rest = name[len(en_svc) + 1:]
                    if el_tr and en_el and rest == en_el:
                        name = _join_localized(tr_svc, el_tr)
                        svc_matched = True
                        el_tr = None
                    else:
                        name = f"{tr_svc} {rest}"
                        svc_matched = True
            if short and el_tr and en_el:
                if name == en_el:
                    name = el_tr
                elif name.endswith(" " + en_el):
                    prefix = name[: -(len(en_el) + 1)]
                    if svc_matched and tr_svc and prefix == tr_svc:
                        name = _join_localized(tr_svc, el_tr)
                    elif _cjk(prefix) and _cjk(el_tr):
                        name = prefix + el_tr
                    else:
                        name = f"{prefix} {el_tr}"
        labels = _value_labels(spec, d, tr) if tr else {}
        role_labels = _role_value_labels(spec, d, tr, mode_fb)
        if name == orig_name and not labels and not role_labels:
            out.append(d)
            continue
        nd = copy.copy(d)
        nd.name = name
        if labels or role_labels:
            opts = {**(getattr(d, "options", None) or {})}
            if labels:
                opts["value_labels"] = labels
            if role_labels:
                opts["role_value_labels"] = role_labels
            nd.options = opts
        out.append(nd)
    return out


def _role_value_labels(
    spec: DeviceSpec,
    d: Any,
    tr: Mapping[str, str],
    mode_fb: Mapping[str, str] | None,
) -> dict[str, dict[Any, str]]:
    props = getattr(d, "props", None) or {}
    if not props:
        return {}
    plat = getattr(getattr(d, "platform", None), "value", getattr(d, "platform", ""))
    is_light = str(plat).lower() == "light"
    out: dict[str, dict[Any, str]] = {}
    for role, ref in props.items():
        if role == "value" or ref is None:
            continue
        p = spec.prop(int(ref.siid), int(ref.piid))
        if p is None or not p.value_list:
            continue
        rmap: dict[Any, str] = {}
        use_mode_fb = mode_fb is not None and is_light and role == "mode"
        for idx, item in enumerate(p.value_list):
            t = tr.get(f"v:{p.siid}:{p.piid}:{idx}") if tr else None
            if not t and use_mode_fb and mode_fb is not None:
                desc = getattr(item, "description", "") or ""
                norm = _MODE_SEP_RE.sub(" ", desc.strip().lower()).strip()
                t = mode_fb.get(norm)
            if t:
                rmap[item.value] = t
        if rmap:
            out[role] = rmap
    return out


def _value_labels(spec: DeviceSpec, d: Any, tr: Mapping[str, str]) -> dict[Any, str]:
    ref = (getattr(d, "props", None) or {}).get("value")
    if ref is None:
        return {}
    p = spec.prop(int(ref.siid), int(ref.piid))
    if p is None or not p.value_list:
        return {}
    out = {}
    for idx, item in enumerate(p.value_list):
        t = tr.get(f"v:{p.siid}:{p.piid}:{idx}")
        if t:
            out[item.value] = t
    return out


__all__ = ["localize", "pick_language", "site_keys"]
