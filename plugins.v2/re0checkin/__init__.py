from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from apscheduler.triggers.cron import CronTrigger
from pytz import timezone as pytz_timezone

from app.core.config import settings
from app.core.event import Event, eventmanager
from app.log import logger
from app.plugins import _PluginBase
from app.schemas import NotificationType
from app.schemas.types import EventType
from app.scheduler import Scheduler

from .browser import configure_paths, is_negative_checkin_result
from .job import run_checkin_once
from .scheduler import KEY_HISTORY, KEY_LAST_DONE, KEY_NEXT_RUN, make_scheduler_tick

# 签到历史保留条数
_HISTORY_MAX = 200

_CHECKIN_MODE_OPTIONS = [
    {"title": "每日签到", "value": "daily"},
    {"title": "赌狗签到", "value": "gamble"},
]


class Re0Checkin(_PluginBase):
    # 插件名称
    plugin_name = "RE0签到"
    # 插件描述
    plugin_desc = "独立轻量 RE0(re0.me) 每日/赌狗签到，支持随机时间窗与 Cloudflare 浏览器自动化"
    # 插件图标
    plugin_icon = "https://chn.picui.cn/15109/2026/12/30/6b3473a853840.jpg"
    # 插件版本
    plugin_version = "1.0.4"
    # 插件作者
    plugin_author = "liu281657985"
    # 作者主页
    author_url = "https://github.com/liu281657985/Re0Checkin"
    # 插件配置项ID前缀
    plugin_config_prefix = "re0checkin_"
    # 加载顺序
    plugin_order = 28
    # 可使用的用户级别
    auth_level = 1

    # 私有属性
    _enabled: bool = False
    _notify: bool = True
    _username: str = ""
    _password: str = ""
    _checkin_mode: str = "daily"
    _daily_enabled: bool = True
    _gamble_enabled: bool = False
    _time_range: str = "06:00-09:00"
    _onlyonce: bool = False

    def init_plugin(self, config: dict = None):
        self.stop_service()
        configure_paths(self.get_data_path(), Path(settings.TEMP_PATH) / "re0checkin")
        (Path(settings.TEMP_PATH) / "re0checkin").mkdir(parents=True, exist_ok=True)
        self.get_data_path().mkdir(parents=True, exist_ok=True)

        if config:
            self._enabled = bool(config.get("enabled", False))
            self._notify = bool(config.get("notify", True))
            self._username = (config.get("username") or "").strip()
            self._password = (config.get("password") or "").strip()
            self._checkin_mode = self._resolve_checkin_mode(config)
            self._daily_enabled = self._checkin_mode == "daily"
            self._gamble_enabled = self._checkin_mode == "gamble"
            self._time_range = (config.get("time_range") or "06:00-09:00").strip()
            self._onlyonce = bool(config.get("onlyonce", False))
            # 旧版双开关迁移为互斥 checkin_mode，保证表单回显正确
            need_normalize = (
                config.get("checkin_mode") != self._checkin_mode
                or bool(config.get("daily_enabled")) != self._daily_enabled
                or bool(config.get("gamble_enabled")) != self._gamble_enabled
            )
            if need_normalize and not self._onlyonce:
                self.update_config(self._public_config())

        if self._onlyonce:
            self._onlyonce = False
            self.update_config(self._public_config())
            logger.info("【RE0 签到】立即运行一次")
            ok, detail = self._run_once(manual=True, send_notify=True)
            logger.info("【RE0 签到】立即运行结果：%s %s", ok, detail)

    @staticmethod
    def _resolve_checkin_mode(config: dict) -> str:
        """签到模式互斥：优先 checkin_mode；兼容旧版双开关（同时开则每日）。"""
        mode = str(config.get("checkin_mode") or "").strip().lower()
        if mode in ("daily", "gamble"):
            return mode
        daily = bool(config.get("daily_enabled", True))
        gamble = bool(config.get("gamble_enabled", False))
        if gamble and not daily:
            return "gamble"
        return "daily"

    def _public_config(self) -> Dict[str, Any]:
        return {
            "enabled": self._enabled,
            "notify": self._notify,
            "username": self._username,
            "password": self._password,
            "checkin_mode": self._checkin_mode,
            "daily_enabled": self._daily_enabled,
            "gamble_enabled": self._gamble_enabled,
            "time_range": self._time_range,
            "onlyonce": self._onlyonce,
        }

    def _should_schedule(self) -> bool:
        if not self._enabled:
            return False
        if not self._username or not self._password:
            return False
        if not self._daily_enabled and not self._gamble_enabled:
            return False
        return True

    def _resolve_gamble(self, manual: bool) -> bool:
        gamble = bool(self._gamble_enabled)
        if manual and not self._daily_enabled and not self._gamble_enabled:
            gamble = False
            logger.info("【RE0 签到】手动触发：每日/赌狗均未开启，按每日签到执行")
        return gamble

    def _run_once(self, manual: bool = False, send_notify: bool = True) -> Tuple[bool, str]:
        if not self._enabled and not manual:
            return False, "插件未启用"
        if not manual and not self._daily_enabled and not self._gamble_enabled:
            return False, "未启用每日或赌狗签到"
        gamble = self._resolve_gamble(manual)
        ok, detail = run_checkin_once(
            username=self._username,
            password=self._password,
            gamble=gamble,
            notify=self._notify,
            manual=manual,
            send_notify=send_notify,
            save_data=self.save_data,
            post_message=self.post_message,
        )
        self._append_history(ok=ok, detail=detail, gamble=gamble, manual=manual)
        return ok, detail

    def _append_history(
        self,
        *,
        ok: bool,
        detail: str,
        gamble: bool,
        manual: bool,
    ) -> None:
        """写入签到历史，最新在前，超出上限截断。"""
        tz = pytz_timezone(settings.TZ)
        now = datetime.now(tz=tz)
        if ok and is_negative_checkin_result(detail):
            status = "成功(积分减少)"
        elif ok:
            status = "成功"
        else:
            status = "失败"
        record = {
            "time": now.strftime("%Y-%m-%d %H:%M:%S"),
            "type": "赌狗签到" if gamble else "每日签到",
            "trigger": "手动" if manual else "定时",
            "success": bool(ok),
            "status": status,
            "detail": (detail or "").strip() or "-",
        }
        history = self.get_data(KEY_HISTORY) or []
        if not isinstance(history, list):
            history = []
        history.insert(0, record)
        if len(history) > _HISTORY_MAX:
            history = history[:_HISTORY_MAX]
        self.save_data(KEY_HISTORY, history)

    def get_state(self) -> bool:
        return self._enabled

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        return [
            {
                "cmd": "/re0_checkin",
                "event": EventType.PluginAction,
                "desc": "RE0 立即签到",
                "category": "站点",
                "data": {"action": "re0_checkin_manual"},
            }
        ]

    def get_api(self) -> List[Dict[str, Any]]:
        return []

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        return [
            {
                "component": "VForm",
                "content": [
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "enabled",
                                            "label": "启用插件",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "notify",
                                            "label": "发送通知",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "onlyonce",
                                            "label": "立即运行一次",
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "username",
                                            "label": "RE0 用户名/邮箱",
                                            "placeholder": "登录账号",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "password",
                                            "label": "RE0 密码",
                                            "type": "password",
                                            "placeholder": "登录密码",
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSelect",
                                        "props": {
                                            "model": "checkin_mode",
                                            "label": "签到模式",
                                            "items": _CHECKIN_MODE_OPTIONS,
                                            "hint": "每日与赌狗互斥，只能选一种",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 8},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "time_range",
                                            "label": "随机时间窗",
                                            "placeholder": "06:00-09:00",
                                            "hint": "格式 HH:MM-HH:MM，在窗口内随机执行",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12},
                                "content": [
                                    {
                                        "component": "VAlert",
                                        "props": {
                                            "type": "info",
                                            "variant": "tonal",
                                            "text": "依赖 cloakbrowser 或 Playwright。启用后每 5 分钟检查一次，在时间窗内随机签到；也可使用命令 /re0_checkin。签到模式每日/赌狗互斥，只能选择一种。",
                                        },
                                    }
                                ],
                            }
                        ],
                    },
                ],
            }
        ], {
            "enabled": False,
            "notify": True,
            "username": "",
            "password": "",
            "checkin_mode": "daily",
            "daily_enabled": True,
            "gamble_enabled": False,
            "time_range": "06:00-09:00",
            "onlyonce": False,
        }

    def get_page(self) -> List[dict]:
        history = self.get_data(KEY_HISTORY) or []
        if not isinstance(history, list):
            history = []

        tz = pytz_timezone(settings.TZ)
        today = datetime.now(tz=tz).strftime("%Y-%m-%d")
        last_done = self.get_data(KEY_LAST_DONE)
        last_done_text = str(last_done).strip() if last_done else "—"
        next_run_text = self._format_next_run(self.get_data(KEY_NEXT_RUN))
        mode_text = "赌狗签到" if self._checkin_mode == "gamble" else "每日签到"

        success_n = sum(1 for r in history if isinstance(r, dict) and r.get("success"))
        fail_n = sum(1 for r in history if isinstance(r, dict) and not r.get("success"))
        today_n = sum(
            1
            for r in history
            if isinstance(r, dict) and str(r.get("time") or "").startswith(today)
        )
        latest = next((r for r in history if isinstance(r, dict)), None)
        latest_status = str((latest or {}).get("status") or "暂无记录")

        items = []
        for row in history:
            if not isinstance(row, dict):
                continue
            items.append(
                {
                    "time": str(row.get("time") or "—"),
                    "type": str(row.get("type") or "—"),
                    "trigger": str(row.get("trigger") or "—"),
                    "status": str(row.get("status") or "—"),
                    "detail": str(row.get("detail") or "—"),
                }
            )

        summary_cards = [
            self._stat_card("签到模式", mode_text, "mdi-tune-variant", "primary"),
            self._stat_card("上次完成日", last_done_text, "mdi-calendar-check", "info"),
            self._stat_card("下次计划", next_run_text, "mdi-clock-outline", "secondary"),
            self._stat_card("最近结果", latest_status, "mdi-flag-outline", "warning"),
            self._stat_card("今日记录", str(today_n), "mdi-calendar-today", "info"),
            self._stat_card("历史成功", str(success_n), "mdi-check-circle", "success"),
            self._stat_card("历史失败", str(fail_n), "mdi-alert-circle", "error"),
            self._stat_card("历史总数", str(len(items)), "mdi-history", "primary"),
        ]

        body: List[dict] = [
            {
                "component": "VRow",
                "props": {"dense": True, "class": "mb-2"},
                "content": summary_cards,
            }
        ]

        if not rows:
            body.append(
                {
                    "component": "VAlert",
                    "props": {
                        "type": "info",
                        "variant": "tonal",
                        "text": "暂无签到历史。启用插件并执行签到后，记录会显示在这里。",
                    },
                }
            )
            return body

        table_headers = [
            {"text": "时间", "class": "text-start ps-4"},
            {"text": "类型", "class": "text-start ps-4"},
            {"text": "触发", "class": "text-start ps-4"},
            {"text": "状态", "class": "text-start ps-4"},
            {"text": "详情", "class": "text-start ps-4"},
        ]
        header_row = {
            "component": "thead",
            "content": [
                {
                    "component": "th",
                    "props": {"class": header["class"]},
                    "text": header["text"],
                }
                for header in table_headers
            ],
        }
        table_rows = []
        for row in rows:
            success = bool(row.get("success"))
            cells = [
                {"text": str(row.get("time") or "—"), "class": "whitespace-nowrap"},
                {"text": str(row.get("type") or "—"), "class": ""},
                {"text": str(row.get("trigger") or "—"), "class": ""},
                {
                    "text": str(row.get("status") or "—"),
                    "class": "text-success" if success else "text-error",
                },
                {"text": str(row.get("detail") or "—"), "class": ""},
            ]
            row_content = []
            for cell in cells:
                item = {"component": "td", "text": cell["text"]}
                if cell["class"]:
                    item["props"] = {"class": cell["class"]}
                row_content.append(item)
            table_rows.append(
                {"component": "tr", "props": {"class": "text-sm"}, "content": row_content}
            )

        body.append(
            {
                "component": "VCol",
                "props": {"cols": 12},
                "content": [
                    {
                        "component": "div",
                        "props": {"class": "text-subtitle-1 mb-2"},
                        "text": f"签到历史（共 {len(rows)} 条）",
                    },
                    {
                        "component": "VTable",
                        "props": {"hover": True},
                        "content": [
                            header_row,
                            {"component": "tbody", "content": table_rows},
                        ],
                    },
                ],
            }
        )
        return body

    @staticmethod
    def _stat_card(label: str, value: str, icon: str, color: str) -> Dict[str, Any]:
        return {
            "component": "VCol",
            "props": {"cols": 6, "sm": 4, "md": 3},
            "content": [
                {
                    "component": "VCard",
                    "props": {"variant": "tonal", "color": color, "class": "mb-2"},
                    "content": [
                        {
                            "component": "VCardText",
                            "props": {"class": "pa-3"},
                            "content": [
                                {
                                    "component": "div",
                                    "props": {
                                        "class": "d-flex align-center text-caption mb-1"
                                    },
                                    "content": [
                                        {
                                            "component": "VIcon",
                                            "props": {
                                                "size": "small",
                                                "class": "me-1",
                                            },
                                            "text": icon,
                                        },
                                        {"component": "span", "text": label},
                                    ],
                                },
                                {
                                    "component": "div",
                                    "props": {"class": "text-subtitle-1 font-weight-medium"},
                                    "text": value,
                                },
                            ],
                        }
                    ],
                }
            ],
        }

    @staticmethod
    def _format_next_run(raw: Any) -> str:
        if raw is None or raw == "":
            return "—"
        try:
            ts = float(raw)
        except (TypeError, ValueError):
            return str(raw)
        try:
            tz = pytz_timezone(settings.TZ)
            return datetime.fromtimestamp(ts, tz=tz).strftime("%Y-%m-%d %H:%M")
        except Exception:
            return str(raw)

    def get_service(self) -> List[Dict[str, Any]]:
        if not self._should_schedule():
            return []
        tick = make_scheduler_tick(
            should_schedule=self._should_schedule,
            get_time_range=lambda: self._time_range,
            get_data=self.get_data,
            save_data=self.save_data,
            run_once=lambda: self._run_once(manual=False, send_notify=True),
        )
        return [
            {
                "id": "Re0Checkin",
                "name": "RE0签到",
                "trigger": CronTrigger.from_crontab("*/5 * * * *", timezone=settings.TZ),
                "func": tick,
                "kwargs": {},
            }
        ]

    def get_dashboard_meta(self) -> Optional[List[Dict[str, str]]]:
        return None

    def stop_service(self):
        try:
            Scheduler().remove_plugin_job(self.__class__.__name__)
        except Exception as e:
            logger.debug("【RE0 签到】移除定时任务失败：%s", e)

    @eventmanager.register(EventType.PluginAction)
    def re0_checkin_manual(self, event: Event = None):
        """远程命令 /re0_checkin"""
        if not event:
            return
        event_data = event.event_data or {}
        if event_data.get("action") != "re0_checkin_manual":
            return
        logger.info("【RE0 签到】收到远程签到命令")
        ok, detail = self._run_once(manual=True, send_notify=False)
        title = (
            "RE0 手动签到完成但积分减少"
            if ok and is_negative_checkin_result(detail)
            else "RE0 手动签到" + ("成功" if ok else "失败")
        )
        self.post_message(
            channel=event_data.get("channel"),
            source=event_data.get("source"),
            mtype=NotificationType.Plugin,
            title=title,
            text="\n" + detail + "\n",
            userid=event_data.get("user") or event_data.get("userid"),
        )
