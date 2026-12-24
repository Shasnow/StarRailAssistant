import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path
from collections.abc import Sequence, Callable
from typing import Any

import cv2
# noinspection package-requirements
import numpy as np
import pyscreeze
import PIL.Image as PILImage
from PIL import ImageDraw, ImageFont
from PIL.Image import Image
from loguru import logger
from rapidocr import RapidOCR
from rapidocr.utils.output import RapidOCROutput

from SRACore.models.app_settings import AppSettings
from SRACore.operators import llm_vision
from SRACore.operators.color_detector import ColorTargetDetector, ContourSort
from SRACore.operators.model import Box, WindowContext
from SRACore.util.const import LogsOCRDir
from SRACore.util.errors import CloudGameFrameError, ThreadStoppedError
from SRACore.util.strutil import StrMatcher, ContainsMatcher

type Waitable = Callable[[], Box | None | tuple[int, Box | None]]

_OCR_FONT_CANDIDATES = ("msyh.ttc", "simhei.ttf", "simsun.ttc")


def _load_ocr_font(size: int = 14) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """加载支持中文的字体用于标注，缺失时退回 PIL 默认字体。"""
    for name in _OCR_FONT_CANDIDATES:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _to_bgr(image: Image) -> np.ndarray:
    """PIL RGB 图像转 OpenCV 用的连续 BGR 数组。

    不要写成 ``np.array(image)[:, :, ::-1]``：那样得到的是负步长视图，
    每次 OpenCV 调用都要先复制一份，检测类算法会慢几倍（实测 1.3s → 9.1s）。
    """
    return cv2.cvtColor(np.array(image.convert("RGB")), cv2.COLOR_RGB2BGR)


def _annotate_ocr_image(image: Image, result: list[tuple[list[tuple[int, int]], str, float]] | None) -> Image:
    """在截图副本上绘制 OCR 识别框、文本与置信度，便于排查识别问题。"""
    annotated = image.convert("RGB")
    if not result:
        return annotated
    draw = ImageDraw.Draw(annotated)
    font = _load_ocr_font()
    for points, text, score in result:
        draw.polygon([tuple(point) for point in points], outline=(0, 255, 0), width=1)
        x = min(point[0] for point in points)
        label_top = max(min(point[1] for point in points) - 16, 0)
        label = f"{text} {score:.2f}"
        left, top, right, bottom = draw.textbbox((x, label_top), label, font=font)
        draw.rectangle((left, top, right, bottom), fill=(0, 0, 0))
        draw.text((x, label_top), label, fill=(0, 255, 0), font=font)
    return annotated


def _annotate_llm_vision_image(image: Image,
                               box: tuple[int, int, int, int] | None,
                               label: str,
                               *,
                               found: bool) -> Image:
    """在截图副本上标注 LLM 视觉定位结果（命中为绿色框，未命中为红色提示）。"""
    annotated = image.convert("RGB")
    draw = ImageDraw.Draw(annotated)
    font = _load_ocr_font()
    color = (0, 255, 0) if found else (255, 64, 64)
    if box is not None:
        draw.rectangle(box, outline=color, width=2)
    left, top, right, bottom = draw.textbbox((8, 8), label, font=font)
    draw.rectangle((left - 2, top - 2, right + 2, bottom + 2), fill=(0, 0, 0))
    draw.text((8, 8), label, fill=color, font=font)
    return annotated


class IOperator(ABC):
    """操作器抽象基类。

    统一封装视觉识别（模板匹配、OCR、颜色/矩形检测）与输入模拟（键鼠、剪贴板），
    由 ``Operator``（本地 PyAutoGUI）与 ``BrowserOperator``（云游戏 Selenium）实现。

    坐标约定：
        - ``int``：窗口内的绝对像素坐标；
        - ``float``：相对窗口宽高的比例（0-1）；
        - 偏移量 ``x_offset``/``y_offset``/``from_x`` 等遵循同一规则。

    线程协作：
        构造时传入的 ``stop_event`` 被置位后，各识别方法会抛出 ``ThreadStoppedError``，
        使任务或扩展被停止时能立即中断，而不必等待识别超时。
    """

    def __init__(self, ocr_engine: RapidOCR, settings: AppSettings,
                 stop_event: threading.Event | None = None,
                 window_context: WindowContext | None = None):
        """初始化操作器。

        Args:
            ocr_engine: OCR 引擎实例，由工厂创建后在多个操作器间共享。
            settings: 应用设置，用于读取模板匹配/OCR 置信度、开发者模式与 OCR 标注开关。
            stop_event: 协作停止信号；置位后识别类方法抛出 ``ThreadStoppedError``。
            window_context: 窗口上下文（标题、进程名、整屏模式），缺省时使用默认实例。

        Note:
            ``type`` 标识实现类型（本地实现为 "Local"），``screenshot_background``
            控制截图的默认是否走后台方式，子类可覆盖。
        """
        self.type = "Local"
        self.settings = settings
        self.window_context: WindowContext = window_context or WindowContext()
        self.tm_confidence: float = self.settings.General.templateMatchConfidence
        self.ocr_confidence: float = self.settings.General.ocrMatchConfidence
        self.is_developer_mode: bool = self.settings.Advanced.isDeveloperModeEnabled
        self.is_save_ocr_image: bool = self.settings.Advanced.isSaveOcrImage if self.is_developer_mode else False
        self.stop_event: threading.Event | None = stop_event
        self.ocr_engine: RapidOCR = ocr_engine
        self.screenshot_background = True
        self._llm_vision: llm_vision.LlmVision | None = None

    @abstractmethod
    def is_window_active(self) -> bool:
        """检查目标窗口是否为当前活动（前台）窗口。

        Returns:
            bool: 目标窗口处于前台返回 True；窗口不存在或不在前台返回 False。
        """
        ...

    def launch(self, channel: int, path: str):
        """启动目标应用程序（由子类实现）。

        Args:
            channel: 启动渠道，0-国服，1-B服，2-国际服。
            path: 游戏启动程序路径，本地实现会据此定位 config.ini 等文件。

        Returns:
            bool: 本地实现返回是否启动成功；基类默认实现不返回结果。
        """
        ...

    def kill(self):
        """终止目标应用程序进程，并清理已缓存的窗口句柄。"""
        ...

    def dispose(self):
        """释放操作器持有的运行时资源。

        默认实现为空：本地操作器只依赖系统窗口与输入，没有需要释放的资源。
        云游戏实现会在调用后安排空闲释放浏览器，避免进程长期驻留占用内存。
        """
        ...

    def set_window_context(self, window_title: str | None = None, executable: str | None = None, full_screen: bool | None = None) -> WindowContext:
        """设置窗口上下文，包括窗口标题、进程名和整屏操作模式。

        Args:
            window_title (str, optional): 目标窗口标题，为 None 时保留原值。
            executable (str, optional): 目标应用程序进程名，为 None 时保留原值。
            full_screen (bool, optional): 是否开启整屏操作模式，
                开启后比例坐标按整屏而非窗口计算。
        Returns:
            WindowContext: 设置后的窗口上下文（与 ``self.window_context`` 为同一对象）。
        """
        self.window_context.window_title = window_title or self.window_context.window_title
        self.window_context.executable = executable or self.window_context.executable
        self.window_context.full_screen = full_screen or self.window_context.full_screen
        return self.window_context

    def login(self, account, password, relogin: bool = False, account_tag: str = "") -> int:
        """登录目标应用（云游戏实现用于登录网页端）。

        Args:
            account: 账号。
            password: 密码。
            relogin: 是否忽略已保存的登录态，强制重新登录。
            account_tag: 账号标识，用于保存/恢复该账号的登录态 Cookie；留空则不保存。

        Returns:
            int: 1 表示登录成功，-1 表示登录失败。
        """
        ...

    def qrcode_login(self, timeout: float = 180.0, relogin: bool = False, account_tag: str = "") -> int:
        """打开二维码登录界面，并轮询等待用户扫码完成登录（云游戏实现）。

        二维码图片保存到日志目录，等待期间按固定间隔轮询登录状态；
        超时或中途停止时返回失败。

        Args:
            timeout: 最长等待扫码的秒数。
            relogin: 是否忽略已保存的登录态，强制重新扫码登录。
            account_tag: 账号标识，用于保存/恢复该账号的登录态 Cookie；留空则不保存。

        Returns:
            int: 1 表示登录成功，-1 表示登录失败或超时。
        """
        ...

    @abstractmethod
    def screenshot(self, *,
                   from_x: float | None = None,
                   from_y: float | None = None,
                   to_x: float | None = None,
                   to_y: float | None = None,
                   background: bool = False,
                   resize: tuple[int, int] | None = None,
                   save_path: str | None = None,
                   jpeg_quality: int | None = None) -> Image:
        """截取屏幕截图
        Args:
            from_x (float, optional): 起始点X坐标比例 (0-1)，相对于窗口左上角
            from_y (float, optional): 起始点Y坐标比例 (0-1)，相对于窗口左上角
            to_x (float, optional): 结束点X坐标比例 (0-1)，相对于窗口左上角
            to_y (float, optional): 结束点Y坐标比例 (0-1)，相对于窗口左上角
            background (bool): 是否在后台截取屏幕截图，默认为False
            resize (tuple[int, int] | None): 如果提供尺寸，则将截图调整为指定大小
            save_path (str | None): 如果提供路径，则将截图保存到指定位置
            jpeg_quality (int | None): 提供时以 JPEG 输出（编码质量 0-100），而非默认的无损 PNG。
                仅用于预览等对体积敏感的场景；OCR/模板匹配等内部调用不要传，以免有损压缩影响识别精度
        Returns:
            PIL.Image.Image: 返回截取的屏幕区域图像对象
        Note:
            - 坐标比例是基于当前窗口区域计算的
            - 如果不提供坐标参数，则截取整个窗口
        Raises:
            ValueError: 如果坐标比例参数不完整或不在0-1范围内
            SRAError: 截图出现错误
        """
        ...

    @property
    def llm_vision(self) -> llm_vision.LlmVision:
        """获取 LLM 识别客户端。"""
        if self._llm_vision is None:
            self._llm_vision = llm_vision.LlmVision.from_settings(self.settings)
        return self._llm_vision

    def locate_all(self,
                   template: str,
                   *,
                   from_x: float | None = None,
                   from_y: float | None = None,
                   to_x: float | None = None,
                   to_y: float | None = None,
                   confidence: float | None = None,
                   trace: bool = True) -> list[Box] | None:
        """在窗口内查找所有匹配的图片位置

        Args:
            template (str): 模板图片路径
            from_x (float, optional): 起始点X坐标比例 (0-1), 相对于窗口左上角
            from_y (float, optional): 起始点Y坐标比例 (0-1), 相对于窗口左上角
            to_x (float, optional): 结束点X坐标比例 (0-1), 相对于窗口左上角
            to_y (float, optional): 结束点Y坐标比例 (0-1), 相对于窗口左上角
            confidence (float | None, optional): 匹配置信度阈值 (0-1), 如果为None则使用默认值。默认为None。
            trace (bool, optional): 是否打印调试信息。默认为True。
        Returns:
            list[Box] | None: 所有匹配到的图片位置；未找到或识别出错时返回 None。
        Raises:
            ValueError: 如果坐标比例参数不完整或不在0-1范围内
        """
        if self.stop_event is not None and self.stop_event.is_set():
            raise ThreadStoppedError("图像识别中断", "线程已停止")
        match_confidence = self.tm_confidence if confidence is None else confidence
        try:
            if not Path(template).exists():
                raise FileNotFoundError("无法找到或读取文件 " + template)
            # noinspection PyTypeChecker
            boxes = pyscreeze.locateAll(template, self.screenshot(from_x=from_x, from_y=from_y, to_x=to_x, to_y=to_y),
                                        confidence=match_confidence)
            self.sleep(0.5)
            result = []
            for box in boxes:
                left, top, width, height = box
                if from_x is not None and from_y is not None:
                    left += int(from_x * self.window_context.width)
                    top += int(from_y * self.window_context.height)
                result.append(Box(left, top, width, height, source=template))  # type: ignore
            return result  # type: ignore
        except (CloudGameFrameError, ThreadStoppedError):
            raise
        except Exception as e:
            if trace:
                logger.trace(f"ImageNotFound: {template} -> {e}")
            return None

    def locate_any(self,
                   templates: list[str],
                   *,
                   from_x: float | None = None,
                   from_y: float | None = None,
                   to_x: float | None = None,
                   to_y: float | None = None,
                   confidence: float | None = None,
                   trace: bool = True) -> tuple[int, Box | None]:
        """在窗口内查找任意一张图片位置
        
        Args:
            templates (list[str]): 模板图片路径列表
            from_x (float, optional): 起始点X坐标比例 (0-1)，相对于窗口左上角
            from_y (float, optional): 起始点Y坐标比例 (0-1)，相对于窗口左上角
            to_x (float, optional): 结束点X坐标比例 (0-1)，相对于窗口左上角
            to_y (float, optional): 结束点Y坐标比例 (0-1)，相对于窗口左上角
            confidence (float | None, optional): 匹配置信度阈值 (0-1)，为 None 时使用
                ``self.tm_confidence``。
            trace (bool, optional): 是否打印调试信息。默认为True。
        Returns:
            tuple[int, Box | None]: 按传入顺序找到的第一张图片的索引和位置；
                全部未找到时返回 ``(-1, None)``。
        Raises:
            ValueError: 如果坐标比例参数不完整或不在0-1范围内
        """
        if self.stop_event is not None and self.stop_event.is_set():
            raise ThreadStoppedError("图像识别中断", "线程已停止")
        match_confidence = self.tm_confidence if confidence is None else confidence
        try:
            screenshot = self.screenshot(from_x=from_x, from_y=from_y, to_x=to_x, to_y=to_y)
            self.sleep(0.5)
        except (CloudGameFrameError, ThreadStoppedError):
            raise
        except Exception as e:
            logger.trace(f"Error taking screenshot: {e}")
            return -1, None
        for img_path in templates:
            if not Path(img_path).exists():
                raise FileNotFoundError("无法找到或读取文件 " + img_path)
            try:
                # noinspection PyTypeChecker
                box = pyscreeze.locate(img_path, screenshot, confidence=match_confidence)
            except (pyscreeze.ImageNotFoundException, ValueError) as e:
                if trace:
                    logger.trace(f"ImageNotFound: {img_path} -> {e}")
                continue
            if box is not None:
                left, top, width, height = box
                if from_x is not None and from_y is not None:
                    left += int(from_x * self.window_context.width)
                    top += int(from_y * self.window_context.height)
                return templates.index(img_path), Box(left, top, width, height, source=img_path)
        return -1, None

    def locate(self,
               template: str,
               *,
               from_x: float | None = None,
               from_y: float | None = None,
               to_x: float | None = None,
               to_y: float | None = None,
               confidence: float | None = None,
               trace: bool = True) -> Box | None:
        """在窗口内查找模板图片位置

        Args:
            template (str): 模板图片路径
            from_x (float, optional): 起始点X坐标比例 (0-1), 相对于窗口左上角
            from_y (float, optional): 起始点Y坐标比例 (0-1), 相对于窗口左上角
            to_x (float, optional): 结束点X坐标比例 (0-1), 相对于窗口左上角
            to_y (float, optional): 结束点Y坐标比例 (0-1), 相对于窗口左上角
            confidence (float | None, optional): 匹配置信度阈值 (0-1), 如果为None则使用默认值。默认为None。
            trace (bool, optional): 是否打印调试信息。默认为True。
        Returns:
            Box | None: 找到的图片位置，如果未找到则返回None
        Raises:
            ValueError: 如果坐标比例参数不完整或不在0-1范围内
        """
        if self.stop_event is not None and self.stop_event.is_set():
            raise ThreadStoppedError("图像识别中断", "线程已停止")
        match_confidence = self.tm_confidence if confidence is None else confidence
        try:
            if not Path(template).exists():
                raise FileNotFoundError("无法找到或读取文件 " + template)
            box = pyscreeze.locate(template,
                                   self.screenshot(from_x=from_x, from_y=from_y, to_x=to_x, to_y=to_y),
                                   confidence=match_confidence)
            if box is None:
                return None
            left, top, width, height = box
            if from_x is not None and from_y is not None:
                left += int(from_x * self.window_context.width)
                top += int(from_y * self.window_context.height)
            self.sleep(0.5)
            return Box(left, top, width, height, source=template)
        except (CloudGameFrameError, ThreadStoppedError):
            raise
        except Exception as e:
            if trace:
                logger.trace(f"ImageNotFound: {template} -> {e}")
            return None

    def llm_locate(self,
                        template: str,
                        *,
                        description: str | None = None,
                        from_x: float | None = None,
                        from_y: float | None = None,
                        to_x: float | None = None,
                        to_y: float | None = None,
                        min_confidence: float | None = None,
                        debug: bool = False,
                        trace: bool = True) -> Box | None:
        """用多模态大模型在截图中定位模板图片。

        把模板图与当前截图一起发送给支持图像输入的对话模型，要求其返回结构化 JSON
        （是否命中、相对外接矩形、可信度、理由），再换算成窗口坐标，可作为 ``locate``
        在缩放、半透明遮罩、动态特效下失效时的兜底。

        模型与接口在设置的“多模态视觉定位”中配置（``settings.json`` 的 ``advanced.llmVision`` 段），
        未启用或缺少接口地址/模型时直接返回 ``None``。

        Args:
            template (str): 模板图片路径，与 ``locate`` 使用同一套资源。
            description (str, optional): 额外的目标说明，例如“金色描边的出战按钮”。
            from_x/from_y/to_x/to_y (float, optional): 仅在该窗口比例区域内查找。
            min_confidence (float, optional): 模型可信度低于该值时视为未找到。
            debug (bool): 是否把标注了定位结果的截图保存到 ``log/ocr``。
                开发者模式下勾选“保存 OCR 图片”时也会自动保存。默认为 False。
            trace (bool): 是否输出调试信息。默认为 True。
        Returns:
            Box | None: 命中返回窗口坐标下的外接矩形；未命中、未配置或调用失败返回 None。
        """
        def _llm_box(screenshot: Image, box: tuple[float, float, float, float]) -> tuple[int, int, int, int]:
            """把归一化矩形换算成截图内的像素坐标 (left, top, right, bottom)。"""
            x1, y1, x2, y2 = box
            return (round(x1 * screenshot.width), round(y1 * screenshot.height),
                    round(x2 * screenshot.width), round(y2 * screenshot.height))

        def _save_llm_vision_debug(screenshot: Image, box: tuple[int, int, int, int] | None,
                                label: str, *, found: bool) -> None:
            """保存标注了 LLM 定位结果的截图，便于排查模型判断。"""
            try:
                LogsOCRDir.mkdir(parents=True, exist_ok=True)
                path = LogsOCRDir / f"llm_vision_{time.time_ns()}.png"
                _annotate_llm_vision_image(screenshot, box, label, found=found).save(path)
                logger.debug(f"LLM 视觉定位调试图已保存：{path}")
            except Exception as error:
                logger.warning(f"保存 LLM 视觉定位调试图失败：{error}")
                
        if self.stop_event is not None and self.stop_event.is_set():
            raise ThreadStoppedError("Operation stopped")
        client = self.llm_vision
        if not client.enabled:
            if trace:
                logger.warning("未启用多模态视觉定位或缺少接口地址/模型配置，跳过")
            return None
        if not Path(template).exists():
            raise FileNotFoundError("无法找到或读取文件 " + template)
        save_debug = debug or self.is_save_ocr_image
        try:
            screenshot = self.screenshot(from_x=from_x, from_y=from_y, to_x=to_x, to_y=to_y)
            with PILImage.open(template) as image:
                template_image = image.convert("RGB")
            result = client.locate(template_image, screenshot, description=description or "")
        except (CloudGameFrameError, ThreadStoppedError):
            raise
        except llm_vision.LlmVisionError as error:
            if trace:
                logger.warning(f"LLM 视觉定位失败：{error}")
            return None
        except Exception as error:  # 编码/网络等异常不应中断任务
            if trace:
                logger.warning(f"LLM 视觉定位异常：{type(error).__name__}: {error}")
            return None
        name = Path(template).stem
        reason = result.reason[:60]
        confidence = "N/A" if result.confidence is None else f"{result.confidence:.2f}"
        if not result.found or result.box is None:
            if trace:
                logger.debug(f"LLM 未定位到 {template}：{result.reason}")
            if save_debug:
                _save_llm_vision_debug(screenshot, None, f"LLM 未找到 {name}：{reason}", found=False)
            return None
        if min_confidence is not None and (result.confidence or 0.0) < min_confidence:
            if trace:
                logger.debug(f"LLM 定位可信度不足（{result.confidence} < {min_confidence}）：{template}")
            if save_debug:
                _save_llm_vision_debug(screenshot, _llm_box(screenshot, result.box),
                                           f"LLM 可信度不足 {name} {confidence}：{reason}", found=False)
            return None
        local_box = _llm_box(screenshot, result.box)
        offset_x = int((from_x or 0.0) * self.window_context.width)
        offset_y = int((from_y or 0.0) * self.window_context.height)
        box = Box(offset_x + local_box[0], offset_y + local_box[1],
                  max(1, local_box[2] - local_box[0]), max(1, local_box[3] - local_box[1]),
                  source=template)
        if save_debug:
            _save_llm_vision_debug(screenshot, local_box, f"LLM {name} {confidence}：{reason}", found=True)
        if trace:
            logger.info(f"LLM 定位 {template} -> {box}（可信度 {result.confidence}）：{result.reason}")
        return box

    def ocr(self,
            from_x: float | None = None,
            from_y: float | None = None,
            to_x: float | None = None,
            to_y: float | None = None,
            grayscale: bool = True,
            confidence: float | None = None,
            trace: bool = True) -> list[tuple[list[tuple[int, int]], str, float]] | None:
        """执行 OCR 文字识别

        考虑使用 ocr_match 或 ocr_match_any 方法来处理文本匹配和位置获取，而不是直接使用此方法。
        Args:
            from_x (float, optional): 起始点X坐标比例 (0-1)，相对于窗口左上角
            from_y (float, optional): 起始点Y坐标比例 (0-1)，相对于窗口左上角
            to_x (float, optional): 结束点X坐标比例 (0-1)，相对于窗口左上角
            to_y (float, optional): 结束点Y坐标比例 (0-1)，相对于窗口左上角
            grayscale (bool, optional): 是否将截图转换为灰度图像，可提升识别稳定性。默认为True。
            confidence (float | None, optional): 结果过滤置信度阈值 (0-1)，为 None 时使用
                ``self.ocr_confidence``；低于该值的结果会被丢弃。
            trace (bool, optional): 是否打印调试信息。默认为True。
        Returns:
            list[tuple[list[tuple[int, int]], str, float]] | None: OCR 引擎返回的原始结果，
                每项为 (四点多边形坐标, 文本, 置信度)。发生错误或未识别到任何文本时返回 None。
        Raises:
            ValueError: 如果坐标比例参数不完整或不在0-1范围内
        """
        if self.stop_event is not None and self.stop_event.is_set():
            raise ThreadStoppedError("Operation stopped")
        ocr_confidence = self.ocr_confidence if confidence is None else confidence
        try:
            screenshot = self.screenshot(from_x=from_x, from_y=from_y, to_x=to_x, to_y=to_y)
            if screenshot is None:
                raise RuntimeError("Failed to capture screenshot for OCR")
            screenshot = screenshot.convert("L") if grayscale else screenshot
            # noinspection PyTypeChecker
            rapid_output: RapidOCROutput = self.ocr_engine(screenshot, use_det=True, use_cls=False,  # pyright: ignore[reportAssignmentType, reportArgumentType]
                                                           use_rec=True)
            if rapid_output.txts is None:
                result = None
            else:
                # noinspection PyTypeChecker
                result = [(box.tolist(), text, score) for box, text, score in
                          zip(rapid_output.boxes, rapid_output.txts, rapid_output.scores) if # pyright: ignore[reportArgumentType]
                          score > ocr_confidence]
            if self.is_save_ocr_image:
                _annotate_ocr_image(screenshot, result).save(LogsOCRDir / f"{time.time_ns()}.png")
            if trace:
                logger.debug(f"OCR Result: {result}")
            return result
        except (CloudGameFrameError, ThreadStoppedError):
            raise
        except Exception as e:
            if trace:
                logger.trace(f"OCR Error: {e}")
            return None

    def ocr_match(self,
                  text: str | StrMatcher,
                  confidence: float | None = None,
                  *,
                  from_x: float | None = None,
                  from_y: float | None = None,
                  to_x: float | None = None,
                  to_y: float | None = None,
                  trace: bool = True) -> Box | None:
        """OCR识别并匹配指定文本，返回文本位置

        Args:
            text (str | StrMatcher): 要匹配的文本（按包含关系匹配）或自定义匹配器
            confidence (float | None, optional): 识别置信度阈值，为 None 时使用
                ``self.ocr_confidence``。
            from_x (float, optional): 识别区域起始x坐标比例(0-1)。
            from_y (float, optional): 识别区域起始y坐标比例(0-1)。
            to_x (float, optional): 识别区域结束x坐标比例(0-1)。
            to_y (float, optional): 识别区域结束y坐标比例(0-1)。
            trace (bool, optional): 是否打印调试信息。默认为True。
        Returns:
            Box | None: 找到的文本位置，如果未找到则返回None。
        """
        boxes = self.ocr_boxes(from_x=from_x, from_y=from_y, to_x=to_x, to_y=to_y,
                               confidence=confidence, trace=trace)
        if not boxes:
            return None
        matcher = ContainsMatcher(text) if isinstance(text, str) else text
        for box in boxes:
            if matcher.match(box.source):
                return box
        if trace:
            logger.debug(f"OCR Result not match text: {text}")
        return None

    def ocr_match_any(self,
                      texts: Sequence[str | StrMatcher],
                      confidence: float | None = None,
                      *,
                      from_x: float | None = None,
                      from_y: float | None = None,
                      to_x: float | None = None,
                      to_y: float | None = None,
                      trace: bool = True) -> tuple[int, Box | None]:
        """OCR识别并匹配任意指定文本，返回文本索引和位置

        Args:
            texts (Sequence[str | StrMatcher]): 要匹配的文本（按包含关系匹配）或自定义匹配器列表
            confidence (float | None, optional): 识别置信度阈值，为 None 时使用
                ``self.ocr_confidence``。
            from_x (float, optional): 识别区域起始x坐标比例(0-1)。
            from_y (float, optional): 识别区域起始y坐标比例(0-1)。
            to_x (float, optional): 识别区域结束x坐标比例(0-1)。
            to_y (float, optional): 识别区域结束y坐标比例(0-1)。
            trace (bool, optional): 是否打印调试信息。默认为True。
        Returns:
            tuple[int, Box | None]: 找到的文本索引和位置，如果未找到则返回-1和None
        """
        boxes = self.ocr_boxes(from_x=from_x, from_y=from_y, to_x=to_x, to_y=to_y,
                               confidence=confidence, trace=trace)
        if not boxes:
            return -1, None
        for index, text in enumerate(texts):
            matcher = ContainsMatcher(text) if isinstance(text, str) else text
            for box in boxes:
                if matcher.match(box.source):
                    return index, box
        if trace:
            logger.debug(f"OCR Result not match any text: {texts}")
        return -1, None

    def ocr_boxes(self,
                  from_x: float | None = None,
                  from_y: float | None = None,
                  to_x: float | None = None,
                  to_y: float | None = None,
                  grayscale: bool = True,
                  confidence: float | None = None,
                  trace: bool = True) -> list[Box] | None:
        """执行 OCR 文字识别，返回窗口坐标系下的 Box 列表

        与 ocr() 行为相同，但返回的 Box 坐标已转换为窗口坐标系，
        可直接用于 click_box 等操作，无需再调用 ocr_match。

        Args:
            from_x (float, optional): 起始点X坐标比例 (0-1)，相对于窗口左上角
            from_y (float, optional): 起始点Y坐标比例 (0-1)，相对于窗口左上角
            to_x (float, optional): 结束点X坐标比例 (0-1)，相对于窗口左上角
            to_y (float, optional): 结束点Y坐标比例 (0-1)，相对于窗口左上角
            grayscale (bool, optional): 是否将截图转换为灰度图像。默认为True。
            confidence (float, optional): 识别置信度。默认为None。
            trace (bool, optional): 是否打印调试信息。默认为True。
        Returns:
            list[Box] | None: Box列表，每个Box包含识别到的文本(source字段)和窗口坐标。
                              如果未识别到任何文本或发生错误，返回None。
        """
        results = self.ocr(from_x=from_x, from_y=from_y, to_x=to_x, to_y=to_y,
                           grayscale=grayscale, confidence=confidence, trace=trace)
        if not results:
            return None
        offset_x = int(self.window_context.width * from_x) if from_x is not None else 0
        offset_y = int(self.window_context.height * from_y) if from_y is not None else 0
        boxes = []
        for result in results:
            left, top = result[0][0]
            width = result[0][2][0] - left
            height = result[0][2][1] - top
            boxes.append(Box(left + offset_x, top + offset_y, width, height, source=result[1]))
        return boxes

    def wait_ocr(self, text: str | StrMatcher,
                 confidence: float | None = None,
                 interval: float = 0.5,
                 timeout: float = 10,
                 *args: Any,
                 **kwargs: Any) -> Box | None:
        """等待OCR识别到指定文本

        Args:
            text (str | StrMatcher): 要匹配的文本或匹配器
            confidence (float | None, optional): 识别置信度阈值，为 None 时使用
                ``self.ocr_confidence``。
            interval (float, optional): 检查间隔时间，单位秒。默认值为0.5秒。
            timeout (float, optional): 超时时间，单位秒。默认值为10秒。
            *args: 传递给ocr_match的其他位置参数。
            **kwargs: 传递给ocr_match的其他关键字参数。
        Returns:
            Box | None: 找到的文本位置；超时或未找到时返回 None。
        """
        start_time = time.time()
        while time.time() - start_time < timeout:
            box = self.ocr_match(text, confidence, *args, **kwargs)
            if box is not None:
                return box
            time.sleep(interval)
        logger.debug(f"Timeout: '{text}' -> NotFound in {timeout} seconds")
        return None

    def wait_ocr_any(self,
                     texts: Sequence[str | StrMatcher],
                     confidence: float | None = None,
                     interval: float = 0.5,
                     timeout: float = 10,
                     *args: Any,
                     **kwargs: Any) -> tuple[int, Box | None]:
        """等待OCR识别到任意指定文本

        Args:
            texts (Sequence[str | StrMatcher]): 要匹配的文本或匹配器列表
            confidence (float | None, optional): 识别置信度阈值，为 None 时使用
                ``self.ocr_confidence``。
            interval (float, optional): 检查间隔时间，单位秒。默认值为0.5秒。
            timeout (float, optional): 超时时间，单位秒。默认值为10秒。
            *args: 传递给ocr_match_any的其他位置参数。
            **kwargs: 传递给ocr_match_any的其他关键字参数。
        Returns:
            tuple[int, Box | None]: 找到的文本索引和位置；超时或未找到时返回 ``(-1, None)``
        """
        start_time = time.time()
        while time.time() - start_time < timeout:
            index, box = self.ocr_match_any(texts, confidence, *args, **kwargs)
            if index != -1:
                return index, box
            time.sleep(interval)
        logger.debug(f"Timeout: '{texts}' -> NotFound in {timeout} seconds")
        return -1, None

    def detect_color(self,
                     hsv_lower: tuple[int, int, int],
                     hsv_upper: tuple[int, int, int],
                     *,
                     from_x: float | None = None,
                     from_y: float | None = None,
                     to_x: float | None = None,
                     to_y: float | None = None,
                     min_area: int = 500,
                     max_targets: int = 1,
                     sort_by: ContourSort = ContourSort.AREA_DESC,
                     trace: bool = True,
                     **kwargs: Any) -> list[Box]:
        """按 HSV 颜色范围检测目标

        截取窗口画面后，通过 HSV 色彩过滤检测目标位置。
        坐标系与 locate/ocr_boxes 一致，可直接用于 click_box。

        Args:
            hsv_lower (tuple[int, int, int]): HSV 下界 (H 0-179, S 0-255, V 0-255)
            hsv_upper (tuple[int, int, int]): HSV 上界
            from_x/from_y/to_x/to_y (float, optional): 截图区域比例 (0-1)，默认全图
            min_area (int): 最小有效轮廓面积（像素）。默认 500
            max_targets (int): 最多返回目标数，0 = 返回全部。默认 1
            sort_by (ContourSort): 多目标排序方式。默认按面积降序
            trace (bool): 是否打印调试信息。默认 True
            **kwargs: 传递给 ColorTargetDetector 的其他参数
                      (max_area, open_kernel, close_kernel, blur_size,
                       min_aspect_ratio, max_aspect_ratio, fallback_hsv_ranges 等)
        Returns:
            list[Box]: 检测到的目标列表。未检测到返回空列表
        """
        if self.stop_event is not None and self.stop_event.is_set():
            raise ThreadStoppedError("颜色检测中断", "线程已停止")
        try:
            screenshot = self.screenshot(from_x=from_x, from_y=from_y, to_x=to_x, to_y=to_y)
            frame = _to_bgr(screenshot)
            detector = ColorTargetDetector(
                hsv_lower=hsv_lower, hsv_upper=hsv_upper,
                min_area=min_area, max_targets=max_targets, sort_by=sort_by,
                **kwargs,
            )
            results = detector.detect(frame)
            offset_x = int(self.window_context.width * from_x) if from_x is not None else 0
            offset_y = int(self.window_context.height * from_y) if from_y is not None else 0
            boxes = [
                Box(r.bbox_x + offset_x, r.bbox_y + offset_y, r.bbox_w, r.bbox_h,
                    source=f"color({r.area:.0f},{r.confidence:.2f})")
                for r in results if r.found
            ]
            if trace:
                logger.debug(f"DetectColor: HSV {hsv_lower}-{hsv_upper} -> {len(boxes)} targets")
            return boxes
        except (CloudGameFrameError, ThreadStoppedError):
            raise
        except Exception as e:
            if trace:
                logger.trace(f"DetectColor error: {e}")
            return []

    def wait_color(self,
                   hsv_lower: tuple[int, int, int],
                   hsv_upper: tuple[int, int, int],
                   timeout: float = 10,
                   interval: float = 0.5,
                   *,
                   from_x: float | None = None,
                   from_y: float | None = None,
                   to_x: float | None = None,
                   to_y: float | None = None,
                   min_area: int = 500,
                   trace: bool = True,
                   **kwargs: Any) -> Box | None:
        """等待 HSV 颜色目标出现

        Args:
            hsv_lower (tuple[int, int, int]): HSV 下界
            hsv_upper (tuple[int, int, int]): HSV 上界
            timeout (float): 超时时间（秒）。默认 10
            interval (float): 检查间隔（秒）。默认 0.5
            from_x/from_y/to_x/to_y (float, optional): 截图区域比例 (0-1)
            min_area (int): 最小轮廓面积。默认 500
            trace (bool): 是否打印调试信息。默认 True
            **kwargs: 传递给 detect_color 的其他参数
        Returns:
            Box | None: 找到的目标位置，超时返回 None
        """
        start_time = time.time()
        while time.time() - start_time < timeout:
            boxes = self.detect_color(
                hsv_lower, hsv_upper,
                from_x=from_x, from_y=from_y, to_x=to_x, to_y=to_y,
                min_area=min_area, trace=trace, **kwargs,
            )
            if boxes:
                return boxes[0]
            time.sleep(interval)
        if trace:
            logger.debug(f"Timeout: wait_color HSV {hsv_lower}-{hsv_upper} -> NotFound in {timeout}s")
        return None

    @abstractmethod
    def click_point(self, x: int | float, y: int | float, x_offset: int | float = 0, y_offset: int | float = 0,
                    after_sleep: float = 0, tag: str = "", trace: bool = True, mode: str = "auto") -> bool:
        """点击指定位置

        如果x和y是整数，则直接点击坐标(x, y)
        如果x和y是浮点数，则将其转换为相对于窗口区域的坐标
        Args:
            x (int | float): 点击位置的x坐标
            y (int | float): 点击位置的y坐标
            x_offset (int | float, optional): x偏移量(px)或百分比(float)。默认值为0。
            y_offset (int | float, optional): y偏移量(px)或百分比(float)。默认值为0。
            after_sleep (float, optional): 点击后等待时间，单位秒。默认值为0。
            tag (str, optional): 日志标记。默认值为空字符串。
            trace (bool): 是否打印日志
            mode (str, optional): 坐标模式。"auto"按类型推断（默认）；"abs"强制按绝对像素；
                "rel"强制按窗口相对比例。默认值为"auto"。
        Returns:
            bool: 点击成功返回True，否则返回False
        """
        ...

    def click_box(self, box: Box | None, x_offset: int | float = 0, y_offset: int | float = 0,
                  after_sleep: float = 0) -> bool:
        """点击Box区域中心
        
        计算box中心点坐标并调用click_point方法进行点击
        Args:
            box (Box): Box对象，表示要点击的区域
            x_offset (int | float, optional): x偏移量(px)或百分比(float)。默认值为0。
            y_offset (int | float, optional): y偏移量(px)或百分比(float)。默认值为0。
            after_sleep (float, optional): 点击后等待时间，单位秒。默认值为0。
        Returns:
            bool: 点击成功返回True，否则返回False
        """
        if box is None:
            logger.debug("Click box failed: Box is None")
            return False
        x, y = box.center
        logger.debug(
            f"Click box center:({x}, {y}), source: {box.source}, offset:({x_offset}, {y_offset}), wait {after_sleep}s")
        return self.click_point(x, y, x_offset, y_offset, after_sleep, trace=False)

    def click_img(self, template: str, x_offset: int | float = 0, y_offset: int | float = 0,
                  after_sleep: float = 0, retry: int = 0, retry_interval: float = 0.5) -> bool:
        """查找图片并点击其中心位置，可选重试直到图片消失
        
        先调用locate方法查找图片位置，如果找到则调用click_box方法点击；
        每次点击后把鼠标移到窗口左上角再重新检测，模板消失即视为点击生效。
        Args:
            template (str): 模板图片路径
            x_offset (int | float, optional): x偏移量(px)或百分比(float)。默认值为0。
            y_offset (int | float, optional): y偏移量(px)或百分比(float)。默认值为0。
            after_sleep (float, optional): 点击后等待时间，单位秒。默认值为0。
            retry (int, optional): 点击后最多重试的次数，0 表示只点击一次。默认值为0。
            retry_interval (float, optional): 每次重试前的等待时间，单位秒。默认值为0.5。
        Returns:
            bool: 点击成功返回True；模板始终未出现时返回False
        """
        retry = max(0, retry)
        for attempt in range(retry + 1):
            box = self.locate(template)
            if box is None:
                # 点击后模板消失说明已生效；首次就找不到则视为失败
                return attempt > 0
            if attempt > 0:
                logger.debug(f"Retry click image: {template} ({attempt}/{retry})")
            self.click_box(box, x_offset, y_offset, after_sleep)
            if attempt < retry:
                self.move_to(0, 0, trace=False)
                if retry_interval > 0:
                    self.sleep(retry_interval)
        return True

    def wait_img(self, template: str, timeout: int = 10, interval: float = 0.5) -> Box | None:
        """等待模板图片出现
        
        Args:
            template (str): 模板图片路径
            timeout (int, optional): 超时时间，单位秒。默认值为10秒。
            interval (float, optional): 检查间隔时间，单位秒。默认值为0.5秒。
        Returns:
            Box | None: 找到的图片位置；超时或未找到时返回 None。
        """
        start_time = time.time()
        logger.debug(f"Waiting for image: {template}")
        while time.time() - start_time < timeout:
            box = self.locate(template)
            if box is not None:
                return box
            time.sleep(interval)
        logger.debug(f"Timeout: {template} -> NotFound in {timeout} seconds")
        return None

    def wait_any_img(self, templates: list[str], timeout: int | float = 10, interval: float = 0.5, trace: bool = True) -> tuple[
        int, Box | None]:
        """等待任意一张图片出现
        
        Args:
            templates (list[str]): 模板图片路径列表
            timeout (int, optional): 超时时间，单位秒。默认值为10秒。
            interval (float, optional): 检查间隔时间，单位秒。默认值为0.5秒。
            trace (bool, optional): 是否打印调试信息。默认为True。
        Returns:
            tuple[int, Box | None]: 按传入顺序找到的第一张图片的索引与位置；
                超时后返回 ``(-1, None)``。
        """
        start_time = time.time()
        while time.time() - start_time < timeout:
            index, box = self.locate_any(templates, trace=trace)
            if index != -1:
                return index, box
            time.sleep(interval)
        logger.debug(f"Timeout: {templates} -> NotFound in {timeout} seconds")
        return -1, None

    def rectangle_detect(self,
                         min_w: int, max_w: int, min_h: int, max_h: int,
                         *,
                         canny_threshold: tuple[int, int] = (30, 90),
                         gaussian_ksize: tuple[int, int] = (5, 5),
                         from_x: float | None = None, from_y: float | None = None,
                         to_x: float | None = None, to_y: float | None = None,
                         trace: bool = False) -> list[Box]:
        """在指定区域检测矩形
        
        Args:
            min_w (int): 最小矩形宽度。
            max_w (int): 最大矩形宽度。
            min_h (int): 最小矩形高度。
            max_h (int): 最大矩形高度。
            canny_threshold (tuple[int, int], optional): Canny边缘检测阈值。默认值为(30, 90)。
            gaussian_ksize (tuple[int, int], optional): 高斯模糊核大小。默认值为(5, 5)。
            from_x (float, optional): 搜索区域起始 X 坐标比例 (0-1)。
            from_y (float, optional): 搜索区域起始 Y 坐标比例 (0-1)。
            to_x (float, optional): 搜索区域结束 X 坐标比例 (0-1)。
            to_y (float, optional): 搜索区域结束 Y 坐标比例 (0-1)。
            trace (bool, optional): 是否将标注框与边缘图拼接后保存到日志目录，便于排查。
                默认为False。
        Returns:
            list[Box]: 尺寸落在 [min_w, max_w] × [min_h, max_h] 范围内的矩形框列表；
                未检测到或发生错误时返回空列表。
        """
        if self.stop_event is not None and self.stop_event.is_set():
            raise ThreadStoppedError("矩形检测中断", "线程已停止")
        try:
            screenshot = self.screenshot(from_x=from_x, from_y=from_y, to_x=to_x, to_y=to_y)
            img = cv2.cvtColor(np.array(screenshot), cv2.COLOR_RGB2BGR)
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            blur = cv2.GaussianBlur(gray, gaussian_ksize, 0)
            edged = cv2.Canny(blur, *canny_threshold, apertureSize=3, L2gradient=True)
            contours, _ = cv2.findContours(edged.copy(), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

            result = []
            for cnt in contours:
                x, y, sw, sh = cv2.boundingRect(cnt)
                if min_w < sw < max_w and min_h < sh < max_h:
                    cv2.rectangle(img, (x, y), (x + sw, y + sh), (0, 255, 0), 2)
                    cv2.putText(img, f"{sw}x{sh}", (x, max(y - 5, 12)),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 0), 1)
                    left, top = x, y
                    if from_x is not None and from_y is not None:
                        left += int(from_x * self.window_context.width)
                        top += int(from_y * self.window_context.height)
                    result.append(Box(left, top, sw, sh, source="rectangle_detect"))

            if trace:
                # 左侧为标注框结果，右侧为 Canny 边缘图，拼接成一张调试图保存
                combined = np.hstack([img, cv2.cvtColor(edged, cv2.COLOR_GRAY2BGR)])
                cv2.imwrite(str(LogsOCRDir / f"rectangle_detect_{int(time.time())}.png"), combined)

            return result
        except (CloudGameFrameError, ThreadStoppedError):
            raise
        except Exception as e:
            logger.trace(f"Rectangle detect error: {e}")
            return []

    @staticmethod
    def wait_any(conditions: list[Waitable], timeout: int = 10, interval: float = 0.5) -> tuple[int, Box | None | tuple[int, Box | None]]:
        """等待任意条件满足

        Args:
            conditions (list[Waitable]): 条件列表，每个条件为无参可调用对象，
                返回 Box/None，或返回 ``(索引, Box)`` 元组（``-1`` 表示未满足）。
            timeout (int, optional): 超时时间，单位秒。默认值为10秒
            interval (float, optional): 检查间隔时间，单位秒。默认值为0.5秒
        Returns:
            tuple[int, Box | None | tuple[int, Box | None]]: 第一个满足条件的索引及其返回值；
                超时未满足任何条件时返回 ``(-1, None)``。
        """
        start_time = time.time()
        while time.time() - start_time < timeout:
            for index, condition in enumerate(conditions):
                result = condition()
                if isinstance(result, tuple):
                    if result[0] != -1:
                        return index, result
                    continue  # 元组结果为 (-1, ...) 表示未找到，继续检查下一个条件
                if result is not None:
                    return index, result
            time.sleep(interval)
        logger.debug(f"Timeout: wait_any conditions -> NotFound in {timeout} seconds")
        return -1, None

    @abstractmethod
    def press_key(self, key: str, presses: int = 1, interval: float = 0, wait: float = 0, trace: bool = True) -> bool:
        """按下按键

        Args:
            key: 按键名称，支持组合键，如 "a"、"ctrl+c"、"ctrl+shift+s"
            presses: 按下次数
            interval: 按键间隔时间(如果填入,程序会间隔interval秒再按下按键)
            wait: 首次按下按键前的等待时间
            trace: 是否打印调试信息
        Returns:
            按键成功返回True，否则返回False
        """
        ...

    @abstractmethod
    def hold_key(self, key: str, duration: float = 0, trace: bool = True) -> bool:
        """按住按键一段时间后释放。

        Args:
            key: 按键名称，支持组合键，如 "a"、"ctrl+shift"。
            duration: 按住时长（秒）；为 0 时按下后立即抬起。
            trace: 是否打印调试信息。

        Returns:
            bool: 按键成功返回 True，否则返回 False。
        """
        ...

    @abstractmethod
    def key_down(self, key: str, trace: bool = True) -> bool:
        """按下按键并保持（不自动抬起），与 key_up 配对使用。

        Args:
            key: 按键名称，如 "a"、"ctrl"。
            trace: 是否打印调试信息。

        Returns:
            bool: 按键成功返回 True，否则返回 False。
        """
        ...

    @abstractmethod
    def key_up(self, key: str, trace: bool = True) -> bool:
        """抬起由 key_down 按下的按键。

        Args:
            key: 按键名称，如 "a"、"ctrl"。
            trace: 是否打印调试信息。

        Returns:
            bool: 抬起成功返回 True，否则返回 False。
        """
        ...

    @staticmethod
    def sleep(seconds: float) -> None:
        """等待指定秒数。

        Args:
            seconds (float): 等待时长，单位为秒。
        """
        time.sleep(seconds)

    @abstractmethod
    def copy(self, text: str) -> None:
        """将文本复制到剪贴板。

        Args:
            text (str): 要复制的文本。
        """
        ...

    @abstractmethod
    def paste(self) -> None:
        """将剪贴板内容粘贴到当前焦点位置。"""
        ...

    @abstractmethod
    def move_rel(self, x_offset: int, y_offset: int, trace: bool = True) -> bool:
        """相对当前位置移动光标。

        Args:
            x_offset (int): X 轴偏移量。
            y_offset (int): Y 轴偏移量。
            trace (bool): 是否打印调试信息。默认为 True。

        Returns:
            bool: 如果移动成功则返回 True，否则返回 False。
        """
        ...

    @abstractmethod
    def move_to(self, x: int | float, y: int | float, duration: float = 0.0, trace: bool = True) -> bool:
        """将鼠标移动到指定位置。

        Args:
            x (int | float): X 坐标。
            y (int | float): Y 坐标。
            duration (float): 移动持续时间，单位为秒。
            trace (bool): 是否打印调试信息。默认为 True。
        Returns:
            bool: 如果移动成功则返回 True，否则返回 False。
        """
        ...

    @abstractmethod
    def mouse_down(self, x: int | float, y: int | float, trace: bool = True, button: str = "left") -> bool:
        """按下鼠标按钮。

        Args:
            x (int | float): X 坐标。
            y (int | float): Y 坐标。
            trace (bool): 是否打印调试信息。默认为 True。
            button (str): 鼠标按钮，可选 left | middle | right。默认为 left。
        Returns:
            bool: 如果按下成功则返回 True，否则返回 False。
        """
        ...

    @abstractmethod
    def mouse_up(self, x: int | float | None = None, y: int | float | None = None, trace: bool = True,
                 button: str = "left") -> bool:
        """释放鼠标按钮。

        Args:
            x (int | float | None): X 坐标；为 None 时在当前位置释放。
            y (int | float | None): Y 坐标；为 None 时在当前位置释放。
            trace (bool): 是否打印调试信息。默认为 True。
            button (str): 鼠标按钮，可选 left | middle | right。默认为 left。
        Returns:
            bool: 如果释放成功则返回 True，否则返回 False。
        """
        ...

    @abstractmethod
    def scroll(self, clicks: int, x: int | float | None = None, y: int | float | None = None, trace: bool = True) -> bool:
        """滚动鼠标滚轮指定次数。

        Args:
            clicks (int): 滚动点击次数。正数表示向上滚动，负数表示向下滚动。
            x (int | float | None): X 坐标。如果为 None，则使用当前鼠标位置。
            y (int | float | None): Y 坐标。如果为 None，则使用当前鼠标位置。
            trace (bool): 是否打印调试信息。默认为 True。

        Returns:
            bool: 如果滚动成功则返回 True，否则返回 False。
        """
        ...

    def drag_to(self,
                from_x: int | float,
                from_y: int | float,
                to_x: int | float,
                to_y: int | float,
                duration: float = 0.5,
                trace: bool = True) -> bool:
        """按下鼠标并从起点拖动到终点，随后释放。

        起点与终点坐标规则同 ``click_point``：int 为绝对像素，float 为窗口比例。

        Args:
            from_x (int | float): 拖动起点 X 坐标。
            from_y (int | float): 拖动起点 Y 坐标。
            to_x (int | float): 拖动终点 X 坐标。
            to_y (int | float): 拖动终点 Y 坐标。
            duration (float): 拖动持续时间，单位为秒。
            trace (bool): 是否打印调试信息。默认为 True。
        Returns:
            bool: 如果拖动成功则返回 True，否则返回 False。
        """
        self.mouse_down(from_x, from_y, trace=trace)
        self.move_to(to_x, to_y, duration, trace=trace)
        self.mouse_up(trace=trace)
        return True

    @staticmethod
    def do_while(action: Callable[[], Any], condition: Callable[[], bool], interval: float = 0.5,
                 max_iterations: int = 50) -> bool:
        """先执行一次操作，再在条件成立时重复执行（do-while 语义）。

        流程：执行 ``action`` → 等待 ``interval`` → 检查 ``condition``；
        条件成立且未达 ``max_iterations`` 时继续循环。

        Args:
            action (Callable[[], Any]): 操作函数，返回值会被忽略。
            condition (Callable[[], bool]): 条件函数，返回 True 时继续循环。
            interval (float): 每次检查条件前的等待时间，单位为秒。默认为 0.5。
            max_iterations (int): 最大迭代次数，防止条件永真时无限循环。默认为 50。

        Returns:
            bool: 因条件不再成立而退出返回 True；达到最大迭代次数返回 False。
        """
        iterations = 0
        action()
        time.sleep(interval)
        while condition() and iterations < max_iterations:
            action()
            time.sleep(interval)
            iterations += 1
        return iterations != max_iterations

    def active_window(self):
        """将目标窗口切换到前台。

        基类为空实现（云游戏等无窗口场景无需处理），本地实现会调用系统 API 激活窗口。
        """
        ...

    @property
    def hwnd(self) -> int:
        """目标窗口句柄，无窗口句柄的实现（如云游戏）返回 0"""
        return 0
