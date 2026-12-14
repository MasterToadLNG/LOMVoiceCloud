# -*- coding: utf-8 -*-
"""云端实时与预读并发额度计算。"""
from dataclasses import dataclass


@dataclass(frozen=True)
class ConcurrencyPlan:
    total: int
    realtime: int
    prefetch: int
    worker_threads: int
    reserved: int
    account_limit: int
    requested: int


def build_plan(account_limit=0, requested=0, prefetch_enabled=True,
               prefetch_workers=2, max_prefetch_workers=3):
    """在账号并发额度内分配实时与预读通道。

    实时始终保留 1 路。预读线程数受配置和全局上限约束。账号额度为 3 时
    使用全部 3 路（1 实时 + 2 预读）；额度更高时程序最多使用
    1 + max_prefetch_workers 路，剩余额度继续保留。
    """
    account_limit = max(0, int(account_limit or 0))
    requested = max(0, int(requested or 0))
    max_prefetch_workers = max(1, int(max_prefetch_workers or 1))
    prefetch_workers = max(
        1, min(int(prefetch_workers or 1), max_prefetch_workers))
    app_max = 1 + prefetch_workers if prefetch_enabled else 1

    if account_limit:
        if requested:
            total = min(app_max, account_limit, requested)
        else:
            total = min(app_max, account_limit)
    else:
        total = min(app_max, requested or 2)
    total = max(1, total)

    prefetch = max(0, total - 1) if prefetch_enabled else 0
    worker_threads = min(prefetch_workers, prefetch)
    reserved = max(0, account_limit - total) if account_limit else 0
    return ConcurrencyPlan(
        total=total,
        realtime=1,
        prefetch=prefetch,
        worker_threads=worker_threads,
        reserved=reserved,
        account_limit=account_limit,
        requested=requested,
    )
