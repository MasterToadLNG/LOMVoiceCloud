# -*- coding: utf-8 -*-
"""Fail-open planning guard for transient gateway/planning failures."""


def build(planner, context, *args, **kwargs):
    error_formatter = kwargs.pop('error_formatter', None)
    try:
        return planner.build(*args, **kwargs)
    except Exception as exc:
        try:
            detail = error_formatter(exc) if error_formatter else ''
        except Exception:
            detail = ''
        print('  [计划失败] %s：%s'
              % (context, detail or str(exc)[:100]), flush=True)
        return None
