# -*- coding: utf-8 -*-
import json
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'desktop'))
sys.path.insert(0, str(ROOT / 'engine'))

import diagnostics


class DiagnosticBundleTests(unittest.TestCase):
    def test_bundle_contains_diagnostics_but_not_config_secrets(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            install_root = root / 'install'
            app_root = install_root / 'app'
            user_root = root / 'user'
            user_data = user_root / 'data'
            game = root / 'game'
            for path in (
                    app_root / 'desktop',
                    app_root / 'plugin' / 'bin',
                    app_root / 'bepinex',
                    user_data,
                    user_root,
                    game / 'BepInEx'):
                path.mkdir(parents=True, exist_ok=True)

            (app_root / 'product.json').write_text(
                json.dumps({'product_version': '0.1.3'}),
                encoding='utf-8')
            for path in (
                    app_root / 'desktop' / 'app.py',
                    app_root / 'desktop' / 'bepinex_install.py',
                    app_root / 'desktop' / 'diagnostics.py',
                    app_root / 'plugin' / 'bin' / 'LomVoiceSpy.dll',
                    app_root / 'bepinex' /
                    'BepInEx_win_x64_5.4.23.2.zip',
                    install_root / 'LOMVoiceCloud.exe',
                    install_root / '启动器.exe',
                    install_root / 'Uninstall.exe'):
                path.write_bytes(b'test-file')

            (user_root / 'config.json').write_text(json.dumps({
                'gateway_invite_code': 'INVITE-SECRET',
                'breeze_api_key': 'BREEZE-SECRET',
            }), encoding='utf-8')
            (user_data / 'render_log.jsonl').write_text(
                json.dumps({
                    'ts': '2026-12-11 20:00:00',
                    'voice_slot': 'core_player',
                    'emotion': '愤怒',
                    'text': '测试台词',
                    'instr': 'SECRET PROMPT',
                    'api_key': 'API-KEY-SECRET',
                }, ensure_ascii=False) + '\n',
                encoding='utf-8')
            (user_data / 'lines.jsonl').write_text(
                '{"speaker":"赵活","text":"测试台词"}\n',
                encoding='utf-8')
            (user_data / 'plugin_runtime.json').write_text(
                json.dumps({
                    'version': '0.1.2',
                    'hooks': {
                        'Fungus.SayDialog:Say': 'patched',
                    },
                    'hook_ok': 1,
                    'lomassistant_detected': True,
                }),
                encoding='utf-8')
            (user_root / 'bepinex_install_manifest.json').write_text(
                '{"version":1,"games":{}}', encoding='utf-8')
            (game / 'BepInEx' / 'LogOutput.log').write_text(
                'BepInEx log', encoding='utf-8')
            mod_dir = game / 'BepInEx' / 'plugins' / 'LOMAssistant'
            mod_dir.mkdir(parents=True, exist_ok=True)
            (mod_dir / 'LOMAssistant.dll').write_bytes(b'fake-mod')

            output = root / 'diagnostic.zip'
            diagnostics.export_bundle(
                output,
                app_root,
                user_root,
                user_data,
                product_version='0.1.3',
                game_path=game,
                ui_log=(
                    '[UI] recent log\n'
                    '[当前台词] 赵活：测试台词\n'
                    '[启动] https://gateway.test/test/auth/exchange'),
                voice_process_running=True,
                gateway_url='https://gateway.test',
                product_mode=True)

            self.assertTrue(output.is_file())
            with zipfile.ZipFile(output) as archive:
                names = archive.namelist()
                self.assertNotIn('config.json', names)
                self.assertIn('summary.json', names)
                self.assertIn('logs/render_log.tail.jsonl', names)
                self.assertIn('logs/lines.tail.jsonl', names)
                self.assertNotIn('logs/BepInEx.LogOutput.log', names)
                self.assertIn('ui/ui_visible.log', names)
                combined = b'\n'.join(
                    archive.read(name) for name in names
                    if not name.endswith('/'))
                self.assertNotIn(b'INVITE-SECRET', combined)
                self.assertNotIn(b'BREEZE-SECRET', combined)
                self.assertNotIn(b'API-KEY-SECRET', combined)
                self.assertNotIn(b'SECRET PROMPT', combined)
                self.assertNotIn(b'gateway.test', combined)
                self.assertNotIn('测试台词'.encode('utf-8'), combined)
                self.assertNotIn('赵活'.encode('utf-8'), combined)
                self.assertNotIn(str(root).encode('utf-8'), combined)
                record = json.loads(
                    archive.read(
                        'logs/render_log.tail.jsonl').decode('utf-8'))
                self.assertEqual(record['voice_slot'], 'core_player')
                self.assertTrue(record['instr_redacted'])
                self.assertTrue(record['text_redacted'])
                line_record = json.loads(
                    archive.read(
                        'logs/lines.tail.jsonl').decode('utf-8'))
                self.assertTrue(line_record['speaker_redacted'])
                self.assertTrue(line_record['text_redacted'])
                summary = json.loads(
                    archive.read('summary.json').decode('utf-8'))
                self.assertTrue(summary['gateway_configured'])
                self.assertTrue(summary['gateway_host_sha256'])
                self.assertEqual(summary['app_root'], '<APP_ROOT>')
                self.assertEqual(summary['game_path'], '<GAME_DIR>')
                self.assertEqual(
                    summary['plugin_runtime']['runtime']['hooks'][
                        'Fungus.SayDialog:Say'],
                    'patched')
                self.assertTrue(summary['mod_compatibility'][
                    'lomassistant_detected'])
                self.assertIn('maintenance', summary)
                self.assertEqual(
                    summary['maintenance']['render']['records'], 1)
                self.assertIn('compatibility', summary)
                self.assertEqual(
                    summary['compatibility']['matrix_version'], 1)
                self.assertEqual(
                    summary['bepinex_plugins'][0]['path'],
                    'LOMAssistant/LOMAssistant.dll')
                self.assertEqual(
                    summary['bepinex_plugins'][0]['bytes'], 8)
                self.assertNotIn(
                    str(root).encode('utf-8'),
                    json.dumps(summary).encode('utf-8'))
                ui_text = archive.read(
                    'ui/ui_visible.log').decode('utf-8')
                self.assertIn('dialog_lines_omitted=1', ui_text)
                self.assertNotIn('测试台词', ui_text)

    def test_malformed_jsonl_never_keeps_raw_secret(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'render_log.jsonl'
            path.write_text(
                '{bad INVITE-SECRET API-KEY-SECRET\n',
                encoding='utf-8')
            text = diagnostics._sanitized_jsonl_tail(path)
            self.assertNotIn('INVITE-SECRET', text)
            self.assertNotIn('API-KEY-SECRET', text)
            row = json.loads(text)
            self.assertTrue(row['malformed'])
            self.assertTrue(row['sha256'])


if __name__ == '__main__':
    unittest.main()
