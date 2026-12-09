"""Constants for the Yadea integration."""
DOMAIN = "yadea"

CONF_ACCOUNT = "account"
CONF_PASSWORD = "password"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_TRACK_INTERVAL = "track_interval"
CONF_AUTO_RELOGIN = "auto_relogin"
CONF_ENERGY_RATE = "energy_rate"  # km per 1% battery, for range/power correction

DEFAULT_SCAN_INTERVAL = 60  # seconds
DEFAULT_TRACK_INTERVAL = 300  # 轨迹/里程统计刷新间隔（秒）
DEFAULT_AUTO_RELOGIN = False  # 雅迪单会话：自动重登会把手机 App 顶下线
# 兜底能耗率：两车实测逐日 km/% 中位数约 1.35~1.4（白鲨/龙霆一致）。
# 集成优先按每车自己的历史数据自适应标定，样本不足时才用此值。
DEFAULT_ENERGY_RATE = 1.4  # km / 1% battery

# ---- 云端网关（逆向自雅迪智行 H5 前端, 见 RESEARCH_NOTES.md） ----
WG_BASE = "https://tspapph5.yadeaiot.com.cn/prod-wg/api/app"
USER_BASE = "https://tspapph5.yadeaiot.com.cn/prod-api/user"
APP_ID = "cfb00038ddac4c9ebc85821694bbd3fa"
SECRET = b"RFC1J02e116b45a0"  # AES-128-ECB key
USER_AGENT = "YadeaApp/7.3.0"

CODE_OK = "000000"

PLATFORMS = ["sensor", "image", "device_tracker"]
