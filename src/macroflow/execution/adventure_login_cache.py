"""Keep each 4399 account's latest login cache ready using MacroFlow's built-in SSJJAccountVault."""
from __future__ import annotations

from pathlib import Path

from macroflow.services.ssjj_accounts import SSJJAccountVault

SKIPPED = '登录缓存未更新，本次沿用当前缓存继续启动'


class AdventureLoginCache:
    """Native login-cache preflight and handoff built on SSJJAccountVault."""

    def __init__(self, vault: SSJJAccountVault | None = None, *, game_dir: Path | str | None = None) -> None:
        self.vault = vault or SSJJAccountVault()
        self.configured_override = Path(game_dir) if game_dir is not None else None
        self.expected_game = None
        self.ready = False
        self.status = ''

    def configured_directory(self) -> Path:
        """Return resolved game directory containing MicroClient64/MicroClient.exe."""
        detected = self.vault.detect_game_dir(self.configured_override)
        if detected is None:
            self.ready = False
            raise RuntimeError('未配置有效的生死狙击客户端目录，请在「管理 → 生死狙击多账号直登」中指定游戏目录')
        return detected.resolve()

    def preflight(self, game_dir=None) -> None:
        """Validate setup once before restart; configuration mismatch only skips cache handling."""
        if game_dir is not None:
            self.expected_game = game_dir
        try:
            configured = self.configured_directory()
            if self.expected_game is not None and configured != Path(self.expected_game).resolve():
                raise ValueError('已配置客户端目录与当前启动实例目录不一致')
        except Exception as exc:
            self.ready = False
            self.status = f'{exc}，本次跳过登录缓存处理'
            return
        self.ready = True
        self.status = '内置多账号登录缓存已就绪，登录前自动保存最近登录账户的缓存'

    def prepare(self, stopped=None) -> None:
        """Save active cache and switch to default/latest account without blocking workflow."""
        if not self.ready:
            self.preflight()
        if not self.ready:
            return
        try:
            result = self.vault.prepare_login(self.expected_game)
        except Exception:
            self.status = SKIPPED
            return
        self.status = result.get('message') or SKIPPED
