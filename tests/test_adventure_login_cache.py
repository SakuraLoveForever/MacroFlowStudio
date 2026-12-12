from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import Mock
from urllib.parse import quote

from macroflow.execution.adventure_login_cache import AdventureLoginCache
from macroflow.services.ssjj_accounts import SSJJAccountVault, inspect_cookie_db


class AdventureLoginCacheTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.game = self.root / 'SSJJ-4399'
        (self.game / 'MicroClient64').mkdir(parents=True)
        (self.game / 'MicroClient64' / 'MicroClient.exe').write_bytes(b'MZ')
        self.vault = Mock()
        self.vault.detect_game_dir.return_value = self.game
        self.cache = AdventureLoginCache(vault=self.vault, game_dir=self.game)
        self.cache.preflight(self.game)

    def test_prepare_uses_vault_prepare_login_and_reports_message(self):
        self.vault.prepare_login.return_value = {'status': 'switched', 'message': '已切换到「甲」的登录缓存，下次登录使用该账户。'}
        self.cache.prepare()
        self.vault.prepare_login.assert_called_once_with(self.game)
        self.assertEqual(self.cache.status, '已切换到「甲」的登录缓存，下次登录使用该账户。')

    def test_cache_failure_never_blocks_launch(self):
        self.vault.prepare_login.side_effect = RuntimeError('PRIVATE_CREDENTIAL')
        self.cache.prepare()
        self.assertIn('沿用当前缓存', self.cache.status)
        self.assertNotIn('PRIVATE_CREDENTIAL', self.cache.status)

    def test_prepare_preflights_when_not_already_preflighted(self):
        self.cache.ready = False
        self.vault.prepare_login.return_value = {'status': 'ready', 'message': '下次登录使用「甲」，当前缓存已是该账户。'}
        self.cache.prepare()
        self.vault.prepare_login.assert_called_once()

    def test_directory_mismatch_skips_cache_handling(self):
        other = self.root / 'other'
        self.cache.preflight(other)
        self.cache.prepare()
        self.vault.prepare_login.assert_not_called()
        self.assertIn('跳过登录缓存处理', self.cache.status)

    def test_missing_game_dir_raises_explicit_error(self):
        self.vault.detect_game_dir.return_value = None
        cache = AdventureLoginCache(vault=self.vault)
        with self.assertRaisesRegex(RuntimeError, '生死狙击客户端目录'):
            cache.configured_directory()


class AdventureLoginCacheVaultIntegrationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.game = self.root / 'SSJJ-4399'
        (self.game / 'MicroClient64').mkdir(parents=True)
        (self.game / 'MicroClient64' / 'MicroClient.exe').write_bytes(b'MZ')
        self.cache_dir = self.root / 'Microclient_64'
        self.cache_dir.mkdir(parents=True)
        self.vault = SSJJAccountVault(
            vault_dir=self.root / 'vault',
            cache_dir=self.cache_dir,
            handytools_dir=self.root / 'ht-unused',
            running_probe=lambda: False,
        )
        self.login_cache = AdventureLoginCache(vault=self.vault, game_dir=self.game)
        self.login_cache.preflight(self.game)

    def _write_cookies(self, *, pauth: str, uid_phone: str, nick: str) -> None:
        path = self.cache_dir / 'Cookies'
        path.unlink(missing_ok=True)
        expiry = int((time.time() + 11644473600 + 86400) * 1000000)
        with closing(sqlite3.connect(path)) as db:
            db.execute('CREATE TABLE cookies(host_key TEXT,name TEXT,value TEXT,expires_utc INTEGER,persistent INTEGER)')
            for name, val in (('Pauth', pauth), ('Uauth', f'u-{pauth[:6]}'), ('Xauth', f'x-{pauth[:6]}')):
                db.execute('INSERT INTO cookies VALUES(?,?,?,?,?)', ('.4399.com', name, val, expiry, 1))
            db.execute('INSERT INTO cookies VALUES(?,?,?,?,?)', ('.4399.com', 'Puser', uid_phone, expiry, 1))
            db.execute('INSERT INTO cookies VALUES(?,?,?,?,?)', ('.4399.com', 'Pnick', quote(nick), expiry, 1))
            db.commit()

    def test_shared_phone_two_accounts_switch_by_default_selection_and_corrupt_log(self):
        # Simulate two 4399 accounts sharing phone Puser but distinct Pauth leading UIDs
        self._write_cookies(pauth='3406844606|111|abc', uid_phone='18300000269', nick='上杉绘梨衣x路明非')
        self.login_cache.prepare()
        self.assertIn('上杉绘梨衣x路明非', self.login_cache.status)

        self._write_cookies(pauth='3830641014|222|def', uid_phone='18300000269', nick='864923710c')
        self.login_cache.prepare()
        self.assertIn('864923710c', self.login_cache.status)

        accounts = self.vault.list_accounts()
        self.assertEqual(len(accounts), 2)
        self.assertEqual({a['uid'] for a in accounts}, {'3406844606', '3830641014'})

        # Selecting first account as default switches cache back to it even with Corrupt Index log
        first = next(a for a in accounts if a['uid'] == '3406844606')
        self.vault.set_default_account_id(first['id'])
        debug_log = self.game / 'MicroClient64' / 'debug.log'
        debug_log.write_text('ERROR: Corrupt Index file detected\n', encoding='utf-8')

        self.login_cache.prepare()
        self.assertIn('已切换到「上杉绘梨衣x路明非」', self.login_cache.status)
        self.assertEqual(inspect_cookie_db(self.cache_dir / 'Cookies')['uid'], '3406844606')
        self.assertFalse(debug_log.exists())
        self.assertTrue(any((self.vault.vault_dir / 'archived-logs').iterdir()))
