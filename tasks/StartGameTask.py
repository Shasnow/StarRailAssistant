import enum
import time
import typing

from SRACore.util.strutil import EqualsMatcher, RegexMatcher, StrMatcher

if typing.TYPE_CHECKING:
    from SRACore.operators.model import Box

from SRACore.operators.factory import OperatorType
from SRACore.task import BaseTask, task
from SRACore.util import encryption, sys_util
from SRACore.util.errors import ThreadStoppedError
from SRACore.util.logger import logger
from tasks.img import IMG, SGIMG


class LoginStatus(enum.IntEnum):
    """登录状态枚举"""

    UNKNOWN_PAGE = -1
    LOGIN_PAGE = 0
    WELCOME_PAGE = 1
    ENTER_GAME_PAGE = 2
    IN_GAME_PAGE = 3
    NEW_VERSION_PAGE = 4


@task(order=0)
class StartGameTask(BaseTask):
    """启动游戏任务"""

    # 登出确认弹窗的标题/说明文案，用于判断弹窗是否已关闭
    LOGOUT_CONFIRM_TITLE = RegexMatcher(r"退出登录|退出并保留登录记录|确定要退出")
    # 弹窗确认按钮
    LOGOUT_CONFIRM_BUTTON = EqualsMatcher("退出")
    # 滑块验证码文案，出现时只能人工处理
    SLIDER_CAPTCHA_TEXT = "请拖动滑块完成拼图"
    # 进入游戏后可能出现的界面（顺序即优先级）：进入按钮、月卡界面、任务资源管理、重启更新
    ENTER_GAME_IMAGES = [
        IMG.ENTER,
        SGIMG.TRAIN_SUPPLY,
        SGIMG.TASK_RESOURCES_MANAGE,
        SGIMG.RESTART_FOR_UPDATE,
    ]
    # 仍停留在启动页时可见的按钮文案
    START_PAGE_TEXTS = ["开始游戏", "点击进入"]

    def run(self):
        """启动游戏并进入游戏

        本任务只负责把游戏推进到可操作状态，任何环节失败都不阻断后续任务：
        失败只记录警告并返回 True，由后续任务自行定位界面。
        """
        logger.info("启动游戏任务开始")
        try:
            if self._already_in_game():
                logger.info("游戏已在运行且已进入游戏，跳过启动与登录")
                return True
            if not self.launch_game():
                logger.warning("游戏未能启动，跳过登录，继续执行后续任务")
                return True
            delay = self.config.StartGame.launchDelay
            logger.info(f"游戏已启动, {delay}秒后开始自动化操作")
            self.operator.sleep(delay)
            if not self.login_and_enter_game():
                logger.warning("启动游戏任务未能进入游戏，继续执行后续任务")
        except ThreadStoppedError:
            raise
        except Exception as error:
            logger.warning(f"启动游戏任务执行出错，继续执行后续任务：{error}")
        return True

    def _detect_in_game(self) -> bool:
        """当前画面是否已处于游戏内（主界面/交互界面可见 Enter 提示）"""
        return self.operator.locate(IMG.ENTER) is not None

    def _already_in_game(self) -> bool:
        """任务开始前游戏已在运行且已进入游戏画面（仅本地实例）"""
        if self.operator.type != OperatorType.Local:
            return False
        if not sys_util.is_process_running(self.operator.window_context.executable):
            return False
        try:
            return self._detect_in_game()
        except Exception as error:  # 窗口尚未就绪时截图会失败，按未进入游戏处理
            logger.debug(f"检测游戏内状态失败：{error}")
            return False

    def _back_to_main_screen(self) -> bool:
        """游戏已在运行但停在其他页面时，尝试返回主界面

        Returns:
            bool: 是否已回到可见 Enter 提示的主界面
        """
        for _ in range(2):
            self.operator.press_key("esc")
            self.operator.sleep(1.5)
            if self._detect_in_game():
                return True
        return False

    def _on_start_page(self) -> bool:
        """当前是否仍停留在启动页（「开始游戏/点击进入」按钮所在页面）"""
        index, _ = self.operator.ocr_match_any(
            self.START_PAGE_TEXTS,
            from_x=0.44,
            from_y=0.74,
            to_x=0.57,
            to_y=0.97,
            trace=False,
        )
        return index != -1

    def _wait_enter_game(self, timeout: int = 120) -> int:
        """等待进入游戏后的已知界面出现

        游戏已处于其他画面（例如已在游戏中、停在公告/活动页）时不会出现这些界面，
        因此期间若仍停留在启动页会重复点击进入，避免把点击未生效误判为未知状态。

        Returns:
            int: 命中的界面索引（对应 ``ENTER_GAME_IMAGES``）；超时返回 -1
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            index, _ = self.operator.locate_any(self.ENTER_GAME_IMAGES)
            if index != -1:
                return index
            if self._on_start_page():
                logger.warning("仍停留在启动页，重新点击进入游戏")
                self.start_game_click()
            else:
                self.operator.sleep(2)
        logger.debug("等待进入游戏界面超时")
        return -1

    def login_and_enter_game(self, _retry_count: int = 0):
        max_retries = 3
        self.operator.screenshot_background = False  # 暂时关闭后台截图
        login_result = self.login()
        self.operator.screenshot_background = True
        match login_result:
            case -1 | 0:
                logger.warning("登录失败")
                return False
            case 1 | 2:
                logger.info("登录成功")
            case 3:
                logger.info("已进入游戏")
                return True
            case _:
                logger.warning("未知登录状态")
                return False
        self.start_game_click()
        res = self._wait_enter_game()
        match res:
            case 0:
                # 月卡界面可能因网络波动或设备性能延迟弹出，等待确认
                if self.operator.wait_img(SGIMG.TRAIN_SUPPLY, timeout=3, interval=1):
                    self._collect_monthly_card()
                    return True
                if self.operator.type == "Browser":
                    self.operator.change_auto_battle(True)  # 云游戏需要在进入游戏后切换自动战斗模式  # pyright: ignore[reportAttributeAccessIssue]
                return True
            case 1:
                self._collect_monthly_card()
                return True
            case 2:
                logger.warning("未能进入游戏，需要下载过往任务资源。")
                return False
            case 3:
                if _retry_count >= max_retries:
                    logger.warning(f"重启游戏更新后仍无法进入，已尝试 {max_retries} 次")
                    return False
                logger.info("需要重启游戏以完成更新，正在重启游戏...")
                self.operator.click_img(IMG.ENSURE2)
                return self.login_and_enter_game(
                    _retry_count=_retry_count + 1
                )  # 递归调用重新登录进入游戏
            case _:
                # 上述界面都没出现：多是游戏已处于其他画面，无法判定状态，
                # 不再直接判失败，交由后续任务自行定位界面
                logger.warning(
                    "未识别到进入游戏后的已知界面，游戏可能已处于其他页面，继续执行后续任务"
                )
                return True

    def _collect_monthly_card(self):
        """领取月卡奖励"""
        self.operator.sleep(1)
        self.operator.click_point(0.5, 0.6, after_sleep=4)
        self.operator.click_point(0.5, 0.8, after_sleep=0.2)
        self.operator.click_point(0.5, 0.5, y_offset=+400)

    def launch_game(self) -> bool:
        """启动所选游戏运行环境。

        Returns:
            bool: 是否成功执行启动（未配置启动路径时返回 False，不抛异常）
        """
        if self.operator.type == "Browser":
            self.operator.launch(0, "")
            return True
        if self.operator.type == "CloudDirect":
            return True
        if self.config.StartGame.isUseGlobalGamePath:
            game_path_index = self.settings.General.gamePathIndex
            game_paths: list[str] = self.settings.General.gamePaths
            raw_path = (
                game_paths[game_path_index]
                if game_path_index < len(game_paths)
                else None
            )
        else:
            raw_path = self.config.StartGame.gamePath
        if not raw_path:
            logger.warning("未设置游戏启动路径")
            return False
        self.operator.launch(channel=self.config.StartGame.gameChannel, path=raw_path)
        return True

    def login(self) -> int:
        """登录游戏。

        Returns:
            int: -1 登录失败，1 登录成功，2 欢迎界面，3 已在游戏中
        """
        if self.operator.type == OperatorType.Browser:
            return self._browser_login()
        if self.operator.type == "CloudDirect":
            return self.operator.login("", "", relogin=False,
                account_tag=self.config.StartGame.cloudAccountId or "")
        status = self._detect_login_state()
        if status is None:
            return -1
        if status != LoginStatus.LOGIN_PAGE:
            logger.info(f"登录状态 {status}")
            if status == LoginStatus.NEW_VERSION_PAGE:
                logger.warning("游戏需要更新，请手动更新游戏后重试")
                return -1
            if self.config.StartGame.isReLogin and status != LoginStatus.IN_GAME_PAGE:
                if not self.logout():
                    logger.warning("登出失败，沿用当前登录状态继续")
                    return status
            else:
                return status
        return self._account_login()

    def _browser_login(self) -> int:
        """云游戏登录，由浏览器 Operator 处理"""
        # 以配置名作为账号标识，分别记住不同账号的登录态
        account_tag = self.config.Name
        if self.config.StartGame.loginMethod == 1:
            logger.info("使用扫码登录云游戏")
            return self.operator.qrcode_login(
                relogin=self.config.StartGame.isReLogin, account_tag=account_tag
            )
        user = encryption.decryptor(self.config.StartGame.EncryptedUsername)
        passwd = encryption.decryptor(self.config.StartGame.EncryptedPassword)
        return self.operator.login(
            user,
            passwd,
            relogin=self.config.StartGame.isReLogin,
            account_tag=account_tag,
        )

    def _detect_login_state(self) -> LoginStatus | None:
        """检测当前登录状态，遇到隐私协议界面自动点击同意并重新检测（最多 3 次）

        Returns:
            LoginStatus | None: 当前登录状态；等待登录界面超时返回 None
        """
        login_pages = [SGIMG.SETTINGS, IMG.ENTER, SGIMG.NEW_VERSION]
        # 顺序即优先级：滑块验证码需最先识别，避免被同屏的「登录」按钮抢先命中
        login_texts: list[str | StrMatcher] = [
            self.SLIDER_CAPTCHA_TEXT,
            "登录",
            "欢迎",
            EqualsMatcher("同意"),
            "开始游戏",
        ]
        for _ in range(3):
            index, result = self.operator.wait_any(
                [
                    lambda: self.operator.locate_any(login_pages),
                    lambda: self.operator.ocr_match_any(login_texts),
                ],
                timeout=60,
                interval=1,
            )
            match index:
                case -1:
                    # 游戏可能已进入但停在其他页面（如公告/活动页），尝试返回主界面
                    logger.warning("等待登录界面超时，尝试返回游戏主界面")
                    if self._back_to_main_screen():
                        return LoginStatus.IN_GAME_PAGE
                    logger.warning("等待登录界面超时，请检查游戏状态")
                    return None
                case 0:  # 特征图片定位
                    page_index: int = typing.cast(int, result[0])  # pyright: ignore[reportOptionalSubscript, reportIndexIssue]
                    return (
                        LoginStatus.ENTER_GAME_PAGE,
                        LoginStatus.IN_GAME_PAGE,
                        LoginStatus.NEW_VERSION_PAGE,
                    )[page_index]
                case 1:  # OCR 匹配
                    ocr_index, box = typing.cast(tuple, result)
                    match ocr_index:
                        case 0:  # 滑块验证码 - 只能人工完成，完成后重新检测
                            if not self._wait_slider_captcha():
                                return None
                        case 1:  # "登录"
                            return LoginStatus.LOGIN_PAGE
                        case 2:  # "欢迎"
                            return LoginStatus.WELCOME_PAGE
                        case 3:  # "同意" - 隐私协议界面，点击后重新检测
                            self.operator.click_box(
                                typing.cast("Box", box), after_sleep=1
                            )
                        case 4:  # "开始游戏" - 已保存登录记录，可直接进入
                            return LoginStatus.ENTER_GAME_PAGE
        return LoginStatus.UNKNOWN_PAGE

    def _wait_slider_captcha(self, timeout: float = 180) -> bool:
        """等待人工完成滑块验证码

        Args:
            timeout: 最长等待秒数

        Returns:
            bool: 验证码是否已完成
        """
        logger.warning("检测到滑块验证码，请在游戏窗口中手动拖动滑块完成验证")
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.operator.sleep(2)
            if self.operator.ocr_match(self.SLIDER_CAPTCHA_TEXT) is None:
                logger.info("滑块验证码已完成")
                return True
        logger.warning("等待滑块验证码超时，请检查游戏状态")
        return False

    def _account_login(self) -> int:
        """进入账号密码界面完成登录，并等待欢迎界面出现"""
        # 登出后可能已停在登录页（没有「其他账号」按钮），此时直接等待登录页
        other_box = self.operator.ocr_match("其他账号")
        if other_box is not None:
            self.operator.click_box(other_box)
        self.operator.move_to(0.5, 0.5)  # 移动到中心位置, 防止按钮提示文本干扰
        # 点击「其他账号」后页面跳转有延迟，国服登录页还会默认停在手机号验证码页，
        # 需要再切到「账号密码」页；这里以账号框（输入手机号/邮箱）出现为准循环等待，避免固定等待抢跑
        if not self._wait_login_form():
            logger.warning("未进入账号密码登录页，请检查游戏状态")
            return -1
        if self.config.StartGame.isAutoLogin:
            if not self._fill_credentials():
                return -1
        else:
            logger.info("未启用自动登录，请手动完成登录")
        if self.operator.wait_ocr_any(
            ["欢迎", "开始游戏", "点击进入"],
            from_x=0.44,
            from_y=0.07,
            to_x=0.6,
            to_y=0.9,
            timeout=180,
        ):
            return 1
        logger.warning("登录后等待欢迎界面超时，请检查游戏状态")
        return -1

    def _wait_login_form(self, timeout: float = 20) -> bool:
        """等待账号密码登录页出现，必要时点击切换入口

        点击「其他账号」后页面可能延迟数秒才跳转，国服登录页还会默认停在手机号
        验证码页（此时没有账号密码输入框），需要在页面出现后点击「账号密码」切换；
        国际服（gb）登录页直接暴露账号输入框，识别到输入框即返回。

        Args:
            timeout: 最长等待秒数

        Returns:
            bool: 账号密码输入框是否已出现
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            # 顺序即优先级：账号输入框的占位符「输入手机号/邮箱」是判断登录界面最稳定的依据
            index, box = self.operator.wait_ocr_any(
                ["邮箱", "其他账号", "账号密码"],
                interval=1,
                timeout=max(deadline - time.time(), 1),
            )
            match index:
                case 0:
                    return True
                case 1:  # 仍停在账号选择页（页面未跳转），重新触发
                    logger.warning("未进入登录界面，重新点击「其他账号」")
                case 2:  # 手机号验证码页，切换到账号密码页
                    logger.info("切换到账号密码登录页")
                case _:
                    return False
            if box is None:
                return False
            self.operator.click_box(box, after_sleep=1.5)
            self.operator.move_to(0.1, 0.1)
        logger.warning(f"等待账号密码登录页超时（{timeout} 秒），请检查游戏状态")
        return False

    def _fill_credentials(self) -> bool:
        """自动填写账号密码并点击登录

        Returns:
            bool: 是否配置了账号密码并完成登录点击
        """
        user = encryption.decryptor(self.config.StartGame.EncryptedUsername)
        passwd = encryption.decryptor(self.config.StartGame.EncryptedPassword)
        if user == "" or passwd == "":
            logger.warning("自动登录账号或密码未设置，请检查配置中的自动登录账号和密码")
            return False
        logger.info(f"登录账号：{user[:3]}*****{user[-3:]}")
        # 账号框占位符固定为「输入手机号/邮箱」，是识别登录界面最稳定的依据。
        # OCR 在低性能设备上较慢，先完整识别一次，只有缺失的项才单独重试
        account_box = login_box = None
        for box in self.operator.ocr_boxes() or ():
            if account_box is None and "邮箱" in box.source:
                account_box = box
            elif login_box is None and "进入游戏" in box.source:
                login_box = box
        if account_box is None:
            account_box = self.operator.wait_ocr("邮箱", timeout=5)
        if login_box is None:
            login_box = self.operator.wait_ocr("进入游戏", timeout=5)
        if login_box is None:
            login_box = self.operator.wait_ocr("登录", timeout=2)
        if account_box is None or login_box is None:
            logger.warning("未检测到登录界面输入框，请检查游戏状态")
            return False
        self.operator.click_box(account_box, after_sleep=1)
        self.operator.copy(user)
        self.operator.paste()
        self.operator.sleep(1)
        self.operator.press_key("tab")
        self.operator.sleep(0.2)
        self.operator.copy(passwd)
        self.operator.paste()
        self.operator.click_box(login_box, after_sleep=1)
        boxes = self.operator.ocr_boxes()
        if boxes is None:
            # 没有隐私政策弹窗也继续，后续任务会自行定位界面
            logger.warning("未检测到同意隐私政策界面，跳过")
            return True
        for box in boxes:
            if box.source == "同意" or box.source == "同意并继续":
                self.operator.click_box(box, after_sleep=1)
                break
        return True

    def select_global_server(self):
        """Select and confirm the configured global server before login."""
        labels = ["Asia", "Europe", "America", "TW,HK,MO"]
        server_index = max(
            0,
            min(int(getattr(self.config.StartGame, "gameServer", 0)), len(labels) - 1),
        )
        target = labels[server_index]
        # All four bounds are required for cropped OCR so the returned box is
        # offset back into window coordinates correctly before click_box().
        index, box = self.operator.wait_ocr_any(
            labels,
            timeout=15,
            from_x=0,
            from_y=0.55,
            to_x=1,
            to_y=0.95,
        )
        if index < 0 or box is None:
            logger.warning("未检测到国际服区服选择器，跳过区服切换")
            return False
        logger.info(
            f"打开国际服区服选择器，当前区服: {labels[index]}，目标区服: {target}"
        )
        self.operator.click_box(box, after_sleep=1)
        index, _ = self.operator.wait_ocr_any(["服务器列表", "Server List"], timeout=10)
        if index < 0:
            logger.warning("未检测到国际服区服选择弹窗")
            return False
        index, box = self.operator.wait_ocr_any([target], timeout=10)
        if index < 0 or box is None:
            logger.warning(f"未检测到国际服目标区服: {target}")
            return False
        self.operator.click_box(box, after_sleep=0.5)
        index, box = self.operator.wait_ocr_any(["确认", "Confirm"], timeout=5)
        if index >= 0 and box is not None:
            self.operator.click_box(box, after_sleep=1)
            logger.info(f"已选择国际服区服: {target}")
            return True
        logger.warning(f"国际服区服选择未找到确认按钮: {target}")
        return False

    def logout(self) -> bool:
        """登出当前账号

        Returns:
            bool: 是否已处于登录界面（登出成功或本身无需登出）
        """
        logger.info("登出账号")
        idx, box = self.operator.wait_ocr_any(
            ["登出", "登入"],
            interval=1,
            timeout=60,
            from_x=0.9375,
            from_y=0.1204,
            to_x=0.96875,
            to_y=0.3935,
        )
        if idx == 1:
            # 已经在登录界面，无需登出
            return True
        if box is None:
            logger.warning("未找到登出按钮")
            return False
        self.operator.click_box(box, after_sleep=1)
        # 先尝试模板点击确认按钮；失败则由 _confirm_logout_dialog 用 OCR 兜底
        self.operator.click_img(IMG.QUIT2, after_sleep=1)
        if self._confirm_logout_dialog():
            return True
        logger.warning("登出确认弹窗未能关闭，登录界面可能被遮挡")
        return False

    def _confirm_logout_dialog(self) -> bool:
        """点击登出确认弹窗的确认按钮，并校验弹窗已关闭

        Returns:
            bool: 弹窗是否已关闭
        """
        for _ in range(3):
            box = self.operator.ocr_match(
                self.LOGOUT_CONFIRM_BUTTON,
                from_x=0.325,
                from_y=0.3,
                to_x=0.675,
                to_y=0.7,
            )
            if box is None:
                return True
            self.operator.click_box(box, after_sleep=1)
        return False

    def start_game_click(self):
        if self.config.StartGame.gameChannel == 2:
            self.select_global_server()
        result, _ = self.operator.wait_ocr_any(
            ["开始游戏", "点击进入"],
            interval=1,
            timeout=60,
            from_x=0.44,
            from_y=0.74,
            to_x=0.57,
            to_y=0.97,
        )
        if result == 0:
            self.operator.click_point(0.5, 0.6, after_sleep=1.5)
            self.operator.wait_ocr(
                "点击进入",
                interval=1,
                timeout=20,
                from_x=0.44,
                from_y=0.74,
                to_x=0.57,
                to_y=0.97,
            )
            self.operator.click_point(0.5, 0.5)
            return True
        elif result == 1:
            self.operator.click_point(0.5, 0.5)
            return True
        else:
            return False
