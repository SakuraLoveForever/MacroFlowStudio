"""Timed condition plugins with a recognition check and one action run.

The service is UI free: the Qt shell supplies a recognition callback and a
playback callback, and receives state changes through a plain callable.
"""
from __future__ import annotations

import copy
import threading
import time
import traceback
import uuid
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

from macroflow.core.modules import recognition_module_for_key
from macroflow.core.storage import resolve_path
from macroflow.execution.interval_plugin import IntervalConditionPlugin

SETTINGS_KEY = "interval_condition_plugins"
INTERVAL_UNITS = {"h": 3_600_000, "min": 60_000, "s": 1_000}
CONDITION_CATEGORIES = ("switch", "recognition", "workflow_global", "script_global")


def interval_ms(value: object, unit: str) -> int:
    try:
        number, multiplier = Decimal(str(value)), INTERVAL_UNITS[unit]
        if not number.is_finite() or not Decimal(1000) / multiplier <= number <= Decimal(31536000000) / multiplier:
            raise ValueError
        return int(number * multiplier)
    except (InvalidOperation, KeyError, ValueError, OverflowError):
        raise ValueError("间隔须为 1 秒至 365 天") from None


def interval_display(milliseconds: int) -> tuple[str, str]:
    for unit, multiplier in INTERVAL_UNITS.items():
        if milliseconds % multiplier == 0:
            return str(milliseconds // multiplier), unit
    return str(Decimal(milliseconds) / 1000), "s"


def period_ms(hours: object, minutes: object) -> int:
    try:
        hours, minutes = Decimal(str(hours)), Decimal(str(minutes))
        if (not hours.is_finite() or not minutes.is_finite()
                or not 0 <= hours <= 8760 or not 0 <= minutes < 60):
            raise ValueError
        total = hours * 3_600_000 + minutes * 60_000
        if not 1000 <= total <= 31_536_000_000:
            raise ValueError
        return int(total.to_integral_value())
    except (InvalidOperation, ValueError, OverflowError):
        raise ValueError("周期须为 1 秒至 365 天，分钟须小于 60") from None


def period_display(milliseconds: int) -> tuple[str, str]:
    hours, remaining = divmod(milliseconds, 3_600_000)
    minutes = Decimal(remaining) / 60_000
    return str(hours), format(minutes.normalize(), "f")


def condition_candidates(modules: dict[str, dict]) -> list[tuple[str, str]]:
    """Module keys usable as a timed condition, with display labels."""
    items: list[tuple[str, str]] = []
    for key, module in modules.items():
        if not isinstance(module, dict):
            continue
        try:
            recognition = recognition_module_for_key(key, modules)
        except ValueError:
            continue
        if recognition.get('recognize') not in ('image', 'text'):
            continue
        if module.get("category", "switch") not in CONDITION_CATEGORIES:
            continue
        items.append((key, str(module.get("name") or key)))
    items.sort(key=lambda item: item[1].casefold())
    return items


def recognition_condition(binding: dict, modules: dict[str, dict]) -> dict:
    key = str(binding.get("module_key") or "")
    try:
        recognition = recognition_module_for_key(key, modules)
    except ValueError as exc:
        raise ValueError(f'请选择图片或文字识别模块。{exc}') from exc
    if recognition.get('recognize') not in ('image', 'text'):
        raise ValueError("请选择图片或文字识别模块。")
    return {**copy.deepcopy(binding),
            "type": "ocr_match" if recognition['recognize'] == 'text' else "image_match"}


def _region(raw: object) -> tuple[int, int, int, int] | None:
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    try:
        value = tuple(int(part) for part in raw)
    except (TypeError, ValueError):
        return None
    return value if value[2] > 0 and value[3] > 0 else None  # type: ignore[return-value]


def module_condition_matches(module: dict | None,
                            source_screen: dict | None = None,
                            target_screen: dict | None = None) -> bool:
    """One-shot read-only recognition of a condition module.

    ``source_screen`` / ``target_screen`` 与播放器同一个口径：模块里的区域和
    模板尺寸是录制时的，换屏/换分辨率后必须按同样的比例换算再识别，否则
    定时插件在别的屏幕上永远认不出来。
    """
    if not isinstance(module, dict):
        raise ValueError("条件模块不存在。")
    mode = module.get("recognize", "image")
    region = _region(module.get("region"))
    if region is not None:
        from macroflow.execution.player.base import scale_screen_point

        left, top = scale_screen_point(region[0], region[1], source_screen, target_screen)
        right, bottom = scale_screen_point(
            region[0] + region[2], region[1] + region[3], source_screen, target_screen,
        )
        region = (left, top, max(1, right - left), max(1, bottom - top))
    if mode == "text":
        from macroflow.core.ocr import find_expected_match, matches_expected, recognize_region_with_boxes

        text, boxes = recognize_region_with_boxes(region)
        expected = str(module.get("expected_text", ""))
        match_mode = module.get("match_mode", "contains")
        return bool(matches_expected(text, expected, match_mode)
                    or find_expected_match(boxes, expected, match_mode) is not None)
    if mode != "image":
        raise ValueError("定时条件只支持图片或文字识别模块。")
    template = str(module.get("template", "")).strip()
    if not template:
        raise ValueError("条件模块缺少模板图片。")
    threshold = float(module.get("threshold", 0.85))
    from macroflow.core.image_match import find_template
    from macroflow.execution.player.base import screen_template_scale

    return find_template(
        resolve_path(template), threshold, region,
        scale=screen_template_scale(source_screen, target_screen),
    ) is not None


class IntervalPluginService:
    """Owns interval plugins, their monitor thread and their state machine."""

    def __init__(self, settings: dict[str, Any], *,
                 save_settings: Callable[[], None],
                 recognize: Callable[[dict], bool],
                 perform: Callable[[list[dict], str], bool],
                 busy: Callable[[], bool],
                 on_log: Callable[[str], None] | None = None,
                 on_state: Callable[[], None] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.settings = settings
        self.save_settings = save_settings
        self.recognize = recognize
        self.perform = perform
        self.busy = busy
        self._frozen = False
        # 暂停判定：边界的「忙」里包含暂停，但这也正是插件唯一能抢到播放器的
        # 口子——play_actions 会 resume() 把暂停解掉，所以暂停时必须挡住。
        self._paused: Callable[[], bool] = lambda: False
        # 插件线程起来时通知播放服务（边界等待用），默认不通知。
        self.on_log = on_log or (lambda _text: None)
        self.on_state = on_state or (lambda: None)
        self.clock = clock
        self._plugins: list[IntervalConditionPlugin] = []
        self._claim_lock = threading.Lock()
        self._exit = threading.Event()
        self._thread: threading.Thread | None = None
        self._error_logged: dict[str, str] = {}
        self.module_keys: set[str] = set()
        self.load()

    # ---- repository ---------------------------------------------------
    def load(self) -> None:
        raw = self.settings.get(SETTINGS_KEY)
        plugins: list[IntervalConditionPlugin] = []
        if isinstance(raw, list):
            for config in raw:
                if not isinstance(config, dict):
                    continue
                plugin = IntervalConditionPlugin(clock=self.clock)
                try:
                    plugin.configure(config)
                except Exception as exc:  # noqa: BLE001 - skip corrupt entries
                    self.on_log(f"定时插件配置无效，已跳过：{exc}")
                    continue
                plugins.append(plugin)
        for plugin in self._plugins:
            plugin.disable()
        self._plugins = plugins
        if self._frozen:
            # load() 也会在运行中被调用（重新加载设置）：新插件同样先冻住，
            # 别让它们带着满周期在暂停期间走完倒计时。这里逐个冻，不能走
            # pause()——它见 _frozen 已为真就直接返回了。
            for plugin in self._plugins:
                plugin.pause()

    def configs(self) -> list[dict]:
        return [copy.deepcopy(plugin.config) for plugin in self._plugins]

    def plugin(self, key: str) -> IntervalConditionPlugin | None:
        for plugin in self._plugins:
            if str(plugin.config.get("id") or "") == str(key):
                return plugin
        return None

    def status(self, key: str) -> str:
        plugin = self.plugin(key)
        return plugin.status() if plugin is not None else ""

    def new_config(self) -> dict:
        return {
            "id": uuid.uuid4().hex,
            "name": f"定时插件 {len(self._plugins) + 1}",
            "enabled": True,
            "interval_ms": 3_600_000,
            "condition": None,
            "actions": [],
            "trigger_on": "success",
            "recheck_ms": 60_000,
        }

    def save(self, config: dict) -> IntervalConditionPlugin:
        draft = copy.deepcopy(dict(config))
        key = str(draft.get("id") or "").strip() or uuid.uuid4().hex
        draft["id"] = key
        name = str(draft.get("name") or "").strip()
        if not name:
            raise ValueError("请填写插件名称")
        draft["name"] = name
        condition = draft.get("condition")
        module_key = str((condition or {}).get("module_key") or "") if isinstance(condition, dict) else ""
        if module_key and module_key not in self.module_keys:
            # 条件模块从库里删掉后，配置还留着旧键：存下去插件永不触发，也看不出原因。
            raise ValueError("条件模块已不在模块库中，请重新选择。")
        probe = IntervalConditionPlugin(clock=self.clock)
        probe.configure(draft)  # validates interval/trigger/actions shapes
        existing = self.plugin(key)
        if existing is None:
            plugin = probe
            self._plugins.append(plugin)
        else:
            existing.configure(draft)
            plugin = existing
        if self._frozen:
            # 暂停期间存的插件也必须冻住：configure() 把倒计时起点重算成「从现在起
            # 一个间隔」，墙钟却还在走，恢复后这一个间隔就白少算了。
            plugin.pause()
        self._persist()
        self.on_state()
        return plugin

    def delete(self, key: str) -> bool:
        plugin = self.plugin(key)
        if plugin is None:
            return False
        plugin.disable()
        self._plugins.remove(plugin)
        self._persist()
        self.on_state()
        return True

    def toggle(self, key: str, enabled: bool) -> bool:
        plugin = self.plugin(key)
        if plugin is None:
            return False
        config = copy.deepcopy(plugin.config)
        config["enabled"] = bool(enabled)
        plugin.configure(config)
        if self._frozen:
            # 暂停期间改设置：新配置把倒计时起点重算成「从现在起一个间隔」，
            # 但暂停时墙钟还在走，恢复后就白少算了整段暂停时间。
            plugin.pause()
        self._persist()
        self.on_state()
        return True

    def _persist(self) -> None:
        self.settings[SETTINGS_KEY] = [copy.deepcopy(plugin.config) for plugin in self._plugins]
        self.save_settings()

    # ---- runtime ------------------------------------------------------
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._exit.clear()
        self.arm_all()
        self._thread = threading.Thread(
            target=self._monitor, name="MacroFlowIntervalPlugins", daemon=True,
        )
        self._thread.start()

    def shutdown(self) -> None:
        self._exit.set()
        self.disarm_all()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2)
        if thread is None or not thread.is_alive():
            self._thread = None

    def arm_all(self) -> None:
        self._frozen = False
        for plugin in self._plugins:
            plugin.arm()

    def disarm_all(self) -> None:
        for plugin in self._plugins:
            plugin.disable()
        self.on_state()

    def _monitor(self) -> None:
        while not self._exit.wait(0.25):
            try:
                if self.busy():
                    continue
                self._sweep()
            except Exception:  # noqa: BLE001 - the monitor thread must survive
                self.on_log("定时插件检查异常：" + traceback.format_exc())

    def retry_after_errors(self) -> None:
        """模块库变了：识别失败的插件下一拍就重试，别等满一个重查间隔。

        check() 失败时已经先把 next_check 推后一个 recheck_ms，用户把模块
        改好之后，界面上的插件却要空等一个检测间隔才可能触发。
        """
        changed = bool(self._error_logged)
        self._error_logged.clear()
        if not changed:
            return
        for plugin in self._plugins:
            plugin.retry_soon()

    def pause(self) -> None:
        """执行暂停：所有插件的倒计时跟着冻住。

        重复的暂停（连按 F8、界面点一次再回调一次）直接忽略：插件按
        pause() 那一刻记起点，再冻一次会把起点往前挪，恢复时补多了。
        """
        if self._frozen:
            return
        self._frozen = True
        for plugin in self._plugins:
            plugin.pause()

    def resume(self) -> None:
        """执行恢复：倒计时从停下的地方接着走。"""
        if not self._frozen:
            return
        self._frozen = False
        for plugin in self._plugins:
            plugin.resume()

    def wake(self) -> None:
        """Sweep now: a run in progress just reached an action boundary.

        The monitor thread skips every sweep while something is running, so
        without this a plugin that came due could not start inside a long
        script. The runner is between two actions right now — that is the
        slot, even though it is still running (see
        ``PlaybackService.set_between_actions``).
        """
        self._sweep(between_actions=True)

    def _sweep(self, *, between_actions: bool = False) -> None:
        selected = self._claim_due(between_actions=between_actions)
        if selected is not None:
            self._spawn(*selected)

    def claim_hit(self, hwnd: int | None = None) -> dict | None:
        """Claim an inline block for the player that already owns the host run."""
        selected = self._claim_due(between_actions=True)
        if selected is None:
            return None
        plugin, claimed = selected
        generation = claimed['generation']

        def complete(success):
            plugin.finish(generation, success)
            self.on_state()

        return {
            'kind': 'success', 'delay_ms': 0,
            'log_subject': f"插件 · {plugin.config.get('name') or '定时插件'}",
            'actions': claimed['actions'], 'hwnd': hwnd,
            'condition_result': claimed['condition_result'],
            '_plugin_valid': lambda: not self._exit.is_set() and plugin.valid(generation),
            '_plugin_complete': complete,
        }

    def _claim_due(self, *, between_actions: bool = False):
        # A concurrent sweep can be waiting on OCR. Retry on a later tick or
        # action boundary instead of making the playback thread wait for it.
        if not self._claim_lock.acquire(blocking=False):
            return None
        try:
            return self._claim_due_locked(between_actions=between_actions)
        finally:
            self._claim_lock.release()

    def _claim_due_locked(self, *, between_actions: bool = False):
        for plugin in list(self._plugins):
            # 边界唤醒时播放器仍然算「在跑」（这一轮的线程还活着），只有宿主
            # 自己的忙——录制、快捷键脚本——才该把插件挡回去；暂停时也要挡住，
            # 插件抢来的 play_actions 会 resume() 把暂停解掉。
            if self._exit.is_set() or self._frozen or self._paused():
                return
            if not between_actions and self.busy():
                return
            key = str(plugin.config.get("id") or "")
            try:
                plugin.check(self.recognize)
                self._error_logged.pop(key, None)
            except Exception as exc:  # noqa: BLE001 - a bad module must not stop the rest
                text = str(exc)
                if self._error_logged.get(key) != text:
                    self._error_logged[key] = text
                    self.on_log(f"定时插件「{plugin.config.get('name')}」识别失败：{text}")
            if self._exit.is_set() or self._frozen or self._paused():
                return
            # Playback may have started while the idle monitor was recognizing.
            # Leave the result available for that worker's next action boundary.
            if not between_actions and self.busy():
                return
            claimed = plugin.claim()
            if claimed is not None:
                return plugin, claimed

    def _spawn(self, plugin: IntervalConditionPlugin, claimed: dict) -> None:
        threading.Thread(
            target=self._execute, args=(plugin, claimed),
            name="MacroFlowIntervalPluginRun", daemon=True,
        ).start()

    def _execute(self, plugin: IntervalConditionPlugin, claimed: dict) -> None:
        generation = int(claimed.get("generation") or 0)
        label = f"插件 · {plugin.config.get('name') or '定时插件'}"
        success = False
        try:
            if self._exit.is_set() or self._frozen or self._paused() or not plugin.valid(generation):
                return
            self.on_log(f"{label}：条件满足，执行 {len(claimed.get('actions') or [])} 个动作。")
            if self._exit.is_set() or self._frozen or self._paused() or not plugin.valid(generation):
                return
            success = bool(self.perform(list(claimed.get("actions") or []), label))
            if not success:
                self.on_log(f"{label}：播放器正忙，本次未执行。")
        except Exception as exc:  # noqa: BLE001 - report and keep the plugin alive
            self.on_log(f"{label} 执行失败：{exc}")
        finally:
            plugin.finish(generation, success)
            self.on_state()
