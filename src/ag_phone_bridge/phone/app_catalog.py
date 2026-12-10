from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


@dataclass(frozen=True)
class AppSignature:
    app_id: str
    label: str
    group: str  # "app" | "system"
    priority: int = 50
    packages: Tuple[str, ...] = ()
    # Relative paths (case-insensitive match) under phone shared storage root
    shared_paths: Tuple[str, ...] = ()
    # Leaf folder names under Download/ Pictures/ DCIM/ Movies/ Documents/ root that identify this app
    folder_names: Tuple[str, ...] = ()
    extensions: Tuple[str, ...] = ()


@dataclass
class PhoneFilterChip:
    id: str
    label: str
    group: str  # "all" | "app" | "system" | "installed_only"
    paths: List[str] = field(default_factory=list)
    package_name: str = ""
    bundle_id: str = ""
    extensions: List[str] = field(default_factory=list)
    priority: int = 50
    installed: bool = False
    has_shared_folder: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# Non-app / system / junk directories to ignore when auto-discovering unknown app folders
IGNORED_DYNAMIC_DIR_NAMES = {
    "android",
    "alarms",
    "audiobooks",
    "backups",
    "camera",
    "captured_media",
    "creative",
    "dcim",
    "dlmanager",
    "documents",
    "download",
    "downloaded_rom",
    "downloaded_xms",
    "dragimgs",
    "email",
    "gallery",
    "google_play_updater",
    "jpush",
    "jz_data",
    "lost.dir",
    "miui",
    "movies",
    "music",
    "notes",
    "notifications",
    "pictures",
    "podcasts",
    "recordings",
    "ringtone",
    "ringtones",
    "scanner",
    "screencapture",
    "screenrecorder",
    "screenshots",
    "sogou",
    "statistic",
    "system_config",
    "tap_sandbox_backup",
    "tencent",
    "user",
    "apminsight",
    "custom",
    "z",
    "mt2",
}


KNOWN_APPS: Tuple[AppSignature, ...] = (
    # ---- IM & Social ----
    AppSignature(
        app_id="wechat",
        label="微信",
        group="app",
        priority=10,
        packages=("com.tencent.mm",),
        shared_paths=(
            "Download/WeiXin",
            "Pictures/WeiXin",
            "Documents/WeChat",
            "Tencent/MicroMsg/Download",
            "Android/data/com.tencent.mm/MicroMsg/Download",
        ),
        folder_names=("weixin", "wechat"),
    ),
    AppSignature(
        app_id="qq",
        label="QQ",
        group="app",
        priority=12,
        packages=("com.tencent.mobileqq", "com.tencent.tim"),
        shared_paths=(
            "Download/QQ",
            "Pictures/QQ",
            "Movies/QQ",
            "Tencent/QQfile_recv",
            "Android/data/com.tencent.mobileqq/Tencent/QQfile_recv",
        ),
        folder_names=("qq", "qqfile_recv"),
    ),
    AppSignature(
        app_id="bilibili",
        label="哔哩哔哩",
        group="app",
        priority=14,
        packages=("tv.danmaku.bili", "com.bilibili.app.in"),
        shared_paths=(
            "Pictures/bili",
            "DCIM/bili",
            "Movies/bilibili",
            "Pictures/bilibili",
            "DCIM/bilibili",
            "Android/data/tv.danmaku.bili/download",
            "Android/data/com.bilibili.app.in/download",
        ),
        folder_names=("bili", "bilibili"),
    ),
    AppSignature(
        app_id="douyin",
        label="抖音",
        group="app",
        priority=16,
        packages=("com.ss.android.ugc.aweme", "com.ss.android.ugc.aweme.lite"),
        shared_paths=(
            "Pictures/douyin",
            "DCIM/douyin",
            "Movies/Douyin",
            "DCIM/Douyin",
            "Android/data/com.ss.android.ugc.aweme/files",
        ),
        folder_names=("douyin",),
    ),
    AppSignature(
        app_id="xiaohongshu",
        label="小红书",
        group="app",
        priority=18,
        packages=("com.xingin.xhs",),
        shared_paths=("Pictures/RedBook", "DCIM/RedBook", "Pictures/小红书", "DCIM/小红书", "Pictures/xhs"),
        folder_names=("redbook", "小红书", "xhs"),
    ),
    AppSignature(
        app_id="quark",
        label="夸克",
        group="app",
        priority=20,
        packages=("com.quark.browser",),
        shared_paths=(
            "Download/QuarkDownloads",
            "Pictures/QuarkPictures",
            "DCIM/QuarkAI",
            "Quark",
            "QuarkArchive",
        ),
        folder_names=("quark", "quarkdownloads", "quarkpictures", "quarkai", "quarkarchive"),
    ),
    AppSignature(
        app_id="wps",
        label="WPS/金山文档",
        group="app",
        priority=22,
        packages=("cn.wps.moffice_eng", "cn.wps.yun"),
        shared_paths=(
            "Download/金山文档",
            "Documents/WPS",
            "Android/data/cn.wps.moffice_eng/files",
        ),
        folder_names=("金山文档", "wps"),
    ),
    AppSignature(
        app_id="dingtalk",
        label="钉钉",
        group="app",
        priority=24,
        packages=("com.alibaba.android.rimet",),
        shared_paths=(
            "Download/DingTalk",
            "DingTalk",
            "Android/data/com.alibaba.android.rimet/files",
        ),
        folder_names=("dingtalk",),
    ),
    AppSignature(
        app_id="lark",
        label="飞书",
        group="app",
        priority=25,
        packages=("com.ss.android.lark",),
        shared_paths=("Download/Lark", "Pictures/Lark", "Android/data/com.ss.android.lark/files"),
        folder_names=("lark", "feishu"),
    ),
    AppSignature(
        app_id="wework",
        label="企业微信",
        group="app",
        priority=26,
        packages=("com.tencent.wework",),
        shared_paths=("Download/WXWork", "Pictures/WXWork", "Android/data/com.tencent.wework/files"),
        folder_names=("wxwork",),
    ),
    AppSignature(
        app_id="qwen",
        label="通义千问",
        group="app",
        priority=27,
        packages=("com.aliyun.tongyi",),
        shared_paths=("Download/QwenDownloads", "Pictures/Qwen"),
        folder_names=("qwendownloads", "tongyi"),
    ),
    AppSignature(
        app_id="deepseek",
        label="DeepSeek",
        group="app",
        priority=28,
        packages=("com.deepseek.chat",),
        shared_paths=("Download/DeepSeek", "Android/data/com.deepseek.chat/files"),
        folder_names=("deepseek",),
    ),
    AppSignature(
        app_id="kimi",
        label="Kimi",
        group="app",
        priority=29,
        packages=("com.moonshot.kimichat",),
        shared_paths=("Download/Kimi", "Android/data/com.moonshot.kimichat/files"),
        folder_names=("kimi",),
    ),
    AppSignature(
        app_id="doubao",
        label="豆包",
        group="app",
        priority=30,
        packages=("com.larus.nova",),
        shared_paths=("Download/Doubao", "Pictures/Doubao", "Android/data/com.larus.nova/files"),
        folder_names=("doubao",),
    ),
    AppSignature(
        app_id="yuanbao",
        label="腾讯元宝",
        group="app",
        priority=31,
        packages=("com.tencent.hunyuan.app.chat",),
        shared_paths=("Download/Yuanbao", "Android/data/com.tencent.hunyuan.app.chat/files"),
    ),
    AppSignature(
        app_id="baidunetdisk",
        label="百度网盘",
        group="app",
        priority=32,
        packages=("com.baidu.netdisk",),
        shared_paths=("BaiduNetdisk", "Download/BaiduNetdisk", "Android/data/com.baidu.netdisk/files"),
        folder_names=("baidunetdisk",),
    ),
    AppSignature(
        app_id="telegram",
        label="Telegram",
        group="app",
        priority=33,
        packages=("org.telegram.messenger", "org.telegram.messenger.web"),
        shared_paths=("Download/Telegram", "Pictures/Telegram", "Movies/Telegram", "Telegram"),
        folder_names=("telegram",),
    ),
    AppSignature(
        app_id="mishare",
        label="小米互传",
        group="app",
        priority=34,
        packages=("com.miui.mishare.connectivity",),
        shared_paths=("Download/MiShare", "Pictures/互传", "MiShare"),
        folder_names=("mishare", "互传"),
    ),
    AppSignature(
        app_id="ucbrowser",
        label="UC浏览器",
        group="app",
        priority=35,
        packages=("com.UCMobile",),
        shared_paths=("Download/UCDownloads", "UCDownloads"),
        folder_names=("ucdownloads",),
    ),
    AppSignature(
        app_id="wemeet",
        label="腾讯会议",
        group="app",
        priority=36,
        packages=("com.tencent.wemeet.app",),
        shared_paths=("Download/WeMeet", "Android/data/com.tencent.wemeet.app/files"),
    ),
    # ---- Reading & Audio ----
    AppSignature(
        app_id="fanqie",
        label="番茄小说",
        group="app",
        priority=38,
        packages=("com.dragon.read",),
        shared_paths=("Download/Fanqie", "Books", "Android/data/com.dragon.read/files"),
        folder_names=("fanqie",),
    ),
    AppSignature(
        app_id="weread",
        label="微信读书",
        group="app",
        priority=39,
        packages=("com.tencent.weread",),
        shared_paths=("Android/data/com.tencent.weread/files",),
    ),
    AppSignature(
        app_id="qidian",
        label="起点读书",
        group="app",
        priority=40,
        packages=("com.qidian.QDReader",),
        shared_paths=("Android/data/com.qidian.QDReader/files",),
    ),
    AppSignature(
        app_id="legado",
        label="阅读",
        group="app",
        priority=41,
        packages=("io.legado.app.release",),
        shared_paths=("Legado", "Yuedu", "Books", "Novel"),
        folder_names=("legado", "yuedu", "novel"),
    ),
    AppSignature(
        app_id="netease_music",
        label="网易云音乐",
        group="app",
        priority=42,
        packages=("com.netease.cloudmusic",),
        shared_paths=("Download/netease", "netease/cloudmusic", "Music/netease"),
        folder_names=("netease", "cloudmusic"),
    ),
    AppSignature(
        app_id="qqmusic",
        label="QQ音乐",
        group="app",
        priority=43,
        packages=("com.tencent.qqmusic",),
        shared_paths=("qqmusic", "Pictures/qqmusic", "Documents/qqmusic"),
        folder_names=("qqmusic",),
    ),
    AppSignature(
        app_id="kugou",
        label="酷狗音乐",
        group="app",
        priority=44,
        packages=("com.kugou.android",),
        shared_paths=("kgmusic",),
        folder_names=("kgmusic",),
    ),
    AppSignature(
        app_id="ximalaya",
        label="喜马拉雅",
        group="app",
        priority=45,
        packages=("com.ximalaya.ting.android",),
        shared_paths=("Android/data/com.ximalaya.ting.android/files",),
    ),
    # ---- Games ----
    AppSignature(
        app_id="sgame",
        label="王者荣耀",
        group="app",
        priority=48,
        packages=("com.tencent.tmgp.sgame",),
        shared_paths=("DCIM/Sgame", "Pictures/Sgame", "Android/data/com.tencent.tmgp.sgame/files"),
        folder_names=("sgame",),
    ),
    AppSignature(
        app_id="pubgm",
        label="和平精英",
        group="app",
        priority=49,
        packages=("com.tencent.tmgp.pubgmhd",),
        shared_paths=("Android/data/com.tencent.tmgp.pubgmhd/files",),
    ),
    AppSignature(
        app_id="dfm",
        label="三角洲行动",
        group="app",
        priority=50,
        packages=("com.tencent.tmgp.dfm",),
        shared_paths=("Android/data/com.tencent.tmgp.dfm/files",),
    ),
    AppSignature(
        app_id="genshin",
        label="原神",
        group="app",
        priority=51,
        packages=("com.miHoYo.Yuanshen",),
        shared_paths=("Pictures/GenshinImpact", "DCIM/GenshinImpact", "Android/data/com.miHoYo.Yuanshen/files"),
        folder_names=("genshinimpact",),
    ),
    AppSignature(
        app_id="starrail",
        label="星穹铁道",
        group="app",
        priority=52,
        packages=("com.miHoYo.hkrpg",),
        shared_paths=("Pictures/StarRail", "Android/data/com.miHoYo.hkrpg/files"),
    ),
    AppSignature(
        app_id="jkchess",
        label="金铲铲之战",
        group="app",
        priority=53,
        packages=("com.tencent.jkchess",),
        shared_paths=("Android/data/com.tencent.jkchess/files",),
    ),
    AppSignature(
        app_id="pvzhe",
        label="植物大战僵尸",
        group="app",
        priority=54,
        packages=(),
        shared_paths=("Download/pvzHE",),
        folder_names=("pvzhe",),
    ),
    # ---- Social / Lifestyle / Study ----
    AppSignature(
        app_id="weibo",
        label="微博",
        group="app",
        priority=56,
        packages=("com.sina.weibo",),
        shared_paths=("Pictures/weibo", "DCIM/weibo", "Pictures/sina"),
        folder_names=("weibo",),
    ),
    AppSignature(
        app_id="tieba",
        label="百度贴吧",
        group="app",
        priority=57,
        packages=("com.baidu.tieba",),
        shared_paths=("DCIM/tieba", "Pictures/tieba"),
        folder_names=("tieba",),
    ),
    AppSignature(
        app_id="zhihu",
        label="知乎",
        group="app",
        priority=58,
        packages=("com.zhihu.android",),
        shared_paths=("Pictures/Zhihu", "DCIM/Zhihu"),
        folder_names=("zhihu",),
    ),
    AppSignature(
        app_id="alipay",
        label="支付宝",
        group="app",
        priority=59,
        packages=("com.eg.android.AlipayGphone",),
        shared_paths=("DCIM/Alipay", "Pictures/Alipay"),
        folder_names=("alipay",),
    ),
    AppSignature(
        app_id="dianping",
        label="大众点评",
        group="app",
        priority=60,
        packages=("com.dianping.v1",),
        shared_paths=("DCIM/dianping", "dianping"),
        folder_names=("dianping",),
    ),
    AppSignature(
        app_id="keep",
        label="Keep",
        group="app",
        priority=61,
        packages=("com.gotokeep.keep",),
        shared_paths=("Download/Keep", "Pictures/Keep"),
        folder_names=("keep",),
    ),
    AppSignature(
        app_id="classin",
        label="ClassIn",
        group="app",
        priority=62,
        packages=("cn.eeo.classin",),
        shared_paths=("Android/data/cn.eeo.classin/files",),
    ),
    AppSignature(
        app_id="gugustudy",
        label="咕咕学习",
        group="app",
        priority=63,
        packages=(),
        shared_paths=("GuGuStudy",),
        folder_names=("gugustudy",),
    ),
    AppSignature(
        app_id="kuaishou",
        label="快手",
        group="app",
        priority=64,
        packages=("com.smile.gifmaker",),
        shared_paths=("DCIM/Kwai", "Pictures/Kwai", "Movies/Kwai"),
        folder_names=("kwai", "kuaishou"),
    ),
    AppSignature(
        app_id="taobao",
        label="淘宝",
        group="app",
        priority=65,
        packages=("com.taobao.taobao",),
        shared_paths=("Pictures/taobao", "DCIM/taobao"),
        folder_names=("taobao",),
    ),
    AppSignature(
        app_id="pdd",
        label="拼多多",
        group="app",
        priority=66,
        packages=("com.xunmeng.pinduoduo",),
        shared_paths=("Pictures/pinduoduo", "DCIM/pinduoduo"),
        folder_names=("pinduoduo",),
    ),
    AppSignature(
        app_id="meituan",
        label="美团",
        group="app",
        priority=67,
        packages=("com.sankuai.meituan",),
        shared_paths=("Pictures/meituan",),
        folder_names=("meituan",),
    ),
    AppSignature(
        app_id="taptap",
        label="TapTap",
        group="app",
        priority=68,
        packages=("com.taptap",),
        shared_paths=("Download/TapTap", "Android/data/com.taptap/files"),
        folder_names=("taptap",),
    ),
    AppSignature(
        app_id="zuhaowan",
        label="租号玩",
        group="app",
        priority=69,
        packages=("com.daofeng.zuhaowan",),
        shared_paths=("Download/zuhaowan",),
        folder_names=("zuhaowan",),
    ),
)


def _norm_rel(path: str) -> str:
    s = str(path or "").strip().replace("\\", "/")
    if s.startswith("/sdcard/"):
        s = s[len("/sdcard/") :]
    return s.strip("/")


def build_android_dynamic_filters(
    *,
    installed_packages: Iterable[str],
    existing_dirs: Iterable[str],
    prefix: str = "",
) -> List[PhoneFilterChip]:
    """Build exact, non-overlapping filter chips from actually detected Android apps & real storage directories.

    `prefix` is `""` for MTP relative paths (e.g. `Pictures/bili`) or `"/sdcard/"` for ADB paths.
    """
    pkg_set = {p.strip() for p in installed_packages if p and p.strip()}
    pkg_lower_map = {p.lower(): p for p in pkg_set}

    # Map lowercase relative dir path -> canonical relative dir path
    dir_map: Dict[str, str] = {}
    for raw_d in existing_dirs:
        rel = _norm_rel(raw_d)
        if not rel:
            continue
        segs = rel.split("/")
        if any(seg.startswith(".") for seg in segs):
            continue
        dir_map.setdefault(rel.lower(), rel)

    def _fmt(rel: str) -> str:
        return f"{prefix.rstrip('/')}/{rel}" if prefix else rel

    matched_dirs: set[str] = set()
    chips: List[PhoneFilterChip] = []

    # 1. Match known apps strictly against detected packages and existing real folders
    for sig in KNOWN_APPS:
        found_pkg = ""
        for p in sig.packages:
            if p.lower() in pkg_lower_map:
                found_pkg = pkg_lower_map[p.lower()]
                break

        app_dirs: List[str] = []
        seen_low: set[str] = set()
        for sp in sig.shared_paths:
            low = sp.lower()
            if low in dir_map and low not in seen_low:
                seen_low.add(low)
                app_dirs.append(dir_map[low])
        if sig.folder_names:
            fnames = {fn.lower() for fn in sig.folder_names}
            for low, canon in dir_map.items():
                parts = canon.split("/")
                # Match direct children of root or standard containers (Download/Pictures/DCIM/Movies/Documents)
                if len(parts) <= 2 and parts[-1].lower() in fnames and low not in seen_low:
                    seen_low.add(low)
                    app_dirs.append(canon)

        # Separate public shared folders from Android/data private folders
        public_dirs = [d for d in app_dirs if not d.lower().startswith("android/data/")]
        has_shared = bool(public_dirs)

        if not found_pkg and not has_shared:
            continue

        # Order public shared dirs first (always readable in MTP + ADB), then Android/data if present
        ordered_dirs = public_dirs + [d for d in app_dirs if d not in public_dirs]
        if not ordered_dirs and found_pkg:
            # Installed in Android/data without an explicit shared folder
            ordered_dirs = [f"Android/data/{found_pkg}/files", f"Android/data/{found_pkg}"]

        for d in public_dirs:
            matched_dirs.add(d.lower())

        chips.append(
            PhoneFilterChip(
                id=f"app:{sig.app_id}",
                label=sig.label,
                group="app" if has_shared else "installed_only",
                paths=[_fmt(d) for d in ordered_dirs],
                package_name=found_pkg,
                priority=sig.priority if has_shared else (200 + sig.priority),
                installed=bool(found_pkg),
                has_shared_folder=has_shared,
            )
        )

    # 2. Auto-discover unknown real app/user folders inside Download/ Pictures/ DCIM/ Movies/
    extra_containers = ("download", "pictures", "dcim", "movies")
    unknown_by_name: Dict[str, List[str]] = {}
    for low, canon in sorted(dir_map.items()):
        if low in matched_dirs:
            continue
        parts = canon.split("/")
        if len(parts) != 2:
            continue
        parent_l, leaf = parts[0].lower(), parts[1]
        leaf_l = leaf.lower()
        if parent_l not in extra_containers:
            continue
        if leaf_l in IGNORED_DYNAMIC_DIR_NAMES or leaf.startswith(".") or leaf.startswith("_"):
            continue
        if len(leaf) > 24 or leaf.startswith("com.android.") or leaf.startswith("com.miui."):
            continue
        unknown_by_name.setdefault(leaf_l, []).append(canon)

    for leaf_l, dirs in list(unknown_by_name.items())[:10]:
        label = dirs[0].split("/")[-1]
        chips.append(
            PhoneFilterChip(
                id=f"dir:{leaf_l}",
                label=label,
                group="app",
                paths=[_fmt(d) for d in dirs],
                priority=95,
                installed=False,
                has_shared_folder=True,
            )
        )

    # 3. Clean, non-overlapping system categories (ONLY include ones that actually exist on this phone)
    sys_defs: List[Tuple[str, str, List[str], List[str], int]] = [
        (
            "sys:documents",
            "文档",
            ["Documents", "Books"],
            [".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".md", ".txt", ".csv", ".json", ".rtf", ".epub"],
            110,
        ),
        (
            "sys:screenshots",
            "截屏/录屏",
            ["DCIM/Screenshots", "Pictures/Screenshots", "Pictures/ScreenCapture", "DCIM/ScreenRecorder"],
            [],
            112,
        ),
        (
            "sys:camera",
            "相册",
            ["DCIM/Camera"],
            [],
            114,
        ),
        (
            "sys:downloads",
            "下载",
            ["Download"],
            [],
            116,
        ),
        (
            "sys:recordings",
            "录音",
            ["Recordings", "MIUI/sound_recorder"],
            [],
            118,
        ),
    ]
    for cid, label, cand_dirs, exts, prio in sys_defs:
        real_dirs = [dir_map[d.lower()] for d in cand_dirs if d.lower() in dir_map]
        if not real_dirs:
            continue
        chips.append(
            PhoneFilterChip(
                id=cid,
                label=label,
                group="system",
                paths=[_fmt(d) for d in real_dirs],
                extensions=exts,
                priority=prio,
                has_shared_folder=True,
            )
        )

    chips.sort(key=lambda c: (c.priority, c.label))

    # Prepend "全部" chip covering top real folders
    all_chip = PhoneFilterChip(
        id="all",
        label="全部",
        group="all",
        paths=[],
        priority=0,
        has_shared_folder=True,
    )
    return [all_chip] + chips
