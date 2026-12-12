"""Deliver workflow and test messages through a Feishu custom bot."""
from __future__ import annotations

import base64
from contextlib import closing
from datetime import datetime
import hmac
from http.client import HTTPException, HTTPSConnection
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Callable


_HOST = 'open.feishu.cn'
_WEBHOOK = re.compile(r'https://open\.feishu\.cn(/open-apis/bot/v2/hook/([A-Za-z0-9_-]+))')
_LINK = re.compile(r'https?://[^\s<>]+', re.IGNORECASE)
_SOCKET_TIMEOUT = 5
_DELIVERY_WAIT = 6
_RESPONSE_LIMIT = 16 * 1024


def _config_path() -> Path:
    return Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'MacroFlowStudio' / 'feishu-bot.json'


def _clean_text(value: str, private_values: tuple[str, ...], limit: int) -> str:
    text = _LINK.sub('（链接已省略）', value)
    for private_value in private_values:
        if private_value:
            text = text.replace(private_value, '（已隐藏）')
    return ' '.join(text.replace('<', '＜').replace('>', '＞').split())[:limit]


def _workflow_failure_text(label: str, detail: str, stamp: int,
                          private_values: tuple[str, ...]) -> str:
    event_time = datetime.fromtimestamp(stamp).astimezone().strftime('%Y-%m-%d %H:%M:%S %z')
    reason = detail.partition('Traceback (most recent call last):')[0]
    return '\n'.join((
        'MacroFlow 工作流失败',
        f'工作流：{_clean_text(label, private_values, 160)}',
        f'失败时间：{event_time}',
        f'原因：{_clean_text(reason, private_values, 1500) or "执行失败"}',
    ))


def _deliver(stamp: int, make_text: Callable[[tuple[str, ...]], str]) -> tuple[bool, str | None]:
    if os.environ.get('MACROFLOW_DISABLE_FEISHU') == '1':
        return False, None
    try:
        config = json.loads(_config_path().read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return False, None
    except (OSError, ValueError, RecursionError):
        return False, '飞书通知发送失败，无法读取本机机器人配置。'
    if not isinstance(config, dict):
        return False, '飞书通知发送失败，本机机器人配置格式无效。'
    webhook, secret = config.get('webhook'), config.get('secret', '')
    match = _WEBHOOK.fullmatch(webhook.strip()) if isinstance(webhook, str) else None
    if match is None or not isinstance(secret, str):
        return False, '飞书通知发送失败，请检查机器人 Webhook 和签名配置。'
    try:
        secret_key = f'{stamp}\n{secret}'.encode('utf-8') if secret else b''
    except UnicodeEncodeError:
        return False, '飞书通知发送失败，机器人签名配置编码无效。'
    path, token = match.groups()
    payload = {'msg_type': 'text', 'content': {'text': make_text((secret, token))}}
    if secret_key:
        signature = hmac.digest(secret_key, b'', 'sha256')
        payload.update(timestamp=str(stamp), sign=base64.b64encode(signature).decode('ascii'))
    try:
        with closing(HTTPSConnection(_HOST, timeout=_SOCKET_TIMEOUT)) as connection:
            connection.request('POST', path, body=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                               headers={'Content-Type': 'application/json; charset=utf-8'})
            response = connection.getresponse()
            if not 200 <= response.status < 300:
                return False, f'飞书通知发送失败，HTTP {response.status}。'
            body = response.read(_RESPONSE_LIMIT + 1)
        result = json.loads(body) if len(body) <= _RESPONSE_LIMIT else None
    except (OSError, HTTPException, ValueError, RecursionError):
        return False, '飞书通知发送失败，未收到有效的机器人响应。'
    code = result.get('code') if isinstance(result, dict) else None
    if type(code) is not int:
        return False, '飞书通知发送失败，机器人响应缺少结果码。'
    if code:
        return False, f'飞书通知发送失败，机器人返回错误码 {code}。'
    return True, None


def send_test_message(on_result: Callable[[bool, str], None]) -> None:
    """Send one test message and report the result from the delivery thread."""
    stamp = int(time.time())

    def deliver() -> None:
        ok, message = _deliver(stamp, lambda _private_values: 'MacroFlow 飞书机器人测试消息')
        if ok:
            message = '飞书测试消息已发送。'
        on_result(ok, message or '未找到本机机器人配置 feishu-bot.json。')

    try:
        threading.Thread(target=deliver, name='MacroFlowFeishuTest', daemon=True).start()
    except RuntimeError:
        on_result(False, '飞书通知发送失败，无法启动发送线程。')


def notify_workflow_failure(event: dict, *, log: Callable[[str], None],
                            background: bool = False) -> None:
    if event.get('workflow_id') is None or event.get('stopped') or event.get('test_mode'):
        return
    kind = event.get('kind')
    if not ((kind == 'finished' and event.get('ok') is False)
            or (kind == 'workflow_recovery' and event.get('phase') == 'failed')):
        return
    label = str(event.get('label') or '未命名工作流')
    detail = str(event.get('detail') or '执行失败')
    stamp = int(time.time())
    event_time = event.get('occurred_at', stamp)
    result = []

    def deliver() -> None:
        ok, message = _deliver(stamp, lambda private_values: _workflow_failure_text(
            label, detail, event_time, private_values))
        if ok:
            message = '已发送飞书工作流失败通知。'
        if background and message:
            log(message)
        result.append(message)

    worker = threading.Thread(target=deliver, name='MacroFlowFeishu', daemon=True)
    try:
        worker.start()
    except RuntimeError:
        log('飞书通知发送失败，无法启动发送线程。')
        return
    if not background:
        worker.join(_DELIVERY_WAIT)
        if worker.is_alive():
            log('飞书通知发送超时，未确认是否送达。')
        elif result and result[0]:
            log(result[0])
