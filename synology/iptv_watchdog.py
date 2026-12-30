#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""IPTV 快速看门狗：并发探测当前全部频道源，有失效则以退出码 1 通知调度触发修复。

不改动 m3u、不调用 Emby；只有调度脚本在本脚本返回非 0 时才执行 light 深度换源。
"""
import os, sys, time
from concurrent.futures import ThreadPoolExecutor, as_completed

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
import iptv_filter as f

WATCH_LOG = os.path.join(f.M3U_DIR, 'iptv-watchdog.log')


def main():
    t0 = time.time()
    current = f.read_m3u(f.OUTPUT_M3U)
    if not current:
        print('m3u 为空，触发修复', flush=True)
        return 1
    with ThreadPoolExecutor(max_workers=f.WORKERS) as ex:
        futs = {ex.submit(f.quick_alive, item[1]): item[2] for item in current}
        dead = []
        alive = 0
        for fut in as_completed(futs):
            nm = futs[fut]
            ok, _ = fut.result()
            if ok:
                alive += 1
            else:
                dead.append(nm)
    dead.sort()
    stamp = f.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    msg = f'{stamp} 存活 {alive}/{len(current)} 失效 {len(dead)} 耗时 {time.time()-t0:.1f}s'
    if dead:
        msg += ' | ' + ', '.join(dead)
    print(msg, flush=True)
    # 无异常时每 6 小时记一次心跳，异常每次都记
    try:
        last_hb = 0
        if os.path.exists(WATCH_LOG):
            with open(WATCH_LOG, encoding='utf-8') as fp:
                lines = fp.readlines()
            import datetime
            for l in reversed(lines[-40:]):
                if '心跳' in l:
                    try:
                        last_hb = datetime.datetime.strptime(l[1:20], '%Y-%m-%d %H:%M:%S').timestamp()
                    except Exception:
                        pass
                    break
        if dead or time.time() - last_hb > 6 * 3600:
            prefix = '!' if dead else '心跳'
            with open(WATCH_LOG, 'a', encoding='utf-8') as fp:
                fp.write(f'[{prefix}] {msg}\n')
    except Exception:
        pass
    return 1 if dead else 0


if __name__ == '__main__':
    sys.exit(main())
