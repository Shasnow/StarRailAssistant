#   This file is part of StarRailAssistant.

#   StarRailAssistant is free software: you can redistribute it and/or modify it
#   under the terms of the GNU Affero General Public License as published by the Free Software Foundation,
#   either version 3 of the License, or (at your option) any later version.

#   StarRailAssistant is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY;
#   without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
#   See the GNU Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License along with StarRailAssistant.
#   If not, see <https://www.gnu.org/licenses/>.

#   yukikage@qq.com
import os
import sys
from pathlib import Path

# 基础的常量定义
VERSION = "2.29.0-beta.1"  # 版本号，此字段由脚本统一管理，不要手动修改
CORE = f"{VERSION} on {sys.platform}"  # 核心版本信息

AppRootDir = Path(__file__).parent.parent.parent.absolute()
if sys.platform == "win32":
    AppDataDir = Path(os.getenv("APPDATA", "")) / "SRA"
else:
    AppDataDir = Path.home() / ".config" / "SRA"

SettingsJson = AppDataDir / "settings.json"
ConfigsDir = AppDataDir / "configs"
CacheDir = AppDataDir / "cache"
LogsDir = Path("log").absolute()
LogsOCRDir = LogsDir / "ocr"
LogsScreenshotDir = LogsDir / "screenshot"
# 云游戏扫码登录的二维码图片，操作器写入、服务端接口读取
QrcodeLoginImage = LogsDir / "qrcode_login.png"
