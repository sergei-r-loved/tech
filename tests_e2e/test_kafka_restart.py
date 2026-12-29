import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from helpers import compose, count, make_run, wait_for

from quarantine_plugin.plugin import _post_result

N_TESTS = 20  # тестов в одном батче
WORKERS = 8
PAUSE = 0.05  # между батчами одного потока
WARMUP = 2  # секунд нагрузки до отказа
AFTER = 3  # секунд нагрузки на одной копии


def test_kill_kafka_under_load(db, lb_url, lag, kill_app1, failed_attempts):
    stop = threading.Event()
    sent: list[tuple[str, bool, object]] = []
    lock = threading.Lock()

    def load():
        while not stop.is_set():
            run_id = str(uuid4())
            ok, status = _post_result(make_run(run_id, "failover", N_TESTS), lb_url)
            with lock:
                sent.append((run_id, ok, status))
            time.sleep(PAUSE)

    with ThreadPoolExecutor(WORKERS) as pool:
        workers = [pool.submit(load) for _ in range(WORKERS)]
        time.sleep(WARMUP)
        start = time.monotonic()
        compose("restart", "kafka")
        wait_for(
            lambda: _post_result(make_run(str(uuid4()), "probe", 1), lb_url, retry_attempts=1)[0],
            "приём снова отвечает 202",
            timeout=90,
        )
        downtime = time.monotonic() - start
        time.sleep(AFTER)
        stop.set()
        for w in workers:
            w.result()  # исключение из потока всплывёт здесь, а не потеряется

    run_ids = [r for r, _, _ in sent]
    print(
        f"\nбатчей {len(sent)}, до DOWN {downtime:.1f} с, "
        f"упало до ретрая {dict(failed_attempts)}, "
        f"итоговые статусы {Counter(str(s) for _, _, s in sent)}"
    )

    ok_ids = [r for r, ok, _ in sent if ok]
    lost_ids = [r for r, ok, _ in sent if not ok]
    lag.wait_zero(timeout=60)
    with db() as conn:
        assert count(conn, "run", ok_ids) == len(ok_ids)
        saved = count(conn, "run", lost_ids)
    print(f"простой {downtime:.1f} с, всего {len(sent)}, потеряно {len(lost_ids) - saved}")
    assert {s for _, _, s in sent} == {202}
