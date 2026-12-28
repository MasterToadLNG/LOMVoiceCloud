# -*- coding: utf-8 -*-
import os
import sys
import unittest
from contextlib import redirect_stdout
from io import StringIO


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'engine'))

import console_style


class ConsoleStyleTests(unittest.TestCase):
    def test_highlight_can_be_disabled(self):
        self.assertEqual(console_style.highlighted('测试', False), '测试')

    def test_highlight_has_reset_sequence(self):
        value = console_style.highlighted('测试', True)
        self.assertIn('测试', value)
        self.assertTrue(value.endswith(console_style.RESET))

    def test_current_text_includes_status(self):
        output = StringIO()
        with redirect_stdout(output):
            console_style.print_current_text(
                '测试', enabled=False, status='缓存')
        self.assertIn('▶ 当前台词：[缓存] 测试', output.getvalue())

    def test_current_text_includes_mod_tag_before_status(self):
        output = StringIO()
        with redirect_stdout(output):
            console_style.print_current_text(
                '测试', enabled=False, status='云端生成',
                tag='[mod] ')
        self.assertIn(
            '▶ 当前台词：[mod] [云端生成] 测试',
            output.getvalue())

    def test_current_text_falls_back_when_arrow_is_not_encodable(self):
        class GbkStream:
            encoding = 'gbk'

            def __init__(self):
                self.parts = []

            def write(self, value):
                if '▶' in value:
                    raise UnicodeEncodeError(
                        'gbk', value, value.index('▶'), value.index('▶') + 1,
                        'illegal multibyte sequence')
                self.parts.append(value)
                return len(value)

            def flush(self):
                pass

        stream = GbkStream()
        with redirect_stdout(stream):
            console_style.print_current_text(
                '测试', enabled=False, status='合成')
        output = ''.join(stream.parts)
        self.assertIn('>> 当前台词：[合成] 测试', output)


if __name__ == '__main__':
    unittest.main()
