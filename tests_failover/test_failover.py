import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import UTC, datetime
from uuid import uuid4

import httpx

from quarantine_plugin.plugin import Result, _post_result
from quarantine_plugin.plugin import (
    Test as ReportTest,
)  # имя Test pytest пытается собрать

N_TESTS = 20  # тестов в одном батче


def make_run(run_id: str) -> Result:
    return Result(
        run_id=run_id,
        repo="failover",
        commit="f00dcafe",
        started_at=datetime.now(UTC).isoformat(),
        tests=[
            ReportTest(
                nodeid=f"test_x.py::test_{i}",
                status="passed",
                duration=0.01,
                quarantined=False,
            )
            for i in range(N_TESTS)
        ],
    )


def count(db, table: str, run_ids: list[str]) -> int:
    query = f"SELECT count(*) FROM {table} WHERE run_id = ANY(%s)"
    return db.execute(query, (run_ids,)).fetchone()[0]


def test_same_run_id_from_10_threads(db, lb_url):
    threads = 10
    run = asdict(make_run(str(uuid4())))
    barrier = threading.Barrier(threads)

    def post(_):
        barrier.wait()  # все 10 стартуют разом, через балансировщик — на обе копии
        return httpx.post(f"{lb_url}/v1/runs", json=run, timeout=5).status_code

    with ThreadPoolExecutor(threads) as pool:
        statuses = sorted(pool.map(post, range(threads)))

    assert statuses == [200] * (threads - 1) + [202]
    assert count(db, "run", [run["run_id"]]) == 1
    assert count(db, "result", [run["run_id"]]) == N_TESTS


WORKERS = 8
PAUSE = 0.05  # между батчами одного потока
WARMUP = 2  # секунд нагрузки до отказа
AFTER = 3  # секунд нагрузки на одной копии


def test_kill_app1_under_load(db, lb_url, kill_app1, failed_attempts):
    stop = threading.Event()
    sent: list[tuple[str, bool, object]] = []
    lock = threading.Lock()

    def load():
        while not stop.is_set():
            run_id = str(uuid4())
            ok, status = _post_result(
                make_run(run_id), lb_url
            )  # клиент с ретраями плагина
            with lock:
                sent.append((run_id, ok, status))
            time.sleep(PAUSE)

    with ThreadPoolExecutor(WORKERS) as pool:
        workers = [pool.submit(load) for _ in range(WORKERS)]
        time.sleep(WARMUP)
        seconds_to_down = kill_app1()  # блокирует, пока HAProxy не пометит app1 DOWN
        time.sleep(AFTER)
        stop.set()
        for w in workers:
            w.result()  # исключение из потока всплывёт здесь, а не потеряется

    run_ids = [r for r, _, _ in sent]
    print(
        f"\nбатчей {len(sent)}, до DOWN {seconds_to_down:.1f} с, "
        f"упало до ретрая {dict(failed_attempts)}, "
        f"итоговые статусы {Counter(str(s) for _, _, s in sent)}"
    )

    lost = [(r, s) for r, ok, s in sent if not ok]
    assert not lost, f"не доставлены после всех ретраев: {len(lost)}, первые {lost[:3]}"
    assert count(db, "run", run_ids) == len(run_ids)
    assert count(db, "result", run_ids) == len(run_ids) * N_TESTS
