from datetime import datetime
from time import sleep
from typing import Callable, Optional, Tuple

from pytz import timezone as pytz_timezone

from app.core.config import settings
from app.log import logger
from app.schemas import NotificationType

from .browser import HDHiveError, HDHivePlaywrightClient, is_negative_checkin_result
from .scheduler import KEY_LAST_DONE

_HDHIVE_CHECKIN_MAX_RETRIES = 3
_HDHIVE_CHECKIN_RETRY_DELAY = 3


def run_checkin_once(
    *,
    username: str,
    password: str,
    gamble: bool = False,
    notify: bool = True,
    manual: bool = False,
    send_notify: bool = True,
    save_data: Optional[Callable[[str, object], None]] = None,
    post_message: Optional[Callable[..., None]] = None,
) -> Tuple[bool, str]:
    """
    使用浏览器自动化登录 RE0 并执行签到。

    :param manual: 远程命令触发时，成功后写入当日已完成标记
    :param send_notify: 是否按通知开关发送插件消息
    :return: (是否成功, 说明文案)
    """
    user = (username or "").strip()
    pwd = (password or "").strip()
    if not user or not pwd:
        msg = "未配置 RE0 账户或密码"
        logger.warning("【RE0 签到】%s", msg)
        return False, msg

    client = HDHivePlaywrightClient(headless=True)
    client.set_credentials(user, pwd)
    try:
        label = "赌狗签到" if gamble else "每日签到"
        ok = False
        detail = ""
        for attempt in range(1, _HDHIVE_CHECKIN_MAX_RETRIES + 1):
            ok, detail = client.checkin(gamble=gamble)
            if ok:
                if is_negative_checkin_result(detail):
                    logger.warning("【RE0 签到】%s 已完成但积分减少：%s", label, detail)
                else:
                    logger.info("【RE0 签到】%s 成功：%s", label, detail)
                if manual and save_data:
                    tz = pytz_timezone(settings.TZ)
                    today_str = datetime.now(tz=tz).strftime("%Y-%m-%d")
                    save_data(KEY_LAST_DONE, today_str)
                break
            if attempt < _HDHIVE_CHECKIN_MAX_RETRIES:
                logger.warning(
                    "【RE0 签到】%s 第 %d/%d 次尝试失败：%s，%d 秒后重试",
                    label,
                    attempt,
                    _HDHIVE_CHECKIN_MAX_RETRIES,
                    detail,
                    _HDHIVE_CHECKIN_RETRY_DELAY,
                )
                sleep(_HDHIVE_CHECKIN_RETRY_DELAY)
            else:
                logger.warning(
                    "【RE0 签到】%s 已重试 %d 次仍失败：%s",
                    label,
                    _HDHIVE_CHECKIN_MAX_RETRIES,
                    detail,
                )

        if send_notify and notify and post_message:
            title = (
                f"RE0 {label} 完成但积分减少"
                if ok and is_negative_checkin_result(detail)
                else f"RE0 {label} {'成功' if ok else '失败'}"
            )
            post_message(
                mtype=NotificationType.Plugin,
                title=title,
                text="\n" + detail + "\n",
            )
        return ok, detail
    except HDHiveError as e:
        logger.error("【RE0 签到】登录异常：%s", e, exc_info=True)
        err = str(e)
        if send_notify and notify and post_message:
            post_message(
                mtype=NotificationType.Plugin,
                title="RE0 签到失败",
                text="\n" + err + "\n",
            )
        return False, err
    except Exception as e:
        logger.error("【RE0 签到】执行异常：%s", e, exc_info=True)
        err = str(e)
        if send_notify and notify and post_message:
            post_message(
                mtype=NotificationType.Plugin,
                title="RE0 签到异常",
                text="\n" + err + "\n",
            )
        return False, err
